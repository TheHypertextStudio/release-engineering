"""Google Play text: prove the apps Play generates carry the words of the bundle the Studio built.

Play builds the APKs people install from the uploaded bundle, and it can put its own saved text into them.
Code that expects the bundle's text can then crash, so a release compares the two resource tables.

A product that publishes outside the engine runs the same comparison on the bundles it uploaded:

    python -m studio.play_text --application-id app.example app-release.aab
"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import io
import os
from pathlib import Path
import re
import struct
import sys
import time
from typing import NamedTuple
import zipfile

from .play import Client, PlayError, protobuf_fields, read_bundle_manifest_versions

TEXT_TYPES = {'string', 'plurals', 'array'}
# Play generates APKs after it accepts a bundle, usually within a minute.
READY_SECONDS = 900
POLL_SECONDS = 15
SHOWN_DIFFERENCES = 40
# Splits for one screen density or processor hold pictures and native code, never text.
TRANSLATION_SETTING = ('Play Console can do this under Grow users > Translations > App strings. '
                       'A language listed there keeps its saved text when the app changes')
# The manifest entry bundletool gives an archived app's APK.
ARCHIVED = 'com.android.vending.archive'
TEXTLESS_SPLIT = re.compile(r'(^|\.)config\.((ldpi|mdpi|tvdpi|hdpi|xhdpi|xxhdpi|xxxhdpi)|(armeabi(_v7a)?|arm64_v8a|x86(_64)?|riscv64))$')
# Android still stores these languages under their old codes.
OLD_LANGUAGES = {'iw': 'he', 'in': 'id', 'ji': 'yi', 'tl': 'fil'}

STRING_POOL, TABLE, PACKAGE, TYPE = 0x0001, 0x0002, 0x0200, 0x0201
SPARSE, SHORT_OFFSETS = 0x01, 0x02
COMPLEX, COMPACT = 0x0001, 0x0008
UTF8 = 1 << 8
NO_ENTRY, NO_SHORT_ENTRY = 0xFFFFFFFF, 0xFFFF
REFERENCE, STRING = 0x01, 0x03
# The attribute IDs Android gives each plural form, in the order the bundle format numbers them.
QUANTITIES = {0x01000005: 'zero', 0x01000006: 'one', 0x01000007: 'two', 0x01000008: 'few', 0x01000009: 'many',
              0x01000004: 'other'}
ARITIES = ('zero', 'one', 'two', 'few', 'many', 'other')


class PlayTextError(ValueError):
    """Play's copy of the app carries text the uploaded bundle does not."""


class NotGeneratedError(PlayTextError):
    """Play has not generated any APK for the version yet."""


def _locale(tag):
    language, *rest = tag.replace('_', '-').split('-')
    return '-'.join([OLD_LANGUAGES.get(language.lower(), language.lower()), *rest])


def _add(table, identifier, name, locale, value):
    """Collect every value a resource has in one language; screen size and Android version variants join one set."""
    entry = table.setdefault(identifier, (name, {}))
    entry[1].setdefault(_locale(locale), set()).add(value)


# The bundle: resources.pb, a protocol buffer that aapt2's Resources.proto describes.

def _message(raw):
    fields = {}
    for number, value in protobuf_fields(raw):
        fields.setdefault(number, []).append(value)
    return fields


def _first(fields, number, default=b''):
    return fields.get(number, [default])[0]


def _text(fields, number):
    return _first(fields, number).decode('utf-8')


def _proto_item(raw):
    item = _message(raw)
    if 2 in item or 3 in item:
        return 'text', _text(_message(item[2][0] if 2 in item else item[3][0]), 1), ()
    if 4 in item:
        styled = _message(item[4][0])
        spans = []
        for span in map(_message, styled.get(2, [])):
            spans.append((_text(span, 1), _first(span, 2, 0), _first(span, 3, 0)))
        return 'text', _text(styled, 1), tuple(sorted(spans))
    if 1 in item:
        return 'reference', _first(_message(item[1][0]), 2, 0)
    if 7 in item:
        number = next((value for _, value in protobuf_fields(item[7][0])), 0)
        if isinstance(number, bytes):
            number = struct.unpack('<I', number)[0] if len(number) == 4 else 0
        return 'number', number & 0xFFFFFFFF
    return ('other',)


