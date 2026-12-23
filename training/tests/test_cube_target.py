"""Reading a .cube file and turning it into chart targets; synthetic LUTs only."""
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
import cube_target

GREY = np.linspace(0, 1, 41)


def write(directory, function, size=5, name='look.cube', head='', order='bgr'):
    """A LUT file in the usual layout: red changes fastest."""
    axis = np.linspace(0, 1, size)
    lines = [head] if head else []
    lines.append(f'LUT_3D_SIZE {size}')
    for blue in axis:
        for green in axis:
            for red in axis:
                lines.append(' '.join(f'{value:.6f}' for value in function(np.array([red, green, blue]))))
    path = Path(directory) / name
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return path


def contrast(strength):
    """S-curve through 0, 0.5 and 1."""
    curve = lambda x: 1 / (1 + np.exp(-strength * (x - .5)))
    return lambda x: (curve(x) - curve(0)) / (curve(1) - curve(0))


def log_to_display(x):
    """Neutral tone of a typical S-Log3 to Rec.709 LUT."""
    return np.interp(x, [0, .093, .15, .25, .41, .5, .6, .7, .8, 1], [0, 0, .02, .11, .46, .68, .85, .92, .96, 1])


def soft_log_to_display(contrast, grey):
    """The same for a calculated low-contrast film curve; grey is the light that 18 % reflection gives."""
    def function(code):
        code = np.asarray(code) * 1023
        reflection = np.where(code >= 171.21, 10 ** ((code - 420) / 261.5) * .19 - .01, (code - 95) * .01125 / 76.21)
        light = grey / (1 - grey) * np.maximum(reflection / .18, 0) ** contrast
        return (light / (1 + light)) ** (1 / 2.4)
    return function


def canon_log3_to_rec709(code):
    """Canon's published Canon Log 3 curve and then the Rec.709 curve, as a plain technical LUT."""
    code = np.asarray(code, float)
    toe, shoulder = (10 ** ((sign * code - sign * .069886632) / .42889912) - 1 for sign in (-1, 1))
    light = .9 * np.where(code < .04076162, -toe / 14.98325,
                          np.where(code <= .105357102, (code - .073059361) / 2.3069815, shoulder / 14.98325))
    light = np.maximum(light, 0)
    return np.clip(np.where(light < .018, 4.5 * light, 1.099 * light ** .45 - .099), 0, 1)


class ReadCubeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = directory.name

    def text(self, content, name='look.cube', encoding='utf-8'):
        path = Path(self.directory) / name
        path.write_bytes(content.encode(encoding))
        return path

    def test_red_changes_fastest_and_channels_keep_their_place(self):
        cube = cube_target.read_cube(write(self.directory, lambda rgb: rgb * [1, .5, .25]))
        self.assertEqual(cube.table.shape, (5, 5, 5, 3))
        np.testing.assert_allclose(cube.table[4, 0, 0], [1, 0, 0])
        np.testing.assert_allclose(cube.table[0, 4, 0], [0, .5, 0])
        np.testing.assert_allclose(cube.table[0, 0, 4], [0, 0, .25])

    def test_identity_returns_the_input_and_values_outside_the_domain_are_clipped(self):
        cube = cube_target.read_cube(write(self.directory, lambda rgb: rgb))
        colours = np.random.default_rng(1).random((200, 3))
        np.testing.assert_allclose(cube.apply(colours), colours, atol=1e-6)
        np.testing.assert_allclose(cube.apply(np.array([[-1, .5, 9]])), [[0, .5, 1]], atol=1e-6)

    def test_interpolation_is_trilinear(self):
        rng = np.random.default_rng(2)
        table = rng.random((4, 4, 4, 3))
        colours = rng.random((60, 3))
        expected = np.zeros((60, 3))
        for row, colour in enumerate(colours):
            for corner in np.ndindex(2, 2, 2):
                node = np.minimum((colour * 3).astype(int), 2) + corner
                expected[row] += np.prod(1 - np.abs(colour * 3 - node)) * table[tuple(node)]
        actual = cube_target.Cube(table, np.zeros(3), np.ones(3), '').apply(colours)
        np.testing.assert_allclose(actual, expected, atol=1e-12)

    def test_title_comments_blank_lines_windows_line_ends_and_byte_order_mark(self):
        body = '\r\n'.join(['\ufeff# made by a test', 'TITLE "Warm evening"', '', 'LUT_3D_SIZE 2', 'DOMAIN_MIN 0 0 0',
                            'DOMAIN_MAX 1.0 1.0 1.0', '# data', *['1e-1 0.2 +0.3'] * 8, ''])
        cube = cube_target.read_cube(self.text(body))
        self.assertEqual(cube.title, 'Warm evening')
        np.testing.assert_allclose(cube.table[1, 0, 1], [.1, .2, .3])

    def test_titles_saved_by_western_and_chinese_programs(self):
        for title, encoding in (('Café ©', 'cp1252'), ('夜景', 'gb18030'), ('夜景', 'utf-8')):
            with self.subTest(title=title, encoding=encoding):
                cube = cube_target.read_cube(self.text(f'TITLE "{title}"\nLUT_3D_SIZE 2\n' + '1 1 1\n' * 8, encoding=encoding))
                self.assertEqual(cube.title, title)

    def test_integer_code_values_are_refused(self):
        for high in (255, 1023, 65535):
            with self.subTest(high=high), self.assertRaisesRegex(ValueError, f'{high}.*0 to 1'):
                cube_target.read_cube(write(self.directory, lambda rgb: rgb * high))
        cube_target.read_cube(write(self.directory, lambda rgb: rgb * 1.2 - .1))  # a little outside is normal

    def test_input_range_of_both_dialects(self):
        rows = '\n'.join(['0 0 0', '1 0 0', '0 1 0', '1 1 0', '0 0 1', '1 0 1', '0 1 1', '1 1 1'])
        for head in ('DOMAIN_MIN 0 0 0\nDOMAIN_MAX 2 2 2', 'LUT_3D_INPUT_RANGE 0 2'):
            with self.subTest(head=head):
                cube = cube_target.read_cube(self.text(f'LUT_3D_SIZE 2\n{head}\n{rows}\n'))
                np.testing.assert_allclose(cube.apply(np.array([[1., .5, 0]])), [[.5, .25, 0]])

    def test_files_that_are_not_a_plain_3d_lut_are_refused(self):
        row = '0.5 0.5 0.5\n'
        cases = {
            'LUT_1D_SIZE 2\n' + row * 2: '1D',
            'LUT_1D_SIZE 2\nLUT_3D_SIZE 2\n' + row * 10: '1D',
            'LUT_3D_SIZE 2\n' + row * 7: '8 .*7',
            'LUT_3D_SIZE 2\n' + row * 9: '8 .*9',
            row * 8: 'LUT_3D_SIZE',
            'LUT_3D_SIZE 1\n' + row: 'LUT_3D_SIZE',
            'LUT_3D_SIZE many\n' + row * 8: 'line 1',
            'LUT_3D_SIZE 2\n' + row * 7 + 'nan 0 0\n': 'line 9',
            'LUT_3D_SIZE 2\n' + row * 7 + '0.1 0.2\n': 'line 9',
            'LUT_3D_SIZE 2\nDOMAIN_MIN 1 1 1\nDOMAIN_MAX 1 1 1\n' + row * 8: 'domain',
            '<?xml version="1.0"?>\n': 'line 1',
        }
        for content, message in cases.items():
            with self.subTest(content=content[:40]):
                with self.assertRaisesRegex(ValueError, message):
                    cube_target.read_cube(self.text(content))

    def test_binary_file_gives_a_readable_message(self):
        path = Path(self.directory) / 'look.cube'
        path.write_bytes(bytes(range(256)))
        with self.assertRaisesRegex(ValueError, 'text'):
            cube_target.read_cube(path)


class LogDetectionTests(unittest.TestCase):
    def neutral(self, function):
        axis = np.linspace(0, 1, 33)
        table = np.stack(np.meshgrid(axis, axis, axis, indexing='ij'), -1)
        return cube_target.Cube(function(table), np.zeros(3), np.ones(3), '')

    def test_log_luts_are_recognised(self):
        self.assertTrue(cube_target.expects_log(self.neutral(log_to_display)))
        lifted = self.neutral(lambda x: .05 + .93 * log_to_display(x))
        self.assertTrue(cube_target.expects_log(lifted))

    def test_plain_canon_log3_lut_is_recognised(self):
        self.assertTrue(cube_target.expects_log(self.neutral(canon_log3_to_rec709)))

    def test_names_of_log_luts_are_recognised(self):
        for name in ('S-Log3 to Rec.709', 'SLog3SGamut3.CineToLC-709', 'Canon Log 3 to Rec.709', 'CLOG3_709', 'FLog2_FGamut_to_BT.709',
                     'vlog-to-v709', 'V-Log', 'AppleLogToRec709', 'applelog_rec709', 'ARRI LogC4', 'LogC2Rec709', 'DJI D-Log M', 'dlogm to 709', 'log'):
            with self.subTest(name=name):
                self.assertTrue(cube_target.names_log(name))
        for name in ('', 'Night walk', 'Analog dream', 'analog', 'Catalog 12', 'logo', 'Blogger warm', 'Dialog', 'LOGAN', 'Portra 400'):
            with self.subTest(name=name):
                self.assertFalse(cube_target.names_log(name))

    def test_soft_log_luts_are_recognised(self):
        for contrast in (1, 1.2, 1.5):
            for grey in (.1, .12, .14):
                with self.subTest(contrast=contrast, grey=grey):
                    self.assertTrue(cube_target.expects_log(self.neutral(soft_log_to_display(contrast, grey))))

    def test_picture_luts_are_not_mistaken_for_log(self):
        looks = dict(identity=lambda x: x, faded=lambda x: .08 + .86 * x, brighter=lambda x: x ** .7, darker=lambda x: x ** 1.4,
                     strong=contrast(7), extreme=contrast(10), negative=lambda x: 1 - x)
        for name, function in looks.items():
            with self.subTest(name=name):
                self.assertFalse(cube_target.expects_log(self.neutral(function)))


