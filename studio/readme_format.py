"""Keep every README in the same shape, so a person who has read one knows where to look in the next.

The written format is in product-standards' repository standards. Its `hypertext doctor` applies the same rules to
repositories that have no studio.yaml, so change both together."""
from pathlib import Path
import re

SECTIONS = ('Status', 'Install', 'Build', 'Code', 'Documentation', 'Contributing', 'License')
OPTIONAL = {'Install'}
DEVELOPMENT_GUIDE = 'docs/DEVELOPMENT.md'
LICENSE_FILES = ('LICENSE', 'LICENSE.md', 'LICENSE.txt', 'COPYING', 'COPYING.md')
FENCE = re.compile(r'^[ \t]*(`{3,}|~{3,})[ \t]*([\w-]*)')
HEADING = re.compile(r'^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$')
LINK = re.compile(r'\]\(\s*<?([^)\s>]+)')
FOLDER_TABLE = re.compile(r'^\|\s*Folder\s*\|\s*Contents\s*\|\s*$', re.M)
SECURITY_CONTACT = re.compile(r'/security/advisories/new\b|mailto:[^)\s]+@', re.I)
SENTENCE_END = re.compile(r'[.!?](?=\s|$)')
OTHER_SHELL_NAMES = {'bash', 'shell', 'zsh', 'console', 'shellsession', 'terminal'}


def _parse(text):
    """Split into the title, the introduction, (line, name, body) sections and fence names."""
    title, extra_titles, fences, sections = None, [], [], []
    introduction, before_title = [], []
    fence = None
    for number, line in enumerate(text.splitlines(), 1):
        match = FENCE.match(line)
        heading = None
        if fence:
            if match and match[1].startswith(fence) and not match[2]:
                fence = None
        elif match:
            fence = match[1]
            fences.append((number, match[2].lower()))
        else:
            heading = HEADING.match(line)
        if heading and len(heading[1]) == 1:
            if title is None:
                title = (number, heading[2])
            else:
                extra_titles.append(number)
        elif heading and len(heading[1]) == 2:
            sections.append((number, heading[2], []))
        elif sections:
            sections[-1][2].append(line)
        elif title:
            introduction.append(line)
        elif line.strip():
            before_title.append(number)
    return {
        "title": title,
        "extra_titles": extra_titles,
        "before_title": before_title,
        "introduction": "\n".join(introduction).strip(),
        "sections": [
            (number, name, "\n".join(body).strip()) for number, name, body in sections
        ],
        "fences": fences,
    }


def problems(text, license_file=None):
    """Return (line, problem) for each way the text departs from the README format."""
    found = []
    parsed = _parse(text)
    if parsed["title"] is None or parsed["before_title"]:
        found.append((1, "Start with the name as a # heading"))
    for line in parsed["extra_titles"]:
        found.append((line, "Use one # heading, for the name"))
    title_line = parsed["title"][0] if parsed["title"] else 1
    opening = parsed["introduction"].split("\n\n")[0].strip()
    if not opening or opening.startswith(("!", "<", "|", "-", "*", "`")):
        found.append(
            (title_line, "Say what this is in one sentence right after the name")
        )
    elif len(SENTENCE_END.findall(opening)) != 1:
        found.append((title_line, "Make the first paragraph one sentence"))

    bodies, last = {}, -1
    for line, name, body in parsed["sections"]:
        if name not in SECTIONS:
            found.append(
                (
                    line,
                    f'"{name}" is not a README section; use a ### heading inside one of '
                    + ", ".join(SECTIONS),
                )
            )
            continue
        if name in bodies:
            found.append((line, f'"{name}" appears twice'))
            continue
        bodies[name] = (line, body)
        position = SECTIONS.index(name)
        if position < last:
            found.append((line, f'"{name}" belongs before "{SECTIONS[last]}"'))
        last = max(last, position)
        if not body:
            found.append((line, f'"{name}" is empty'))
    end = len(text.splitlines()) or 1
    for name in SECTIONS:
        if name not in bodies and name not in OPTIONAL:
            found.append((end, f'Add a "{name}" section'))

    def expect(name, satisfied, problem):
        if name in bodies and bodies[name][1] and not satisfied(bodies[name][1]):
            found.append((bodies[name][0], problem))

    def links(body):
        return {target.split("#")[0] for target in LINK.findall(body)}

    expect(
        "Build",
        lambda body: DEVELOPMENT_GUIDE in links(body),
        f'Link {DEVELOPMENT_GUIDE} from "Build"',
    )
    expect(
        "Code",
        FOLDER_TABLE.search,
        'List the main folders in "Code" in a table headed Folder and Contents',
    )
    expect(
        "Documentation", lambda body: links(body), 'Link the guides in "Documentation"'
    )
    expect(
        "Contributing",
        SECURITY_CONTACT.search,
        'Say in "Contributing" where to report security problems privately',
    )
    if license_file:
        expect(
            "License",
            lambda body: license_file in links(body),
            f'Link {license_file} from "License"',
        )
    for line, name in parsed["fences"]:
        if name in OTHER_SHELL_NAMES:
            found.append((line, f'Mark shell commands as "sh" instead of "{name}"'))
    return sorted(found)


def check(root):
    path = Path(root) / 'README.md'
    if path.is_symlink() or not path.is_file():
        raise ValueError('Product requires a README.md')
    license_file = next((name for name in LICENSE_FILES if (Path(root) / name).is_file()), None)
    found = problems(path.read_text(errors='replace'), license_file)
    if found:
        raise ValueError('README.md does not follow the README format: '
                         + '; '.join(f'line {line}: {problem}' for line, problem in found))
