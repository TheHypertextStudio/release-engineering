"""Keep release notes about the product, because customers read them on the website and in GitHub Releases."""
from pathlib import Path
import re

# Words that name how a product is built or shipped, never something a customer sees. Each is unambiguous
# in a release note. Words with an everyday meaning, such as "schema" or "sync", stay out.
INTERNAL = {
    'a database or storage engine': r'databases?|sqlite|postgres(?:ql)?|D1|KV namespace|R2 bucket|durable objects?',
    'server plumbing': r'webhooks?|endpoints?|backend|cloud run|cloudflare|workers? (?:binding|deployment|secret)s?',
    'internal design': r'(?:provider|shared|api) contracts?|ledgers?|refactor(?:ed|ing|s)?|app bundles?|WindowServer',
    'the release process': r'candidate `?\d+(?:-\d+)?|manifest SHA-256|CI|pull requests?|staging|production (?:database|environment|deployment)s?',
}
PATTERNS = {reason: re.compile(rf'(?<![\w-])(?:{words})(?![\w-])', re.IGNORECASE if reason != 'the release process' else 0)
            for reason, words in INTERNAL.items()}
REVISION = re.compile(r'(?<![\w-])(?=[0-9a-f]*[a-f])(?=[0-9a-f]*[0-9])(?:[0-9a-f]{7,12}|[0-9a-f]{40})(?![\w-])|#\d+\b')


def problems(text):
    """Every phrase in these notes that tells a customer about the implementation."""
    # A command or a link target is typed or followed, not read, and may hold any word.
    prose = re.sub(r'\]\([^)]*\)', ']', re.sub(r'(?s)```.*?```', '', text))
    found = [(match.group(0), reason) for reason, pattern in PATTERNS.items() for match in pattern.finditer(prose)]
    return found + [(match.group(0), 'a commit or pull request') for match in REVISION.finditer(prose)]


def check(root):
    for path in sorted((Path(root) / 'release-notes').glob('*.md')):
        found = problems(path.read_text())
        if found:
            named = ', '.join(f'"{phrase}" names {reason}' for phrase, reason in found)
            raise ValueError(f'release-notes/{path.name} tells customers how the product is built: {named}. '
                             'Say what changed for them instead, or leave it out')
