package studio.hypertext.widgets

import com.android.build.api.artifact.SingleArtifact
import com.android.build.api.dsl.ApplicationExtension
import com.android.build.api.variant.ApplicationAndroidComponentsExtension
import com.android.build.api.variant.ApplicationVariant
import org.gradle.api.Plugin
import org.gradle.api.Project
import org.gradle.api.file.Directory
import org.gradle.api.provider.Provider
import org.gradle.api.tasks.Copy
import org.gradle.api.tasks.TaskProvider
import org.gradle.api.tasks.testing.Test
import org.gradle.api.tasks.testing.logging.TestExceptionFormat

/**
 * Adds the widget collateral tasks to an Android app.
 *
 * An ordinary build is untouched: the renderer, the stage and their dependencies join the app's tests
 * only when one of these tasks is named on the command line.
 */
class WidgetCollateralPlugin : Plugin<Project> {
    override fun apply(project: Project) {
        val extension = project.extensions.create("widgetCollateral", WidgetCollateralExtension::class.java)
        extension.conventions()
        project.pluginManager.withPlugin("com.android.application") {
            val tasks = CollateralTasks(project, extension)
            if (project.gradle.startParameter.taskNames
                    .any { it.substringAfterLast(':') in NAMES }
            ) {
                tasks.activate()
            }
        }
    }

    private fun WidgetCollateralExtension.conventions() {
        variant.convention("debug")
        appearances.convention(listOf("light", "dark"))
        timezone.convention("America/Los_Angeles")
        locale.convention("en-US")
        device.api.convention(36)
        device.width.convention(1080)
        device.height.convention(2400)
        device.dpi.convention(420)
        screens.configureEach { page.convention(0) }
    }

    internal companion object {
        const val GROUP = "widget collateral"
        const val PREVIEWS = "generateWidgetPreviews"
        const val PICKER = "updateWidgetPickerImages"
        const val SCREENS = "captureWidgetScreens"
        const val VIDEOS = "recordWidgetVideos"
        const val ALL = "generateWidgetCollateral"
        val NAMES = setOf(PREVIEWS, PICKER, SCREENS, VIDEOS, ALL)
    }
}