class SLog3Tests(unittest.TestCase):
    def test_code_values_of_the_published_curve(self):
        # Sony, Technical Summary for S-Gamut3.Cine/S-Log3: 0 %, 18 % and 90 % reflection.
        codes = cube_target.slog3(np.array([0, .18, .9])) * 1023
        np.testing.assert_allclose(codes, [95, 420, 598], atol=.6)

    def test_curve_is_continuous_where_its_two_parts_meet(self):
        values = cube_target.slog3(np.array([.01125 - 1e-9, .01125 + 1e-9]))
        self.assertLess(abs(np.diff(values)[0]), 1e-6)

    def test_gamut_matrix_matches_the_published_one(self):
        # S-Gamut3.Cine to XYZ (D65) as printed by Sony.
        expected = [[.5990839208, .2489255161, .1024464902], [.2150758201, .8850685017, -.1001443219],
                    [-.0320658495, -.0276583907, 1.1487819910]]
        np.testing.assert_allclose(cube_target.SGAMUT3_CINE_TO_XYZ, expected, atol=2e-4)

    def test_neutral_camera_values_stay_neutral_and_grey_lands_on_41_percent(self):
        signal = cube_target.slog3_signal(np.array([[300.] * 3, [600.] * 3, [4000.] * 3]), grey=600)
        np.testing.assert_allclose(np.ptp(signal, axis=1), 0, atol=2e-4)
        self.assertAlmostEqual(signal[1, 0], 420 / 1023, places=4)

    def test_photo_white_reaches_the_level_that_log_luts_treat_as_white(self):
        signal = cube_target.slog3_signal(np.full((1, 3), 8183.), grey=605)
        six_stops = cube_target.slog3(np.array([.18 * 2 ** 6]))
        np.testing.assert_allclose(signal[0], six_stops[0], atol=1e-3)

    def test_highlight_extension_leaves_skin_and_shadows_alone_and_never_folds(self):
        levels = np.geomspace(5, 16383, 300)
        extended = cube_target.slog3_signal(np.repeat(levels[:, None], 3, 1), grey=605)[:, 1]
        plain = cube_target.slog3(levels * .18 / 605)
        below = levels <= 605 * 2
        np.testing.assert_allclose(extended[below], plain[below], atol=2e-4)
        self.assertTrue(np.all(np.diff(extended) > 0))
        self.assertTrue(np.all(extended[~below] >= plain[~below] - 2e-4))


class TargetTests(unittest.TestCase):
    def setUp(self):
        self.linear = np.repeat(np.linspace(0, 8183, 60)[:, None], 3, 1)
        self.picture = np.clip(.4613 * (self.linear / 605) ** .45, 0, 1)

    def make(self, function):
        axis = np.linspace(0, 1, 33)
        table = np.stack(np.meshgrid(axis, axis, axis, indexing='ij'), -1)
        return cube_target.Cube(function(table), np.zeros(3), np.ones(3), 'made up')

    def test_picture_lut_works_on_the_finished_picture(self):
        target = cube_target.chart_target(self.make(lambda x: 1 - x), self.picture, self.linear, 'picture')
        np.testing.assert_allclose(target, 1 - self.picture, atol=1e-6)

    def test_log_lut_keeps_middle_grey_where_the_camera_puts_it(self):
        target = cube_target.chart_target(self.make(log_to_display), self.picture, self.linear, 'slog3')
        grey = np.interp(605, self.linear[:, 0], target[:, 1])
        self.assertAlmostEqual(grey, .46, delta=.02)
        self.assertGreater(target[-1].min(), .95)

    def test_targets_stay_displayable(self):
        target = cube_target.chart_target(self.make(lambda x: x * 1.5 - .2), self.picture, self.linear, 'picture')
        self.assertGreaterEqual(target.min(), 0)
        self.assertLessEqual(target.max(), 1)

    def test_unknown_input_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'input'):
            cube_target.chart_target(self.make(lambda x: x), self.picture, self.linear, 'hlg')


if __name__ == '__main__':
    unittest.main()
