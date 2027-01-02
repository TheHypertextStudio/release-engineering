"""Declarative TestFlight beta setup after App Store Connect build upload."""
import json
import os
from pathlib import Path

from . import macos


class TestFlightError(macos.MacOSError):
    pass


def _review_contact():
    raw = os.environ.get('STUDIO_BETA_REVIEW_CONTACT', '').strip()
    if not raw:
        return None
    if raw.startswith('{'):
        return json.loads(raw)
    path = Path(raw).expanduser()
    if path.is_file():
        return json.loads(path.read_text())
    return None


def _locale(settings):
    return settings.get('locale') or 'en-US'


def ensure_app_localization(client, app_id, settings):
    """Create or update the TestFlight beta app localization from declared metadata."""
    mapping = {
        'description': settings.get('description'),
        'feedbackEmail': settings.get('feedback_email'),
        'marketingUrl': settings.get('marketing_url'),
        'privacyPolicyUrl': settings.get('privacy_policy_url'),
    }
    attributes = {key: value for key, value in mapping.items() if value}
    if not attributes:
        return None
    locale = _locale(settings)
    existing = client.request('GET', f'/v1/apps/{app_id}/betaAppLocalizations').get('data', [])
    current = next((item for item in existing if item.get('attributes', {}).get('locale') == locale), None)
    if current is None:
        return client.request('POST', '/v1/betaAppLocalizations', {
            'data': {
                'type': 'betaAppLocalizations',
                'attributes': {'locale': locale, **attributes},
                'relationships': {'app': {'data': {'type': 'apps', 'id': app_id}}},
            },
        }).get('data')
    if any(current.get('attributes', {}).get(key) != value for key, value in attributes.items()):
        return client.request('PATCH', f'/v1/betaAppLocalizations/{current["id"]}', {
            'data': {'type': 'betaAppLocalizations', 'id': current['id'], 'attributes': attributes},
        }).get('data')
    return current


def ensure_review_detail(client, app_id, settings, contact=None):
    """Update beta app review notes and optional out-of-repo contact details."""
    notes = settings.get('review_notes')
    contact = _review_contact() if contact is None else contact
    if not notes and not contact:
        return None
    detail = client.request('GET', f'/v1/apps/{app_id}/betaAppReviewDetail').get('data') or {}
    current = detail.get('attributes', {})
    wanted = {}
    if notes:
        wanted['notes'] = notes
        wanted['demoAccountRequired'] = False
    for key in ('contactFirstName', 'contactLastName', 'contactPhone', 'contactEmail'):
        if contact and contact.get(key):
            wanted[key] = contact[key]
    changes = {key: value for key, value in wanted.items() if current.get(key) != value}
    if changes and detail.get('id'):
        return client.request('PATCH', f'/v1/betaAppReviewDetails/{detail["id"]}', {
            'data': {'type': 'betaAppReviewDetails', 'id': detail['id'], 'attributes': changes},
        }).get('data')
    return detail


def ensure_build_notes(client, build_id, settings):
    """Create or update What to Test notes for one TestFlight build."""
    whats_new = settings.get('what_to_test')
    if not whats_new:
        return None
    locale = _locale(settings)
    existing = client.request('GET', f'/v1/builds/{build_id}/betaBuildLocalizations').get('data', [])
    current = next((item for item in existing if item.get('attributes', {}).get('locale') == locale), None)
    if current is None:
        return client.request('POST', '/v1/betaBuildLocalizations', {
            'data': {
                'type': 'betaBuildLocalizations',
                'attributes': {'locale': locale, 'whatsNew': whats_new},
                'relationships': {'build': {'data': {'type': 'builds', 'id': build_id}}},
            },
        }).get('data')
    if current.get('attributes', {}).get('whatsNew') != whats_new:
        return client.request('PATCH', f'/v1/betaBuildLocalizations/{current["id"]}', {
            'data': {'type': 'betaBuildLocalizations', 'id': current['id'], 'attributes': {'whatsNew': whats_new}},
        }).get('data')
    return current


def ensure_external_group(client, app_id, name):
    """Find or create an external TestFlight beta group; refuse an internal group with the same name."""
    groups = client.request('GET', f'/v1/apps/{app_id}/betaGroups?limit=200').get('data', [])
    group = next((item for item in groups if item.get('attributes', {}).get('name') == name), None)
    if group is None:
        group = client.request('POST', '/v1/betaGroups', {
            'data': {
                'type': 'betaGroups',
                'attributes': {'name': name, 'feedbackEnabled': True},
                'relationships': {'app': {'data': {'type': 'apps', 'id': app_id}}},
            },
        })['data']
    if group.get('attributes', {}).get('isInternalGroup'):
        raise TestFlightError(f'TestFlight group "{name}" is an internal group; declare an external group name')
    return group


def assign_build_to_group(client, group_id, build_id):
    """Attach a build to a TestFlight group if it is not already assigned."""
    existing = client.request('GET', f'/v1/betaGroups/{group_id}/relationships/builds?limit=200').get('data', [])
    if any(item.get('id') == build_id for item in existing):
        return False
    client.request('POST', f'/v1/betaGroups/{group_id}/relationships/builds', {
        'data': [{'type': 'builds', 'id': build_id}],
    })
    return True


def enable_public_link(client, group):
    """Enable the group's TestFlight public link; tolerate Apple refusing before review passes."""
    attrs = group.get('attributes', {})
    if attrs.get('publicLinkEnabled') and attrs.get('publicLink'):
        return group
    try:
        return client.request('PATCH', f'/v1/betaGroups/{group["id"]}', {
            'data': {
                'type': 'betaGroups',
                'id': group['id'],
                'attributes': {'publicLinkEnabled': True, 'publicLinkLimitEnabled': False},
            },
        }).get('data') or group
    except Exception as error:
        if 'HTTP 409' in str(error) or 'HTTP 422' in str(error):
            return group
        raise


def submit_beta_review(client, build_id):
    """Submit a build for external TestFlight beta review unless already submitted or approved."""
    existing = client.request('GET', f'/v1/builds/{build_id}/betaAppReviewSubmission').get('data')
    if existing:
        return existing.get('attributes', {}).get('betaReviewState') or 'SUBMITTED'
    created = client.request('POST', '/v1/betaAppReviewSubmissions', {
        'data': {
            'type': 'betaAppReviewSubmissions',
            'relationships': {'build': {'data': {'type': 'builds', 'id': build_id}}},
        },
    }).get('data') or {}
    return created.get('attributes', {}).get('betaReviewState') or 'WAITING_FOR_REVIEW'


def configure(component, *, client, build_id=None, contact=None):
    """Apply declarative component.testflight settings after a build is in App Store Connect."""
    settings = component.get('testflight')
    app_id = str(component.get('app_store_id') or '')
    if not settings or not app_id:
        return {}
    ensure_app_localization(client, app_id, settings)
    ensure_review_detail(client, app_id, settings, contact=contact)
    result = {}
    if build_id:
        ensure_build_notes(client, build_id, settings)
    group_name = settings.get('group')
    if group_name:
        group = ensure_external_group(client, app_id, group_name)
        result['group_id'] = group['id']
        if build_id:
            assign_build_to_group(client, group['id'], build_id)
            result['review_state'] = submit_beta_review(client, build_id)
        if settings.get('public_link'):
            group = enable_public_link(client, group)
        link = group.get('attributes', {}).get('publicLink')
        if link and group.get('attributes', {}).get('publicLinkEnabled'):
            result['testflight_url'] = link
    elif build_id and settings.get('what_to_test'):
        result['review_state'] = submit_beta_review(client, build_id)
    return result
