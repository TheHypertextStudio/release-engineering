package studio.hypertext.flows

import org.w3c.dom.Element
import org.w3c.dom.Node
import org.xml.sax.InputSource
import java.io.StringReader
import javax.xml.parsers.DocumentBuilderFactory

internal data class Bounds(
    val left: Int,
    val top: Int,
    val right: Int,
    val bottom: Int,
) {
    val width get() = right - left
    val height get() = bottom - top
    val centerX get() = (left + right) / 2
    val centerY get() = (top + bottom) / 2
}

/** Something on the screen, as Android describes it to programs outside the app. */
internal data class Control(
    val name: String,
    val text: String,
    val enabled: Boolean,
    val scrollable: Boolean,
    val bounds: Bounds,
)

/** What `uiautomator dump` reported at one moment. */
internal data class Screen(
    val controls: List<Control>,
) {
    /** The control called [name], or null when none is visible. Two of one name leave no way to tell which was meant. */
    fun find(name: String): Control? {
        val found = controls.filter { it.name == name && it.bounds.width > 0 && it.bounds.height > 0 }
        check(found.size <= 1) { "${found.size} controls on this screen are named $name" }
        return found.singleOrNull()
    }

    fun names(): String =
        controls
            .map { it.name }
            .filter { it.isNotEmpty() && ":id/" !in it }
            .distinct()
            .joinToString()
            .ifEmpty { "none" }

    companion object {
        private val BOUNDS = Regex("""\[(-?\d+),(-?\d+)]\[(-?\d+),(-?\d+)]""")

        /** Reads [dump], which is a line about where it was saved and then the XML. */
        fun read(dump: String): Screen {
            val end = dump.lastIndexOf("</hierarchy>")
            check(end >= 0) { "Android could not describe the screen: ${dump.trim()}" }
            val xml = dump.substring(dump.indexOf('<'), end) + "</hierarchy>"
            val document = DocumentBuilderFactory.newInstance().newDocumentBuilder().parse(InputSource(StringReader(xml)))
            return Screen(
                document.documentElement
                    .below()
                    .map(::control)
                    .toList(),
            )
        }

        private fun Node.below(): Sequence<Element> =
            sequence {
                for (index in 0 until childNodes.length) {
                    val child = childNodes.item(index) as? Element ?: continue
                    yield(child)
                    yieldAll(child.below())
                }
            }

        private fun control(node: Element): Control {
            val sides =
                BOUNDS
                    .matchEntire(node.getAttribute("bounds"))
                    ?.groupValues
                    ?.drop(1)
                    ?.map(String::toInt)
            val (left, top, right, bottom) = sides ?: listOf(0, 0, 0, 0)
            return Control(
                name = node.getAttribute("resource-id"),
                text = node.getAttribute("text").ifEmpty { node.getAttribute("content-desc") },
                enabled = node.getAttribute("enabled") != "false",
                scrollable = node.getAttribute("scrollable") == "true",
                bounds = Bounds(left, top, right, bottom),
            )
        }
    }
}
