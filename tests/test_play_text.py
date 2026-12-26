import io
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest import mock
import zipfile

from studio import ci, play, play_text

COMPONENT = {'id': 'app', 'application_id': 'app.docket'}
STRING, PLURALS = 1, 2


def varint(value):
    encoded = bytearray()
    while value > 0x7F:
        encoded.append(value & 0x7F | 0x80)
        value >>= 7
    return bytes([*encoded, value])


def field(number, value):
    if isinstance(value, int):
        return varint(number << 3) + varint(value)
    value = value.encode() if isinstance(value, str) else value
    return varint(number << 3 | 2) + varint(len(value)) + value


def proto_string(text):
    return field(2, field(1, text))


def bundle_table(strings, plurals=None):
    """Encode {name: {locale: text}} the way a bundle stores it."""
    def entry(index, name, values):
        configured = b''.join(field(6, field(1, field(3, locale) if locale else b'') + field(2, value))
                              for locale, value in values.items())
        return field(3, field(1, field(1, index)) + field(2, name) + configured)

    def kind(number, name, entries):
        return field(3, field(1, field(1, number)) + field(2, name) + b''.join(entries))

    texts = [entry(index, name, {locale: field(4, proto_string(text)) for locale, text in values.items()})
             for index, (name, values) in enumerate(strings.items())]
    forms = [entry(index, name, {'': field(5, field(5, b''.join(
        field(1, field(3, play_text.ARITIES.index(form)) + field(4, proto_string(text))) for form, text in values.items())))})
        for index, (name, values) in enumerate((plurals or {}).items())]
    return field(2, field(1, field(1, 0x7F)) + kind(STRING, 'string', texts) + kind(PLURALS, 'plurals', forms))


def pool(strings, *, utf8=True):
    offsets, data = [], b''
    for text in strings:
        offsets.append(len(data))
        if utf8:
            data += bytes([len(text), len(text.encode())]) + text.encode() + b'\0'
        else:
            data += struct.pack('<H', len(text)) + text.encode('utf-16-le') + b'\0\0'
    data += b'\0' * (-len(data) % 4)
    start = 28 + 4 * len(strings)
    return struct.pack('<HHI5I', 1, 28, start + len(data), len(strings), 0, play_text.UTF8 if utf8 else 0, start, 0) \
        + struct.pack(f'<{len(strings)}I', *offsets) + data


def config(locale):
    language, _, region = locale.partition('-')
    raw = struct.pack('<I4x2s2s', 52, language.encode(), region.encode())
    return raw + b'\0' * (52 - len(raw))


