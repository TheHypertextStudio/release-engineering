package studio.hypertext.flows

import org.snakeyaml.engine.v2.api.Load
import org.snakeyaml.engine.v2.api.LoadSettings
import java.io.File

/** One step of a flow, as product-standards' `docs/app-control.md` defines them. */
internal sealed interface FlowStep {
    data class Tap(
        val control: String,
    ) : FlowStep

    data class Type(
        val control: String,
        val text: String,
    ) : FlowStep

    data class ScrollTo(
        val control: String,
    ) : FlowStep

    data object Back : FlowStep

    /**
     * Holds when the control is on screen and, if [text] is given, says exactly that. When [gone] is set, it
     * holds when no such control is on screen.
     */
    data class Expect(
        val control: String,
        val text: String?,
        val gone: Boolean = false,
    ) : FlowStep

    /** A frame worth keeping in a recording. A test passes over it. */
    data class Beat(
        val name: String,
    ) : FlowStep
}

/** What a person does in the app, starting on [screen] in [scenario]. */
internal data class Flow(
    val name: String,
    val scenario: String,
    val screen: String,
    val steps: List<FlowStep>,
) {
    companion object {
        /** Reads every flow in [folder], or only the one called [only]. */
        fun readAll(
            folder: File,
            only: String?,
        ): List<Flow> {
            val files =
                folder
                    .listFiles { file -> file.extension == "yaml" }
                    .orEmpty()
                    .sortedBy { it.name }
            val chosen = files.filter { only == null || it.nameWithoutExtension == only }
            require(chosen.isNotEmpty()) {
                if (only == null) "$folder has no flows" else "No flow is named $only. $folder has: ${names(files)}"
            }
            return chosen.map { read(it.nameWithoutExtension, it.readText()) }
        }

        /** Fails on anything it does not know, so no step is passed over in silence. */
        fun read(
            name: String,
            yaml: String,
        ): Flow =
            try {
                val fields = Load(LoadSettings.builder().build()).loadFromString(yaml).fields()
                fields.allow("flow", "scenario", "open", "steps")
                require(fields.text("flow") == name) { "the file has to be named after its flow, ${fields["flow"]}" }
                val steps = requireNotNull(fields["steps"] as? List<*>) { "steps has to be a list" }
                Flow(name, fields.text("scenario"), fields.text("open"), steps.map(::step))
            } catch (problem: RuntimeException) {
                throw IllegalArgumentException("$name.yaml: ${problem.message}", problem)
            }

        private fun step(entry: Any?): FlowStep {
            // A step with nothing to say, such as `- back`, is a plain word.
            if (entry == "back") return FlowStep.Back
            val (kind, value) = entry.fields().entries.singleOrNull() ?: error("$entry has to be a single step")
            return when (kind) {
                "tap" -> {
                    FlowStep.Tap(value.word(kind))
                }

                "scroll-to" -> {
                    FlowStep.ScrollTo(value.word(kind))
                }

                "beat" -> {
                    FlowStep.Beat(value.word(kind))
                }

                "type" -> {
                    value.fields().allow("control", "text").let { FlowStep.Type(it.text("control"), it.text("text")) }
                }

                "expect" -> {
                    value.fields().allow("control", "text", "gone").let {
                        FlowStep.Expect(it.text("control"), it["text"]?.toString(), it["gone"] == true)
                    }
                }

                else -> {
                    error("no step is called $kind")
                }
            }
        }

        private fun Any?.fields(): Map<String, Any?> =
            requireNotNull(this as? Map<*, *>) { "\"$this\" has to be a set of names and values" }
                .entries
                .associate { (key, value) -> key.toString() to value }

        private fun Map<String, Any?>.allow(vararg known: String) =
            also { fields -> (fields.keys - known.toSet()).firstOrNull()?.let { error("nothing here is called $it") } }

        private fun Map<String, Any?>.text(key: String) = this[key].word(key)

        private fun Any?.word(key: String): String {
            require(this is String || this is Number) { "$key is missing" }
            return toString()
        }

        private fun names(files: List<File>) = files.joinToString { it.nameWithoutExtension }
    }
}
