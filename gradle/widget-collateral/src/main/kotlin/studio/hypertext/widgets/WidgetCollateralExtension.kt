package studio.hypertext.widgets

import org.gradle.api.Action
import org.gradle.api.Named
import org.gradle.api.NamedDomainObjectContainer
import org.gradle.api.file.RegularFileProperty
import org.gradle.api.model.ObjectFactory
import org.gradle.api.provider.ListProperty
import org.gradle.api.provider.Property
import org.gradle.api.tasks.Nested
import javax.inject.Inject

/**
 * What an app shows in its widget collateral.
 *
 * ```
 * widgetCollateral {
 *     widgets.register("needs-you") { receiver = "NeedsYouWidgetReceiver"; size(4, 2) }
 *     screens.register("home") { place("needs-you", x = 0, y = 0) }
 *     videos.register("add-needs-you") { addFromPicker("needs-you") }
 * }
 * ```
 */
abstract class WidgetCollateralExtension
    @Inject
    constructor(
        objects: ObjectFactory,
    ) {
        /** The app's widgets, each named for the files it produces. */
        val widgets: NamedDomainObjectContainer<WidgetSpec> = objects.domainObjectContainer(WidgetSpec::class.java)

        /** Home screens to arrange on the emulator's launcher. */
        val screens: NamedDomainObjectContainer<HomeScreenSpec> =
            objects.domainObjectContainer(HomeScreenSpec::class.java)

        /** Recordings of someone adding or using a widget. */
        val videos: NamedDomainObjectContainer<VideoSpec> = objects.domainObjectContainer(VideoSpec::class.java)

        @get:Nested
        abstract val device: DeviceSpec

        /** The build variant to capture; `debug` by default. */
        abstract val variant: Property<String>

        /** Where and in which language the captures are set: a time zone id and a language tag. */
        abstract val timezone: Property<String>
        abstract val locale: Property<String>

        /** Appearances to capture; `light` and `dark` by default. */
        abstract val appearances: ListProperty<String>

        /**
         * A class in `src/widgetCollateral` that implements `CollateralDemo` and fills the app with sample
         * data. It needs a constructor with no arguments. Without one, widgets show their `providePreview`
         * content.
         */
        abstract val demo: Property<String>

        fun device(configure: Action<DeviceSpec>) = configure.execute(device)
    }

/** One widget and the size it has when no screen says otherwise. */
abstract class WidgetSpec
    @Inject
    constructor(
        private val name: String,
    ) : Named {
        override fun getName() = name

        /** The widget's receiver, by class name alone or with its package. */
        abstract val receiver: Property<String>
        abstract val columns: Property<Int>
        abstract val rows: Property<Int>

        /** The `drawable-nodpi` name of the picture the widget picker shows, when this app ships one. */
        abstract val previewImage: Property<String>

        /** The size in launcher cells. */
        fun size(
            columns: Int,
            rows: Int,
        ) {
            this.columns.set(columns)
            this.rows.set(rows)
        }

        /** Draws the standalone preview at this size in dp, instead of the size [columns] and [rows] suggest. */
        fun previewSize(
            width: Int,
            height: Int,
        ) {
            previewSize = width to height
        }

        private var previewSize: Pair<Int, Int>? = null

        // A 411dp phone with four launcher columns.
        internal fun previewWidth() = previewSize?.first ?: (columns.get() * CELL_WIDTH - GAP)

        internal fun previewHeight() = previewSize?.second ?: (rows.get() * CELL_HEIGHT - GAP)

        private companion object {
            const val CELL_WIDTH = 92
            const val CELL_HEIGHT = 110
            const val GAP = 8
        }
    }

