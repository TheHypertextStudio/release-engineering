package studio.hypertext.widgets

import android.app.WallpaperManager
import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProviderInfo
import android.content.ComponentName
import android.content.Context
import android.graphics.Point
import android.os.ParcelFileDescriptor
import android.os.SystemClock
import android.view.WindowManager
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
import androidx.test.runner.lifecycle.ActivityLifecycleCallback
import androidx.test.runner.lifecycle.ActivityLifecycleMonitorRegistry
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
import java.io.Writer
import java.time.LocalDate
import java.time.ZoneId
import kotlin.math.abs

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
    private val demo = job.optString("demo").ifEmpty { null }?.let { create<CollateralDemo>(it) }

    /**
     * Android records a window marked secure as black. This process holds only sample data once there is a
     * demo, so its windows may be recorded. The monitor keeps a weak reference, so this field keeps it alive.
     */
    private val showSecureWindows =
        ActivityLifecycleCallback { activity, _ -> activity.window.clearFlags(WindowManager.LayoutParams.FLAG_SECURE) }

    /** Asked through the shell, because Android hides the launcher from an app that does not declare it. */
    private val launcher =
        shell("cmd package resolve-activity --brief -a android.intent.action.MAIN -c android.intent.category.HOME")
            .trim()
            .lines()
            .last()
            .substringBefore('/')

    @Test
    fun perform() {
        shell("cmd alarm set-timezone ${job.getString("timezone")}")
        shell("settings put global auto_time 0")
        // An emulator that has just booted can start the app before it has noticed the app's widgets.
        until("Android to list this app's widgets") { providers().isNotEmpty() }
        if (demo != null) ActivityLifecycleMonitorRegistry.getInstance().addLifecycleCallback(showSecureWindows)
        job.getJSONArray("appearances").strings().forEach { appearance ->
            shell("cmd uimode night ${if (appearance == "dark") "yes" else "no"}")
            job.getJSONArray("capture").strings().forEach { name ->
                arrange(screen(name), appearance)
                shell("screencap -p $FOLDER/out/$name-$appearance.png")
            }
            job.getJSONArray("videos").objects().forEach { record(it, appearance) }
        }
    }

    /**
     * Sets the emulator's own clock, so a widget that shows the time agrees with the status bar. Android lets only
     * root change it, and the Google APIs emulator image has `su`.
     */
    private fun setClock() {
        val zone = ZoneId.of(job.getString("timezone"))
        val shown =
            LocalDate
                .now(zone)
                .atTime(HOUR, MINUTE)
                .atZone(zone)
                .toEpochSecond()
        val answer = shell("su 0 date @$shown")
        check(abs(System.currentTimeMillis() / 1_000 - shown) < CLOCK_SLACK) { "The clock did not change: $answer" }
    }

    private inline fun <reified T> create(name: String): T =
        Class.forName(name).getDeclaredConstructor().newInstance() as? T
            ?: error("$name does not implement ${T::class.java.name}")

    /** Runs after the wallpaper and appearance are set, because both make the status bar start over. */
    private fun quietStatusBar() {
        shell("settings put global sysui_demo_allowed 1")
        listOf(
            "enter",
            "clock -e hhmm %02d%02d".format(HOUR, MINUTE),
            FULL_BATTERY,
            "network -e wifi show -e level 4 -e fully true",
            "network -e mobile hide",
            "notifications -e visible false",
        ).forEach(::statusBar)
    }

    private fun statusBar(command: String) = shell("am broadcast -a com.android.systemui.demo -e command $command")

    private fun screen(name: String) = job.getJSONArray("screens").objects().first { it.getString("name") == name }

    /** Gives the launcher [screen] as its only layout and waits until it has drawn every widget. */
    private fun arrange(
        screen: JSONObject,
        appearance: String,
    ) {
        setClock()
        // Whatever the last capture changed is put back, so each one starts from the same sample data.
        demo?.prepare(context)
        wallpaper(screen.optString("wallpaper-$appearance").ifEmpty { screen.optString("wallpaper-light") })
        write(layout(screen), "$FOLDER/layout.xml")
        shell("settings put secure launcher3.layout.provider studio.hypertext.widgets.layout")
        val old =
            widgets
                .keys()
                .asSequence()
                .flatMap { ids(it).asSequence() }
                .toSet()
        shell("pm clear $launcher")
        val placed =
            screen
                .getJSONArray("items")
                .objects()
                .map { it.getString("widget") }
                .filter { it.isNotEmpty() }
        val expected = placed.groupingBy { it }.eachCount()
        // Usually the launcher restarts by itself, with new widgets before the old ones are seen to go. If
        // Android is still ending its old process, that start fails and nothing else tries again.
        until("the launcher to replace its widgets with ${placed.ifEmpty { listOf("none") }.joinToString()}") {
            if (!device.wait(Until.hasObject(By.pkg(launcher).depth(0)), RESTART)) {
                shell("am start -a android.intent.action.MAIN -c android.intent.category.HOME")
            }
            widgets.keys().asSequence().all { widget ->
                val now = ids(widget)
                now.none(old::contains) && now.size == (expected[widget] ?: 0)
            }
        }
        useUpFirstRunHint()
        repeat(screen.getInt("page")) {
            device.findObject(By.pkg(launcher).scrollable(true))?.scroll(Direction.RIGHT, 1f)
        }
        // Arranging takes a while, and the widgets are about to read the time.
        setClock()
        placed.distinct().forEach { widget ->
            ids(widget).forEach { demo?.placed(context, widget, it) }
            draw(widget)
        }
        device.waitForIdle(QUIET)
        quietStatusBar()
        Thread.sleep(SETTLE)
    }

    /** The dock bounces to teach swiping up until someone has come home three times and then opened the app list. */
    private fun useUpFirstRunHint() {
        repeat(3) {
            shell("am start -a android.settings.SETTINGS")
            Thread.sleep(BEAT)
            device.pressHome()
            Thread.sleep(BEAT)
        }
        val middle = device.displayWidth / 2
        until("the launcher to open its app list") {
            device.swipe(middle, device.displayHeight * 3 / 4, middle, device.displayHeight / 4, SWIPE_STEPS)
            device.wait(Until.hasObject(By.res(launcher, "apps_list_view")), BEAT)
        }
        Thread.sleep(BEAT)
        device.pressHome()
        device.wait(Until.gone(By.res(launcher, "apps_list_view")), WAIT)
    }

    /** The layout format Launcher3 reads for a phone's first home screen. */
    private fun layout(screen: JSONObject): String {
        val dock =
            screen.getJSONArray("dock").strings().mapIndexed { rank, app ->
                """<appicon container="hotseat" screen="$rank" rank="$rank" x="$rank" y="0" ${launchable(app)} />"""
            }
        val items =
            screen.getJSONArray("items").objects().map { item ->
                val cell = """x="${item.getInt("x")}" y="${item.getInt("y")}""""
                val at = """container="desktop" screen="${screen.getInt("page")}" $cell"""
                val app = item.getString("app")
                if (item.getString("widget").isEmpty()) return@map "<appicon $at ${launchable(app)} />"
                val span = """spanX="${item.getInt("columns")}" spanY="${item.getInt("rows")}""""
                val receiver = info(item.getString("widget")).provider
                """<appwidget $at $span packageName="${receiver.packageName}" className="${receiver.className}" />"""
            }
        return (listOf("<workspace>") + dock + items + "</workspace>").joinToString("\n")
    }

    private fun launchable(app: String): String {
        val opens = "-a android.intent.action.MAIN -c android.intent.category.LAUNCHER"
        val activity = shell("cmd package resolve-activity --brief $opens $app").trim().lines().last()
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
            if (demo != null) {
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
        shell("settings put system show_touches 1")
        val finger = Finger()
        recorder.start()
        try {
            until("the recording to start") { shell("ls $FOLDER/out").contains(File(file).name) }
            Thread.sleep(BEAT)
            video.getJSONArray("steps").objects().forEach { act(it, finger) }
            Thread.sleep(ENDING)
            // The recorder writes a frame only when the screen is redrawn, so a still ending needs a change
            // nobody notices.
            statusBar(FULL_BATTERY.replace("100", "99"))
            Thread.sleep(REDRAW)
        } finally {
            finger.close()
            shell("settings put system show_touches 0")
            shell("pkill -INT screenrecord")
            recorder.join(WAIT)
        }
    }

    private fun act(
        step: JSONObject,
        finger: Finger,
    ) {
        when (step.getString("do")) {
            "add" -> addFromPicker(step.getString("widget"), step.getJSONArray("setup").objects(), finger)
            "tap" -> finger.tap(find(step).visibleCenter)
            "type" -> find(step).text = step.getString("input")
            "scroll" -> scrollTo(selector(step), finger)
            "wait" -> waitFor(step)
            "run" -> create<CollateralStep>(step.getString("class")).perform(Stage(finger))
            "back" -> device.pressBack()
            "home" -> device.pressHome()
            "pause" -> Thread.sleep((step.getDouble("seconds") * 1_000).toLong())
        }
        device.waitForIdle(QUIET)
        Thread.sleep(BEAT)
    }

    /**
     * Long-presses the home screen, opens Widgets, opens this app's section, taps Add, completes the widget's
     * setup screen if it has one, and leaves resizing.
     */
    private fun addFromPicker(
        name: String,
        setup: List<JSONObject>,
        finger: Finger,
    ) {
        check(setup.isNotEmpty() == opensSetup(info(name))) {
            if (setup.isEmpty()) {
                "$name opens a setup screen. Say how to complete it: addFromPicker(\"$name\") { tap(\"Done\") }"
            } else {
                "addFromPicker(\"$name\") has setup steps, but adding $name opens no setup screen"
            }
        }
        val before = ids(name)
        finger.tap(Point(device.displayWidth / 2, device.displayHeight * 2 / 5), LONG_PRESS)
        Thread.sleep(BEAT)
        finger.tap(find("Widgets").visibleCenter)
        Thread.sleep(BEAT)
        val app = context.applicationInfo.loadLabel(context.packageManager).toString()
        val info = info(name)
        finger.tap(scrollTo(By.text(app), finger).visibleCenter)
        Thread.sleep(BEAT)
        val title = info.loadLabel(context.packageManager)
        finger.tap(scrollTo(By.textStartsWith(title), finger).visibleCenter)
        Thread.sleep(BEAT)
        finger.tap(find("Add").visibleCenter)
        until("the launcher to add $name") { ids(name).size > before.size }
        if (setup.isEmpty()) {
            ids(name).filterNot(before::contains).forEach { demo?.placed(context, name, it) }
        } else {
            completeSetup(name, setup, finger)
            // The launcher takes back a widget whose setup was left unfinished.
            check(ids(name).size > before.size) { "The setup steps for $name ended without adding it" }
        }
        draw(name)
        Thread.sleep(BEAT)
        device.pressHome()
    }

    private fun completeSetup(
        name: String,
        steps: List<JSONObject>,
        finger: Finger,
    ) {
        until("the setup screen of $name") { device.hasObject(By.pkg(context.packageName).depth(0)) }
        Thread.sleep(BEAT)
        steps.forEach { act(it, finger) }
        until("the setup steps for $name to return to the home screen") {
            device.hasObject(By.pkg(launcher).depth(0))
        }
        Thread.sleep(BEAT)
    }

    /** Launcher3 skips setup only for a widget that marks it optional and can be set up again later. */
    private fun opensSetup(info: AppWidgetProviderInfo): Boolean {
        val skips =
            AppWidgetProviderInfo.WIDGET_FEATURE_CONFIGURATION_OPTIONAL or
                AppWidgetProviderInfo.WIDGET_FEATURE_RECONFIGURABLE
        return info.configure != null && info.widgetFeatures and skips != skips
    }

    private fun scrollTo(
        target: BySelector,
        finger: Finger,
    ): UiObject2 {
        repeat(MAX_SCROLLS) {
            device.wait(Until.findObject(target), 1_000)?.let { return it }
            device.findObject(By.scrollable(true))?.visibleBounds?.let { list ->
                val low = Point(list.centerX(), list.bottom - list.height() / 5)
                finger.drag(low, Point(low.x, low.y - list.height() / 2))
            }
        }
        error("Scrolling did not reach $target. On screen: ${onScreen()}")
    }

    private fun find(text: String): UiObject2 = firstOf(text, By.text(text), By.desc(text))

    /** A widget can draw words inside a picture, and then only the picture's description has them. */
    private fun waitFor(step: JSONObject): UiObject2 {
        if (step.has("name")) return find(step)
        val text = step.getString("text")
        return firstOf(text, By.text(text), By.descContains(text))
    }

    /** Looks for every target each time, so one that is already on screen does not wait for another to time out. */
    private fun firstOf(
        text: String,
        vararg targets: BySelector,
    ): UiObject2 {
        val deadline = SystemClock.uptimeMillis() + WAIT
        while (true) {
            targets.firstNotNullOfOrNull { device.findObject(it) }?.let { return it }
            check(SystemClock.uptimeMillis() < deadline) {
                "Nothing on screen says \"$text\". On screen: ${onScreen()}"
            }
            Thread.sleep(POLL)
        }
    }

    /** By the name the app gives a control, or else by the words on it. */
    private fun find(step: JSONObject): UiObject2 =
        if (step.has("name")) find(selector(step)) else find(step.getString("text"))

    private fun find(target: BySelector): UiObject2 =
        device.wait(Until.findObject(target), WAIT) ?: error("Nothing matches $target. On screen: ${onScreen()}")

    /** Compose gives a test tag to UI Automator as a resource name, with no package in front. */
    private fun selector(step: JSONObject): BySelector =
        if (step.has("name")) By.res(step.getString("name")) else By.text(step.getString("text"))

    private fun onScreen() = device.findObjects(By.text(".+".toPattern())).mapNotNull { it.text }.joinToString(" | ")

    private fun info(name: String): AppWidgetProviderInfo =
        providers().let { all ->
            val receiver = widgets.getString(name).removePrefix(".")
            all.singleOrNull { it.provider.className == receiver || it.provider.className.endsWith(".$receiver") }
                ?: error("No widget named $receiver. This app has: ${all.map { it.provider.className }}")
        }

    private fun providers(): List<AppWidgetProviderInfo> =
        AppWidgetManager.getInstance(context).getInstalledProvidersForPackage(context.packageName, null)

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
        val deadline = SystemClock.uptimeMillis() + WAIT
        while (!ready()) {
            check(SystemClock.uptimeMillis() < deadline) {
                shell("screencap -p $FOLDER/out/failure.png")
                "Waited ${WAIT / 1_000}s for $what"
            }
            Thread.sleep(POLL)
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

    private inner class Stage(
        private val finger: Finger,
    ) : CollateralStage {
        override val context = this@WidgetStage.context
        override val device = this@WidgetStage.device

        override fun tap(target: BySelector) {
            finger.tap(find(target).visibleCenter)
            device.waitForIdle(QUIET)
        }

        override fun pause(seconds: Double) = Thread.sleep((seconds * 1_000).toLong())
    }

    /**
     * A touchscreen of its own, made with Android's `uinput` command. Android draws its touch dots only
     * for real input devices, so the taps UiDevice injects would not show in a video.
     */
    private inner class Finger : AutoCloseable {
        private val report: ParcelFileDescriptor
        private val commands: Writer

        init {
            val (output, input) = instrumentation.uiAutomation.executeShellCommandRw("uinput -")
            report = output
            commands = ParcelFileDescriptor.AutoCloseOutputStream(input).writer()
            val axes =
                mapOf(
                    "ABS_MT_SLOT" to 9,
                    "ABS_MT_TRACKING_ID" to 65_535,
                    "ABS_MT_POSITION_X" to device.displayWidth - 1,
                    "ABS_MT_POSITION_Y" to device.displayHeight - 1,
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
                "name" to "Widget collateral finger",
                "vid" to 1,
                "pid" to 1,
                "bus" to "usb",
                "configuration" to abilities.map { (type, data) -> mapOf("type" to type, "data" to data) },
                "abs_info" to axes.map { (code, most) -> mapOf("code" to code, "info" to range(most)) },
            )
            Thread.sleep(BEAT)
        }

        fun tap(
            at: Point,
            milliseconds: Long = TAP,
        ) = gesture(listOf(at), milliseconds)

        /** Slows down before it lifts, so the list stops where the finger does. */
        fun drag(
            from: Point,
            to: Point,
        ) = gesture(
            (0..DRAG_FRAMES).map { frame ->
                val left = 1f - frame.toFloat() / DRAG_FRAMES
                val moved = 1f - left * left * left
                Point(from.x + ((to.x - from.x) * moved).toInt(), from.y + ((to.y - from.y) * moved).toInt())
            },
            TAP,
        )

        private fun gesture(
            points: List<Point>,
            hold: Long,
        ) {
            points.forEachIndexed { index, point ->
                val at = listOf(EV_ABS, ABS_MT_POSITION_X, point.x, EV_ABS, ABS_MT_POSITION_Y, point.y) + SYNC
                send("inject", "events" to if (index == 0) DOWN + at else at)
                Thread.sleep(if (index == points.lastIndex) hold else FRAME)
            }
            send("inject", "events" to UP + SYNC)
        }

        private fun send(
            command: String,
            vararg values: Pair<String, Any>,
        ) {
            commands.write("${JSONObject(mapOf("id" to 1, "command" to command) + values)}\n")
            commands.flush()
        }

        private fun range(most: Int) =
            mapOf("value" to 0, "minimum" to 0, "maximum" to most, "fuzz" to 0, "flat" to 0, "resolution" to 0)

        override fun close() {
            commands.close()
            report.close()
        }
    }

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
        const val HOUR = 9
        const val MINUTE = 41
        const val CLOCK_SLACK = 30L
        const val WAIT = 60_000L
        const val POLL = 250L

        /** A widget with a running timer never goes quiet, and Android's own limit is ten seconds a step. */
        const val QUIET = 2_000L
        const val RESTART = 5_000L
        const val SETTLE = 4_000L
        const val BEAT = 1_200L
        const val FULL_BATTERY = "battery -e level 100 -e plugged false"
        const val ENDING = 2_500L
        const val REDRAW = 300L
        const val LONG_PRESS = 900L
        const val TAP = 120L
        const val FRAME = 16L
        const val SWIPE_STEPS = 20
        const val MAX_SCROLLS = 12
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
