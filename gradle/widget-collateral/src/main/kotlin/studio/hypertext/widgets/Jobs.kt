package studio.hypertext.widgets

import groovy.json.JsonOutput
import java.io.File
import kotlin.math.roundToInt

/** Four device pixels to the dp, so every size is whole pixels and stays sharp when enlarged. */
private const val PREVIEW_DPI = 640
private const val BLANK = "blank"

/** What WidgetRenderer.kt draws: each widget in each appearance, and the light picker pictures. */
internal fun WidgetCollateralExtension.previewJob(
    previews: File,
    picker: File,
): String {
    val scale = device.dpi.get() / 160.0
    val cells =
        widgets.flatMap { widget ->
            val images = appearances.get().map { it to previews.resolve("${widget.name}-$it.png") }
            val shipped = widget.previewImage.orNull?.let { "light" to picker.resolve("$it.webp") }
            (images + listOfNotNull(shipped)).map { (appearance, file) ->
                mapOf(
                    "receiver" to widget.receiver.get(),
                    "width" to widget.previewWidth(),
                    "height" to widget.previewHeight(),
                    "screen_width" to (device.width.get() / scale).roundToInt(),
                    "screen_height" to (device.height.get() / scale).roundToInt(),
                    "dpi" to PREVIEW_DPI,
                    "night" to (appearance == "dark"),
                    "locale" to locale.get(),
                    "out" to file.path,
                )
            }
        }
    return JsonOutput.toJson(mapOf("timezone" to timezone.get(), "widgets" to cells))
}

/** What WidgetStage.kt does on the emulator: photograph every screen, or record every video. */
internal fun WidgetCollateralExtension.stageJob(videos: Boolean): String {
    // A video that starts on the plain home screen gets the first declared screen's wallpaper.
    val blank =
        screens.firstOrNull()?.job(this).orEmpty() +
            mapOf("name" to BLANK, "page" to 0, "items" to emptyList<Any>(), "dock" to emptyList<Any>())
    val job =
        mapOf(
            "demo" to demo.getOrElse(""),
            "timezone" to timezone.get(),
            "appearances" to appearances.get(),
            "widgets" to widgets.associate { it.name to it.receiver.get() },
            "screens" to screens.map { it.job(this) } + blank,
            "capture" to if (videos) emptyList() else screens.map { it.name },
            "videos" to if (videos) this.videos.map { it.job(this) } else emptyList(),
        )
    return JsonOutput.toJson(job)
}

private fun HomeScreenSpec.job(collateral: WidgetCollateralExtension): Map<String, Any> =
    mapOf(
        "name" to name,
        "page" to page.get(),
        "wallpaper-light" to if (wallpaper.isPresent) wallpaperName("light") else "",
        "wallpaper-dark" to if (darkWallpaper.isPresent) wallpaperName("dark") else "",
        "dock" to dock,
        "items" to
            items.map { item ->
                val widget = item.widget?.let { collateral.declared(it, "Screen \"$name\"") }
                mapOf(
                    "widget" to item.widget.orEmpty(),
                    "app" to item.app.orEmpty(),
                    "x" to item.x,
                    "y" to item.y,
                    "columns" to (item.columns ?: widget!!.columns.get()),
                    "rows" to (item.rows ?: widget!!.rows.get()),
                )
            },
    )

private fun VideoSpec.job(collateral: WidgetCollateralExtension): Map<String, Any> {
    val start = screen.getOrElse(BLANK)
    require(start == BLANK || collateral.screens.findByName(start) != null) {
        "Video \"$name\" starts on screen \"$start\", which is not declared"
    }
    steps.mapNotNull { it["widget"] }.forEach { collateral.declared(it.toString(), "Video \"$name\"") }
    return mapOf("name" to name, "screen" to start, "steps" to steps)
}

private fun WidgetCollateralExtension.declared(
    widget: String,
    user: String,
): WidgetSpec =
    requireNotNull(widgets.findByName(widget)) {
        "$user uses widget \"$widget\", which is not declared. Declared: ${widgets.names.joinToString()}"
    }

internal fun HomeScreenSpec.wallpaperName(appearance: String) = "$name-$appearance.png"

/** Every wallpaper in use, by the name the stage knows it by. */
internal fun WidgetCollateralExtension.wallpapersByName(): Map<String, String> =
    screens
        .flatMap { screen ->
            listOfNotNull(
                screen.wallpaper.orNull?.let { screen.wallpaperName("light") to it.asFile.path },
                screen.darkWallpaper.orNull?.let { screen.wallpaperName("dark") to it.asFile.path },
            )
        }.toMap()