/** Registers the tasks and, once [activate]d, connects them to the app's test components. */
private class CollateralTasks(
    private val project: Project,
    private val extension: WidgetCollateralExtension,
) {
    private val android = project.extensions.getByType(ApplicationAndroidComponentsExtension::class.java)
    private val images = project.layout.buildDirectory.dir("outputs/widget-collateral")
    private val work = project.layout.buildDirectory.dir("intermediates/widget-collateral")
    private val previews = task(WidgetCollateralPlugin.PREVIEWS, "Draws every widget on its own, with no emulator.")
    private val picker =
        project.tasks.register(WidgetCollateralPlugin.PICKER, Copy::class.java) {
            group = WidgetCollateralPlugin.GROUP
            description = "Redraws the pictures the app ships for Android's widget picker."
            from(work.map { it.dir("picker") })
            into(project.layout.projectDirectory.dir("src/main/res/drawable-nodpi"))
        }
    private val screens = stage(WidgetCollateralPlugin.SCREENS, "Photographs the widgets on an emulator's home screen.")
    private val videos = stage(WidgetCollateralPlugin.VIDEOS, "Records people adding and using the widgets.")

    init {
        task(WidgetCollateralPlugin.ALL, "Generates the previews, screenshots and videos.")
            .configure { dependsOn(previews, screens, videos) }
        videos.configure { mustRunAfter(screens) }
    }

    fun activate() {
        android.finalizeDsl { useOnlyBundledTests(it) }
        val sources =
            project.tasks.register("prepareWidgetCollateral", CollateralSources::class.java) {
                unit.set(work.map { it.dir("sources/unit") })
                deviceKotlin.set(work.map { it.dir("sources/device-kotlin") })
                deviceJava.set(work.map { it.dir("sources/device-java") })
                manifest.set(work.map { it.file("sources/AndroidManifest.xml") })
            }
        val previewJob =
            project.tasks.register("writeWidgetPreviewJob", PreviewJob::class.java) {
                content
                    .set(
                        project.provider {
                            extension.previewJob(directory(images, "previews"), directory(work, "picker"))
                        },
                    )
                job.set(work.map { it.file("previews.json") })
            }
        android.onVariants { variant ->
            if (variant.name != extension.variant.get()) return@onVariants
            addSources(variant, sources)
            connectStage(variant)
            val suffix = variant.name.replaceFirstChar(Char::uppercase)
            connectPreviews("test${suffix}UnitTest", previewJob)
        }
        addDependencies()
    }

    private fun directory(
        parent: Provider<Directory>,
        child: String,
    ) = parent.get().dir(child).asFile

    /** The app's own tests stay out, so one that does not compile cannot stop a capture. */
    private fun useOnlyBundledTests(app: ApplicationExtension) {
        listOf("test", "androidTest").forEach { name ->
            app.sourceSets.getByName(name).run {
                kotlin.directories.clear()
                java.directories.clear()
            }
        }
        app.testOptions.unitTests.isIncludeAndroidResources = true
        // The default runner starts the app's real Application, so its widgets work as they do for people.
        app.defaultConfig.testInstrumentationRunner = StageTask.RUNNER
        app.defaultConfig.testInstrumentationRunnerArguments.clear()
    }

    private fun addSources(
        variant: ApplicationVariant,
        sources: TaskProvider<CollateralSources>,
    ) {
        val unit =
            checkNotNull(variant.hostTests["UnitTest"]) { "${variant.name} has no unit tests to draw previews with" }
        val device =
            checkNotNull(variant.deviceTests["AndroidTest"]) {
                "${variant.name} has no instrumented tests. Capture a variant that matches testBuildType."
            }
        unit.sources.kotlin!!.addGeneratedSourceDirectory(sources, CollateralSources::unit)
        device.sources.kotlin!!.addGeneratedSourceDirectory(sources, CollateralSources::deviceKotlin)
        device.sources.java!!.addGeneratedSourceDirectory(sources, CollateralSources::deviceJava)
        device.sources.manifests.addGeneratedManifestFile(sources, CollateralSources::manifest)
        val demo = project.layout.projectDirectory.dir("src/widgetCollateral/kotlin")
        if (demo.asFile.isDirectory) device.sources.kotlin!!.addStaticSourceDirectory(demo.asFile.path)
    }

    private fun connectPreviews(
        testTask: String,
        previewJob: TaskProvider<PreviewJob>,
    ) {
        project.tasks.withType(Test::class.java).configureEach {
            if (name != testTask) return@configureEach
            val job = previewJob.flatMap { it.job }
            val file = job.get().asFile.path
            inputs.file(job)
            outputs.dir(images.map { it.dir("previews") })
            outputs.dir(work.map { it.dir("picker") })
            systemProperty("widgets.job", file)
            systemProperty("robolectric.pixelCopyRenderMode", "hardware")
            maxHeapSize = "2g"
            testLogging.exceptionFormat = TestExceptionFormat.FULL
        }
        previews.configure { dependsOn(testTask) }
        picker.configure { dependsOn(testTask) }
    }

    private fun connectStage(variant: ApplicationVariant) {
        val test = variant.deviceTests.getValue("AndroidTest")
        val sdk = android.sdkComponents.sdkDirectory
        val emulator =
            project.gradle.sharedServices.registerIfAbsent("widgetCollateralEmulator", EmulatorService::class.java) {
                parameters.sdk.set(sdk)
                parameters.work.set(work.map { it.dir("emulator") })
                parameters.api.set(extension.device.api)
                parameters.width.set(extension.device.width)
                parameters.height.set(extension.device.height)
                parameters.dpi.set(extension.device.dpi)
                maxParallelUsages.set(1)
            }
        listOf(screens, videos).forEach { task ->
            task.configure {
                this.emulator.set(emulator)
                usesService(emulator)
                appApks.set(variant.artifacts.get(SingleArtifact.APK))
                testApks.set(test.artifacts.get(SingleArtifact.APK))
                loader.set(variant.artifacts.getBuiltArtifactsLoader())
            }
        }
        screens.configure {
            job.set(project.provider { extension.stageJob(videos = false) })
            wallpapers.set(project.provider { extension.wallpapersByName() })
        }
        videos.configure {
            job.set(project.provider { extension.stageJob(videos = true) })
            wallpapers.set(project.provider { extension.wallpapersByName() })
        }
    }

    private fun addDependencies() {
        fun add(
            configuration: String,
            vararg libraries: String,
        ) = libraries.forEach { project.dependencies.add(configuration, it) }
        add("testImplementation", "junit:junit:4.13.2", "org.robolectric:robolectric:4.18.1", GLANCE)
        add(
            "androidTestImplementation",
            "androidx.test:runner:1.7.0",
            "androidx.test.ext:junit:1.3.0",
            "androidx.test.uiautomator:uiautomator:2.3.0",
            GLANCE,
        )
    }

    private fun task(
        name: String,
        about: String,
    ) = project.tasks.register(name) {
        group = WidgetCollateralPlugin.GROUP
        description = about
    }

    private fun stage(
        name: String,
        about: String,
    ) = project.tasks.register(name, StageTask::class.java) {
        group = WidgetCollateralPlugin.GROUP
        description = about
        output.set(images.map { it.dir(if (name == WidgetCollateralPlugin.SCREENS) "screens" else "videos") })
    }

    private companion object {
        const val GLANCE = "androidx.glance:glance-appwidget:1.2.0"
    }
}
