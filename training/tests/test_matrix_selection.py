"""Looks whose photo matrices change with white balance are only partly simulated."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
import edit_bridge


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


if __name__ == '__main__':
    unittest.main()
