"""The runtime copy must load a C maths library that exists on this system."""
from pathlib import Path
import ctypes
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
import camera_model


class RuntimeLibraryTests(unittest.TestCase):
    def test_replacement_for_each_system(self):
        for name, platform, expected in (('nt', 'win32', 'ucrtbase.dll'),
                                         ('posix', 'linux', 'libm.so.6'),
                                         ('posix', 'darwin', None)):
            with self.subTest(platform=platform):
                self.assertEqual(camera_model.runtime_libm(name, platform), expected)

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux library check')
    def test_linux_library_has_the_functions_used_upstream(self):
        library = ctypes.CDLL(camera_model.runtime_libm())
        for function in ('fma', 'powf', 'expf', 'logf'):
            self.assertTrue(hasattr(library, function), function)


if __name__ == '__main__':
    unittest.main()
