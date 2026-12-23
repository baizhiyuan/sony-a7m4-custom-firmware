"""Turning the tables of a Sony look into a look file; made-up tables, no Sony files."""
from pathlib import Path
import base64
import copy
import struct
import sys
import tempfile
import unittest

import numpy as np

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS.parent / 'source'), str(TESTS), str(TESTS.parent / 'third_party/sonylook')]
import edit_bridge
import look_v2
import native_codec
import sony_standard
import sr2
from test_native_fit import synthetic_look


def renderer_tags(look):
    """What the renderer would read from a RAW with this look: the inverse of the function under test."""
    payload = edit_bridge.photo_payloads(look)
    tags = {'0x780f': 'base64:' + base64.b64encode(bytes(24) + payload['matrix96'] + bytes(60)).decode()}
    for key, field in (('0x7805', 'gamma_axis'), ('0x7806', 'gamma')):
        tags[key] = ' '.join(map(str, struct.unpack('<128i', payload[field])))
    for tag, binary in payload['cc'].items():
        tags[f'0x{tag:04x}'] = ' '.join(map(str, struct.unpack('<8h', binary)))
    return tags


class SonyStandardTests(unittest.TestCase):
    def setUp(self):
        self.template = synthetic_look()
        source = synthetic_look(gains=(300, 310, 320, 330), daylight=[1, -2, 3, -4, 5, -6, 7, -8])
        rng = np.random.default_rng(6)
        source['parameters']['photo']['matrices']['values'][0] = rng.integers(-900, 900, (16, 6)).tolist()
        self.source = look_v2.seal(source)
        self.tags = renderer_tags(self.source)

    def test_tables_survive_the_way_into_a_look_and_back(self):
        look = sony_standard.look_from_tags(self.template, self.tags)
        look_v2.validate(look)
        self.assertEqual(renderer_tags(look), self.tags)

    def test_both_branches_all_white_balances_and_every_record_get_the_same_values(self):
        look = sony_standard.look_from_tags(self.template, self.tags)
        photo, live = (look['parameters'][name] for name in ('photo', 'live'))
        self.assertEqual(photo['coefficients'], live['coefficients'])
        self.assertEqual(photo['matrices'], live['matrices'])
        first = photo['matrices']['values'][0]
        self.assertTrue(all(endpoint == first for endpoint in photo['matrices']['values']))
        curves = [native_codec.decode_gamma(bytes(record))['y'] for branch in (photo, live) for record in branch['gamma']['records']]
        self.assertTrue(all(curve == curves[0] for curve in curves))

    def test_grid_starts_empty_and_the_template_is_not_changed(self):
        self.template['parameters']['grid']['photo'][0][0][0][0] = 5
        self.template = look_v2.seal(self.template)
        before = copy.deepcopy(self.template)
        look = sony_standard.look_from_tags(self.template, self.tags)
        self.assertEqual(self.template, before)
        self.assertFalse(np.any(look['parameters']['grid']['photo']) or np.any(look['parameters']['grid']['live']))

    def test_the_look_does_not_borrow_the_identity_of_the_template(self):
        """The receipt of a fit names its start look; that must not be somebody else's work."""
        self.template = look_v2.seal({**self.template, 'author': 'Someone', 'provenance': dict(base='another look')})
        look = sony_standard.look_from_tags(self.template, self.tags)
        self.assertNotEqual(look['id'], self.template['id'])
        self.assertEqual(look['id'], sony_standard.look_from_tags(self.template, self.tags)['id'])
        self.assertEqual((look['name'], look['author']), ('Sony Standard', 'Sony'))
        self.assertNotIn('another look', str(look['provenance']))

    def test_a_curve_on_another_axis_is_refused(self):
        axis = self.tags['0x7805'].split()
        axis[5] = str(int(axis[5]) + 1)
        with self.assertRaisesRegex(ValueError, 'axis'):
            sony_standard.look_from_tags(self.template, {**self.tags, '0x7805': ' '.join(axis)})

    def test_values_that_a_look_cannot_hold_are_refused(self):
        odd = self.tags['0x7842'].split()
        odd[6] = str(int(odd[6]) + 1)
        with self.assertRaisesRegex(ValueError, 'half'):
            sony_standard.look_from_tags(self.template, {**self.tags, '0x7842': ' '.join(odd)})


def directory(entries, at):
    """A TIFF directory for this position in the file; entries are (tag, type, count, bytes)."""
    rows, data = [], b''
    after = at + 2 + 12 * len(entries) + 4
    for tag, kind, count, payload in entries:
        if len(payload) > 4:
            payload, data = struct.pack('<I', after + len(data)), data + payload + bytes(len(payload) % 2)
        rows.append(struct.pack('<HHI', tag, kind, count) + payload.ljust(4, b'\0'))
    return struct.pack('<H', len(rows)) + b''.join(rows) + bytes(4) + data


def look_directory(name, tags, at):
    """One creative look as the camera stores it: name, matrix, tone curve and colour gains."""
    entries = [(0x7770, 2, len(name) + 1, name.encode() + b'\0')]
    for key, value in tags.items():
        if value.startswith('base64:'):
            data = base64.b64decode(value.removeprefix('base64:'))
            entries.append((int(key, 16), 7, len(data), data))
        else:
            numbers = [int(number) for number in value.split()]
            kind, letter = (8, 'h') if key.startswith('0x784') else (4, 'I')
            entries.append((int(key, 16), kind, len(numbers), struct.pack(f'<{len(numbers)}{letter}', *numbers)))
    return directory(sorted(entries), at)


