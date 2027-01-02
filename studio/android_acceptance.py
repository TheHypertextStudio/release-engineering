"""Sharded Android managed-device acceptance, zero-XML crash retry, and coverage checks."""
import argparse
import json
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET

from .config import ConfigError

SHARD = re.compile(r'([1-9]\d*)/([1-9]\d*)')
TEST_CLASS = re.compile(r'[A-Za-z_][\w.$]*(?:#[A-Za-z_][\w$]*)?(?:,[A-Za-z_][\w.$]*(?:#[A-Za-z_][\w$]*)?)*')


def device_test_results(directory, since=0.0):
    """Yield `(path, testcases)` for result XMLs written at or after `since`; `None` means truncated."""
    for path in sorted(Path(directory).glob('**/build/outputs/androidTest-results/**/TEST-*.xml')):
        if since and path.stat().st_mtime < since:
            continue
        try:
            yield path, list(ET.parse(path).iter('testcase'))
        except ET.ParseError:
            yield path, None


def zero_xml_crash(directory, since=0.0):
    """Whether a failed device run wrote zero valid test-case XMLs (emulator infra crash)."""
    for _, cases in device_test_results(directory, since):
        if cases:
            return False
    return True


def shard_properties(shard):
    """Return AndroidJUnitRunner shard properties for `k/N`, validating bounds."""
    if not shard:
        return []
    match = SHARD.fullmatch(str(shard))
    if not match or int(match[1]) > int(match[2]):
        raise ConfigError(f'--shard must be 1/N to N/N (got {shard!r})')
    index, total = int(match[1]), int(match[2])
    return [
        f'-Pandroid.testInstrumentationRunnerArguments.numShards={total}',
        f'-Pandroid.testInstrumentationRunnerArguments.shardIndex={index - 1}',
    ]


def class_properties(classes):
    """Return AndroidJUnitRunner class filter properties when specific test classes are requested."""
    if not classes:
        return []
    text = str(classes).strip()
    if not TEST_CLASS.fullmatch(text):
        raise ConfigError(f'Invalid Android test class filter: {classes!r}')
    return [f'-Pandroid.testInstrumentationRunnerArguments.class={text}']


def should_write_full_record(selected_journey=None):
    """Skip writing a full suite acceptance record when only a single journey was dispatched."""
    return not str(selected_journey or '').strip()


def _parse_results_dir(results_dir):
    results_dir = Path(results_dir)
    if not results_dir.is_dir():
        return [], 0, 0, 0, set()
    incomplete = []
    ran = skipped = failed = 0
    classes = set()
    for path in sorted(results_dir.rglob('TEST-*.xml')):
        try:
            cases = list(ET.parse(path).iter('testcase'))
        except ET.ParseError:
            incomplete.append(path.name)
            continue
        for case in cases:
            classname = case.get('classname')
            if classname:
                classes.add(classname)
            if case.find('skipped') is not None:
                skipped += 1
                continue
            ran += 1
            if case.findall('failure') or case.findall('error'):
                failed += 1
    return incomplete, ran, failed, skipped, classes


def check_combined_coverage(results_dir, expected_classes=()):
    """Verify combined shard XMLs cover every expected class with no failures or truncated files."""
    expected = sorted({item.strip() for item in expected_classes if item and item.strip()})
    incomplete, ran, failed, skipped, classes = _parse_results_dir(results_dir)
    missing = [name for name in expected if name not in classes]
    passed = ran > 0 and failed == 0 and not incomplete and not missing
    return {
        'passed': passed,
        'ran': ran,
        'failed': failed,
        'skipped': skipped,
        'incomplete_files': incomplete,
        'classes': sorted(classes),
        'missing_classes': missing,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--results', type=Path, required=True)
    parser.add_argument('--classes', default='', help='Comma-separated expected test class names')
    parser.add_argument('--journey', default='', help='Single dispatched journey id; skips full record')
    parser.add_argument('--record-output', type=Path, help='Where to write the full acceptance record JSON')
    args = parser.parse_args(argv)
    expected = [item.strip() for item in args.classes.split(',') if item.strip()]
    summary = check_combined_coverage(args.results, expected_classes=expected)
    summary['record_written'] = False
    if args.record_output and should_write_full_record(args.journey):
        args.record_output.parent.mkdir(parents=True, exist_ok=True)
        args.record_output.write_text(json.dumps(summary, indent=2) + '\n')
        summary['record_written'] = True
    print(json.dumps(summary, indent=2))
    if not summary['passed']:
        print(
            f'studio: acceptance check failed (ran={summary["ran"]}, failed={summary["failed"]}, '
            f'incomplete={len(summary["incomplete_files"])}, missing={summary["missing_classes"]})',
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
