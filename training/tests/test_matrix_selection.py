"""Looks whose photo matrices change with white balance are only partly simulated."""
from pathlib import Path
import contextlib
import io
import json
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

TRAINING = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(TRAINING / 'source'), str(TRAINING)]
import camera_model
import edit_bridge
import run
import support


def look(*endpoints):
    values = [[[value] * 6 for _ in range(16)] for value in endpoints]
    return dict(parameters=dict(photo=dict(matrices=dict(values=values))))


class MatrixSelectionTests(unittest.TestCase):
    def test_equal_endpoints_need_no_warning(self):
        self.assertEqual(edit_bridge.matrix_selection(look(5, 5, 5)),
                         dict(used_endpoint=0, endpoints_differ=False))
        self.assertIsNone(edit_bridge.matrix_warning(look(5, 5, 5)))

    def test_any_differing_endpoint_is_reported(self):
        for endpoints in ((5, 6, 6), (5, 5, 6)):
            with self.subTest(endpoints=endpoints):
                self.assertTrue(edit_bridge.matrix_selection(look(*endpoints))['endpoints_differ'])
                self.assertIn('white balance', edit_bridge.matrix_warning(look(*endpoints)))

    def render_chart(self, native):
        """Run the real command with a stand-in model; return its receipt and messages."""
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            charts = folder / 'charts'
            charts.mkdir()
            colours = np.random.default_rng(1).random((12, 3))
            (charts / 'dataset.json').write_text(json.dumps(dict(dataset_id='synthetic')))
            np.savez(charts / 'fuji_targets.npz', CC=colours)
            np.savez(charts / 'sony_input.npz', kind=np.array(['gray'] * 6 + ['colour'] * 6))
            look_file = folder / 'look.json'
            look_file.write_text('{}')
            model = mock.Mock(assets=folder, path=look_file, identity='synthetic')
            model.sample.return_value = np.rint(colours * 65535)
            command = ['run.py', 'render-chart', '--assets', str(folder), '--device', 'cpu',
                       '--native', str(look_file), '--output', str(folder / 'out')]
            messages = io.StringIO()
            with mock.patch.object(camera_model, 'CameraModel', return_value=model), \
                 mock.patch.object(support.fmt, 'parse', return_value=native), \
                 mock.patch.object(sys, 'argv', command), \
                 contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(messages):
                run.main()
            return json.loads((folder / 'out/receipt.json').read_text()), messages.getvalue()

    def test_command_warns_and_records_which_matrix_was_used(self):
        receipt, messages = self.render_chart(look(5, 6, 6))
        self.assertIn('white balance', messages)
        self.assertEqual(receipt['photo_matrices'], dict(used_endpoint=0, endpoints_differ=True))

    def test_command_stays_quiet_for_equal_matrices(self):
        receipt, messages = self.render_chart(look(5, 5, 5))
        self.assertEqual(messages, '')
        self.assertFalse(receipt['photo_matrices']['endpoints_differ'])


if __name__ == '__main__':
    unittest.main()
