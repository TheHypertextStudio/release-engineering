package studio.hypertext.flows

import com.android.build.api.variant.BuiltArtifactsLoader
import org.gradle.api.DefaultTask
import org.gradle.api.file.DirectoryProperty
import org.gradle.api.provider.ListProperty
import org.gradle.api.provider.Property
import org.gradle.api.tasks.Input
import org.gradle.api.tasks.InputDirectory
import org.gradle.api.tasks.Internal
import org.gradle.api.tasks.Optional
import org.gradle.api.tasks.OutputDirectory
import org.gradle.api.tasks.PathSensitive
import org.gradle.api.tasks.PathSensitivity
import org.gradle.api.tasks.TaskAction
import org.gradle.api.tasks.options.Option
import org.gradle.work.DisableCachingByDefault
import studio.hypertext.widgets.EmulatorService
import java.io.File

private const val NO_CACHE = "The emulator image is not an input Gradle can see"

/** Installs the capture build on the emulator and goes through the flows. */
@DisableCachingByDefault(because = NO_CACHE)
abstract class FlowTask : DefaultTask() {
    @get:Internal
    abstract val emulator: Property<EmulatorService>

    @get:Internal
    abstract val loader: Property<BuiltArtifactsLoader>

    @get:InputDirectory
    @get:PathSensitive(PathSensitivity.NONE)
    abstract val apks: DirectoryProperty

    @get:InputDirectory
    @get:PathSensitive(PathSensitivity.NAME_ONLY)
    abstract val directory: DirectoryProperty

    @get:Input
    abstract val activity: Property<String>

    @get:Input
    abstract val appearances: ListProperty<String>

    @get:Input
    @get:Optional
    @get:Option(option = "flow", description = "Only the flow with this name.")
    abstract val only: Property<String>

    @get:OutputDirectory
    abstract val output: DirectoryProperty

    init {
        outputs.upToDateWhen { false }
    }

    /** Plays [flow] and leaves its files in [folder]. */
    internal abstract fun perform(
        flow: Flow,
        device: FlowDevice,
        app: CaptureApp,
        folder: File,
    )

    @TaskAction
    fun run() {
        val folder = output.get().asFile
        folder.deleteRecursively()
        folder.mkdirs()
        // Read first, so a typo in a flow does not cost an emulator start.
        val flows = Flow.readAll(directory.get().asFile, only.orNull)
        val built = checkNotNull(loader.get().load(apks.get())) { "The capture build has no APK" }
        val app = CaptureApp(built.applicationId, activity.get())
        val problems =
            FlowDevice(emulator.get().with(listOf(File(built.elements.first().outputFile)))).use { device ->
                flows.mapNotNull { flow ->
                    runCatching { perform(flow, device, app, folder) }
                        .onSuccess { logger.lifecycle("Flow ${flow.name}: done") }
                        .exceptionOrNull()
                        ?.let { problem ->
                            val picture = folder.resolve("${flow.name}-failed.png")
                            runCatching { device.photograph(picture) }
                            "${flow.name}: ${problem.message}\n  The screen then: $picture"
                        }
                }
            }
        check(problems.isEmpty()) { "${problems.size} of ${flows.size} flows failed.\n${problems.joinToString("\n")}" }
    }
}

/** Plays every flow as fast as the app settles. */
@DisableCachingByDefault(because = NO_CACHE)
abstract class PlayFlows : FlowTask() {
    internal override fun perform(
        flow: Flow,
        device: FlowDevice,
        app: CaptureApp,
        folder: File,
    ) {
        device.prepare(appearances.get().first())
        FlowPlayer(device, app).run {
            open(flow)
            play(flow)
        }
    }
}

/** Plays every flow at a person's pace and records it. A flow that fails leaves no video. */
@DisableCachingByDefault(because = NO_CACHE)
abstract class RecordFlows : FlowTask() {
    internal override fun perform(
        flow: Flow,
        device: FlowDevice,
        app: CaptureApp,
        folder: File,
    ) = appearances.get().forEach { appearance ->
        device.prepare(appearance)
        val pictures = mutableListOf<File>()
        val player =
            FlowPlayer(device, app, pause = READING) { beat ->
                val picture = folder.resolve("${flow.name}-$beat-$appearance.png")
                pictures += picture
                device.photograph(picture)
            }
        player.open(flow)
        try {
            device.record(folder.resolve("${flow.name}-$appearance.mp4")) { player.play(flow) }
        } catch (problem: IllegalStateException) {
            pictures.forEach(File::delete)
            throw problem
        }
    }

    private companion object {
        const val READING = 2_000L
    }
}
