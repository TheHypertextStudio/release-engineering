"""Render readable install and tester opt-in links for CI/CD summaries and releases."""
import json
import os
from pathlib import Path

PLAY_TESTING = 'https://play.google.com/apps/testing/{app_id}'
PLAY_STORE = 'https://play.google.com/store/apps/details?id={app_id}'
TESTFLIGHT_CONSOLE = 'https://appstoreconnect.apple.com/apps/{app_id}/testflight'
APP_STORE = 'https://apps.apple.com/app/id{app_id}'
DISCOVERED_LINKS_FILE = 'install-links.json'
INTERNAL_TESTING_NOTE = (
    'Optional: paste your Play Console internal testing opt-in link as '
    '`internal_testing_url` in `studio.yaml` to include track opt-in alongside direct builds.'
)


def _packages_url(repository):
    owner, _, name = repository.partition('/')
    if not owner or not name:
        return None
    return f'https://github.com/orgs/{owner}/packages?repo_name={name}'


def _release_url(repository, tag):
    return f'https://github.com/{repository}/releases/tag/{tag}'


def _asset_download_url(repository, tag, filename):
    return f'https://github.com/{repository}/releases/download/{tag}/{filename}'


def load_discovered_links(candidate_dir):
    """Read autopopulated per-component links saved alongside candidate.json, if present."""
    path = Path(candidate_dir) / DISCOVERED_LINKS_FILE
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_discovered_links(candidate_dir, links):
    """Persist autopopulated per-component links alongside candidate.json without altering its digest."""
    if not links:
        return
    path = Path(candidate_dir) / DISCOVERED_LINKS_FILE
    path.write_text(json.dumps(links, sort_keys=True, indent=2) + '\n', encoding='utf-8')


def _sideload_url(repository, candidate, component, candidate_url):
    if candidate is None:
        return candidate_url
    tag = f'component-ready-{candidate.data["id"]}'
    entries = candidate.data.get('artifacts', [])
    match = next(
        (item for item in entries if item.get('component') == component['id'] and item.get('channel') == 'sideload'),
        None,
    )
    if match and match.get('path'):
        return _asset_download_url(repository, tag, Path(match['path']).name)
    return candidate_url


def _active_play_tracks(tracks, comp_id):
    """Return track names with active releases from play.tracks() output, or None when unknown."""
    if not isinstance(tracks, dict):
        return None
    info = tracks.get('components', {}).get(comp_id)
    if not isinstance(info, dict):
        return None
    active = set()
    for entry in info.get('tracks', []):
        if not isinstance(entry, dict):
            continue
        has_release = any(
            (rel.get('version_codes') or rel.get('versionCodes'))
            for rel in entry.get('releases', [])
            if isinstance(rel, dict)
        )
        if has_release and entry.get('track'):
            active.add(str(entry['track']))
    return active