def _proto_value(raw):
    value = _message(raw)
    if 4 in value:
        return _proto_item(value[4][0])
    compound = _message(_first(value, 5))
    if 4 in compound:
        elements = _message(compound[4][0]).get(1, [])
        return 'array', tuple(_proto_item(_first(_message(element), 3)) for element in elements)
    if 5 in compound:
        forms = map(_message, _message(compound[5][0]).get(1, []))
        return 'plurals', tuple(sorted((ARITIES[_first(form, 3, 0)], _proto_item(_first(form, 4))) for form in forms))
    return ('other',)


def _identifier(fields, number):
    return _first(_message(_first(fields, number)), 1, 0)


def read_proto_table(raw, table=None):
    """Read the text in a bundle module's resources.pb as {resource ID: (name, {language: values})}."""
    table = {} if table is None else table
    for package in map(_message, _message(raw).get(2, [])):
        for kind in map(_message, package.get(3, [])):
            type_name = _text(kind, 2)
            if type_name not in TEXT_TYPES:
                continue
            for entry in map(_message, kind.get(3, [])):
                identifier = _identifier(package, 1) << 24 | _identifier(kind, 1) << 16 | _identifier(entry, 1)
                for configured in map(_message, entry.get(6, [])):
                    locale = _text(_message(_first(configured, 1)), 3)
                    _add(table, identifier, f'{type_name}/{_text(entry, 2)}', locale, _proto_value(_first(configured, 2)))
    return table


# The APK: resources.arsc, the binary table that Android's ResourceTypes.h describes.

def _chunks(raw, start, end):
    while start + 8 <= end:
        kind, header, size = struct.unpack_from('<HHI', raw, start)
        if size < 8 or start + size > end:
            raise PlayTextError('A generated APK holds a damaged resource table')
        yield kind, start, header, start + size
        start += size


def _length(raw, position, wide):
    """Read a string length, which takes two units when the first has its top bit set."""
    size, form, top = (2, '<H', 0x8000) if wide else (1, '<B', 0x80)
    value = struct.unpack_from(form, raw, position)[0]
    if value & top:
        low = struct.unpack_from(form, raw, position + size)[0]
        return (value & (top - 1)) << (size * 8) | low, position + size * 2
    return value, position + size


class _StringPool:
    def __init__(self, raw, start, header):
        self.raw, self.start = raw, start
        count, styles, flags, strings, spans = struct.unpack_from('<5I', raw, start + 8)
        self.utf8 = bool(flags & UTF8)
        self.strings, self.spans = start + strings, start + spans
        self.offsets = struct.unpack_from(f'<{count}I', raw, start + header)
        self.styles = struct.unpack_from(f'<{styles}I', raw, start + header + count * 4)

    def __getitem__(self, index):
        position = self.strings + self.offsets[index]
        if self.utf8:
            _, position = _length(self.raw, position, False)
            size, position = _length(self.raw, position, False)
            # Android writes characters beyond the basic plane as two surrogates of three bytes each.
            text = self.raw[position:position + size].decode('utf-8', 'surrogatepass')
            return text.encode('utf-16-le', 'surrogatepass').decode('utf-16-le')
        size, position = _length(self.raw, position, True)
        return self.raw[position:position + size * 2].decode('utf-16-le')

    def value(self, index):
        spans = []
        if index < len(self.styles):
            position = self.spans + self.styles[index]
            while (name := struct.unpack_from('<I', self.raw, position)[0]) != NO_ENTRY:
                first, last = struct.unpack_from('<2I', self.raw, position + 4)
                spans.append((self[name], first, last))
                position += 12
        return 'text', self[index], tuple(sorted(spans))


def _packed(raw, base):
    """Unpack a language or region: two letters, or three packed into 15 bits."""
    if not raw[0]:
        return ''
    if raw[0] & 0x80:
        letters = (raw[1] & 0x1F, (raw[1] & 0xE0) >> 5 | (raw[0] & 0x03) << 3, (raw[0] & 0x7C) >> 2)
        return ''.join(chr(ord(base) + letter) for letter in letters)
    return raw[:2].decode('ascii')


