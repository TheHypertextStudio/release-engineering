"""Publish a promoted direct-distribution Mac app: GitHub Release and update feed.

Every product with a `distribution: direct` component gets the same two steps.
The GitHub Release `v<version>` carries the notes from `release-notes/<version>.md`,
the notarized DMG as `<App>-v<version>.dmg` and the Sparkle ZIP. The Sparkle feed is
served by the Workers component named in `release.macos.sparkle.host`.
`TheHypertextStudio/homebrew-tap` pulls published releases automatically using its
own built-in `GITHUB_TOKEN`.
"""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import urllib.parse
import urllib.request

from .providers import execute

NOTES = 'release-notes'


def api(route):
    result = subprocess.run(['gh', 'api', route], capture_output=True, text=True, check=False)
    if result.returncode:
        return None
    return json.loads(result.stdout) if result.stdout.strip() else None


def download_url(config, version):
    return f'https://github.com/{config["repository"]}/releases/download/v{version}/'


def release_notes(root, version):
    path = Path(root) / NOTES / f'{version}.md'
    return path if path.is_file() else None


def _app_name(config):
    names = {component.get('macos', {}).get('app_name') for component in config.components
             if component['kind'] == 'macos' and component.get('distribution') == 'direct'}
    if len(names) != 1 or None in names:
        raise ValueError('Direct distribution publishes exactly one macOS app')
    return names.pop()


def _entries(candidate):
    return {Path(entry['path']).name: entry for entry in candidate.data['artifacts']
            if entry.get('channel') in {'direct', 'release-notes'}}


def verify_url(url, expected):
    """Read a public download and compare its SHA-256 to the reviewed artifact."""
    digest = hashlib.sha256()
    request = urllib.request.Request(url, headers={'Cache-Control': 'no-cache', 'User-Agent': 'Studio-Release-Probe/1.0'})
    with urllib.request.urlopen(request, timeout=60) as response:
        if urllib.parse.urlparse(response.geturl()).scheme != 'https':
            raise ValueError('Release downloads cannot downgrade HTTPS')
        for block in iter(lambda: response.read(128 * 1024), b''):
            digest.update(block)
    if digest.hexdigest() != expected:
        raise ValueError(f'Public download differs from the reviewed artifact: {url}')
    return {'url': url, 'sha256': expected, 'status': 'passed'}


def github_release(config, candidate, *, runner=execute):
    """Create the user-facing release once; a retry must find the same bytes."""
    version = candidate.data['version']
    entries = _entries(candidate)
    notes = entries.get('release-notes.md')
    if notes is None:
        raise ValueError(f'Promotion requires {NOTES}/{version}.md in the reviewed source')
    app = _app_name(config)
    base = candidate.path.parent
    dmg = next(entry for name, entry in entries.items() if name.endswith('.dmg'))
    archive = next(entry for name, entry in entries.items() if name.endswith('.zip'))
    published = {f'{app}-v{version}.dmg': dmg, Path(archive['path']).name: archive}
    tag = f'v{version}'
    repository = config['repository']
    existing = api(f'repos/{repository}/releases/tags/{tag}')
    with tempfile.TemporaryDirectory(prefix='studio-release-') as temporary:
        staged = []
        for name, entry in published.items():
            path = Path(temporary) / name
            shutil.copyfile(base / entry['path'], path)
            staged.append(path)
        if existing is None:
            runner(['gh', 'release', 'create', tag, '--repo', repository, '--target', candidate.data['source_sha'],
                    '--title', f'{app} {version}', '--notes-file', str(base / notes['path']), '--latest',
                    *map(str, staged)])
        else:
            assets = {asset['name']: asset for asset in existing.get('assets', [])}
            for path in staged:
                asset = assets.get(path.name)
                if asset is None:
                    runner(['gh', 'release', 'upload', tag, str(path), '--repo', repository])
                elif asset.get('digest') != 'sha256:' + published[path.name]['sha256']:
                    raise ValueError(f'Release {tag} already holds different bytes for {path.name}')
    urls = {name: download_url(config, version) + name for name in published}
    for name, entry in published.items():
        verify_url(urls[name], entry['sha256'])
    dmg_name = f'{app}-v{version}.dmg'
    return {'state': 'completed', 'tag': tag, 'dmg': urls[dmg_name], 'dmg_sha256': dmg['sha256']}


def host(config):
    return config['release'].get('macos', {}).get('sparkle', {}).get('host')


def host_files(config, candidate, component_id):
    """The feed file the update host serves, keyed by its path under the host's assets."""
    if host(config) != component_id:
        return {}
    feed = urllib.parse.urlparse(config['release']['macos']['sparkle']['feed_url']).path.lstrip('/')
    entry = _entries(candidate).get('appcast.xml')
    if not feed or entry is None:
        raise ValueError('The update host needs the candidate feed and a feed_url path')
    return {feed: candidate.path.parent / entry['path']}
