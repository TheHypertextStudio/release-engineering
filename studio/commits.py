"""The commit policy every product follows.

A commit header is `feat(scope): outcome`, `fix(scope): outcome` or
`chore(scope): maintenance`, and the scope is one the product registers under
`commit_scopes` in studio.yaml. The committer is a Studio address unless the
product declares a personal identity profile. Main only moves forward and never
receives a merge commit, so every product merges pull requests by rebase.

    ./run commits [BASE..HEAD]   check every commit in the range; in GitHub Actions
                                 the range is the pull request or push being checked
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

SCOPE_NAME = re.compile(r'[a-z][a-z0-9]*(?:-[a-z0-9]+)*')
# A scope names a domain of the product. These name nothing.
CATCH_ALL = {'all', 'general', 'internal', 'misc', 'other', 'stuff', 'various'}
SCOPE_KEYS = {'description', 'includes', 'excludes', 'technical', 'retired'}
HEADER = re.compile(r'(feat|fix|chore)\(([a-z][a-z0-9]*(?:-[a-z0-9]+)*)\)(!)?: (\S(?:.*\S)?)')
IDENTITY = re.compile(r'[^<>\r\n]+ <[^<>\s@]+@[^<>\s@]+>')
TECHNICAL = re.compile(
    r'\b(?:refactor(?:ing|ed)?|middleware|JWT|OAuth|SQL|React|SwiftUI|ViewModel|DTO|ORM|webpack|tsconfig|node_modules|useEffect)\b'
    r'|`[^`]+`|\b\w+\.(?:tsx?|jsx?|py|swift|kt|rs)\b', re.I)
VAGUE = re.compile(r'^(?:update|fix|change|improve|add|remove)(?: (?:stuff|things|code|files|misc|something|updates?))?[.!]?$', re.I)
METADATA = re.compile(
    r'Co-authored-by: ' + IDENTITY.pattern
    + r'|(?:Refs|Closes|Fixes): (?:#[0-9]+|[A-Z][A-Z0-9]+-[0-9]+|https://\S+)(?:, (?:#[0-9]+|[A-Z][A-Z0-9]+-[0-9]+|https://\S+))*',
    re.I)
STUDIO_EMAIL = re.compile(r'[^@\s]+@hypertext\.studio', re.I | re.ASCII)
ZERO = re.compile(r'0+')
MAX_COMMITS = 10000


def _scope(name, value):
    if not isinstance(name, str) or not SCOPE_NAME.fullmatch(name):
        raise ValueError(f'commit_scopes: {name} must be a kebab-case domain name')
    if name in CATCH_ALL:
        raise ValueError(f'commit_scopes: {name} is a catch-all; name the product domain the change belongs to')
    if isinstance(value, str):
        value = {'description': value}
    if not isinstance(value, dict):
        raise ValueError(f'commit_scopes.{name} must be a description or a mapping')
    unknown = sorted(set(value) - SCOPE_KEYS)
    if unknown:
        raise ValueError(f'commit_scopes.{name} has unknown keys: {", ".join(unknown)}')
    if not isinstance(value.get('description'), str) or not value['description'].strip():
        raise ValueError(f'commit_scopes.{name} needs a description of its domain')
    for key in ('includes', 'excludes'):
        items = value.get(key, [])
        if not isinstance(items, list) or any(not isinstance(item, str) or not item.strip() for item in items):
            raise ValueError(f'commit_scopes.{name}.{key} must list domain boundaries')
    for key in ('technical', 'retired'):
        if key in value and type(value[key]) is not bool:
            raise ValueError(f'commit_scopes.{name}.{key} must be true or false')
    return {'description': value['description'], 'includes': value.get('includes', []),
            'excludes': value.get('excludes', []), 'technical': value.get('technical', False),
            'retired': value.get('retired', False)}


def _identity(value):
    if not isinstance(value, dict):
        raise ValueError('commit_identity must be a mapping')
    if value == {'profile': 'studio'}:
        return value
    emails = value.get('allowed_emails')
    if (value.get('profile') != 'personal' or set(value) != {'profile', 'allowed_emails'} or not isinstance(emails, list)
            or not emails or len(set(emails)) != len(emails)
            or any(not isinstance(email, str) or not re.fullmatch(r'[^\s<>@*?\[\]]+@[^\s<>@*?\[\]]+', email) for email in emails)):
        raise ValueError('commit_identity is either {profile: studio} or {profile: personal, allowed_emails: [exact addresses]}')
    return value


def validate_registry(data):
    """Validate the commit facts a studio.yaml declares, when it declares any."""
    scopes = data.get('commit_scopes')
    if scopes is not None:
        if not isinstance(scopes, dict) or not scopes:
            raise ValueError('commit_scopes must map each product domain to its description')
        for name, value in scopes.items():
            _scope(name, value)
    if 'commit_identity' in data:
        _identity(data['commit_identity'])


def policy(data):
    """The commit policy for a product's declared facts."""
    data = getattr(data, 'data', data)
    if not data.get('commit_scopes'):
        raise ValueError("studio.yaml declares no commit_scopes; register the product's domains there")
    validate_registry(data)
    return {'scopes': {name: _scope(name, value) for name, value in data['commit_scopes'].items()},
            'identity': data.get('commit_identity', {'profile': 'studio'})}


