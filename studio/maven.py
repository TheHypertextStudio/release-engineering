"""Maven libraries: stage publications into the candidate, upload the staged bytes on promotion."""
import os
from pathlib import Path
from urllib.request import Request

from .network import urlopen


def stage_command(repository, wrapper='./gradlew'):
    return [wrapper, 'publishToMavenLocal', '--max-workers=2', '--no-daemon', f'-Dmaven.repo.local={repository}']


def _put(url, data):
    token = os.environ.get('GITHUB_TOKEN') or os.environ['GH_TOKEN']
    request = Request(url, data=data, method='PUT', headers={'Authorization': f'Bearer {token}'})
    with urlopen(request, timeout=300) as response:
        if response.status not in {200, 201, 204}:
            raise ValueError(f'Maven upload failed with HTTP {response.status}: {url}')


def publish(staged, repository, *, put=_put):
    staged = Path(staged)
    uploaded = []
    for path in sorted(staged.rglob('*')):
        # Local repository metadata describes this machine, not the published artifact.
        if not path.is_file() or path.name.startswith('maven-metadata-local') or path.name == '_remote.repositories':
            continue
        relative = path.relative_to(staged).as_posix()
        put(f'https://maven.pkg.github.com/{repository}/{relative}', path.read_bytes())
        uploaded.append(relative)
    if not uploaded:
        raise ValueError('The candidate contains no staged Maven publication')
    return {'state': 'completed', 'files': uploaded}
