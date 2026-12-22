package studio.hypertext.widgets

import groovy.json.JsonSlurper
import org.gradle.testfixtures.ProjectBuilder
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/** What the build file declares reaches the renderer and the emulator. */
class JobsTest {
    private val project = ProjectBuilder.builder().build()
    private val collateral: WidgetCollateralExtension

    init {
        project.pluginManager.apply(WidgetCollateralPlugin::class.java)
        collateral = project.extensions.getByType(WidgetCollateralExtension::class.java)
        collateral.widgets.register("clock") {
            receiver.set("ClockReceiver")
            size(4, 2)
        }
    }

    @Test
    fun `each widget is drawn once per appearance, at whole pixels`() {
        val cells = previews()
        assertEquals(listOf("clock-light.png", "clock-dark.png"), cells.map { File(it["out"].toString()).name })
        assertEquals(listOf(false, true), cells.map { it["night"] })
        assertEquals(setOf(360 to 212), cells.map { it["width"] to it["height"] }.toSet())
    }

    @Test
    fun `an app that ships a picker picture gets it redrawn in light`() {
        collateral.widgets.named("clock") { previewImage.set("widget_preview_clock") }
        val shipped = previews().last()
        assertEquals("widget_preview_clock.webp", File(shipped["out"].toString()).name)
        assertEquals(false, shipped["night"])
    }

    @Test
    fun `a preview can have its own size`() {
        collateral.widgets.named("clock") { previewSize(300, 100) }
        assertEquals(setOf(300 to 100), previews().map { it["width"] to it["height"] }.toSet())
    }

    @Test
    fun `a placed widget keeps its own size unless the screen gives another`() {
        collateral.screens.register("home") {
            place("clock", x = 0, y = 1)
            place("clock", x = 0, y = 3, columns = 2, rows = 1)
        }
        val home = stage(videos = false).list("screens").first { it["name"] == "home" }
        assertEquals(listOf(4 to 2, 2 to 1), home.list("items").map { it["columns"] to it["rows"] })
    }

    @Test
    fun `screenshots and videos are separate runs`() {
        collateral.screens.register("home") { place("clock", x = 0, y = 1) }
        collateral.videos.register("add") { addFromPicker("clock") }
        assertEquals(emptyList<Any>(), stage(videos = false)["videos"])
        assertEquals(listOf("home"), stage(videos = false)["capture"])
        assertEquals(emptyList<Any>(), stage(videos = true)["capture"])
        assertEquals(
            listOf(mapOf("do" to "add", "widget" to "clock", "setup" to emptyList<Any>())),
            stage(videos = true).list("videos").single()["steps"],
        )
    }

    @Test
    fun `a video with no screen starts on an empty home screen with the first screen's wallpaper`() {
        collateral.screens.register("home") {
            wallpaper.set(File("/light.png"))
            place("clock", x = 0, y = 1)
        }
        val blank = stage(videos = true).list("screens").last()
        assertEquals("home-light.png", blank["wallpaper-light"])
        assertEquals(emptyList<Any>(), blank["items"])
    }

    @Test
    fun `a misspelled widget or screen fails with the name`() {
        collateral.videos.register("add") { addFromPicker("clokc") }
        val wrongWidget = assertThrows(IllegalArgumentException::class.java) { collateral.stageJob(videos = true) }
        assertTrue(wrongWidget.message!!, "\"clokc\"" in wrongWidget.message!! && "clock" in wrongWidget.message!!)
        collateral.videos.named("add") { screen.set("hoem") }
        val wrongScreen = assertThrows(IllegalArgumentException::class.java) { collateral.stageJob(videos = true) }
        assertTrue(wrongScreen.message!!, "\"hoem\"" in wrongScreen.message!!)
    }

    @Test
    fun `setup steps travel with the widget they set up`() {
        collateral.videos.register("add") {
            addFromPicker("clock") {
                tap(name = "clock-setup.24-hour")
                type("Lisbon", name = "clock-setup.city")
                run("app.PickCity")
                tap("Done")
            }
            home()
        }
        val (add, home) = stage(videos = true).list("videos").single().list("steps")
        assertEquals(
            listOf(
                mapOf("do" to "tap", "name" to "clock-setup.24-hour"),
                mapOf("do" to "type", "name" to "clock-setup.city", "input" to "Lisbon"),
                mapOf("do" to "run", "class" to "app.PickCity"),
                mapOf("do" to "tap", "text" to "Done"),
            ),
            add["setup"],
        )
        assertEquals("home", home["do"])
    }

    @Test
    fun `a step names one control, one way`() {
        val video = collateral.videos.create("add")
        assertThrows(IllegalArgumentException::class.java) { video.tap() }
        assertThrows(IllegalArgumentException::class.java) { video.tap(text = "Done", name = "clock-setup.done") }
    }

    private fun previews(): List<Map<String, Any?>> =
        parse(collateral.previewJob(File("previews"), File("picker"))).list("widgets")

    private fun stage(videos: Boolean) = parse(collateral.stageJob(videos))

    @Suppress("UNCHECKED_CAST")
    private fun parse(json: String) = JsonSlurper().parseText(json) as Map<String, Any?>

    @Suppress("UNCHECKED_CAST")
    private fun Map<String, Any?>.list(key: String) = get(key) as List<Map<String, Any?>>
}
