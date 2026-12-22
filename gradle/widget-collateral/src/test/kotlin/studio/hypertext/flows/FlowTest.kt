package studio.hypertext.flows

import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

class FlowTest {
    private fun read(steps: String) = Flow.read("approve", "flow: approve\nscenario: northline\nopen: inbox\nsteps:\n$steps")

    private fun problem(steps: String) = assertThrows(IllegalArgumentException::class.java) { read(steps) }.message.orEmpty()

    @Test
    fun `reads every kind of step in order`() {
        val flow =
            read(
                """
                |  - expect: { control: inbox.request-title, text: Email Halden }
                |  - expect: { control: inbox.approve }
                |  - expect: { control: inbox.skip, gone: true }
                |  - tap: inbox.answer:beta
                |  - type: { control: inbox.reply, text: 42 }
                |  - scroll-to: inbox.reject
                |  - back
                |  - beat: approved
                """.trimMargin(),
            )
        assertEquals("inbox", flow.screen)
        assertEquals("northline", flow.scenario)
        assertEquals(
            listOf(
                FlowStep.Expect("inbox.request-title", "Email Halden"),
                FlowStep.Expect("inbox.approve", null),
                FlowStep.Expect("inbox.skip", null, gone = true),
                FlowStep.Tap("inbox.answer:beta"),
                FlowStep.Type("inbox.reply", "42"),
                FlowStep.ScrollTo("inbox.reject"),
                FlowStep.Back,
                FlowStep.Beat("approved"),
            ),
            flow.steps,
        )
    }

    @Test
    fun `refuses what it does not know`() {
        assertTrue("shake" in problem("  - shake: phone"))
        assertTrue("texts" in problem("  - expect: { control: a, texts: b }"))
        assertTrue("control" in problem("  - type: { text: b }"))
        assertTrue("single step" in problem("  - { tap: a, beat: b }"))
    }

    @Test
    fun `refuses a file named differently from its flow`() {
        val yaml = "flow: approve\nscenario: northline\nopen: inbox\nsteps: []"
        assertThrows(IllegalArgumentException::class.java) { Flow.read("reject", yaml) }
    }
}
