package studio.hypertext.widgets

import com.android.build.api.variant.BuiltArtifactsLoader
import org.gradle.api.DefaultTask
import org.gradle.api.file.DirectoryProperty
import org.gradle.api.file.RegularFileProperty
import org.gradle.api.provider.MapProperty
import org.gradle.api.provider.Property
import org.gradle.api.services.BuildService
import org.gradle.api.services.BuildServiceParameters
import org.gradle.api.tasks.Input
import org.gradle.api.tasks.InputDirectory
import org.gradle.api.tasks.Internal
import org.gradle.api.tasks.OutputDirectory
import org.gradle.api.tasks.OutputFile
import org.gradle.api.tasks.PathSensitive
import org.gradle.api.tasks.PathSensitivity
import org.gradle.api.tasks.TaskAction
import org.gradle.work.DisableCachingByDefault
import java.io.File

/** Unpacks the renderer and the stage that this plugin carries into generated source folders. */
@DisableCachingByDefault(because = "Copying a few files is faster than the cache")
abstract class CollateralSources : DefaultTask() {
    @get:OutputDirectory
    abstract val unit: DirectoryProperty

    @get:OutputDirectory
    abstract val deviceKotlin: DirectoryProperty

    @get:OutputDirectory
    abstract val deviceJava: DirectoryProperty

    @get:OutputFile
    abstract val manifest: RegularFileProperty

    /** Reruns the copy when a new plugin version carries different sources. */
    @get:Input
    val bundled: Map<String, String> =
        listOf(RENDERER, STAGE, CONTRACT, PROVIDER, MANIFEST).associateWith { path ->
            checkNotNull(CollateralSources::class.java.getResource(path)) { "The plugin is missing $path" }.readText()
        }

    @TaskAction
    fun unpack() {
        unit.write(RENDERER)
        deviceKotlin.write(STAGE)
        deviceKotlin.write(CONTRACT)
        deviceJava.write(PROVIDER)
        manifest.get().asFile.writeText(bundled.getValue(MANIFEST))
    }

    private fun DirectoryProperty.write(path: String) =
        get().file("$PACKAGE/${path.substringAfterLast('/')}").asFile.run {
            parentFile.mkdirs()
            writeText(bundled.getValue(path))
        }

    private companion object {
        const val PACKAGE = "studio/hypertext/widgets"
        const val RENDERER = "unit/WidgetRenderer.kt"
        const val STAGE = "device/WidgetStage.kt"
        const val CONTRACT = "device/Collateral.kt"
        const val PROVIDER = "device/LauncherLayoutProvider.java"
        const val MANIFEST = "device/AndroidManifest.xml"
    }
}

/** Writes the list of previews to draw. */
@DisableCachingByDefault(because = "Writing one small file is faster than the cache")
abstract class PreviewJob : DefaultTask() {
    @get:Input
    abstract val content: Property<String>

    @get:OutputFile
    abstract val job: RegularFileProperty

    @TaskAction
    fun write() = job.get().asFile.writeText(content.get())
}

/** One emulator for the whole build. It boots when a task first needs it and is deleted at the end. */
abstract class EmulatorService :
    BuildService<EmulatorService.Shape>,
    AutoCloseable {
    interface Shape : BuildServiceParameters {
        val sdk: DirectoryProperty
        val work: DirectoryProperty
        val api: Property<Int>
        val width: Property<Int>
        val height: Property<Int>
        val dpi: Property<Int>
    }

    private var started = false
    private val installed = mutableSetOf<File>()
    private val emulator by lazy {
        val shape = parameters.run { DeviceShape(api.get(), width.get(), height.get(), dpi.get()) }
        val folder =
            parameters.work
                .get()
                .asFile
                .apply { mkdirs() }
        Emulator(parameters.sdk.get().asFile, folder, shape).also {
            started = true
            it.start()
        }
    }

    internal fun with(apks: List<File>): Emulator {
        apks.filter(installed::add).forEach { emulator.adb("install", "-r", "-g", "-t", it.path) }
        return emulator
    }

    override fun close() {
        if (started) emulator.close()
    }
}

/** Runs WidgetStage.kt on the emulator and collects what it captured. */
@DisableCachingByDefault(because = "The emulator image is not an input Gradle can see")
abstract class StageTask : DefaultTask() {
    @get:Internal
    abstract val emulator: Property<EmulatorService>

    @get:Internal
    abstract val loader: Property<BuiltArtifactsLoader>

    @get:InputDirectory
    @get:PathSensitive(PathSensitivity.NONE)
    abstract val appApks: DirectoryProperty

    @get:InputDirectory
    @get:PathSensitive(PathSensitivity.NONE)
    abstract val testApks: DirectoryProperty

    @get:Input
    abstract val job: Property<String>

    /** Wallpaper files by the name the job gives them. */
    @get:Input
    abstract val wallpapers: MapProperty<String, String>

    @get:OutputDirectory
    abstract val output: DirectoryProperty

    init {
        outputs.upToDateWhen { false }
    }

    @TaskAction
    fun run() {
        val app = checkNotNull(loader.get().load(appApks.get())) { "The app APK was not built" }
        val test = checkNotNull(loader.get().load(testApks.get())) { "The test APK was not built" }
        val target =
            output
                .get()
                .asFile
                .apply { deleteRecursively() }
                .apply { mkdirs() }
        val device = emulator.get().with(listOf(app, test).map { File(it.elements.first().outputFile) })
        device.shell("rm -rf $FOLDER && mkdir -p $FOLDER/out")
        val jobFile = temporaryDir.resolve("job.json").apply { writeText(job.get()) }
        device.adb("push", jobFile.path, "$FOLDER/job.json")
        wallpapers.get().forEach { (name, file) -> device.adb("push", file, "$FOLDER/$name") }
        // The launcher reads these as another app.
        device.shell("chmod -R a+rX $FOLDER")
        val report =
            device.adb(
                "shell",
                "am instrument -w -e class studio.hypertext.widgets.WidgetStage ${test.applicationId}/$RUNNER",
                timeoutSeconds = 1_800,
            )
        device.adb("pull", "$FOLDER/out/.", target.path)
        if ("OK (1 test)" !in report) {
            temporaryDir.resolve("logcat.txt").writeText(device.adb("logcat", "-d"))
            error("The emulator run failed. Its last screen is in $target and its log in $temporaryDir.\n$report")
        }
        logger.lifecycle("Widget collateral: $target")
    }

    internal companion object {
        const val RUNNER = "androidx.test.runner.AndroidJUnitRunner"
        const val FOLDER = "/data/local/tmp/widget-collateral"
    }
}