/** One launcher page. Positions are launcher cells, counted from the top left. */
abstract class HomeScreenSpec
    @Inject
    constructor(
        private val name: String,
    ) : Named {
        override fun getName() = name

        /** An image for the light appearance, and for dark too unless [darkWallpaper] is set. */
        abstract val wallpaper: RegularFileProperty
        abstract val darkWallpaper: RegularFileProperty

        /** The launcher page. The launcher keeps the top row of page 0 for its date and weather. */
        abstract val page: Property<Int>
        internal val items = mutableListOf<Placed>()
        internal val dock = mutableListOf<String>()

        /** Places a declared widget, at its own size unless [columns] and [rows] are given. */
        fun place(
            widget: String,
            x: Int,
            y: Int,
            columns: Int? = null,
            rows: Int? = null,
        ) {
            items += Placed(widget = widget, app = null, x, y, columns, rows)
        }

        /** Places an installed app's icon, by package name. */
        fun app(
            packageName: String,
            x: Int,
            y: Int,
        ) {
            items += Placed(widget = null, app = packageName, x, y, 1, 1)
        }

        /** Fills the dock from the left, by package name. */
        fun dock(vararg packageNames: String) {
            dock += packageNames
        }
    }

internal data class Placed(
    val widget: String?,
    val app: String?,
    val x: Int,
    val y: Int,
    val columns: Int?,
    val rows: Int?,
)

/**
 * What a person does, one step after another.
 *
 * A control is found by its `text`, or by its `name`: the `Modifier.testTag` the app gives it. Names
 * work in every language, and only in windows whose root turns on `testTagsAsResourceId`.
 */
abstract class StepsSpec {
    internal val steps = mutableListOf<Map<String, Any>>()

    /** Taps a control, found by its visible text or content description, or by its name. */
    fun tap(
        text: String? = null,
        name: String? = null,
    ) = on("tap", text, name)

    /** Puts [input] in the text field called [name]. */
    fun type(
        input: String,
        name: String,
    ) = on("type", null, name, "input" to input)

    /** Scrolls the list on screen down until it shows a control. */
    fun scrollTo(
        text: String? = null,
        name: String? = null,
    ) = on("scroll", text, name)

    /** Waits until a control is on screen, or a picture whose description contains [text]. */
    fun waitFor(
        text: String? = null,
        name: String? = null,
    ) = on("wait", text, name)

    /** Runs the app's own code: a class in `src/widgetCollateral` that implements `CollateralStep`. */
    fun run(className: String) {
        steps += mapOf("do" to "run", "class" to className)
    }

    fun back() {
        steps += mapOf("do" to "back")
    }

    /** Returns to the home screen. */
    fun home() {
        steps += mapOf("do" to "home")
    }

    fun pause(seconds: Double) {
        steps += mapOf("do" to "pause", "seconds" to seconds)
    }

    private fun on(
        action: String,
        text: String?,
        name: String?,
        vararg more: Pair<String, Any>,
    ) {
        require((text == null) != (name == null)) { "A $action step needs either a text or a name" }
        steps += mapOf("do" to action, if (name != null) "name" to name else "text" to text!!, *more)
    }
}

/** What a person does on a widget's setup screen. */
class SetupSpec internal constructor() : StepsSpec()

/** A recording. */
abstract class VideoSpec
    @Inject
    constructor(
        private val name: String,
    ) : StepsSpec(),
        Named {
        override fun getName() = name

        /** The declared screen the recording starts on; an empty page when unset. */
        abstract val screen: Property<String>

        /**
         * Opens the launcher's widget picker, finds the widget and adds it. A widget that opens a setup
         * screen needs [setup], whose last step finishes that screen.
         */
        fun addFromPicker(
            widget: String,
            setup: Action<SetupSpec>? = null,
        ) {
            val steps = SetupSpec().also { setup?.execute(it) }.steps
            this.steps += mapOf("do" to "add", "widget" to widget, "setup" to steps)
        }
    }

/** The throwaway emulator. It is created for one run and deleted afterwards. */
abstract class DeviceSpec {
    abstract val api: Property<Int>
    abstract val width: Property<Int>
    abstract val height: Property<Int>
    abstract val dpi: Property<Int>
}