def trailers(message):
    """Only the terminal trailer paragraph counts; quoted claims in prose do not."""
    lines = message.strip().split('\n\n')[-1].splitlines()
    if not lines or not all(re.match(r'^[A-Za-z][A-Za-z -]*: .+', line) or line.startswith((' ', '\t')) for line in lines):
        return []
    return [(key.lower(), value.strip()) for line in lines if not line.startswith((' ', '\t'))
            for key, value in [line.split(': ', 1)]]


def coauthors(message):
    values = [value for key, value in trailers(message) if key == 'co-authored-by']
    if any(not IDENTITY.fullmatch(value) for value in values):
        raise ValueError('Co-authored-by must contain the actual contributor name and email')
    return values


def validate_message(message, policy, history=False):
    if not isinstance(message, str) or not message or '\r' in message or any(ord(c) < 32 and c not in '\n\t' for c in message):
        raise ValueError('Commit message must be plain text with LF line endings')
    lines = message.rstrip().split('\n')
    match = HEADER.fullmatch(lines[0])
    if not match:
        raise ValueError('Use feat(scope): outcome, fix(scope): outcome, or chore(scope): specific maintenance')
    kind, scope, bang, description = match.groups()
    if scope not in policy['scopes']:
        known = ', '.join(sorted(name for name, value in policy['scopes'].items() if not value['retired']))
        raise ValueError(f'Unregistered scope {scope}; choose one of {known}, or register a new domain in studio.yaml commit_scopes')
    if policy['scopes'][scope]['retired'] and not history:
        raise ValueError(f'Scope {scope} is retired and only describes past commits; choose a current domain')
    if VAGUE.fullmatch(description) or description.lower() in {'wip', 'work in progress', 'changes', 'updates'}:
        raise ValueError('Describe the actual high-level change; generic maintenance messages are insufficient')
    if len(lines) > 1 and lines[1] != '':
        raise ValueError('Separate the title and body/trailers with a blank line')
    authors = coauthors(message)
    # Machine footers are metadata, not product prose.
    narrative = '\n'.join(line for line in lines if not METADATA.fullmatch(line))
    if kind in {'feat', 'fix'} and not policy['scopes'][scope]['technical'] and TECHNICAL.search(narrative):
        raise ValueError(f'Use product-facing language for {scope}; explain what people can do or what now works')
    body = '\n'.join(lines[2:]).strip()
    footer = message.strip().split('\n\n')[-1] if trailers(message) else ''
    substantive = body[:-len(footer)].strip() if footer and body.endswith(footer) else body
    if kind == 'chore' and not substantive:
        raise ValueError('chore needs a body explaining the maintenance and why it matters; attribution alone is insufficient')
    breaking = re.search(r'^BREAKING(?: CHANGE|-CHANGE): (\S[^\n]*)', message, re.M)
    if bang and not breaking:
        raise ValueError('Breaking changes require a BREAKING CHANGE: explanation and migration impact')
    return {'type': kind, 'scope': scope, 'description': description,
            'breaking': breaking.group(1) if breaking else None, 'coauthors': authors}


def git(root, *args, check=True):
    environment = {key: value for key, value in os.environ.items()
                   if not key.startswith('GIT_') or key in {'GIT_INDEX_FILE', 'GIT_COMMITTER_EMAIL', 'GIT_COMMITTER_NAME'}}
    environment.update(GIT_TERMINAL_PROMPT='0')
    result = subprocess.run(['git', '-C', str(root), *args], capture_output=True, text=True, env=environment, timeout=60)
    if check and result.returncode:
        raise ValueError(f'git {args[0]} failed: {result.stderr.strip()}')
    return result.stdout.strip() if result.returncode == 0 else None


def _commit(root, value):
    return git(root, 'rev-parse', '--verify', '--quiet', '--end-of-options', value + '^{commit}', check=False)


def _require_history(root):
    if git(root, 'rev-parse', '--is-shallow-repository') != 'false':
        raise ValueError('Shallow history cannot show which commits are new; fetch complete history')


def validate_commits(root, commits, policy):
    rows = []
    for commit in commits:
        if len(git(root, 'rev-list', '--parents', '-n', '1', commit).split()) > 2:
            raise ValueError(f'{commit[:12]} is a merge commit; main stays linear, so rebase the change instead')
        try:
            row = validate_message(git(root, 'show', '-s', '--format=%B', commit), policy)
        except ValueError as error:
            raise ValueError(f'{commit[:12]}: {error}') from None
        rows.append({**row, 'commit': commit})
    return rows


