package studio.hypertext.flows

import groovy.json.JsonOutput
import java.io.Writer

/**
 * A touchscreen of its own, made with Android's `uinput` command. The app gets the same input a finger
 * gives it, and Android draws its touch dots, which it does only for real input devices.
 */
internal class Finger(
    private val process: Process,
    width: Int,
    height: Int,
) : AutoCloseable {
    private val commands: Writer = process.outputStream.writer()

    init {
        val axes =
            mapOf(
                "ABS_MT_SLOT" to 9,
                "ABS_MT_TRACKING_ID" to 65_535,
                "ABS_MT_POSITION_X" to width - 1,
                "ABS_MT_POSITION_Y" to height - 1,
            )
        val abilities =
            mapOf(
                "UI_SET_EVBIT" to listOf("EV_KEY", "EV_ABS"),
                "UI_SET_KEYBIT" to listOf("BTN_TOUCH"),
                "UI_SET_ABSBIT" to axes.keys,
                "UI_SET_PROPBIT" to listOf("INPUT_PROP_DIRECT"),
            )
        send(
            "register",
            "name" to "Flow finger",
            "vid" to 1,
            "pid" to 1,
            "bus" to "usb",
            "configuration" to abilities.map { (type, data) -> mapOf("type" to type, "data" to data) },
            "abs_info" to axes.map { (code, most) -> mapOf("code" to code, "info" to range(most)) },
        )
        Thread.sleep(REGISTER)
    }

    fun tap(
        x: Int,
        y: Int,
    ) = gesture(listOf(x to y))

    /** Slows down before it lifts, so a list stops where the finger does. */
    fun drag(
        x: Int,
        from: Int,
        to: Int,
    ) = gesture(
        (0..DRAG_FRAMES).map { frame ->
            val left = 1f - frame.toFloat() / DRAG_FRAMES
            x to from + ((to - from) * (1f - left * left * left)).toInt()
        },
    )

    private fun gesture(points: List<Pair<Int, Int>>) {
        points.forEachIndexed { index, (x, y) ->
            val at = listOf(EV_ABS, ABS_MT_POSITION_X, x, EV_ABS, ABS_MT_POSITION_Y, y) + SYNC
            send("inject", "events" to if (index == 0) DOWN + at else at)
            Thread.sleep(if (index == points.lastIndex) HOLD else FRAME)
        }
        send("inject", "events" to UP + SYNC)
    }

    private fun send(
        command: String,
        vararg values: Pair<String, Any>,
    ) {
        check(process.isAlive) { "Android refused a touchscreen: ${process.inputStream.bufferedReader().readText()}" }
        commands.write(JsonOutput.toJson(mapOf("id" to 1, "command" to command) + values) + "\n")
        commands.flush()
    }

    private fun range(most: Int) = mapOf("value" to 0, "minimum" to 0, "maximum" to most, "fuzz" to 0, "flat" to 0, "resolution" to 0)

    override fun close() {
        runCatching { commands.close() }
        process.destroy()
    }

    private companion object {
        const val REGISTER = 1_200L
        const val HOLD = 120L
        const val FRAME = 16L
        const val DRAG_FRAMES = 40

        // Linux input events, each a type, a code and a value.
        const val EV_ABS = 3
        const val ABS_MT_POSITION_X = 0x35
        const val ABS_MT_POSITION_Y = 0x36
        val SYNC = listOf(0, 0, 0)
        val DOWN = listOf(EV_ABS, 0x2f, 0, EV_ABS, 0x39, 1, 1, 0x14a, 1)
        val UP = listOf(EV_ABS, 0x39, -1, 1, 0x14a, 0)
    }
}
