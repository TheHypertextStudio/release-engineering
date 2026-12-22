package studio.hypertext.flows

import java.io.File

/** What the player needs from the device it plays on. */
internal interface Phone {
    val height: Int

    /** Runs a shell command on the device and returns what it printed. */
    fun shell(command: String): String

    /** Saves a picture of the screen as [file]. */
    fun photograph(file: File)

    fun tap(
        x: Int,
        y: Int,
    )

    /** Moves a finger up or down the screen at [x]. */
    fun drag(
        x: Int,
        from: Int,
        to: Int,
    )

    fun sleep(milliseconds: Long) = Thread.sleep(milliseconds)

    /** Milliseconds from some fixed point. */
    fun now(): Long = System.nanoTime() / 1_000_000
}

/** The app under control: its [id], and the [activity] in its capture build that opens any screen. */
internal data class CaptureApp(
    val id: String,
    val activity: String,
)

/**
 * Opens the app where a flow starts, then does each step from outside the app, as a person would.
 *
 * @param pause how long the screen rests before each touch, so a viewer can follow. A test does not rest.
 * @param onBeat called at each `beat` once the screen has settled.
 */
internal class FlowPlayer(
    private val phone: Phone,
    private val app: CaptureApp,
    private val pause: Long = 0,
    private val onBeat: (String) -> Unit = {},
) {
    private var process = ""

    /** When the screen last settled. */
    private var settledAt = 0L

    /** What the screen showed after it settled, until something is done to it. */
    private var known: Screen? = null

    fun open(flow: Flow) {
        val names = "--es hypertext_collateral_screen ${flow.screen} --es hypertext_collateral_scenario ${flow.scenario}"
        val started = phone.shell("am start -W -S -n ${app.id}/${app.activity} $names")
        check("Error" !in started) { "The app did not open: ${started.trim()}" }
        waitUntil({ "${flow.screen} in ${flow.scenario} did not open: ${crash()}" }) {
            process = phone.shell("pidof ${app.id} || true").trim()
            process.isNotEmpty()
        }
        settle()
    }

    fun play(flow: Flow) =
        flow.steps.forEachIndexed { index, step ->
            try {
                play(step)
            } catch (problem: IllegalStateException) {
                throw IllegalStateException("Step ${index + 1}, $step: ${problem.message}", problem)
            }
        }

    private fun play(step: FlowStep) {
        when (step) {
            is FlowStep.Tap -> {
                tap(step.control)
            }

            is FlowStep.Type -> {
                type(step)
            }

            is FlowStep.ScrollTo -> {
                scrollTo(step.control)
            }

            is FlowStep.Back -> {
                rest()
                phone.shell("input keyevent KEYCODE_BACK")
            }

            is FlowStep.Expect -> {
                return expect(step)
            }

            is FlowStep.Beat -> {
                return onBeat(step.name)
            }
        }
        // Android hands the touch to the app a moment later. Until then the app still says it has settled.
        phone.sleep(DELIVERY)
        settle()
    }

    /** Reading the screen takes a while on its own, so this waits only for what is left of [pause]. */
    private fun rest() = phone.sleep((settledAt + pause - phone.now()).coerceAtLeast(0))

    private fun tap(name: String) {
        var control: Control? = null
        var screen: Screen? = null
        waitUntil({ missing(name, screen) }) {
            screen = look()
            control = screen?.find(name)
            if (control == null) known = null
            control != null
        }
        val target = checkNotNull(control)
        check(target.enabled) { "$name is disabled" }
        rest()
        phone.tap(target.bounds.centerX, target.bounds.centerY)
    }

    private fun type(step: FlowStep.Type) {
        check(step.text.all { it in ' '..'~' }) { "Android's input command types only plain ASCII" }
        tap(step.control)
        phone.sleep(DELIVERY)
        settle()
        // `input text` reads %s as a space, and the shell must not read anything else in the text.
        val words = step.text.replace("'", "'\\''").replace(" ", "%s")
        phone.shell("input text '$words'")
    }

    /** Goes down the largest list until the control shows or the list ends, then back up. */
    private fun scrollTo(name: String) {
        if (scroll(name, towardsEnd = true) || scroll(name, towardsEnd = false)) return
        error("Scrolling did not reach $name. Named controls: ${look().names()}.")
    }

    private fun scroll(
        name: String,
        towardsEnd: Boolean,
    ): Boolean {
        var screen = look()
        repeat(MAX_SCROLLS) {
            if (screen.find(name)?.let { it.bounds.centerY in 0 until phone.height } == true) return true
            val list =
                screen.controls
                    .filter { it.scrollable }
                    .maxByOrNull { it.bounds.width * it.bounds.height }
                    ?.bounds
                    ?: error("${missing(name, screen)} Nothing here scrolls.")
            val low = list.centerY + list.height / 4
            val high = list.centerY - list.height / 4
            phone.drag(list.centerX, if (towardsEnd) low else high, if (towardsEnd) high else low)
            phone.sleep(DELIVERY)
            settle()
            val before = screen
            screen = look()
            if (screen == before) return false
        }
        return false
    }

    private fun expect(step: FlowStep.Expect) {
        var screen: Screen? = null
        waitUntil({ if (step.gone) "it is still on screen" else unlike(step, screen) }) {
            val seen = look().also { screen = it }.find(step.control)
            val shown = seen != null && (step.text == null || seen.text == step.text)
            if (shown == step.gone) known = null
            shown != step.gone
        }
    }

    private fun unlike(
        step: FlowStep.Expect,
        screen: Screen?,
    ) = screen?.find(step.control)?.let { "it says \"${it.text}\"" } ?: missing(step.control, screen)

    private fun missing(
        name: String,
        screen: Screen?,
    ) = "Nothing on screen is named $name. Named controls: ${screen?.names()}."

    private fun look(): Screen = known ?: describe().also { known = it }

    /** Android describes the screen only while nothing on it moves, so a moving one gets a few tries. */
    private fun describe(): Screen {
        repeat(LOOKS) { runCatching { Screen.read(phone.shell(LOOK)) }.onSuccess { return it } }
        return Screen.read(phone.shell(LOOK))
    }

    /** Waits for the last thing the app reported to be that it settled. */
    private fun settle() {
        known = null
        waitUntil({ "The app never settled: ${crash()}" }) {
            check(phone.shell("pidof ${app.id} || true").trim() == process) { "The app stopped: ${crash()}" }
            lastEvent(phone.shell("logcat -d -v raw --pid=$process -s $EVENTS:I")) == "settled"
        }
        settledAt = phone.now()
    }

    private fun crash() =
        phone
            .shell("logcat -d -b crash -v raw -t 12")
            .trim()
            .ifEmpty { "it reported no crash" }

    private fun waitUntil(
        problem: () -> String,
        ready: () -> Boolean,
    ) {
        // Measured in time, because on a busy computer one look at the screen can take seconds.
        val deadline = phone.now() + PATIENCE
        while (!ready()) {
            if (phone.now() > deadline) error(problem())
            phone.sleep(RETRY)
        }
    }

    internal companion object {
        /** The log tag under which a capture build reports its events. */
        const val EVENTS = "HypertextCollateral"
        const val DELIVERY = 400L
        const val RETRY = 250L
        const val PATIENCE = 30_000L
        const val MAX_SCROLLS = 12
        const val LOOKS = 3

        // The command writes only to a file. Removing the last one keeps a failure from showing an old screen.
        const val DUMP = "/data/local/tmp/flow-screen.xml"
        const val LOOK = "rm -f $DUMP; uiautomator dump $DUMP && cat $DUMP"
        private val EVENT = Regex(""""event"\s*:\s*"([a-z]+)"""")

        /** The name of the last event in [log], or null when there is none. */
        fun lastEvent(log: String): String? =
            EVENT
                .findAll(log)
                .lastOrNull()
                ?.groupValues
                ?.get(1)
    }
}
