"""Extraction layout of 7-Zip on Windows and on Linux/macOS; no Sony files needed."""
from pathlib import Path
import contextlib
import hashlib
import io
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import prepare_sony


class FakeSevenZip:
    """Reproduces the member names and folders the two 7-Zip builds were seen to use."""

    def __init__(self, windows):
        self.windows = windows
        self.separator = '\\' if windows else '/'

    def __call__(self, command, check):
        output = next(Path(part[2:]) for part in command if part.startswith('-o'))
        source, members = Path(command[command.index('-o' + str(output)) + 1]), command[command.index('-o' + str(output)) + 2:]
        if not source.is_file():
            raise AssertionError(f'7-Zip was given a missing archive: {source.name}')
        output.mkdir(parents=True, exist_ok=True)
        if source.suffix == '.dmg':
            (output / 'IE_INST.pkg').write_bytes(b'pkg')
        elif source.name == 'IE_INST.pkg':
            if self.windows:
                (output / 'Payload~').write_bytes(b'cpio')
            else:
                (output / 'Startup.pkg').mkdir()
                (output / 'Startup.pkg/Payload').write_bytes(b'gzip')
        elif source.name == 'Payload':
            (output / 'Payload~').write_bytes(b'cpio')
        else:
            contents = output / 'Edit.app/Contents'
            wanted = {self.separator.join(('.', 'Edit.app', 'Contents', *tail)): (path, data) for tail, path, data in (
                (('MacOS', 'Edit'), 'MacOS/Edit', b'binary'),
                (('Resources', '*'), 'Resources/srsettings0000.tbl', b'table'))}
            for member in members:  # an unknown name extracts nothing, without an error
                if member in wanted:
                    path, data = wanted[member]
                    (contents / path).parent.mkdir(parents=True, exist_ok=True)
                    (contents / path).write_bytes(data)


class PrepareSonyTests(unittest.TestCase):
    def test_both_seven_zip_layouts(self):
        digest = lambda data: hashlib.sha256(data).hexdigest()
        for windows in (True, False):
            with self.subTest(windows=windows), tempfile.TemporaryDirectory() as folder:
                package = Path(folder) / 'package.dmg'
                package.write_bytes(b'dmg')
                output = Path(folder) / 'out'
                arguments = ['prepare_sony.py', '--package', str(package), '--output', str(output), '--sevenzip', '7z']
                with mock.patch.multiple(prepare_sony, PACKAGE_SHA=digest(b'dmg'), BINARY_SHA=digest(b'binary'),
                                         TABLE_SHA=digest(b'table'), SEPARATOR='\\' if windows else '/'), \
                        mock.patch.object(prepare_sony.subprocess, 'run', FakeSevenZip(windows)), \
                        mock.patch.object(sys, 'argv', arguments), \
                        contextlib.redirect_stdout(io.StringIO()) as printed:
                    prepare_sony.main()
                self.assertIn('Reference extraction verified', printed.getvalue())


if __name__ == '__main__':
    unittest.main()
