package studio.hypertext.flows

import studio.hypertext.widgets.Emulator
import java.io.File
import java.util.concurrent.TimeUnit

/** The emulator as [FlowPlayer] uses it, and as a camera. */
internal class FlowDevice(
    private val emulator: Emulator,
) : Phone,
    AutoCloseable {
    private val size =
        Regex("""(\d+)x(\d+)""")
            .find(emulator.shell("wm size"))!!
            .groupValues
            .drop(1)
            .map(String::toInt)
    private val finger = Finger(emulator.start("uinput", "-"), size.first(), size.last())

    override val height = size.last()

    override fun shell(command: String) = emulator.shell(command)

    override fun tap(
        x: Int,
        y: Int,
    ) = finger.tap(x, y)

    override fun drag(
        x: Int,
        from: Int,
        to: Int,
    ) = finger.drag(x, from, to)

    override fun photograph(file: File) {
        shell("screencap -p $FOLDER/picture.png")
        emulator.adb("pull", "$FOLDER/picture.png", file.path)
    }

    /** Sets the appearance and gives the status bar the same quiet content in every run. */
    fun prepare(appearance: String) {
        shell("mkdir -p $FOLDER")
        shell("cmd uimode night ${if (appearance == "dark") "yes" else "no"}")
        shell("settings put global sysui_demo_allowed 1")
        listOf(
            // Entering twice without leaving adds a second Wi-Fi icon.
            "exit",
            "enter",
            "clock -e hhmm 0941",
            FULL_BATTERY,
            "network -e wifi show -e level 4 -e fully true",
            "network -e mobile hide",
            "notifications -e visible false",
        ).forEach(::statusBar)
    }

    private fun statusBar(command: String) = shell("am broadcast -a com.android.systemui.demo -e command $command")

    /** Records what [action] does, with a dot at every touch. When [action] fails there is no [file]. */
    fun record(
        file: File,
        action: () -> Unit,
    ) {
        val video = "$FOLDER/video.mp4"
        shell("rm -f $video")
        shell("settings put system show_touches 1")
        val recorder = emulator.start("screenrecord", "--bit-rate", "24000000", video)
        try {
            Emulator.waitFor("the recording to start", START_SECONDS) { "video.mp4" in shell("ls $FOLDER") }
            action()
            // The recorder writes a frame only when the screen is redrawn, so a still ending needs a change
            // nobody notices.
            sleep(ENDING)
            statusBar(FULL_BATTERY.replace("100", "99"))
            sleep(REDRAW)
            check(recorder.isAlive) { "The flow outlasted the ${LIMIT_MINUTES}-minute recording Android allows" }
        } finally {
            shell("settings put system show_touches 0")
            shell("pkill -INT screenrecord || true")
            if (!recorder.waitFor(STOP_SECONDS, TimeUnit.SECONDS)) recorder.destroyForcibly()
        }
        emulator.adb("pull", video, file.path)
    }

    override fun close() = finger.close()

    private companion object {
        const val FOLDER = "/data/local/tmp/flows"
        const val FULL_BATTERY = "battery -e level 100 -e plugged false"
        const val START_SECONDS = 60L
        const val STOP_SECONDS = 60L
        const val LIMIT_MINUTES = 3
        const val ENDING = 2_000L
        const val REDRAW = 300L
    }
}
