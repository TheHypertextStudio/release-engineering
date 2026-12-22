package studio.hypertext.widgets

import java.io.File
import java.net.InetAddress
import java.net.ServerSocket
import java.util.concurrent.TimeUnit

/** The emulator image and screen for one run. */
internal data class DeviceShape(
    val api: Int,
    val width: Int,
    val height: Int,
    val dpi: Int,
)

/**
 * A windowless emulator that exists for one run. It has its own AVD folder, so it never opens, changes
 * or stops an emulator someone else is using, and [close] stops it and deletes everything it wrote.
 * Every adb call names this emulator's serial, so a connected phone is never touched.
 */
internal class Emulator(
    private val sdk: File,
    private val work: File,
    private val shape: DeviceShape,
) : AutoCloseable {
    private val port = freePort()
    val serial = "emulator-$port"
    private val avds = work.resolve("avd")
    private var process: Process? = null

    /** On a Mac, "auto" draws a windowless emulator in software, too slowly for smooth video. */
    private val gpu = if (System.getProperty("os.name").startsWith("Mac")) "host" else "auto"
    private val stopOnExit = Thread { stop() }

    fun start() {
        val image = systemImage()
        avds.deleteRecursively()
        val avd = avds.resolve("$NAME.avd").apply { mkdirs() }
        avds.resolve("$NAME.ini").writeText("path=$avd\ntarget=android-${shape.api}\n")
        avd.resolve("config.ini").writeText(config(image))
        Runtime.getRuntime().addShutdownHook(stopOnExit)
        val command =
            listOf(tool("emulator/emulator"), "-avd", NAME, "-port", "$port") +
                listOf("-no-window", "-no-audio", "-no-boot-anim", "-no-snapshot", "-gpu", gpu)
        process =
            ProcessBuilder(command)
                .redirectErrorStream(true)
                .redirectOutput(work.resolve("emulator.log"))
                .apply { environment()["ANDROID_AVD_HOME"] = avds.path }
                .start()
        waitFor("the emulator to boot", BOOT_SECONDS) {
            check(process!!.isAlive) { "The emulator stopped while booting. See ${work.resolve("emulator.log")}" }
            runCatching { shell("getprop sys.boot_completed").trim() == "1" }.getOrDefault(false)
        }
        waitFor("the launcher", BOOT_SECONDS) { "mCurrentFocus=" in shell("dumpsys window displays") }
    }

    fun shell(command: String): String = adb("shell", command)

    /** Starts [command] on the device and leaves it running, with its input and output open. */
    fun start(vararg command: String): Process =
        ProcessBuilder(listOf(tool("platform-tools/adb"), "-s", serial, "shell", *command))
            .redirectErrorStream(true)
            .start()

    fun adb(
        vararg arguments: String,
        timeoutSeconds: Long = 300,
    ): String {
        val log = File.createTempFile("adb", ".log", work)
        try {
            val child =
                ProcessBuilder(listOf(tool("platform-tools/adb"), "-s", serial, *arguments))
                    .redirectErrorStream(true)
                    .redirectOutput(log)
                    .start()
            if (!child.waitFor(timeoutSeconds, TimeUnit.SECONDS)) {
                child.destroyForcibly()
                error("adb ${arguments.joinToString(" ")} took longer than ${timeoutSeconds}s")
            }
            check(child.exitValue() == 0) { "adb ${arguments.joinToString(" ")} failed:\n${log.readText()}" }
            return log.readText()
        } finally {
            log.delete()
        }
    }

    override fun close() {
        stop()
        runCatching { Runtime.getRuntime().removeShutdownHook(stopOnExit) }
    }

    private fun stop() {
        process?.let { running ->
            running.destroy()
            if (!running.waitFor(STOP_SECONDS, TimeUnit.SECONDS)) running.destroyForcibly().waitFor()
        }
        process = null
        avds.deleteRecursively()
    }

    private fun systemImage(): String {
        val abi = if (System.getProperty("os.arch") in listOf("aarch64", "arm64")) "arm64-v8a" else "x86_64"
        val path = "system-images/android-${shape.api}/google_apis/$abi"
        if (!sdk.resolve("$path/system.img").isFile) {
            val manager = sdk.resolve("cmdline-tools/latest/bin/sdkmanager")
            val name = path.replace('/', ';')
            check(manager.canExecute()) { "Install the emulator image \"$name\" with Android Studio's SDK Manager." }
            val log = work.resolve("sdkmanager.log")
            val status =
                ProcessBuilder(manager.path, "--sdk_root=$sdk", "emulator", "platform-tools", name)
                    .redirectErrorStream(true)
                    .redirectOutput(log)
                    .start()
                    .waitFor()
            check(status == 0) { "Could not install $name. See $log" }
        }
        return path
    }

    private fun config(image: String): String {
        val abi = image.substringAfterLast('/')
        return """
            abi.type=$abi
            disk.dataPartition.size=6G
            hw.cpu.arch=${if (abi == "arm64-v8a") "arm64" else abi}
            hw.cpu.ncore=4
            hw.gpu.enabled=yes
            hw.gpu.mode=$gpu
            hw.keyboard=no
            hw.lcd.density=${shape.dpi}
            hw.lcd.height=${shape.height}
            hw.lcd.width=${shape.width}
            hw.mainKeys=no
            hw.ramSize=4096
            image.sysdir.1=$image/
            tag.id=google_apis
            """.trimIndent() + "\n"
    }

    private fun tool(path: String): String =
        sdk.resolve(path).also { check(it.canExecute()) { "The Android SDK at $sdk has no $path" } }.path

    internal companion object {
        const val NAME = "widget-collateral"
        const val BOOT_SECONDS = 420L
        const val STOP_SECONDS = 20L

        /** An emulator takes an even console port and the one after it. */
        fun freePort(): Int =
            (5600..5680 step 2).first { port ->
                listOf(port, port + 1).all {
                    runCatching { ServerSocket(it, 1, InetAddress.getLoopbackAddress()).close() }.isSuccess
                }
            }

        fun waitFor(
            what: String,
            seconds: Long,
            ready: () -> Boolean,
        ) {
            val deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(seconds)
            while (!ready()) {
                check(System.nanoTime() < deadline) { "Waited ${seconds}s for $what" }
                Thread.sleep(1_000)
            }
        }
    }
}
