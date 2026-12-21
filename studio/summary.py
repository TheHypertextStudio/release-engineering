"""Render clickable install and tester opt-in links for CI/CD job summaries."""
import os
from pathlib import Path

PLAY_TESTING = 'https://play.google.com/apps/testing/{app_id}'
PLAY_STORE = 'https://play.google.com/store/apps/details?id={app_id}'
TESTFLIGHT_CONSOLE = 'https://appstoreconnect.apple.com/apps/{app_id}/testflight'
APP_STORE = 'https://apps.apple.com/app/id{app_id}'
INTERNAL_TESTING_NOTE = (
    'Internal testing opt-in link: copy from Play Console → Testing → Internal testing → Testers '
    'and set `internal_testing_url` in `studio.yaml`.'
)


def _packages_url(repository):
    owner, _, name = repository.partition('/')
    if not owner or not name:
        return None
    return f'https://github.com/orgs/{owner}/packages?repo_name={name}'


def _release_url(repository, tag):
    return f'https://github.com/{repository}/releases/tag/{tag}'


def _play_links(config, component, *, stage, candidate, play_track, release_url):
    app_id = component.get('application_id')
    comp_id = component['id']
    entries = []
    if component.get('hold'):
        entries.append((comp_id, 'Candidate artifact (held from Play)', release_url))
        return entries, False
    internal_url = component.get('internal_testing_url')
    needs_note = False
    if stage in {'candidate', 'tracks'}:
        if internal_url:
            entries.append((comp_id, 'Google Play internal testing opt-in', internal_url))
        else:
            needs_note = True
        if app_id:
            entries.append((comp_id, 'Google Play testing opt-in', PLAY_TESTING.format(app_id=app_id)))
    elif stage == 'promote':
        if play_track in {'alpha', 'beta'} and app_id:
            label = 'Google Play closed testing opt-in' if play_track == 'alpha' else 'Google Play open testing opt-in'
            entries.append((comp_id, label, PLAY_TESTING.format(app_id=app_id)))
        elif play_track == 'internal':
            if internal_url:
                entries.append((comp_id, 'Google Play internal testing opt-in', internal_url))
            else:
                needs_note = True
        elif app_id:
            entries.append((comp_id, 'Google Play Store', PLAY_STORE.format(app_id=app_id)))
    if component.get('sideload_variant') and release_url:
        entries.append((comp_id, 'Signed sideload APK', release_url))
    return entries, needs_note


def _component_links(config, component, *, stage, candidate, play_track, candidate_url, prod_url):
    comp_id = component['id']
    distribution = component.get('distribution')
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
        )
    if distribution == 'app-store':
        entries = []
        app_store_id = component.get('app_store_id')
        testflight_url = component.get('testflight_url')
        if testflight_url:
            entries.append((comp_id, 'TestFlight invite', testflight_url))
        if stage == 'candidate' and app_store_id:
            entries.append((comp_id, 'TestFlight in App Store Connect', TESTFLIGHT_CONSOLE.format(app_id=app_store_id)))
        elif stage == 'promote' and app_store_id:
            entries.append((comp_id, 'App Store', APP_STORE.format(app_id=app_store_id)))
        return entries, False
    if distribution == 'direct':
        entries = []
        if stage == 'candidate' and candidate_url:
            entries.append((comp_id, 'Candidate DMG release', candidate_url))
        elif stage == 'promote':
            if prod_url:
                entries.append((comp_id, 'GitHub Release', prod_url))
            feed = config['release'].get('macos', {}).get('sparkle', {}).get('feed_url')
            if feed:
                entries.append((comp_id, 'Sparkle update feed', feed))
        return entries, False
    if distribution in {'workers', 'cloud-run'}:
        health_url = component.get('health_url')
        return ([(comp_id, 'Service health', health_url)] if health_url else []), False
    if distribution in {'npm', 'maven'}:
        url = _packages_url(config['repository'])
        return ([(comp_id, f'GitHub Packages ({distribution})', url)] if url else []), False
    return [], False


def install_links(config, *, stage, candidate=None, play_track=None):
    """Return structured link dicts and whether to show the Play internal testing setup note."""
    repository = config['repository']
    data = candidate.data if candidate is not None else {}
    candidate_id = data.get('id')
    version = data.get('version')
    candidate_url = _release_url(repository, f'component-ready-{candidate_id}') if candidate_id else None
    prod_url = _release_url(repository, f'v{version}') if version else None
    items = []
    needs_internal_note = False
    for component in config.components:
        entries, note = _component_links(
            config,
            component,
            stage=stage,
            candidate=candidate,
            play_track=play_track,
            candidate_url=candidate_url,
            prod_url=prod_url,
        )
        if note:
            needs_internal_note = True
        for comp_id, label, url in entries:
            if url:
                items.append({'component': comp_id, 'label': label, 'url': url})
    return items, needs_internal_note


def render_links_section(config, *, stage, candidate=None, play_track=None):
    """Render the Markdown install/join links subsection for job summaries and review.md."""
    items, needs_internal_note = install_links(config, stage=stage, candidate=candidate, play_track=play_track)
    if not items and not needs_internal_note:
        return ''
    lines = ['### Install and testing links', '']
    for item in items:
        lines.append(f'- **{item["component"]}** — [{item["label"]}]({item["url"]})')
    if needs_internal_note:
        if items:
            lines.append('')
        lines.append(f'> {INTERNAL_TESTING_NOTE}')
    return '\n'.join(lines) + '\n'


def render_summary(config, *, stage, candidate=None, play_track=None, result=None, tracks=None):
    """Render the full GitHub Actions job summary for a candidate, promotion, or tracks run."""
    data = candidate.data if candidate is not None else {}
    title_map = {
        'candidate': 'Candidate',
        'promote': 'Promoted',
        'tracks': 'Play tracks',
    }
    heading_parts = [config.product]
    if data.get('version'):
        heading_parts.append(str(data['version']))
    if data.get('build_number') is not None:
        heading_parts.append(f'(build {data["build_number"]})')
    lines = [f'## {" ".join(heading_parts)} — {title_map.get(stage, stage)}', '']
    if candidate is not None:
        lines.append(f'Manifest SHA-256: `{candidate.digest}`')
    if stage == 'promote':
        if isinstance(result, dict) and result.get('state'):
            lines.append(f'Promotion state: **{result["state"]}**')
        if play_track:
            lines.append(f'Play track: `{play_track}`')
    if stage == 'tracks' and isinstance(tracks, dict):
        components = tracks.get('components', {})
        for comp_id, info in components.items():
            summary_bits = []
            for track in info.get('tracks', []) if isinstance(info, dict) else []:
                codes = [str(code) for release in track.get('releases', []) for code in release.get('versionCodes', [])]
                if codes:
                    summary_bits.append(f'{track.get("track")}: {", ".join(codes)}')
            if summary_bits:
                lines.append(f'- **{comp_id}** tracks: {"; ".join(summary_bits)}')
    if lines[-1] != '':
        lines.append('')
    section = render_links_section(config, stage=stage, candidate=candidate, play_track=play_track)
    if section:
        lines.append(section.rstrip('\n'))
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
