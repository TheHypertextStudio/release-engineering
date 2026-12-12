"""Acceptance that every component of a kind gets after its build: UI tests, links and browsers.

A Mac or iPhone app runs its declared `ui_test_plan` and keeps the screenshots the
tests attach and one small video per recorded flow, trimmed to a fixed budget so
retained artifacts stay small. A Workers
site has every internal link in its built assets checked, and a component that
carries a native Playwright configuration runs it in Chromium.
"""
from html.parser import HTMLParser
from pathlib import Path
import json
import os
import posixpath
import re
import subprocess
import urllib.parse

from .toolchains import tool_path  # noqa: F401
from . import workers
from .config import XCODE

RESULTS = 'build/ui-tests.xcresult'
SCREENSHOTS = 'build/screenshots'
# Short retention and this budget keep a month of runs inside the 0.5 GB artifact cap.
SCREENSHOT_BUDGET = 20 * 1024 * 1024
# A UI test plan whose screen capture format is video records each test. Re-encoding at
# 960x540 keeps a typical flow near a megabyte, so several fit inside the same budget.
FLOW_PRESET = 'Preset960x540'
FLOWS = 'flows'
VIDEO = {'.mov', '.mp4', '.m4v'}
IMAGE = {'.png', '.jpg', '.jpeg', '.heic'}
PLAYWRIGHT = ('playwright.config.ts', 'playwright.config.mts', 'playwright.config.js', 'playwright.config.mjs',
              'playwright.config.cjs')
EXTERNAL = ('http:', 'https:', 'mailto:', 'tel:', 'data:', 'javascript:', 'blob:', '//')


def can_install_system_packages():
    """Whether this job may install OS packages: it is root, or sudo needs no password.

    Playwright's `--with-deps` installs browser libraries through sudo. GitHub-hosted
    runners allow that. Studio's self-hosted guests run jobs as an account without sudo
    and install every Playwright system dependency when their image is built, so there
    only the browsers are downloaded. A library that is still missing fails the browser
    test itself, with Playwright naming it, rather than a sudo password prompt.
    """
    if os.geteuid() == 0:
        return True
    try:
        return subprocess.run(['sudo', '-n', 'true'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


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


def encode_flows(directory, runner):
    """Re-encode each test's screen recording as one small video, numbered in test order."""
    directory = Path(directory)
    manifest = directory / 'manifest.json'
    if not manifest.is_file():
        return []
    videos = []
    for test in json.loads(manifest.read_text()):
        recordings = [directory / item['exportedFileName'] for item in test.get('attachments', [])
                      if Path(item.get('exportedFileName', '')).suffix.lower() in VIDEO]
        if not recordings:
            continue
        name = re.sub(r'[^A-Za-z0-9_-]+', '-', test.get('testIdentifier', '').replace('()', '')).strip('-')
        target = directory / FLOWS / f'{len(videos) + 1:02d}-{name}.mp4'
        target.parent.mkdir(exist_ok=True)
        if runner(['avconvert', '--preset', FLOW_PRESET, '--source', str(recordings[-1]), '--output', str(target), '--replace'], directory):
            raise RuntimeError(f'Could not encode the UI flow recording of {test.get("testIdentifier")}')
        for recording in recordings:
            recording.unlink(missing_ok=True)
        videos.append(target.relative_to(directory).as_posix())
    return videos


def trim_screenshots(directory, budget=SCREENSHOT_BUDGET):
    """Keep flow videos in test order, then images in name order, until the budget is spent; delete the rest."""
    directory = Path(directory)
    if not directory.is_dir():
        return []
    kept, used = [], 0
    files = sorted((path for path in directory.rglob('*') if path.is_file()), key=lambda item: item.as_posix())
    flows = [path for path in files if path.parent == directory / FLOWS and path.suffix == '.mp4']
    for path in [*flows, *(path for path in files if path not in flows)]:
        size = path.stat().st_size
        if (path in flows or path.suffix.lower() in IMAGE) and used + size <= budget:
            kept.append(path.relative_to(directory).as_posix())
            used += size
        else:
            path.unlink()
    return kept


def xcode_steps(component):
    from .lifecycle import _destination, _xcode_target, build_settings
    if not component.get('ui_test_plan'):
        return []
    return [['xcodebuild', 'test', *_xcode_target(component), '-testPlan', str(component['ui_test_plan']),
             '-destination', _destination(component, 'test'), '-jobs', '2', '-parallel-testing-enabled', 'NO',
             '-resultBundlePath', RESULTS, *build_settings(component, 'staging'), 'CODE_SIGNING_ALLOWED=NO', 'CODE_SIGNING_REQUIRED=NO'],
            ['xcrun', 'xcresulttool', 'export', 'attachments', '--path', RESULTS, '--output-path', SCREENSHOTS]]


def run(root, component, runner):
    cwd = (Path(root) / component['path']).resolve()
    kind = component['kind']
    if kind in XCODE:
        steps = xcode_steps(component)
        if steps:
            failed = runner(steps[0], cwd)
            # Screenshots matter most when a UI test fails, so export them either way.
            runner(steps[1], cwd)
            encode_flows(cwd / SCREENSHOTS, runner)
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
        # With no browser named, Playwright installs every browser the
        # product's config runs, so a Firefox or WebKit project has its browser.
        install = ['pnpm', 'exec', 'playwright', 'install']
        if can_install_system_packages():
            install.append('--with-deps')
        for command in (install, ['pnpm', 'exec', 'playwright', 'test', '--workers=2']):
            if runner(command, cwd):
                raise RuntimeError(f'Browser acceptance failed for component {component["id"]}')