def _listed(root, *selection):
    commits = git(root, 'rev-list', '--reverse', f'--max-count={MAX_COMMITS + 1}', *selection).splitlines()
    if len(commits) > MAX_COMMITS:
        raise ValueError(f'The range holds more than {MAX_COMMITS} commits; choose the actual base')
    return commits


def check_range(root, base, head, policy):
    """Validate every commit in base..head; a missing parent of a root commit means the whole history."""
    _require_history(root)
    resolved_head = _commit(root, head)
    if not resolved_head:
        raise ValueError(f'{head} is not a commit in this checkout')
    resolved_base = _commit(root, base) if base else None
    if base and not resolved_base and base != head + '^':
        raise ValueError(f'{base} is not a commit in this checkout; fetch complete history')
    selection = [f'{resolved_base}..{resolved_head}'] if resolved_base else [resolved_head]
    return validate_commits(root, _listed(root, *selection), policy)


def ci_range():
    """The commits a GitHub pull request, merge queue entry or push brings, as (base, head)."""
    event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text())
    if os.environ.get('GITHUB_EVENT_NAME', '').startswith('pull_request') or 'pull_request' in event:
        request = event['pull_request']
        return request['base']['sha'], request['head']['sha']
    if 'merge_group' in event:
        return event['merge_group']['base_sha'], event['merge_group']['head_sha']
    before, after = event.get('before') or '', event.get('after') or os.environ.get('GITHUB_SHA', '')
    if not after:
        raise ValueError('This event names no commits to check')
    # A newly created branch has no previous commit, so only its tip is new to review.
    return (after + '^' if ZERO.fullmatch(before) or not before else before), after


def committer_email(root):
    match = re.search(r'<([^<>]+)>', git(root, 'var', 'GIT_COMMITTER_IDENT') or '')
    if not match:
        raise ValueError('Git could not resolve the committer email; set git config user.email')
    return match.group(1)


def require_identity(root, policy):
    email = committer_email(root)
    identity = policy['identity']
    if identity['profile'] == 'personal':
        if email not in identity['allowed_emails']:
            raise ValueError(f'Committer {email} is not an approved identity in studio.yaml commit_identity')
        return
    if not STUDIO_EMAIL.fullmatch(email) and os.environ.get('HYPERTEXT_ALLOW_NON_STUDIO_EMAIL') != '1':
        raise ValueError(f'Committer {email} is outside @hypertext.studio. Run git config --local user.email '
                         'YOU@hypertext.studio, or set HYPERTEXT_ALLOW_NON_STUDIO_EMAIL=1 for an authorized exception. '
                         'Co-authored-by emails are unrestricted.')


def verify_push(root, remote, updates, policy):
    """Validate the ref updates Git hands the pre-push hook; return how many commits were checked."""
    _require_history(root)
    inspected = set()
    for line in updates.splitlines():
        if not line.strip():
            continue
        parts = line.split()
        if len(parts) != 4:
            raise ValueError('Malformed pre-push ref update')
        _, local, remote_ref, published = parts
        if ZERO.fullmatch(local):
            if remote_ref == 'refs/heads/main':
                raise ValueError('Deleting main is prohibited')
            continue
        if ZERO.fullmatch(published):
            commits = _listed(root, local, '--not', f'--remotes={remote}')
        else:
            if not _commit(root, published):
                raise ValueError(f'The published {remote_ref} is missing locally; fetch {remote} before pushing')
            if remote_ref == 'refs/heads/main' and git(root, 'merge-base', '--is-ancestor', published, local, check=False) is None:
                raise ValueError('Rewriting main history is prohibited; main only moves forward')
            # A rebased branch carries the remote's history; those commits were
            # checked when they were published, under whatever policy held then.
            commits = _listed(root, f'{published}..{local}', '--not', f'--remotes={remote}')
        validate_commits(root, [commit for commit in commits if commit not in inspected], policy)
        inspected.update(commits)
    return len(inspected)


def main(config, arguments):
    import argparse
    parser = argparse.ArgumentParser(prog='./run commits', description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('range', nargs='?', help='BASE..HEAD; defaults to the GitHub event being checked')
    selected = parser.parse_args(arguments)
    if selected.range:
        base, separator, head = selected.range.partition('..')
        if not separator or not base or not head or head.startswith('.'):
            raise ValueError('Name the range as BASE..HEAD')
    elif os.environ.get('GITHUB_EVENT_PATH'):
        base, head = ci_range()
    else:
        raise ValueError('Name the range as BASE..HEAD')
    rows = check_range(config.root, base, head, policy(config))
    print(f'{len(rows)} commit(s) follow the commit policy.')
    return 0


if __name__ == '__main__':
    print(__doc__, file=sys.stderr)
    raise SystemExit(64)
