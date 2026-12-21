"""Derive release versions from conventional commits, enforcing SemVer >= 0.1.0."""
import re
import subprocess

MINIMUM_SEMVER = (0, 1, 0)
SEMVER_CORE_RE = re.compile(r'(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)')
SEMVER_RE = re.compile(
    r'(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)'
    r'(?:-(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*)?'
    r'(?:\+[0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*)?'
)
CANDIDATE_VERSION_RE = re.compile(r'(?m)^studio-version:\s*(\S+)\s*$')


def _core_tuple(normalized):
    core = normalized.split('+', 1)[0].split('-', 1)[0]
    return tuple(map(int, core.split('.')))


def validate_semver(value, *, allow_prerelease=False, allow_v_prefix=False, allow_below_minimum=False, label='Version'):
    """Validate that a version uses Semantic Versioning 2.0.0 at or above 0.1.0."""
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f'{label} must use SemVer (for example 0.1.0): {value!r}')
    normalized = value[1:] if allow_v_prefix and value.startswith('v') else value
    pattern = SEMVER_RE if allow_prerelease else SEMVER_CORE_RE
    if not pattern.fullmatch(normalized):
        raise ValueError(f'{label} must use SemVer (for example 0.1.0): {value!r}')
    if not allow_below_minimum and _core_tuple(normalized) < MINIMUM_SEMVER:
        raise ValueError(f'{label} must be at least 0.1.0: {value!r}')
    return normalized


def _version(value, *, allow_v_prefix=False, allow_below_minimum=False):
    normalized = validate_semver(
        value,
        allow_prerelease=False,
        allow_v_prefix=allow_v_prefix,
        allow_below_minimum=allow_below_minimum,
        label='Version',
    )
    return tuple(map(int, normalized.split('.')))


def next_version(previous, commits, override=None, *, allow_v_prefix=False):
    current = _version(previous, allow_v_prefix=allow_v_prefix, allow_below_minimum=True)
    if override is not None:
        target = _version(override, allow_v_prefix=False, allow_below_minimum=False)
        if target <= current:
            raise ValueError('Explicit next version must advance the released version')
        return '.'.join(map(str, target))
    bump = 0
    for message in commits:
        subject = message.splitlines()[0] if message else ''
        match = re.match(r'([a-z]+)(?:\([^\n)]+\))?(!)?: ', subject)
        if match and match.group(2) or re.search(r'(?m)^BREAKING[ -]CHANGE:', message):
            bump = max(bump, 3)
        elif match and match.group(1) == 'feat':
            bump = max(bump, 2)
        elif match and match.group(1) == 'fix':
            bump = max(bump, 1)
    major, minor, patch = current
    if not bump:
        bump = 1
    derived = (major + 1, 0, 0) if bump == 3 else (major, minor + 1, 0) if bump == 2 else (major, minor, patch + 1)
    if derived < MINIMUM_SEMVER:
        derived = MINIMUM_SEMVER
    return '.'.join(map(str, derived))


def _candidate_tag_baselines(root, *, head_sha):
    def git(*args):
        return subprocess.run(['git', *args], cwd=root, check=False, text=True, capture_output=True)

    refs = git('for-each-ref', '--format=%(refname:short)\t%(objecttype)\t%(*objectname)', 'refs/tags/build/*')
    if refs.returncode != 0 or not refs.stdout.strip():
        return None, None
    at_head = []
    ancestors = []
    for line in refs.stdout.splitlines():
        parts = line.split('\t')
        if len(parts) != 3:
            continue
        name, object_type, target = parts
        if object_type != 'tag' or not re.fullmatch(r'[0-9a-f]{40}', target):
            continue
        number_text = name.removeprefix('build/')
        if not number_text.isdigit():
            continue
        is_head = target == head_sha
        if not is_head and git('merge-base', '--is-ancestor', target, 'HEAD').returncode != 0:
            continue
        body = git('for-each-ref', '--format=%(contents)', f'refs/tags/{name}')
        if body.returncode != 0:
            continue
        match = CANDIDATE_VERSION_RE.search(body.stdout)
        if not match:
            continue
        try:
            semver = _version(match.group(1), allow_below_minimum=True)
        except ValueError:
            continue
        record = {
            'version': '.'.join(map(str, semver)),
            'source_sha': target,
            'build_number': int(number_text),
            '_semver': semver,
        }
        (at_head if is_head else ancestors).append(record)
    best_head = max(at_head, key=lambda item: (item['_semver'], item['build_number'])) if at_head else None
    best_ancestor = max(ancestors, key=lambda item: (item['_semver'], item['build_number'])) if ancestors else None
    for item in (best_head, best_ancestor):
        if item is not None:
            item.pop('_semver', None)
    return best_head, best_ancestor


def latest_candidate_tag_baseline(root):
    """Return the highest annotated build/<number> tag baseline strictly before HEAD."""
    head = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=root, check=True, text=True, capture_output=True).stdout.strip()
    _, ancestor = _candidate_tag_baselines(root, head_sha=head)
    return ancestor


def version_from_git(root, override=None, *, previous=None):
    def git(*args):
        return subprocess.run(['git', *args], cwd=root, check=True, text=True, capture_output=True).stdout.strip()

    head_sha = git('rev-parse', 'HEAD')
    head_candidate, ancestor_candidate = _candidate_tag_baselines(root, head_sha=head_sha)
    if head_candidate is not None and override is None:
        head_version = _version(head_candidate['version'], allow_below_minimum=True)
        if head_version >= MINIMUM_SEMVER:
            return head_candidate['version']
    chosen = None
    if previous is not None:
        source = previous['source_sha']
        if not re.fullmatch('[0-9a-f]{40}', source):
            raise ValueError('Production version requires its immutable source revision')
        git('merge-base', '--is-ancestor', source, 'HEAD')
        chosen = previous
    if ancestor_candidate is not None:
        if chosen is None or _version(ancestor_candidate['version'], allow_below_minimum=True) > _version(chosen['version'], allow_below_minimum=True):
            chosen = ancestor_candidate
    allow_v_tag = False
    if chosen is not None:
        baseline = chosen['version']
        revision = f'{chosen["source_sha"]}..HEAD'
    else:
        try:
            tag = git('describe', '--tags', '--abbrev=0', '--match', 'v[0-9]*')
            baseline = tag
            revision = f'{tag}..HEAD'
            allow_v_tag = True
        except subprocess.CalledProcessError:
            baseline, revision = '0.0.0', 'HEAD'
    commits = git('log', '--format=%B%x00', revision).split('\x00')
    # A committed override is consumed once that version reaches production or a candidate tag.
    if chosen is not None and override is not None and _version(override, allow_below_minimum=True) == _version(baseline, allow_below_minimum=True):
        override = None
    if head_candidate is not None and override is None:
        head_version = _version(head_candidate['version'], allow_below_minimum=True)
        if head_version >= MINIMUM_SEMVER:
            return head_candidate['version']
    return next_version(
        baseline,
        [message.strip() for message in commits if message.strip()],
        override,
        allow_v_prefix=allow_v_tag,
    )