def _play_links(config, component, *, stage, candidate, play_track, release_url, discovered, tracks=None):
    app_id = component.get('application_id')
    comp_id = component['id']
    extra = discovered.get(comp_id, {}) if isinstance(discovered, dict) else {}
    entries = []
    if component.get('hold'):
        sideload = _sideload_url(config['repository'], candidate, component, release_url)
        if component.get('sideload_variant') and sideload:
            entries.append((comp_id, 'Download APK', sideload, 'Signed direct install (held from Play)'))
        elif release_url:
            entries.append((comp_id, 'Download candidate', release_url, 'Held from Play'))
        return entries, False

    sharing_url = extra.get('internal_app_sharing_url')
    internal_url = component.get('internal_testing_url')
    needs_note = False

    if stage == 'tracks':
        active = _active_play_tracks(tracks, comp_id)
        if sharing_url:
            entries.append((comp_id, 'Download build', sharing_url, 'Google Play Internal App Sharing'))
        if active is None or 'internal' in active:
            if internal_url:
                entries.append((comp_id, 'Join internal testing', internal_url, 'Play internal track opt-in'))
            elif not sharing_url:
                needs_note = True
        if app_id and active is not None:
            if 'alpha' in active:
                entries.append((comp_id, 'Join closed testing', PLAY_TESTING.format(app_id=app_id), 'Play alpha track'))
            if 'beta' in active:
                entries.append((comp_id, 'Join open testing', PLAY_TESTING.format(app_id=app_id), 'Play beta track'))
            if 'production' in active:
                entries.append((comp_id, 'Open on Google Play', PLAY_STORE.format(app_id=app_id), 'Production listing'))
        elif app_id:
            entries.append((comp_id, 'Join testing', PLAY_TESTING.format(app_id=app_id), 'Play testing opt-in'))
    elif stage == 'candidate':
        if sharing_url:
            entries.append((comp_id, 'Download build', sharing_url, 'Google Play Internal App Sharing'))
        if internal_url:
            entries.append((comp_id, 'Join internal testing', internal_url, 'Play internal track opt-in'))
        elif not sharing_url:
            needs_note = True
        if app_id:
            entries.append((comp_id, 'Join testing', PLAY_TESTING.format(app_id=app_id), 'Play testing opt-in'))
    elif stage == 'promote':
        if play_track in {'alpha', 'beta'} and app_id:
            label = 'Join closed testing' if play_track == 'alpha' else 'Join open testing'
            entries.append((comp_id, label, PLAY_TESTING.format(app_id=app_id), f'Play {play_track} track'))
        elif play_track == 'internal':
            if sharing_url:
                entries.append((comp_id, 'Download build', sharing_url, 'Google Play Internal App Sharing'))
            if internal_url:
                entries.append((comp_id, 'Join internal testing', internal_url, 'Play internal track opt-in'))
            elif not sharing_url:
                needs_note = True
        elif app_id:
            entries.append((comp_id, 'Open on Google Play', PLAY_STORE.format(app_id=app_id), 'Production listing'))

    if component.get('sideload_variant'):
        sideload = _sideload_url(config['repository'], candidate, component, release_url)
        if sideload:
            entries.append((comp_id, 'Download APK', sideload, 'Direct install'))
    return entries, needs_note


def _component_links(config, component, *, stage, candidate, play_track, candidate_url, prod_url, discovered, tracks=None):
    comp_id = component['id']
    distribution = component.get('distribution')
    extra = discovered.get(comp_id, {}) if isinstance(discovered, dict) else {}
    if not distribution:
        return [], False
    if distribution == 'play':
        return _play_links(
            config,
            component,
            stage=stage,
            candidate=candidate,
            play_track=play_track,
            release_url=candidate_url,
            discovered=discovered,
            tracks=tracks,
        )
    if distribution == 'app-store':
        entries = []
        app_store_id = component.get('app_store_id')
        testflight_url = extra.get('testflight_url') or component.get('testflight_url')
        if testflight_url:
            source = 'TestFlight public link' if extra.get('testflight_url') else 'TestFlight invite'
            entries.append((comp_id, 'Join TestFlight', testflight_url, source))
        elif stage == 'candidate' and app_store_id:
            entries.append((comp_id, 'Open TestFlight', TESTFLIGHT_CONSOLE.format(app_id=app_store_id), 'App Store Connect'))
        if stage == 'promote' and app_store_id:
            entries.append((comp_id, 'Open on App Store', APP_STORE.format(app_id=app_store_id), 'Production listing'))
        return entries, False
    if distribution == 'direct':
        entries = []
        if stage == 'candidate' and candidate_url:
            entries.append((comp_id, 'Download candidate', candidate_url, 'macOS draft release'))
        elif stage == 'promote':
            if prod_url:
                entries.append((comp_id, 'Download release', prod_url, 'GitHub Release'))
            feed = config['release'].get('macos', {}).get('sparkle', {}).get('feed_url')
            if feed:
                entries.append((comp_id, 'Open update feed', feed, 'Sparkle appcast'))
        return entries, False
    if distribution in {'workers', 'cloud-run'}:
        health_url = component.get('health_url')
        return ([(comp_id, 'Check service', health_url, 'Health endpoint')] if health_url else []), False
    if distribution in {'npm', 'maven'}:
        url = _packages_url(config['repository'])
        return ([(comp_id, 'Browse packages', url, f'GitHub Packages ({distribution})')] if url else []), False
    return [], False


