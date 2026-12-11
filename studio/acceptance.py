"""Acceptance that every component of a kind gets after its build: UI tests, links and browsers.

A macOS component runs its declared `ui_test_plan` and keeps the screenshots the
tests attach, trimmed to a fixed budget so retained artifacts stay small. A Workers
site has every internal link in its built assets checked, and a component that
carries a native Playwright configuration runs it in Chromium.
"""
from html.parser import HTMLParser
from pathlib import Path
import posixpath
import urllib.parse

from .toolchains import tool_path  # noqa: F401
from . import workers

RESULTS = 'build/ui-tests.xcresult'
SCREENSHOTS = 'build/screenshots'
# Short retention and this budget keep a month of runs inside the 0.5 GB artifact cap.
SCREENSHOT_BUDGET = 20 * 1024 * 1024
PLAYWRIGHT = ('playwright.config.ts', 'playwright.config.mts', 'playwright.config.js', 'playwright.config.mjs',
              'playwright.config.cjs')
EXTERNAL = ('http:', 'https:', 'mailto:', 'tel:', 'data:', 'javascript:', 'blob:', '//')


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attributes):
        for name, value in attributes:
            if name in {'href', 'src'} and value:
                self.links.append(value.strip())


def _target(assets, page, link):
    if link.startswith('#') or link.lower().startswith(EXTERNAL):
        return None
    path = urllib.parse.unquote(urllib.parse.urlsplit(link).path)
    if not path:
        return None
    if path.startswith('/'):
        first = path.lstrip('/').split('/', 1)[0]
        # An extensionless root path the assets never ship belongs to the Worker's own routes,
        # but a file reference such as /logo.png must exist in the assets.
        if first and not (assets / first).exists() and not (assets / f'{first}.html').exists() \
                and not posixpath.splitext(path)[1]:
            return None
        resolved = posixpath.normpath(path.lstrip('/'))
    else:
        resolved = posixpath.normpath(posixpath.join(page.parent.relative_to(assets).as_posix(), path))
    return assets / ('' if resolved == '.' else resolved)


def broken_links(assets):
    assets = Path(assets).resolve()
    broken = []
    for page in sorted(assets.rglob('*.html')):
        parser = _Links()
        parser.feed(page.read_text(errors='replace'))
        for link in parser.links:
            target = _target(assets, page, link)
            if target is None:
                continue
            if not target.resolve().is_relative_to(assets):
                broken.append((page.relative_to(assets).as_posix(), link))
            elif not (target.is_file() or (target / 'index.html').is_file() or target.with_name(target.name + '.html').is_file()):
                broken.append((page.relative_to(assets).as_posix(), link))
    return broken


def trim_screenshots(directory, budget=SCREENSHOT_BUDGET):
    """Keep image attachments in name order until the budget is spent; delete everything else."""
    directory = Path(directory)
    if not directory.is_dir():
        return []
    kept, used = [], 0
    for path in sorted(directory.rglob('*'), key=lambda item: item.as_posix()):
        if not path.is_file():
            continue
        size = path.stat().st_size
        if path.suffix.lower() in {'.png', '.jpg', '.jpeg', '.heic'} and used + size <= budget:
            kept.append(path.relative_to(directory).as_posix())
            used += size
        else:
            path.unlink()
    return kept


def mac_steps(component):
    from .lifecycle import _xcode_target
    if not component.get('ui_test_plan'):
        return []
    return [['xcodebuild', 'test', *_xcode_target(component), '-testPlan', str(component['ui_test_plan']),
             '-destination', 'platform=macOS', '-jobs', '2', '-parallel-testing-enabled', 'NO',
             '-resultBundlePath', RESULTS, 'CODE_SIGNING_ALLOWED=NO', 'CODE_SIGNING_REQUIRED=NO'],
            ['xcrun', 'xcresulttool', 'export', 'attachments', '--path', RESULTS, '--output-path', SCREENSHOTS]]


def run(root, component, runner):
    cwd = (Path(root) / component['path']).resolve()
    kind = component['kind']
    if kind == 'macos':
        steps = mac_steps(component)
        if steps:
            failed = runner(steps[0], cwd)
            # Screenshots matter most when a UI test fails, so export them either way.
            runner(steps[1], cwd)
            trim_screenshots(cwd / SCREENSHOTS)
            if failed:
                raise RuntimeError(f'UI tests failed for component {component["id"]}')
        return
    if kind == 'homebrew-tap':
        from . import homebrew
        from .config import load_config
        homebrew.acceptance(load_config(Path(root) / 'studio.yaml'), component, cwd, runner)
        return
    if kind not in workers.KINDS:
        return
    assets = cwd / workers.ASSETS
    configuration = workers.config_path(root, component)
    if configuration is not None:
        assets = configuration.parent / workers.ASSETS
    if kind == 'static-site' and assets.is_dir():
        broken = broken_links(assets)
        if broken:
            listing = ', '.join(f'{page} -> {link}' for page, link in broken[:20])
            raise RuntimeError(f'{component["id"]} has broken internal links: {listing}')
    if any((cwd / name).is_file() for name in PLAYWRIGHT):
        for command in (['pnpm', 'exec', 'playwright', 'install', '--with-deps', 'chromium'],
                        ['pnpm', 'exec', 'playwright', 'test', '--workers=2']):
            if runner(command, cwd):
                raise RuntimeError(f'Browser acceptance failed for component {component["id"]}')
