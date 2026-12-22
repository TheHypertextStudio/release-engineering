package studio.hypertext.flows

import com.android.build.api.artifact.SingleArtifact
import com.android.build.api.variant.ApplicationAndroidComponentsExtension
import org.gradle.api.Plugin
import org.gradle.api.Project
import org.gradle.api.file.DirectoryProperty
import org.gradle.api.provider.ListProperty
import org.gradle.api.provider.Property
import studio.hypertext.widgets.EmulatorService

/**
 * How to play an app's flows.
 *
 * ```
 * flows {
 *     activity = "studio.hypertext.docket.collateral.CollateralActivity"
 * }
 * ```
 */
abstract class FlowsExtension {
    /** The activity in the capture build that opens any screen in any scenario, with its package. */
    abstract val activity: Property<String>

    /** The build variant to play them on; `capture` by default. */
    abstract val variant: Property<String>

    /** Where the flows are; `flows` at the root of the repository by default. */
    abstract val directory: DirectoryProperty

    /** Appearances to record; `light` and `dark` by default. Tests play in the first one. */
    abstract val appearances: ListProperty<String>

    /** The throwaway phone: its Android version and its screen in pixels. */
    abstract val api: Property<Int>
    abstract val width: Property<Int>
    abstract val height: Property<Int>
    abstract val dpi: Property<Int>
}

/** Adds `playFlows` and `recordFlows` to an Android app. Neither changes what the app's own builds contain. */
class FlowsPlugin : Plugin<Project> {
    override fun apply(project: Project) {
        val flows = project.extensions.create("flows", FlowsExtension::class.java)
        flows.variant.convention("capture")
        flows.directory.convention(
            project.rootProject.layout.projectDirectory
                .dir("flows"),
        )
        flows.appearances.convention(listOf("light", "dark"))
        flows.api.convention(36)
        flows.width.convention(1080)
        flows.height.convention(2400)
        flows.dpi.convention(420)
        project.pluginManager.withPlugin("com.android.application") { register(project, flows) }
    }

    private fun register(
        project: Project,
        flows: FlowsExtension,
    ) {
        val android = project.extensions.getByType(ApplicationAndroidComponentsExtension::class.java)
        val build = project.layout.buildDirectory
        val emulator =
            project.gradle.sharedServices.registerIfAbsent("flowsEmulator", EmulatorService::class.java) {
                parameters.sdk.set(android.sdkComponents.sdkDirectory)
                parameters.work.set(build.dir("intermediates/flows/emulator"))
                parameters.api.set(flows.api)
                parameters.width.set(flows.width)
                parameters.height.set(flows.height)
                parameters.dpi.set(flows.dpi)
                maxParallelUsages.set(1)
            }
        val play =
            project.tasks.register("playFlows", PlayFlows::class.java) {
                description = "Plays every flow on an emulator and fails when a step does."
                output.set(build.dir("outputs/flows/failures"))
            }
        val record =
            project.tasks.register("recordFlows", RecordFlows::class.java) {
                description = "Records every flow as a video, with a picture at each beat."
                output.set(build.dir("outputs/flows/videos"))
                mustRunAfter(play)
            }
        listOf(play, record).forEach { task ->
            task.configure {
                group = "flows"
                activity.set(flows.activity)
                directory.set(flows.directory)
                appearances.set(flows.appearances)
                this.emulator.set(emulator)
                usesService(emulator)
            }
        }
        android.onVariants { variant ->
            if (variant.name != flows.variant.get()) return@onVariants
            listOf(play, record).forEach { task ->
                task.configure {
                    apks.set(variant.artifacts.get(SingleArtifact.APK))
                    loader.set(variant.artifacts.getBuiltArtifactsLoader())
                }
            }
        }
    }
}