def _config_locale(raw):
    language = _packed(raw[8:10], 'a')
    if not language:
        return ''
    region = _packed(raw[10:12], '0')
    script = raw[36:40].rstrip(b'\0').decode('ascii') if len(raw) >= 40 else ''
    variant = raw[40:48].rstrip(b'\0').decode('ascii') if len(raw) >= 48 else ''
    if len(raw) >= 49 and raw[48]:
        # Android worked this script out from the language and region; nobody wrote it.
        script = ''
    return '-'.join(part for part in (language, script, region, variant) if part)


def _arsc_item(kind, data, pool):
    if kind == STRING:
        return pool.value(data)
    if kind == REFERENCE:
        return 'reference', data
    return 'number', data


def _arsc_value(raw, position, pool, type_name):
    size, flags, _ = struct.unpack_from('<HHI', raw, position)
    if flags & COMPACT:
        return None, _arsc_item(flags >> 8, struct.unpack_from('<I', raw, position + 4)[0], pool)
    key = struct.unpack_from('<I', raw, position + 4)[0]
    if not flags & COMPLEX:
        return key, _arsc_item(raw[position + size + 3], struct.unpack_from('<I', raw, position + size + 4)[0], pool)
    count = struct.unpack_from('<I', raw, position + 12)[0]
    items = []
    for index in range(count):
        name, _, _, kind, data = struct.unpack_from('<IHBBI', raw, position + size + index * 12)
        items.append((name, _arsc_item(kind, data, pool)))
    if type_name == 'plurals':
        return key, ('plurals', tuple(sorted((QUANTITIES.get(name, hex(name)), item) for name, item in items)))
    return key, ('array', tuple(item for _, item in items))


def _entries(raw, start, header):
    flags, _, count, entries = struct.unpack_from('<BHII', raw, start + 9)
    offsets = start + header
    for index in range(count):
        if flags & SPARSE:
            entry, offset = struct.unpack_from('<HH', raw, offsets + index * 4)
            offset *= 4
        elif flags & SHORT_OFFSETS:
            entry, offset = index, struct.unpack_from('<H', raw, offsets + index * 2)[0]
            if offset == NO_SHORT_ENTRY:
                continue
            offset *= 4
        else:
            entry, offset = index, struct.unpack_from('<I', raw, offsets + index * 4)[0]
            if offset == NO_ENTRY:
                continue
        yield entry, start + entries + offset


def read_binary_table(raw, table=None):
    """Read the text in an APK's resources.arsc in the shape read_proto_table returns."""
    table = {} if table is None else table
    kind, header, size = struct.unpack_from('<HHI', raw)
    if kind != TABLE:
        raise PlayTextError('A generated APK holds no resource table')
    values = None
    for kind, start, inner, end in _chunks(raw, header, size):
        if kind == STRING_POOL:
            values = _StringPool(raw, start, inner)
        elif kind == PACKAGE:
            _read_package(raw, start, inner, end, values, table)
    return table


def _read_package(raw, start, header, end, values, table):
    package = struct.unpack_from('<I', raw, start + 8)[0]
    types_at = start + struct.unpack_from('<I', raw, start + 268)[0]
    pools = {position: _StringPool(raw, position, inner)
             for kind, position, inner, _ in _chunks(raw, start + header, end) if kind == STRING_POOL}
    keys_at = start + struct.unpack_from('<I', raw, start + 276)[0]
    types, keys = pools[types_at], pools[keys_at]
    for kind, position, inner, _ in _chunks(raw, start + header, end):
        if kind != TYPE:
            continue
        type_id = raw[position + 8]
        type_name = types[type_id - 1]
        if type_name not in TEXT_TYPES:
            continue
        config = position + 20
        locale = _config_locale(raw[config:config + struct.unpack_from('<I', raw, config)[0]])
        for entry, offset in _entries(raw, position, inner):
            key, value = _arsc_value(raw, offset, values, type_name)
            if key is None:
                key = struct.unpack_from('<H', raw, offset)[0]
            _add(table, package << 24 | type_id << 16 | entry, f'{type_name}/{keys[key]}', locale, value)