def write_raw(path, looks, *, model='ILCE-7M4', saturation=0, key=0x1234567):
    """The parts of an ARW that matter here. The look tables are encrypted as in a real one."""
    data = bytearray(b'II*\0' + bytes(4))

    def append(part):
        at = len(data)
        data.extend(part(at) if callable(part) else part)
        return at
    notes = append(lambda at: directory([(0x2005, 9, 1, struct.pack('<i', saturation)), (0x2006, 9, 1, bytes(4))], at))
    exif = append(lambda at: directory([(0x927c, 7, 30, struct.pack('<I', notes))], at))
    start, size, offsets = len(data), 2 + 12 + 4 + 4 * len(looks), []
    body = b''
    for name, tags in looks.items():
        offsets.append(start + size + len(body))
        body += look_directory(name, tags, offsets[-1])
    listing = directory([(0x74c0, 4, len(looks), struct.pack(f'<{len(looks)}I', *offsets))], start)
    block = (listing.ljust(size, b'\0') + body).ljust((size + len(body) + 3) // 4 * 4, b'\0')
    append(sr2.decrypt(block, key))  # an XOR stream, so the same step encrypts
    private = append(lambda at: directory([(0x7200, 4, 1, struct.pack('<I', start)), (0x7201, 4, 1, struct.pack('<I', len(block))),
                                           (0x7221, 4, 1, struct.pack('<I', key))], at))
    first = append(lambda at: directory([(0x0110, 2, len(model) + 1, model.encode() + b'\0'), (0x8769, 4, 1, struct.pack('<I', exif)),
                                         (0xc634, 4, 1, struct.pack('<I', private))], at))
    data[4:8] = struct.pack('<I', first)
    path.write_bytes(data)
    return path


class OwnRawTests(unittest.TestCase):
    """Standard comes from a photo of the user's camera: every model has its own tables."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'photo.ARW'
        self.look = synthetic_look(gains=(496, 416, 512, 560), daylight=[1, -2, 3, -4, -48, 32, -64, 0],
                                   cool=[0, 5, -6, 7, -96, 48, -112, 0])
        self.tags = renderer_tags(self.look)

    def at_saturation(self, value):
        """The camera multiplies the four gains of every row by 1 + saturation / 16 before it writes them."""
        look = copy.deepcopy(self.look)
        for row in look['parameters']['photo']['coefficients']['values']:
            row[4:] = [round(gain * (1 + value / 16)) for gain in row[4:]]
        return renderer_tags(look)

    def test_tables_of_standard_are_read_and_not_those_of_another_look(self):
        write_raw(self.path, {'Vivid': renderer_tags(synthetic_look()), 'Standard': self.tags})
        self.assertEqual(sony_standard.read_tables(self.path), self.tags)

    def test_the_saturation_setting_of_the_photo_is_taken_out(self):
        for saturation in (-3, 1, 5):
            with self.subTest(saturation=saturation):
                write_raw(self.path, {'Standard': self.at_saturation(saturation)}, saturation=saturation)
                self.assertEqual(sony_standard.read_tables(self.path), self.tags)

    def test_a_saturation_that_the_camera_cannot_set_is_refused(self):
        for saturation in (-120, -16, -10, 10, 99):
            write_raw(self.path, {'Standard': self.tags}, saturation=saturation)
            with self.subTest(saturation=saturation), self.assertRaisesRegex(ValueError, 'ARW'):
                sony_standard.read_tables(self.path)

    def test_damaged_tables_are_explained(self):
        short = 'base64:' + base64.b64encode(bytes(90)).decode()
        for name, change in (('look without a readable name', {'0x7770': '1 2'}), ('matrix cut off', {'0x780f': short}),
                             ('gain missing', {'0x7842': '16 16 16 16'})):
            write_raw(self.path, {'Standard': {**self.tags, **change}})
            with self.subTest(name), self.assertRaisesRegex(ValueError, 'ARW'):
                sony_standard.read_tables(self.path)

    def test_another_camera_is_refused(self):
        for looks in ({'Standard': self.tags}, {}):  # older cameras have no look of this name
            write_raw(self.path, looks, model='ILCE-7RM5')
            with self.subTest(looks=list(looks)), self.assertRaisesRegex(ValueError, 'ILCE-7RM5.*ILCE-7M4'):
                sony_standard.read_tables(self.path)

    def test_a_file_that_is_no_arw_is_refused(self):
        complete = write_raw(self.path, {'Standard': self.tags}).read_bytes()
        for content in (b'', b'II*\0', b'\xff\xd8\xff\xe0' + bytes(500), complete[:200], bytes(range(256)) * 20):
            with self.subTest(content=content[:8], size=len(content)):
                self.path.write_bytes(content)
                with self.assertRaisesRegex(ValueError, 'ARW'):
                    sony_standard.read_tables(self.path)


if __name__ == '__main__':
    unittest.main()
