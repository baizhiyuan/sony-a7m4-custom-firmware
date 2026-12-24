"""Grid fitting regressions; synthetic operators, no model assets needed."""
from pathlib import Path
import contextlib
import io
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np
import torch

TRAINING = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(TRAINING / 'source'), str(TRAINING)]
import fit_grid
import pixel_bridge
import run
from camera_model import CameraModel


def synthetic_model():
    model = CameraModel.__new__(CameraModel)
    model.device = 'cpu'
    model.grid_model = model.calibration = model.anchor_grid = None
    # Any differentiable response works here; each output channel follows its own grid.
    model.response = lambda base, grid: [[(base[0] + grid[0].reshape(3, -1).mean(1)).clamp(0, 255)]]
    return model


class GridFitTests(unittest.TestCase):
    def setUp(self):
        self.calls = 0

        def bridge(rgb, grid, *unused):
            self.calls += 1
            return rgb * .9 + 5
        patcher = mock.patch.object(pixel_bridge, 'torch_transform', bridge)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.model = synthetic_model()
        rng = np.random.default_rng(3)
        self.native16 = rng.integers(0, 65536, (64, 3), dtype=np.uint16)
        self.target = rng.random((64, 3))
        self.seed = dict(parameters=dict(grid=dict(photo=np.zeros(1215, dtype=int).tolist())))

    def test_fixed_bridge_is_computed_once_for_all_steps(self):
        fit_grid.propose(self.model, self.seed, self.native16, self.target, steps=6)
        self.assertEqual(self.calls, 1)

    def test_prepared_nodes_give_the_same_colours_as_a_direct_evaluation(self):
        grid = torch.as_tensor(np.random.default_rng(5).normal(0, 9, (3, 5, 9, 9)), dtype=torch.float32)
        nodes = fit_grid.prepare_nodes(self.model, self.native16, chunk=100)
        prepared = fit_grid.interpolate_nodes(self.model, nodes, grid)
        direct = fit_grid.interpolated_proposal(self.model, self.native16, grid, chunk=100)
        self.assertTrue(torch.equal(prepared, direct))
        self.assertEqual(prepared.shape, (64, 3))

    def test_interpolation_matches_an_independent_trilinear_calculation(self):
        grid = np.random.default_rng(6).normal(0, 9, (3, 5, 9, 9))
        shift = grid.reshape(3, -1).mean(1)
        expected = np.zeros((64, 3))
        for row, colour in enumerate(self.native16):
            position = colour.astype(float) * 128 / 65535
            for corner in np.ndindex(2, 2, 2):
                node = np.minimum(np.floor(position), 127) + corner
                share = np.prod(1 - np.abs(position - node))
                expected[row] += share * np.clip(node * 255 / 128 * .9 + 5 + shift, 0, 255)
        actual = fit_grid.interpolated_proposal(self.model, self.native16, torch.as_tensor(grid, dtype=torch.float32))
        np.testing.assert_allclose(actual.numpy(), expected, atol=1e-3)

    def test_second_table_reuses_the_bridge_and_matches_a_fresh_model(self):
        looks = [dict(parameters=dict(grid=dict(photo=np.random.default_rng(seed).integers(-20, 20, 1215))))
                 for seed in (1, 2)]
        fresh = []
        for look in looks:
            model = synthetic_model()
            model.bridge_tables = {}
            fresh.append(model.bake(look, size=9))
        self.model.bridge_tables = {}
        self.calls = 0
        tables = [self.model.bake(look, size=9) for look in looks]
        self.assertEqual(self.calls, 1)
        for table, expected in zip(tables, fresh):
            np.testing.assert_array_equal(table, expected)
        self.assertFalse(np.array_equal(*tables))
        self.assertIsNot(tables[0], tables[1])


class NameTests(unittest.TestCase):
    """A name the camera format rejects must stop the command before the long fit."""

    def error_for(self, name):
        stream = io.StringIO()
        with tempfile.TemporaryDirectory() as folder:
            arguments = ['run.py', 'fit-chart', '--assets', folder, '--device', 'cpu', '--native', 'seed.json', '--name', name]
            with mock.patch.object(sys, 'argv', arguments), contextlib.redirect_stderr(stream):
                with self.assertRaises(SystemExit) as stopped:
                    run.main()
        self.assertEqual(stopped.exception.code, 2)
        return stream.getvalue().splitlines()[-1]  # the lines before it list all options

    def test_long_blank_and_control_character_names(self):
        for name in ('名' * 22, '   ', 'a\nb'):
            with self.subTest(name=name):
                self.assertIn('--name', self.error_for(name))

    def test_longest_allowed_name_passes_the_check(self):
        with tempfile.TemporaryDirectory() as folder:
            arguments = ['run.py', 'fit-chart', '--assets', folder, '--device', 'cpu', '--native', 'seed.json', '--name', '名' * 21]
            with mock.patch.object(sys, 'argv', arguments):
                # The empty asset folder is the next obstacle after the name.
                with self.assertRaises(FileNotFoundError):
                    run.main()


if __name__ == '__main__':
    unittest.main()