def bundle_text(path):
    """Read the text of every module in an app bundle."""
    table = {}
    with zipfile.ZipFile(path) as archive:
        for name in archive.namelist():
            if re.fullmatch(r'[^/]+/resources\.pb', name):
                read_proto_table(archive.read(name), table)
    if not table:
        raise PlayTextError(f'The bundle holds no text resources: {path}')
    return table


def apk_text(raw, table=None):
    """Read the text of one APK into the table; a split without resources adds nothing."""
    table = {} if table is None else table
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        if 'resources.arsc' in archive.namelist():
            read_binary_table(archive.read('resources.arsc'), table)
    return table


def is_archived(raw):
    """Tell whether an APK is the placeholder that stays on a phone after Android archives an unused app.

    Play makes one for every app. It holds an icon and a link to download the app again, and none of its text.
    """
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        manifest = archive.read('AndroidManifest.xml') if 'AndroidManifest.xml' in archive.namelist() else b''
    return ARCHIVED.encode() in manifest or ARCHIVED.encode('utf-16-le') in manifest


# The comparison.

def _shown(value):
    if value[0] == 'text':
        return repr(value[1]) + (' (styled)' if value[2] else '')
    if value[0] == 'plurals':
        return '{' + ', '.join(f'{form}: {_shown(item)}' for form, item in value[1]) + '}'
    if value[0] == 'array':
        return '[' + ', '.join(map(_shown, value[1])) + ']'
    return ' '.join(str(part) for part in value)


def _all(values):
    return ', '.join(sorted(map(_shown, values)))


class Differences(NamedTuple):
    """How Play's text differs from the bundle's."""

    # Text a person would read differently.
    changed: list
    # Entries Play added that no code in the bundle can ask for.
    unused: list
    # Each text Play put under a language itself, as (language, 'adds' or 'replaces', name).
    languages: list


def _source(ours, locale):
    """The bundle's text a person reading this language sees: its own, its parent language's or the default."""
    while locale and locale not in ours:
        locale = locale.rpartition('-')[0]
    return ours.get(locale, set())


def differences(built, delivered):
    """Say how Play's text differs from the bundle's, one line for each resource and language.

    Play may repeat the default text under a language of its own; only different words count as a change. The
    language itself is still reported, because Play keeps that copy when the app's own text changes later.
    """
    changed, unused, languages = [], [], []
    for identifier, (name, locales) in sorted(delivered.items()):
        if identifier not in built:
            unused.append(f'{name}: only in the app Play made')
            continue
        name, ours = built[identifier]
        for locale, values in sorted(locales.items()):
            source = _source(ours, locale)
            if locale and (locale not in ours or values - source):
                languages.append((locale, 'replaces' if locale in ours else 'adds', name))
            if extra := values - source:
                changed.append(f'{name} [{locale or "default"}]: Play has {_all(extra)}; the bundle has {_all(source) or "nothing"}')
    for identifier, (name, locales) in sorted(built.items()):
        theirs = delivered.get(identifier, (name, {}))[1]
        # A changed text is already reported above; this finds text that is gone.
        changed.extend(f'{name} [{locale or "default"}]: missing from the app Play made'
                       for locale in sorted(locales) if locale not in theirs)
    return Differences(changed, unused, languages)


# Google Play.

def _generated(component, code, client):
    path = f'/androidpublisher/v3/applications/{component["application_id"]}/generatedApks/{int(code)}'
    try:
        response = client.request('GET', path)
    except PlayError as error:
        if error.status == 404:
            return path, []
        raise
    return path, response.get('generatedApks', [])


def generated_apks(component, code, *, client, wait=0, sleep=time.sleep, clock=time.monotonic):
    """List the APKs Play generated for a version code, by signing key, with the API path that serves them."""
    deadline = clock() + wait
    while True:
        path, keys = _generated(component, code, client)
        if any(key.get('generatedSplitApks') or key.get('generatedStandaloneApks') for key in keys):
            return path, keys
        if clock() >= deadline:
            raise NotGeneratedError(f'Google Play has not generated the apps for version code {code}')
        sleep(POLL_SECONDS)


