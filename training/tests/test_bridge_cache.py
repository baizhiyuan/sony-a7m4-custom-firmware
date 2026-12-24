"""The slow fixed table is kept on disk, but only for exactly the same calculation."""
from pathlib import Path
import contextlib
import io
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

TRAINING = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(TRAINING / 'source'), str(TRAINING), str(Path(__file__).resolve().parent)]
import camera_model
import host_grid
import pixel_bridge
from bridge_cache import BridgeCache
from test_fit_grid import synthetic_model


class BridgeCacheTests(unittest.TestCase):
    def setUp(self):
        self.calls = 0

        def bridge(rgb, *unused):
            self.calls += 1
            return rgb * .9 + 5
        patcher = mock.patch.object(pixel_bridge, 'torch_transform', bridge)
        patcher.start()
        self.addCleanup(patcher.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.look = dict(parameters=dict(grid=dict(photo=np.arange(1215) % 7)))

    def bake(self, facts=(b'model', 'cpu'), folder=None, size=9):
        """One table from a new model, as in a new run of the command."""
        model = synthetic_model()
        model.bridge_tables = {}
        if facts is not None:
            model.bridge_cache = BridgeCache(folder or self.folder, facts)
        return model.bake(self.look, size=size)

    def test_next_run_reads_the_table_and_gives_the_same_colours(self):
        expected = self.bake(facts=None)
        first = self.bake()
        self.calls = 0
        second = self.bake()
        self.assertEqual(self.calls, 0)
        np.testing.assert_array_equal(first, expected)
        np.testing.assert_array_equal(second, expected)

    def test_another_model_or_size_is_calculated_again(self):
        self.bake()
        for change in (dict(facts=(b'other model', 'cpu')), dict(facts=(b'model', 'cuda')),
                       dict(facts=(b'modelc', 'pu')), dict(size=5)):
            with self.subTest(change=change):
                self.calls = 0
                self.bake(**change)
                self.assertGreater(self.calls, 0)

    def test_damaged_file_is_calculated_again_and_replaced(self):
        expected = self.bake()
        path, = self.folder.iterdir()
        good = path.read_bytes()
        flipped = [good[:i] + bytes([good[i] ^ 1]) + good[i + 1:] for i in (0, 68, len(good) // 2, len(good) - 1)]
        for damaged in (b'', good[:len(good) // 2], good + b'x', bytes(len(good)), *flipped):
            with self.subTest(length=len(damaged), start=damaged[:4]):
                path.write_bytes(damaged)
                self.calls = 0
                np.testing.assert_array_equal(self.bake(), expected)
                self.assertEqual(self.calls, 1)
                self.calls = 0
                self.bake()
                self.assertEqual(self.calls, 0)
        self.assertEqual(len(list(self.folder.iterdir())), 1)

    def test_facts_follow_every_input_of_the_table(self):
        def facts(**change):
            model = synthetic_model()
            values = dict(grid_model=dict(channels=[1.5]), calibration=dict(width=.1),
                          anchor_grid=np.arange(1215).reshape(3, 5, 9, 9), device='cpu')
            for name, value in {**values, **change}.items():
                setattr(model, name, value)
            return model.bridge_facts()

        base = facts()
        self.assertEqual(facts(), base)
        for change in (dict(grid_model=dict(channels=[1.5000001])), dict(calibration=dict(width=.2)),
                       dict(anchor_grid=np.arange(1215).reshape(3, 5, 9, 9)[::-1]), dict(device='cuda')):
            with self.subTest(change=list(change)):
                self.assertNotEqual(facts(**change), base)
        # Source files edited after the import do not describe the code that is running.
        with mock.patch.object(Path, 'read_bytes', return_value=b'edited later'):
            self.assertEqual(facts(), base)
        # A module that was edited and loaded again brings its new source with it.
        for module in (camera_model, pixel_bridge, host_grid):
            with self.subTest(module=module.__name__):
                self.assertEqual(module.SOURCE, Path(module.__file__).read_bytes())
                with mock.patch.object(module, 'SOURCE', b'loaded again'):
                    self.assertNotEqual(facts(), base)

    def test_folder_that_cannot_be_written_only_gives_a_message(self):
        blocked = self.folder / 'file'
        blocked.write_text('not a folder')
        messages = io.StringIO()
        with contextlib.redirect_stderr(messages):
            table = self.bake(folder=blocked)
        np.testing.assert_array_equal(table, self.bake(facts=None))
        self.assertIn('not saved', messages.getvalue())


if __name__ == '__main__':
    unittest.main()
