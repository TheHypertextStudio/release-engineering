package studio.hypertext.widgets

import android.app.WallpaperManager
import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProviderInfo
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.graphics.Point
import android.os.ParcelFileDescriptor
import androidx.glance.ExperimentalGlanceApi
import androidx.glance.GlanceId
import androidx.glance.appwidget.GlanceAppWidget
import androidx.glance.appwidget.GlanceAppWidgetManager
import androidx.glance.appwidget.GlanceAppWidgetReceiver
import androidx.glance.appwidget.SizeMode
import androidx.glance.appwidget.compose
import androidx.glance.appwidget.updateAll
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import androidx.test.uiautomator.By
import androidx.test.uiautomator.BySelector
import androidx.test.uiautomator.Direction
import androidx.test.uiautomator.UiDevice
import androidx.test.uiautomator.UiObject2
import androidx.test.uiautomator.Until
import kotlinx.coroutines.runBlocking
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File

/**
 * Arranges the device's real launcher, then photographs or records it.
 *
 * It runs as a test inside the app, so the widgets on the home screen are the app's own, placed and
 * drawn by the launcher. The Gradle plugin writes job.json and collects what this writes beside it.
 */
@RunWith(AndroidJUnit4::class)
class WidgetStage {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val device = UiDevice.getInstance(instrumentation)
    private val context: Context = instrumentation.targetContext
    private val job = JSONObject(shell("cat $FOLDER/job.json"))
    private val widgets = job.getJSONObject("widgets")
    private val launcher =
        checkNotNull(
            context.packageManager
                .resolveActivity(Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_HOME), 0)
                ?.activityInfo
                ?.packageName,
        ) { "This device has no launcher" }

    @Test
    fun perform() {
        shell("cmd alarm set-timezone ${job.getString("timezone")}")
        prepareDemo()
        quietStatusBar()
        job.getJSONArray("appearances").strings().forEach { appearance ->
            shell("cmd uimode night ${if (appearance == "dark") "yes" else "no"}")
            job.getJSONArray("capture").strings().forEach { name ->
                arrange(screen(name), appearance)
                shell("screencap -p $FOLDER/out/$name-$appearance.png")
            }
            job.getJSONArray("videos").objects().forEach { record(it, appearance) }
        }
    }

    private fun prepareDemo() {
        val name = job.optString("demo").ifEmpty { return }
        val demo = Class.forName(name).getDeclaredConstructor().newInstance()
        demo.javaClass.getMethod("prepare", Context::class.java).invoke(demo, context)
    }

    private fun quietStatusBar() {
        shell("settings put global sysui_demo_allowed 1")
        listOf(
            "enter",
            "clock -e hhmm 0941",
            "battery -e level 100 -e plugged false",
            "network -e wifi show -e level 4 -e fully true",
            "network -e mobile hide",
            "notifications -e visible false",
        ).forEach { shell("am broadcast -a com.android.systemui.demo -e command $it") }
    }

    private fun screen(name: String) =
        job.getJSONArray("screens").objects().first { it.getString("name") == name }

    /** Gives the launcher [screen] as its only layout and waits until it has drawn every widget. */
    private fun arrange(
        screen: JSONObject,
        appearance: String,
    ) {
        wallpaper(screen.optString("wallpaper-$appearance").ifEmpty { screen.optString("wallpaper-light") })
        write(layout(screen), "$FOLDER/layout.xml")
        shell("settings put secure launcher3.layout.provider studio.hypertext.widgets.layout")
        shell("pm clear $launcher")
        until("the launcher to forget its old widgets") { widgets.keys().asSequence().all { ids(it).isEmpty() } }
        shell("am start -W -a android.intent.action.MAIN -c android.intent.category.HOME")
        device.wait(Until.hasObject(By.pkg(launcher).depth(0)), WAIT)
        val placed = screen.getJSONArray("items").objects().map { it.getString("widget") }.filter { it.isNotEmpty() }
        val expected = placed.groupingBy { it }.eachCount()
        until("the launcher to add ${placed.joinToString()}") {
            expected.all { (widget, count) -> ids(widget).size >= count }
        }
        repeat(screen.getInt("page")) {
            device.findObject(By.pkg(launcher).scrollable(true))?.scroll(Direction.RIGHT, 1f)
        }
        placed.distinct().forEach(::draw)
        device.waitForIdle()
        Thread.sleep(SETTLE)
    }

    /** The layout format Launcher3 reads for a phone's first home screen. */
    private fun layout(screen: JSONObject): String {
        val dock =
            screen.getJSONArray("dock").strings().mapIndexed { rank, app ->
                """<appicon container="hotseat" screen="$rank" rank="$rank" x="$rank" y="0" ${launchable(app)} />"""
            }
        val items =
            screen.getJSONArray("items").objects().map { item ->
                val at = """container="desktop" screen="${screen.getInt("page")}" x="${item.getInt("x")}" y="${item.getInt("y")}""""
                if (item.getString("widget").isEmpty()) return@map "<appicon $at ${launchable(item.getString("app"))} />"
                val span = """spanX="${item.getInt("columns")}" spanY="${item.getInt("rows")}""""
                val receiver = info(item.getString("widget")).provider
                """<appwidget $at $span packageName="${receiver.packageName}" className="${receiver.className}" />"""
            }
        return (listOf("<workspace>") + dock + items + "</workspace>").joinToString("\n")
    }

    private fun launchable(app: String): String {
        val query = "cmd package resolve-activity --brief -a android.intent.action.MAIN -c android.intent.category.LAUNCHER"
        val activity = shell("$query $app").trim().lines().last()
        check(activity.startsWith("$app/")) { "This emulator has no app $app" }
        val name = activity.substringAfter('/').let { if (it.startsWith(".")) app + it else it }
        return """packageName="$app" className="$name""""
    }

    private fun wallpaper(path: String) {
        if (path.isEmpty()) return
        val bytes = shellBytes("cat $FOLDER/$path")
        withShellPermission { WallpaperManager.getInstance(context).setStream(bytes.inputStream()) }
    }

    /** The app redraws its own widget from the demo data. With no demo, the widget gets its preview. */
    @OptIn(ExperimentalGlanceApi::class)
    private fun draw(name: String) =
        runBlocking {
            val widget = glance(name)
            if (job.optString("demo").isNotEmpty()) {
                widget.updateAll(context)
                return@runBlocking
            }
            val manager = GlanceAppWidgetManager(context)
            ids(name).forEach { id ->
                val glanceId = manager.getGlanceIdBy(id)
                val size = manager.getAppWidgetSizes(glanceId).minBy { it.width.value }
                val views = PreviewAtAnySize(widget).compose(context, id = glanceId, size = size)
                AppWidgetManager.getInstance(context).updateAppWidget(id, views)
            }
        }

    private fun record(
        video: JSONObject,
        appearance: String,
    ) {
        arrange(screen(video.getString("screen")), appearance)
        val file = "$FOLDER/out/${video.getString("name")}-$appearance.mp4"
        val recorder = Thread { shell("screenrecord --bit-rate 24000000 $file") }
        recorder.start()
        try {
            until("the recording to start") { shell("ls $FOLDER/out").contains(File(file).name) }
            Thread.sleep(BEAT)
            video.getJSONArray("steps").objects().forEach(::act)
            Thread.sleep(BEAT)
        } finally {
            shell("pkill -INT screenrecord")
            recorder.join(WAIT)
        }
    }

    private fun act(step: JSONObject) {
        when (step.getString("do")) {
            "add" -> addFromPicker(step.getString("widget"))
            "tap" -> find(step.getString("text")).click()
            "home" -> device.pressHome()
            "pause" -> Thread.sleep((step.getDouble("seconds") * 1_000).toLong())
        }
        device.waitForIdle()
        Thread.sleep(BEAT)
    }

    /** Long-presses the home screen, opens Widgets, opens this app's section and taps Add. */
    private fun addFromPicker(name: String) {
        val before = ids(name).size
        val empty = Point(device.displayWidth / 2, device.displayHeight * 2 / 3)
        device.swipe(empty.x, empty.y, empty.x, empty.y, LONG_PRESS_STEPS)
        find("Widgets").click()
        Thread.sleep(BEAT)
        val app = context.applicationInfo.loadLabel(context.packageManager).toString()
        val info = info(name)
        scrollTo(By.text(app)).click()
        Thread.sleep(BEAT)
        val title = info.loadLabel(context.packageManager)
        scrollTo(By.textStartsWith(title)).click()
        Thread.sleep(BEAT)
        find("Add").click()
        until("the launcher to add $name") { ids(name).size > before }
        draw(name)
    }

    private fun scrollTo(target: BySelector): UiObject2 {
        repeat(MAX_SCROLLS) {
            device.wait(Until.findObject(target), 1_000)?.let { return it }
            device.findObject(By.pkg(launcher).scrollable(true))?.scroll(Direction.DOWN, 0.6f)
        }
        error("The widget picker does not show $target. On screen: ${onScreen()}")
    }

    private fun find(text: String): UiObject2 =
        device.wait(Until.findObject(By.text(text)), WAIT)
            ?: device.findObject(By.desc(text))
            ?: error("Nothing on screen says \"$text\". On screen: ${onScreen()}")

    private fun onScreen() = device.findObjects(By.text(".+".toPattern())).mapNotNull { it.text }.joinToString(" | ")

    private fun info(name: String): AppWidgetProviderInfo =
        AppWidgetManager
            .getInstance(context)
            .getInstalledProvidersForPackage(context.packageName, null)
            .let { all ->
                val receiver = widgets.getString(name).removePrefix(".")
                all.singleOrNull { it.provider.className == receiver || it.provider.className.endsWith(".$receiver") }
                    ?: error("No widget named $receiver. This app has: ${all.map { it.provider.className }}")
            }

    private fun ids(name: String): IntArray =
        AppWidgetManager.getInstance(context).getAppWidgetIds(
            ComponentName(context, info(name).provider.className),
        )

    private fun glance(name: String): GlanceAppWidget {
        val receiver = Class.forName(info(name).provider.className).getDeclaredConstructor().newInstance()
        return (receiver as? GlanceAppWidgetReceiver)?.glanceAppWidget ?: error("$name does not use Glance")
    }

    private fun until(
        what: String,
        ready: () -> Boolean,
    ) {
        val deadline = System.currentTimeMillis() + WAIT
        while (!ready()) {
            check(System.currentTimeMillis() < deadline) {
                shell("screencap -p $FOLDER/out/failure.png")
                "Waited ${WAIT / 1_000}s for $what"
            }
            Thread.sleep(250)
        }
    }

    private fun withShellPermission(block: () -> Unit) {
        val automation = instrumentation.uiAutomation
        automation.adoptShellPermissionIdentity()
        try {
            block()
        } finally {
            automation.dropShellPermissionIdentity()
        }
    }

    private fun write(
        text: String,
        path: String,
    ) {
        val (output, input) = instrumentation.uiAutomation.executeShellCommandRw("dd of=$path")
        ParcelFileDescriptor.AutoCloseOutputStream(input).use { it.write(text.encodeToByteArray()) }
        ParcelFileDescriptor.AutoCloseInputStream(output).use { it.readBytes() }
        shell("chmod 644 $path")
    }

    private fun shell(command: String) = shellBytes(command).decodeToString()

    private fun shellBytes(command: String): ByteArray =
        ParcelFileDescriptor
            .AutoCloseInputStream(instrumentation.uiAutomation.executeShellCommand(command))
            .use { it.readBytes() }

    private fun JSONArray.strings() = (0 until length()).map(::getString)

    private fun JSONArray.objects() = (0 until length()).map(::getJSONObject)

    private class PreviewAtAnySize(
        private val widget: GlanceAppWidget,
    ) : GlanceAppWidget() {
        override val sizeMode = SizeMode.Exact
        override val stateDefinition = widget.stateDefinition

        override suspend fun provideGlance(
            context: Context,
            id: GlanceId,
        ) = widget.providePreview(context, AppWidgetProviderInfo.WIDGET_CATEGORY_HOME_SCREEN)
    }

    private companion object {
        const val FOLDER = "/data/local/tmp/widget-collateral"
        const val WAIT = 60_000L
        const val SETTLE = 4_000L
        const val BEAT = 1_200L
        const val LONG_PRESS_STEPS = 160
        const val MAX_SCROLLS = 12
    }
}
