package studio.hypertext.flows

import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class FlowPlayerTest {
    /** A phone whose app shows [screens] in turn: each touch moves it on to the next. */
    private class FakePhone(
        private vararg val screens: String,
    ) : Phone {
        var shown = 0
        var log = """{"event":"changing"} {"event":"settled"}"""
        val did = mutableListOf<String>()
        override val height = 2400

        override fun shell(command: String): String {
            if (command.startsWith("am ") || command.startsWith("input ")) did += command
            return when {
                command.startsWith("pidof") -> "77\n"
                command.startsWith("logcat -d -b crash") -> "it broke"
                command.startsWith("logcat") -> log
                "uiautomator" in command -> dump(screens[shown])
                else -> ""
            }
        }

        override fun photograph(file: File) = Unit

        override fun tap(
            x: Int,
            y: Int,
        ) = moved("tap $x,$y")

        override fun drag(
            x: Int,
            from: Int,
            to: Int,
        ) = moved(if (to < from) "drag up" else "drag down")

        private var time = 0L

        override fun sleep(milliseconds: Long) {
            time += milliseconds
        }

        override fun now() = time

        private fun moved(what: String) {
            did += what
            shown = minOf(shown + 1, screens.lastIndex)
        }
    }

    private fun play(
        phone: FakePhone,
        vararg steps: FlowStep,
    ) = FlowPlayer(phone, CaptureApp("app", "app.Capture")).run {
        val flow = Flow("flow", "northline", "inbox", steps.toList())
        open(flow)
        play(flow)
    }

    private fun problem(
        phone: FakePhone,
        vararg steps: FlowStep,
    ) = assertThrows(IllegalStateException::class.java) { play(phone, *steps) }.message.orEmpty()

    @Test
    fun `opens the screen and taps the middle of a control`() {
        val phone = FakePhone(node("inbox.approve"), node("inbox.request-title", text = "Next & last"))
        play(phone, FlowStep.Tap("inbox.approve"), FlowStep.Expect("inbox.request-title", "Next & last"))
        assertTrue("collateral_screen inbox" in phone.did[0] && "collateral_scenario northline" in phone.did[0])
        assertEquals("tap 150,250", phone.did[1])
    }

    @Test
    fun `waits for a control to go, or to stop saying something`() {
        val title = node("request.title", text = "Email Halden")
        val phone = FakePhone(title + node("a"), node("request.title", text = "Next"))
        play(phone, FlowStep.Tap("a"), FlowStep.Expect("request.title", "Email Halden", gone = true))
        assertTrue("still" in problem(FakePhone(title), FlowStep.Expect("request.title", null, gone = true)))
    }

    @Test
    fun `says what the control showed instead`() {
        val phone = FakePhone(node("inbox.request-title", text = "Email Halden"))
        assertTrue("Email Halden" in problem(phone, FlowStep.Expect("inbox.request-title", "Something else")))
    }

    @Test
    fun `refuses a control a person could not press`() {
        assertTrue("disabled" in problem(FakePhone(node("a", enabled = false)), FlowStep.Tap("a")))
        assertTrue("2 controls" in problem(FakePhone(node("a") + node("a")), FlowStep.Tap("a")))
        assertTrue("Named controls: b" in problem(FakePhone(node("b")), FlowStep.Tap("a")))
    }

    @Test
    fun `scrolls down, then back up when the list ends`() {
        val list = """<node resource-id="list" scrollable="true" bounds="[0,0][1080,2000]"/>"""
        val phone = FakePhone(list, list + node("b"), list + node("b"), list + node("a"))
        play(phone, FlowStep.ScrollTo("a"))
        assertEquals(listOf("drag up", "drag up", "drag down"), phone.did.drop(1))
    }

    @Test
    fun `types spaces and quotes as written`() {
        val phone = FakePhone(node("a"))
        play(phone, FlowStep.Type("a", "Jordan's day"))
        assertEquals("""input text 'Jordan'\''s%sday'""", phone.did.last())
    }

    @Test
    fun `stops when the app never settles`() {
        val phone = FakePhone(node("a")).apply { log = """{"event":"settled"} {"event":"changing"}""" }
        assertTrue("never settled" in problem(phone))
    }

    private companion object {
        fun node(
            name: String,
            text: String = "",
            enabled: Boolean = true,
        ) = """<node resource-id="$name" text="${text.replace("&", "&amp;")}" enabled="$enabled" bounds="[100,200][200,300]"/>"""

        fun dump(nodes: String) =
            """
            UI hierchary dumped to: /data/local/tmp/flow-screen.xml
            <?xml version='1.0' encoding='UTF-8'?><hierarchy rotation="0"><node bounds="[0,0][1080,2400]">
            """.trimIndent() + nodes + "</node></hierarchy>"
    }
}
