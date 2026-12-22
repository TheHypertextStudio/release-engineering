package studio.hypertext.widgets

import android.app.Activity
import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProviderInfo
import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.Color
import android.graphics.Rect
import android.graphics.drawable.ColorDrawable
import android.os.Handler
import android.os.Looper
import android.view.PixelCopy
import android.view.View
import android.view.ViewGroup
import android.widget.FrameLayout
import androidx.compose.ui.unit.DpSize
import androidx.compose.ui.unit.dp
import androidx.glance.ExperimentalGlanceApi
import androidx.glance.GlanceId
import androidx.glance.appwidget.GlanceAppWidget
import androidx.glance.appwidget.GlanceAppWidgetReceiver
import androidx.glance.appwidget.SizeMode
import androidx.glance.appwidget.compose
import kotlinx.coroutines.runBlocking
import org.json.JSONObject
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.io.File
import java.util.Locale
import java.util.TimeZone
import kotlin.math.roundToInt

/**
 * Draws an app's real widgets, each on its own, with no emulator.
 *
 * Each widget shows its own `providePreview` content, which is what Android's widget picker shows
 * people, at the exact size, density, appearance and locale the build asks for. Outside
 * the widget the image is transparent. The Gradle plugin compiles this file into the app's unit tests
 * only while it generates previews.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class WidgetRenderer {
    @Test
    fun render() {
        val job = JSONObject(File(System.getProperty("widgets.job")!!).readText())
        TimeZone.setDefault(TimeZone.getTimeZone(job.getString("timezone")))
        val widgets = job.getJSONArray("widgets")
        for (index in 0 until widgets.length()) {
            val cell = widgets.getJSONObject(index)
            configure(cell)
            val image = draw(cell)
            check(!image.isBlank()) {
                "${cell.getString("receiver")} drew nothing. " +
                    "Give its GlanceAppWidget a providePreview with sample content."
            }
            write(image, cell.getString("out"))
        }
    }

    /** Puts the whole simulated device, not one context, in the cell's appearance, density and locale. */
    private fun configure(cell: JSONObject) {
        val locale = Locale.forLanguageTag(cell.getString("locale"))
        val language = "b+" + locale.toLanguageTag().replace('-', '+')
        val night = if (cell.getBoolean("night")) "night" else "notnight"
        val size = "w${cell.getInt("screen_width")}dp-h${cell.getInt("screen_height")}dp"
        RuntimeEnvironment.setQualifiers("$language-$size-$night-${cell.getInt("dpi")}dpi")
        Locale.setDefault(locale)
    }

    @OptIn(ExperimentalGlanceApi::class)
    private fun draw(cell: JSONObject): Bitmap {
        val activity = Robolectric.buildActivity(Activity::class.java).setup().get()
        activity.window.setBackgroundDrawable(ColorDrawable(Color.TRANSPARENT))
        val size = DpSize(cell.getDouble("width").dp, cell.getDouble("height").dp)
        val preview = PreviewAtAnySize(widget(activity, cell.getString("receiver")))
        val views = runBlocking { preview.compose(activity, size = size) }
        val density = activity.resources.displayMetrics.density
        val width = (cell.getDouble("width") * density).roundToInt()
        val height = (cell.getDouble("height") * density).roundToInt()
        val host = FrameLayout(activity)
        host.addView(views.apply(activity, host))
        val root = FrameLayout(activity)
        root.addView(host, ViewGroup.LayoutParams(width, height))
        activity.setContentView(root)
        shadowOf(Looper.getMainLooper()).idle()
        return pixels(activity, host, width, height)
    }

    private fun pixels(
        activity: Activity,
        view: View,
        width: Int,
        height: Int,
    ): Bitmap {
        val at = IntArray(2).also(view::getLocationInWindow)
        val area = Rect(at[0], at[1], at[0] + width, at[1] + height)
        val bitmap = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888)
        var result = -1
        PixelCopy.request(activity.window, area, bitmap, { result = it }, Handler(Looper.getMainLooper()))
        shadowOf(Looper.getMainLooper()).idle()
        check(result == PixelCopy.SUCCESS) { "PixelCopy failed with $result" }
        return bitmap
    }

    /** Finds the widget by its receiver's class name among the receivers the app's manifest declares. */
    private fun widget(
        context: Context,
        receiver: String,
    ): GlanceAppWidget {
        val declared =
            context.packageManager
                .queryBroadcastReceivers(
                    Intent(AppWidgetManager.ACTION_APPWIDGET_UPDATE).setPackage(context.packageName),
                    0,
                ).map { it.activityInfo.name }
        val name =
            declared.singleOrNull { it == receiver || it.endsWith(".${receiver.removePrefix(".")}") }
                ?: error("No widget receiver named $receiver. This app declares: ${declared.sorted().joinToString()}")
        val instance = Class.forName(name).getDeclaredConstructor().newInstance()
        return (instance as? GlanceAppWidgetReceiver)?.glanceAppWidget
            ?: error("$receiver does not use Glance; collateral draws Glance widgets only")
    }

    private fun Bitmap.isBlank(): Boolean {
        val row = IntArray(width)
        return (0 until height).all { y ->
            getPixels(row, 0, width, 0, y, width, 1)
            row.all { Color.alpha(it) == 0 }
        }
    }

    private fun write(
        bitmap: Bitmap,
        path: String,
    ) = File(path).also { it.parentFile?.mkdirs() }.outputStream().use {
        val format = if (path.endsWith(".webp")) Bitmap.CompressFormat.WEBP_LOSSLESS else Bitmap.CompressFormat.PNG
        check(bitmap.compress(format, 100, it)) { "Could not write $path" }
    }

    /** Runs [widget]'s own preview at the size asked for, instead of the sizes it declares for the picker. */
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
}
