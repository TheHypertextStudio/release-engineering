package studio.hypertext.widgets

import android.content.Context
import androidx.test.uiautomator.BySelector
import androidx.test.uiautomator.UiDevice

/** Fills the app with sample data, never a real person's. It runs inside the app on the capture emulator. */
interface CollateralDemo {
    /**
     * Runs before every image and every video. It must put the sample data back however the last one left it, such as
     * a task a recording started. The device's clock already says 9:41 AM.
     */
    fun prepare(context: Context)

    /**
     * Runs for each widget on a home screen, and for each widget added from the picker that opens no setup
     * screen. An app whose widgets keep their own settings saves them here. [widget] is the build file's name.
     */
    fun placed(
        context: Context,
        widget: String,
        appWidgetId: Int,
    ) = Unit
}

/** The app's own code in a recording, for what the build file's steps cannot say. */
interface CollateralStep {
    fun perform(stage: CollateralStage)
}

/** What a [CollateralStep] works with. */
interface CollateralStage {
    val context: Context

    /** UI Automator, to look for anything on screen and wait for it. Touches made with it show no dot. */
    val device: UiDevice

    /** Waits for [target] and touches it, with a dot in the video. */
    fun tap(target: BySelector)

    fun pause(seconds: Double)
}