def apk(entries, plurals=None, *, utf8=True, compact=False, sparse=False):
    """Build an APK from {(index, name): {locale: text}} the way Android stores it."""
    texts = [text for values in entries.values() for text in values.values()]
    texts += [text for forms in (plurals or {}).values() for text in forms.values()]
    names = [name for _, name in [*entries, *(plurals or {})]]

    def block(type_id, locale, items):
        count = max(items) + 1
        data, offsets = b'', {}
        for index, item in sorted(items.items()):
            offsets[index] = len(data)
            data += item
        if sparse:
            table = b''.join(struct.pack('<HH', index, offset // 4) for index, offset in offsets.items())
            count = len(offsets)
        else:
            table = b''.join(struct.pack('<I', offsets.get(index, play_text.NO_ENTRY)) for index in range(count))
        header = 20 + 52
        return struct.pack('<HHIBBHII', 0x0201, header, header + len(table) + len(data), type_id,
                           play_text.SPARSE if sparse else 0, 0, count, header + len(table)) + config(locale) + table + data

    def simple(name, text):
        if compact:
            return struct.pack('<HHI', names.index(name), play_text.COMPACT | play_text.STRING << 8, texts.index(text))
        return struct.pack('<HHIHBBI', 8, 0, names.index(name), 8, 0, play_text.STRING, texts.index(text))

    chunks = b''
    for locale in sorted({locale for values in entries.values() for locale in values}):
        chunks += block(STRING, locale, {index: simple(name, values[locale])
                                         for (index, name), values in entries.items() if locale in values})
    quantity = {form: identifier for identifier, form in play_text.QUANTITIES.items()}
    if plurals:
        chunks += block(PLURALS, '', {index: struct.pack('<HHIII', 16, play_text.COMPLEX, names.index(name), 0, len(forms))
                                      + b''.join(struct.pack('<IHBBI', quantity[form], 8, 0, play_text.STRING, texts.index(text))
                                                 for form, text in forms.items())
                                      for (index, name), forms in plurals.items()})
    types, keys = pool(['string', 'plurals']), pool(names)
    package = struct.pack('<I256xIIIII', 0x7F, 288, 0, 288 + len(types), 0, 0) + types + keys + chunks
    body = pool(texts, utf8=utf8) + struct.pack('<HHI', 0x0200, 288, 8 + len(package)) + package
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, 'w') as target:
        target.writestr('resources.arsc', struct.pack('<HHII', 2, 12, 12 + len(body), 1) + body)
    return archive.getvalue()


# Docket 0.7.0: the bundle's default text takes a string, and Play's English split still asked for a number.
BUILT = {'time_free': {'': 'Free · %s'}, 'plan_empty': {'': 'Nothing planned for today yet.', 'de': 'Heute ist nichts geplant.'}}
BASE = apk({(0, 'time_free'): BUILT['time_free'], (1, 'plan_empty'): {'': 'Nothing planned for today yet.'}})
GERMAN = apk({(1, 'plan_empty'): {'de': 'Heute ist nichts geplant.'}})
SAME_ENGLISH = apk({(0, 'time_free'): {'en': 'Free · %s'}})
OLD_ENGLISH = apk({(0, 'time_free'): {'en': 'Free · %d min'}})


def archived(encoding='utf-8'):
    """The placeholder Play makes for an archived app, whose resource IDs repeat the app's with other text."""
    raw = io.BytesIO(apk({(0, 'reactivation_app_store_package_name'): {'': 'com.android.vending'}}))
    with zipfile.ZipFile(raw, 'a') as archive:
        archive.writestr('AndroidManifest.xml', b'\x03\0' + play_text.ARCHIVED.encode(encoding))
    return raw.getvalue()


class Client:
    def __init__(self, splits, *, empty=0):
        self.splits, self.empty, self.downloads = splits, empty, []

    def request(self, method, path, data=None, upload=None):
        if self.empty:
            self.empty -= 1
            raise play.PlayError(method, path, 404, 'not found')
        return {'generatedApks': [{'certificateSha256Hash': 'aa', 'generatedSplitApks': [
            {'moduleName': 'base', 'splitId': name, 'variantId': 1, 'downloadId': name or 'base'} for name in self.splits]}]}

    def download(self, path):
        self.downloads.append(path)
        name = path.rsplit('/', 1)[-1].removesuffix(':download')
        return self.splits['' if name == 'base' else name]


class PlayTextTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.bundle = Path(directory.name) / 'app-release.aab'
        self.write_bundle(BUILT)

    def write_bundle(self, strings, plurals=None):
        with zipfile.ZipFile(self.bundle, 'w') as archive:
            archive.writestr('base/resources.pb', bundle_table(strings, plurals))

    def compare(self, splits, **options):
        return play_text.compare(COMPONENT, self.bundle, 70009, client=Client(splits), **options)

    def test_old_text_in_an_added_language_is_a_change(self):
        found = self.compare({'': BASE, 'config.de': GERMAN, 'config.en': OLD_ENGLISH})
        self.assertEqual(found.changed, ["string/time_free [en]: Play has 'Free · %d min'; the bundle has 'Free · %s'"])
        self.assertEqual(found.unused, [])
        self.assertEqual(play_text.describe('app 70009', found)[0], 'Google Play changed the text of app 70009 in 1 places')

    def test_the_default_text_repeated_under_a_language_is_no_change(self):
        self.assertEqual(self.compare({'': BASE, 'config.de': GERMAN, 'config.en': SAME_ENGLISH}), ([], [], [('en', 'adds', 'string/time_free')]))

    def test_the_report_names_each_language_play_manages_and_the_setting(self):
        for splits, line in (({'config.de': GERMAN, 'config.en': SAME_ENGLISH}, 'Google Play adds 1 text in en, which the bundle does not have'),
                             ({'config.de': apk({(1, 'plan_empty'): {'de': 'Alt'}})}, "Google Play replaces 1 text in de, in place of the bundle's own")):
            lines = play_text.describe('app 70009', self.compare({'': BASE, **splits}))
            self.assertEqual(lines[1], line)
            self.assertIn('Grow users > Translations > App strings', lines[2])
        self.assertEqual(len(play_text.describe('app 70009', self.compare({'': BASE, 'config.de': GERMAN}))), 1)

    def test_text_missing_from_every_split_is_a_change(self):
        found = self.compare({'': BASE})
        self.assertEqual(found.changed, ['string/plan_empty [de]: missing from the app Play made'])

    def test_text_under_a_name_the_bundle_lacks_is_unused(self):
        added = apk({(7, 'time_free_old'): {'en': 'Free · %d min'}})
        found = self.compare({'': BASE, 'config.de': GERMAN, 'config.en': added})
        self.assertEqual(found, ([], ['string/time_free_old: only in the app Play made'], []))

    def test_a_changed_translation_is_a_change(self):
        found = self.compare({'': BASE, 'config.de': apk({(1, 'plan_empty'): {'de': 'Alt'}})})
        self.assertEqual(found.changed, ["string/plan_empty [de]: Play has 'Alt'; the bundle has 'Heute ist nichts geplant.'"])

    def test_plurals_compare_every_form(self):
        self.write_bundle({}, {'shared': {'one': '%d captured', 'other': '%d captured'}})
        same = apk({}, {(0, 'shared'): {'other': '%d captured', 'one': '%d captured'}})
        self.assertEqual(self.compare({'': same}), ([], [], []))
        old = apk({}, {(0, 'shared'): {'other': '%d shared', 'one': '%d captured'}})
        self.assertEqual(len(self.compare({'': old}).changed), 1)

    def test_every_way_android_stores_a_table_reads_the_same(self):
        entries = {(0, 'first'): {'': 'Free · %s', 'en-GB': 'Colour'}, (5, 'sixth'): {'': 'x' * 100}}
        plain = play_text.apk_text(apk(entries))
        self.assertEqual(plain[0x7F010000], ('string/first', {'': {('text', 'Free · %s', ())}, 'en-GB': {('text', 'Colour', ())}}))
        self.assertEqual(plain[0x7F010005][0], 'string/sixth')
        for options in ({'utf8': False}, {'compact': True}, {'sparse': True}):
            with self.subTest(options):
                self.assertEqual(play_text.apk_text(apk(entries, **options)), plain)

    def test_pictures_and_native_code_are_not_downloaded(self):
        client = Client({'': BASE, 'config.de': GERMAN, 'config.xxhdpi': b'', 'config.arm64_v8a': b''})
        play_text.compare(COMPONENT, self.bundle, 70009, client=client)
        self.assertEqual(len(client.downloads), 2)

    def test_the_placeholder_of_an_archived_app_is_not_compared(self):
        for encoding in ('utf-8', 'utf-16-le'):
            self.assertEqual(self.compare({'': BASE, 'config.de': GERMAN, 'archived': archived(encoding)}), ([], [], []))
        with self.assertRaises(play_text.PlayTextError):
            self.compare({'': archived()})

    def test_it_waits_until_play_has_generated_the_apps(self):
        waits = []
        client = Client({'': BASE, 'config.de': GERMAN}, empty=2)
        found = play_text.compare(COMPONENT, self.bundle, 70009, client=client, wait=60, sleep=waits.append, clock=lambda: 0)
        self.assertEqual((found, len(waits)), (([], [], []), 2))
        with self.assertRaises(play_text.NotGeneratedError):
            play_text.compare(COMPONENT, self.bundle, 70009, client=Client({}, empty=9))

    def release(self, *compared):
        with mock.patch.object(play_text, 'compare', side_effect=compared), mock.patch.object(play, 'upload') as upload, \
                mock.patch.object(play, 'release_internal') as release, mock.patch('sys.stderr', new_callable=io.StringIO) as log:
            try:
                ci._play_internal(COMPONENT, self.bundle, 70009)
                failed = False
            except ci.CandidateError:
                failed = True
        upload.assert_called_once()
        return failed, release.called, log.getvalue()

    def test_testers_never_get_an_app_whose_text_play_changed(self):
        same = play_text.Differences([], [], [])
        old = play_text.Differences(["string/time_free [en]: Play has 'Free · %d min'"], [], [('en', 'adds', 'string/time_free')])
        early = play_text.NotGeneratedError('not yet')
        self.assertEqual(self.release(same)[:2], (False, True))
        failed, released, log = self.release(old)
        self.assertEqual((failed, released), (True, False))
        self.assertIn('Free · %d min', log)
        # When Play needs a track first, the comparison still decides the run.
        self.assertEqual(self.release(early, same)[:2], (False, True))
        self.assertEqual(self.release(early, old)[:2], (True, True))

    def test_a_language_play_manages_is_a_warning_while_its_text_matches(self):
        failed, released, log = self.release(play_text.Differences([], [], [('en', 'adds', 'string/time_free')]))
        self.assertEqual((failed, released), (False, True))
        self.assertIn('::warning::Google Play adds 1 text in en', log)

    def test_the_command_checks_the_version_each_bundle_carries(self):
        for splits, status in (({'': BASE, 'config.de': GERMAN}, 0), ({'': BASE, 'config.de': GERMAN, 'config.en': OLD_ENGLISH}, 1)):
            with mock.patch.object(play_text, 'Client', return_value=Client(splits)), \
                    mock.patch.object(play_text, 'read_bundle_manifest_versions', return_value={'version_code': 70009}), \
                    mock.patch('sys.stdout', new_callable=io.StringIO) as output:
                self.assertEqual(play_text.main(['--application-id', 'app.docket', str(self.bundle)]), status)
            self.assertIn('app.docket 70009', output.getvalue())

    def test_the_tracks_report_compares_each_live_version_with_its_candidate(self):
        config = mock.MagicMock(components=[COMPONENT])
        config.__getitem__.return_value = 'Studio/app'
        candidate = mock.Mock(path=self.bundle.with_name('candidate.json'),
                              data={'artifacts': [{'component': 'app', 'channel': 'play', 'path': self.bundle.name, 'version_code': 70009}]})
        tracks = {'components': {'app': {'tracks': [{'releases': [{'version_codes': [70009, 1]}]}]}}}
        client = Client({'': BASE, 'config.de': GERMAN, 'config.en': OLD_ENGLISH})
        with mock.patch.object(play_text, 'Client', return_value=client), mock.patch.object(ci, 'download', return_value=candidate), \
                mock.patch.object(ci, 'api', return_value=[{'tag_name': 'component-ready-9-1', 'created_at': '2026-12-26'}]):
            report = ci.play_text_report(config, tracks)
        self.assertEqual([(item['version_code'], len(item['changed'])) for item in report['checked']], [(70009, 1)])
        self.assertEqual(report['without_a_bundle'], [{'component': 'app', 'version_code': 1}])


if __name__ == '__main__':
    unittest.main()