def install_links(config, *, stage, candidate=None, play_track=None, discovered_links=None, tracks=None):
    """Return structured link dicts and whether to show the optional Play setup hint."""
    repository = config['repository']
    data = candidate.data if candidate is not None else {}
    candidate_id = data.get('id')
    version = data.get('version')
    candidate_url = _release_url(repository, f'component-ready-{candidate_id}') if candidate_id else None
    prod_url = _release_url(repository, f'v{version}') if version else None
    discovered = discovered_links
    if discovered is None and candidate is not None and getattr(candidate, 'path', None) is not None:
        discovered = load_discovered_links(Path(candidate.path).parent)
    discovered = discovered or {}
    items = []
    needs_internal_note = False
    for component in getattr(config, 'components', ()):
        entries, note = _component_links(
            config,
            component,
            stage=stage,
            candidate=candidate,
            play_track=play_track,
            candidate_url=candidate_url,
            prod_url=prod_url,
            discovered=discovered,
            tracks=tracks,
        )
        if note:
            needs_internal_note = True
        for comp_id, label, url, detail in entries:
            if url:
                items.append({'component': comp_id, 'label': label, 'url': url, 'detail': detail})
    return items, needs_internal_note


def render_links_section(config, *, stage, candidate=None, play_track=None, discovered_links=None, tracks=None):
    """Render a clean Markdown table of clickable install and tester opt-in links."""
    items, needs_internal_note = install_links(
        config,
        stage=stage,
        candidate=candidate,
        play_track=play_track,
        discovered_links=discovered_links,
        tracks=tracks,
    )
    if not items and not needs_internal_note:
        return ''
    lines = ['### Install and test', '']
    if items:
        lines.append('| Component | Link | Channel |')
        lines.append('| --- | --- | --- |')
        for item in items:
            lines.append(f'| `{item["component"]}` | [{item["label"]}]({item["url"]}) | {item["detail"]} |')
    if needs_internal_note:
        if items:
            lines.append('')
        lines.append(f'> {INTERNAL_TESTING_NOTE}')
    return '\n'.join(lines) + '\n'


def render_summary(config, *, stage, candidate=None, play_track=None, result=None, tracks=None, discovered_links=None):
    """Render the GitHub Actions job summary for a candidate, promotion, or tracks run."""
    data = candidate.data if candidate is not None else {}
    heading_parts = [config.product]
    if data.get('version'):
        heading_parts.append(str(data['version']))
    if data.get('build_number') is not None:
        heading_parts.append(f'(build {data["build_number"]})')
    status_label = {
        'candidate': 'Candidate ready',
        'promote': f'Promoted ({play_track})' if play_track else 'Promoted',
        'tracks': 'Play tracks',
    }.get(stage, stage)
    lines = [f'## {" ".join(heading_parts)}', '', status_label]
    if stage == 'promote' and isinstance(result, dict) and result.get('state'):
        lines[-1] = f'{status_label} — state: **{result["state"]}**'
    if stage == 'tracks' and isinstance(tracks, dict):
        components = tracks.get('components', {})
        track_lines = []
        for comp_id, info in components.items():
            summary_bits = []
            for track in info.get('tracks', []) if isinstance(info, dict) else []:
                codes = []
                for release in track.get('releases', []):
                    raw_codes = release.get('version_codes')
                    if raw_codes is None:
                        raw_codes = release.get('versionCodes', [])
                    codes.extend(str(code) for code in raw_codes)
                if codes:
                    summary_bits.append(f'{track.get("track")}: {", ".join(codes)}')
            if summary_bits:
                track_lines.append(f'- `{comp_id}`: {"; ".join(summary_bits)}')
        if track_lines:
            lines.append('')
            lines.extend(track_lines)
    section = render_links_section(
        config,
        stage=stage,
        candidate=candidate,
        play_track=play_track,
        discovered_links=discovered_links,
        tracks=tracks,
    )
    if section:
        lines.append('')
        lines.append(section.rstrip('\n'))
    if candidate is not None:
        lines.append('')
        lines.append(f'Manifest SHA-256: `{candidate.digest}`')
    return '\n'.join(lines).rstrip('\n') + '\n'


def append_step_summary(markdown):
    """Append Markdown to GITHUB_STEP_SUMMARY when running in GitHub Actions."""
    target = os.environ.get('GITHUB_STEP_SUMMARY', '').strip()
    if not target or not markdown:
        return False
    path = Path(target)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8') as handle:
        handle.write(markdown if markdown.endswith('\n') else markdown + '\n')
    return True