def delivered_text(component, code, *, client=None, wait=0, sleep=time.sleep, clock=time.monotonic):
    """Read the text people get for a version code: one table for each signing key and device variant."""
    client = client or Client()
    path, keys = generated_apks(component, code, client=client, wait=wait, sleep=sleep, clock=clock)
    variants = {}
    for key in keys:
        signer = key.get('certificateSha256Hash', '')
        for apk in key.get('generatedSplitApks', []):
            if not TEXTLESS_SPLIT.search(apk.get('splitId', '')):
                variants.setdefault((signer, 'split', apk.get('variantId', 0)), []).append(apk['downloadId'])
        for apk in key.get('generatedStandaloneApks', []):
            variants.setdefault((signer, 'standalone', apk.get('variantId', 0)), []).append(apk['downloadId'])
    wanted = sorted({identifier for identifiers in variants.values() for identifier in identifiers})

    def read(identifier):
        raw = client.download(f'{path}/downloads/{identifier}:download')
        return None if is_archived(raw) else apk_text(raw)

    with ThreadPoolExecutor(8) as pool:
        texts = dict(zip(wanted, pool.map(read, wanted)))
    tables = []
    for (_, kind, variant), downloads in variants.items():
        identifiers = [identifier for identifier in downloads if texts[identifier] is not None]
        if not identifiers:
            continue
        table = {}
        for identifier in identifiers:
            for resource, (name, locales) in texts[identifier].items():
                for locale, values in locales.items():
                    table.setdefault(resource, (name, {}))[1].setdefault(locale, set()).update(values)
        print(f'studio: Google Play {kind} variant {variant} of {component["application_id"]} {code} has {len(table)} texts',
              file=sys.stderr)
        tables.append(table)
    if not tables:
        raise PlayTextError(f'Google Play generated no app to compare for version code {code}')
    return tables


def compare(component, bundle, code, **options):
    """Compare the bundle's text with every app Play generated for the version code."""
    built = bundle_text(bundle)
    # Device variants usually repeat the same text, so each difference is kept once.
    changed, unused, languages = {}, {}, {}
    for table in delivered_text(component, code, **options):
        found = differences(built, table)
        changed.update(dict.fromkeys(found.changed))
        unused.update(dict.fromkeys(found.unused))
        languages.update(dict.fromkeys(found.languages))
    return Differences(list(changed), list(unused), list(languages))


def _describe_languages(languages):
    """Name each language Play manages, and the Play Console page that turns this on and off."""
    counts = Counter((locale, action) for locale, action, _ in languages)
    lines = [f'Google Play {action} {count} {"text" if count == 1 else "texts"} in {locale}'
             + (', which the bundle does not have' if action == 'adds' else ', in place of the bundle\'s own')
             for (locale, action), count in sorted(counts.items())]
    return [*lines, TRANSLATION_SETTING] if lines else []


def describe(name, found):
    """Put a comparison into words: one line for the outcome, then its languages and each difference."""
    if found.changed:
        head = f'Google Play changed the text of {name} in {len(found.changed)} places'
    else:
        head = f"Google Play's copy of {name} has the bundle's text"
    lines = [*found.changed, *found.unused]
    more = [f'and {len(lines) - SHOWN_DIFFERENCES} more'] if len(lines) > SHOWN_DIFFERENCES else []
    return [head, *_describe_languages(found.languages), *lines[:SHOWN_DIFFERENCES], *more]


def main(argv=None):
    """Compare uploaded bundles with Play's apps; exit 1 when Play changed any text."""
    parser = argparse.ArgumentParser(prog='python -m studio.play_text', description=main.__doc__)
    parser.add_argument('--application-id', required=True)
    parser.add_argument('--wait', type=int, default=0, metavar='SECONDS', help='how long to wait for Play to generate the apps')
    parser.add_argument('bundles', type=Path, nargs='+')
    options = parser.parse_args(argv)
    # A workflow that already holds a Play access token passes it here; otherwise gcloud supplies one.
    client = Client(os.environ.get('PLAY_ACCESS_TOKEN'))
    changed = False
    for bundle in options.bundles:
        code = read_bundle_manifest_versions(bundle)['version_code']
        component = {'id': bundle.stem, 'application_id': options.application_id}
        found = compare(component, bundle, code, client=client, wait=options.wait)
        print('\n  '.join(describe(f'{options.application_id} {code}', found)))
        changed = changed or bool(found.changed)
    return int(changed)


if __name__ == '__main__':
    sys.exit(main())
