"""Compose Preview screenshot tests, split across lanes when one lane cannot hold them.

The Compose Preview Screenshot Testing plugin keeps one folder of reference images per preview
class. Those folders say which classes exist and how much work each one is, so the engine splits
the tests from them and no product lists a class.
"""
from collections import Counter
from pathlib import Path
import re

from .config import ConfigError
from .toolchains import GENERATED

SHARD = re.compile(r'([1-9]\d*)/([1-9]\d*)')


def classes(directory):
    """Each preview class with committed references, and how many images it has."""
    found = Counter()
    for image in Path(directory).glob('**/src/screenshotTest*/reference/**/*.png'):
        parts = image.relative_to(directory).parts
        if set(parts) & set(GENERATED):
            continue
        found['.'.join(parts[parts.index('reference') + 1:-1])] += 1
    return dict(found)


def split(weights, count):
    """Assign every class to one of `count` groups, keeping the image counts close to equal."""
    groups = [[0, []] for _ in range(count)]
    for name, images in sorted(weights.items(), key=lambda item: (-item[1], item[0])):
        smallest = min(groups, key=lambda group: group[0])
        smallest[0] += images
        smallest[1].append(name)
    return [sorted(names) for _, names in groups]


def properties(component, directory, shard):
    """The Gradle properties that make verification.init.gradle run one shard, or every test.

    The last shard runs whatever the others do not, so a new preview without a reference still
    runs, and fails, on some lane.
    """
    if shard is None:
        return []
    count = component['screenshot_shards']
    match = SHARD.fullmatch(shard)
    if not match or int(match[2]) != count or int(match[1]) > count:
        raise ConfigError(f'--shard must be 1/{count} to {count}/{count} for {component["id"]}')
    weights = classes(directory)
    if len(weights) < count:
        raise ConfigError(f'{component["id"]} declares {count} screenshot shards but has references for {len(weights)} preview classes')
    groups = split(weights, count)
    index = int(match[1]) - 1
    if index < count - 1:
        return [f'-PstudioScreenshotInclude={",".join(groups[index])}']
    return [f'-PstudioScreenshotExclude={",".join(name for group in groups[:-1] for name in group)}']
