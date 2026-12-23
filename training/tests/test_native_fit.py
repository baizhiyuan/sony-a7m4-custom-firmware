"""The differentiable colour stage and the whole-look fit; made-up tables, no Sony files."""
from pathlib import Path
from types import SimpleNamespace
import copy
import importlib
import struct
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np
import torch

TRAINING = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(TRAINING / 'source'), str(Path(__file__).resolve().parent)]
import camera_model
import edit_bridge
import look_v2
import native_codec
import native_fit
from evaluation import metrics

CURVE_END = 130944
DIVISIONS = [3] * 8 + [4] * 4


def curve_record(profile, gamma=.45):
    x = np.array(native_codec.gamma_x(DIVISIONS)) / 65535
    y = np.rint(CURVE_END * np.minimum(x * 2, 1) ** gamma).astype(int)
    metadata = bytearray(bytes.fromhex(profile['metadata_hex']))
    metadata[16:20] = CURVE_END.to_bytes(4, 'little')
    return list(struct.pack('<129I', *y) + bytes(DIVISIONS) + bytes(metadata))


def synthetic_look(matrix=0, gains=(600, 500, 550, 520), daylight=None, cool=None):
    """A complete, valid look with the same curve in every record."""
    profiles = {p['name']: p for p in native_codec.photo_profiles()}
    first, last = profiles['FL2_photo_ctx0'], profiles['FL2_photo_ctx6']
    rows = [[-100, 60, 40, -80, *gains], daylight or [0] * 8, cool or [0] * 8]

    def branch(records):
        return dict(coefficients=dict(encoding=look_v2.ENCODINGS['coefficients'], values=copy.deepcopy(rows)),
                    matrices=dict(encoding=look_v2.ENCODINGS['matrices'],
                                  values=[[[matrix] * 6 for _ in range(16)] for _ in range(3)]),
                    gamma=dict(encoding=look_v2.ENCODINGS['gamma'], records=records))
    empty = np.zeros((3, 5, 9, 9), int).tolist()
    value = dict(format=look_v2.FORMAT, version=look_v2.VERSION, model=look_v2.MODEL, engine_abi=look_v2.ABI,
                 required_capabilities=sorted((*look_v2.BASE_CAPS, look_v2.GRID_CAP)),
                 id='00000000-0000-4000-8000-000000000001', revision=1, draft=False, mode='photo',
                 name='Synthetic', author='', description='',
                 defaults={name: max(low, 0) for name, (low, _) in
                           zip(look_v2.ADJUSTMENTS, native_codec.ADJUSTMENT_RANGES)},
                 parameters=dict(photo=branch([curve_record(first)] * 6 + [curve_record(last)]),
                                 live=branch([curve_record(look_v2.LIVE_PROFILE)]),
                                 grid=dict(mode='custom', encoding=look_v2.GRID_ENCODING, photo=empty,
                                           live=copy.deepcopy(empty))), payload_sha256='')
    return look_v2.seal(value)


class ThirdPartyComparison(unittest.TestCase):
    """The renderer in third_party decides; the torch version has to follow it."""

    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        library = camera_model.runtime_libm()
        for path in (TRAINING / 'third_party/sonylook').glob('*.py'):
            text = path.read_text('utf8')
            if library:
                text = text.replace('/usr/lib/libSystem.B.dylib', library)
            (Path(directory.name) / path.name).write_text(text, encoding='utf8')
        sys.path.insert(0, directory.name)
        cls.addClassCleanup(sys.path.remove, directory.name)
        cls.look, cls.ycc, cls.stages = map(importlib.import_module, ('sony_look', 'sony_ycc', 'sony_ycc_stages'))

    def setUp(self):
        rng = np.random.default_rng(4)
        self.linear = np.concatenate([rng.uniform(0, 8183, (3000, 3)), np.repeat(rng.uniform(0, 8183, (60, 1)), 3, 1),
                                      rng.uniform(0, 16383, (200, 3))]).round()
        self.hue = rng.uniform(0, 1023, len(self.linear)).astype(int)
        self.terms = rng.integers(-400, 400, (16, 6)) / 1024
        self.gains = [-52, 184, 252, -396, 816, 840, 936, 1120]
        self.luma = [19, 38, 7]
        self.area = self.stages.area_comp_params(0x3600, True, 2)
        self.suppress = (300, 15000, 9, 700)
        x = np.array(native_codec.gamma_x(DIVISIONS)) / 4
        self.curve = (np.delete(x, 127), np.delete(16368 * np.minimum(x / 16384 * 2, 1) ** .45, 127))
        self.ylut = np.arange(0x10000) - 0x8000
        self.offset, self.gain = 64, 1.055

    def renderer(self):
        """The same operations with the retained functions."""
        table = np.zeros((1024, 18), np.float32)
        for index in range(1024):
            left, share = index // 64, index % 64 / 64
            own = self.terms[left] * (1 - share) + self.terms[(left + 1) % 16] * share
            for row, (a, b) in enumerate(((1, 2), (0, 2), (0, 1))):
                first, second = own[2 * row:2 * row + 2]
                table[index, 3 * row + row] = 1 + first + second
                table[index, 3 * row + a], table[index, 3 * row + b] = -first, -second
                table[index, 9 + 3 * row + row] = -(first + second)
                table[index, 9 + 3 * row + a], table[index, 9 + 3 * row + b] = first, second
        positive = np.interp(np.arange(0x8000), *self.curve)
        lut = np.concatenate([-positive[::-1], positive]).astype(np.int16)
        planes = [column.astype(np.float32) for column in self.linear.T]
        mixed = self.look.apply_lm16(planes, self.hue, table)
        y, cr, cb = self.ycc.rgb2ycc(*(self.look.apply_main_gamma(plane, lut) for plane in mixed), self.gains, self.luma)
        cr, cb = self.stages.area_comp_apply(cr, cb, self.area)
        y, cr, cb = self.stages.chroma_suppress_apply(y, cr, cb, self.suppress)
        y = self.stages.ygamma_apply(y, self.ylut.astype(np.int16), self.offset, self.gain)
        return np.stack(self.ycc.ycc2rgb(y, cr, cb), 1).astype(float)

    def stage(self):
        return native_fit.NativeStage(self.linear, self.hue, *self.curve, luma=self.luma, area=self.area[0],
                                      suppress=self.suppress, ylut=self.ylut[0x8000:], y_offset=self.offset,
                                      y_gain=self.gain)

    def test_stage_follows_the_renderer(self):
        expected = self.renderer()
        actual = self.stage()(torch.tensor(self.terms), torch.tensor(self.gains, dtype=torch.float64),
                              torch.zeros(native_fit.TONE_POINTS, dtype=torch.float64)).numpy()
        difference = np.abs(actual - expected)
        self.assertLess(difference.mean(), 4)  # of 16383; the renderer truncates after every step
        self.assertLess(np.percentile(difference, 99), 25)

    def test_every_parameter_has_a_gradient(self):
        values = [torch.tensor(self.terms, requires_grad=True),
                  torch.tensor(self.gains, dtype=torch.float64, requires_grad=True),
                  torch.zeros(native_fit.TONE_POINTS, dtype=torch.float64, requires_grad=True)]
        self.stage()(*values).square().mean().backward()
        for value in values:
            self.assertTrue(torch.all(torch.isfinite(value.grad)))
            self.assertGreater(torch.count_nonzero(value.grad), .9 * value.numel())


def daylight_gains(look, branch='photo'):
    """What the renderer uses at 5300 K: base row plus daylight row, in its own order and units."""
    base, daylight, _ = look['parameters'][branch]['coefficients']['values']
    return np.array([(base[k] + daylight[k]) * scale for k, scale in zip(edit_bridge.GAIN_ORDER, edit_bridge.GAIN_SCALE)], float)


class WriteBackTests(unittest.TestCase):
    neutral = np.zeros(native_fit.TONE_POINTS)
    empty = np.zeros((3, 5, 9, 9), int)

    def setUp(self):
        # File order: four shears, then four gains. Other light changes both.
        self.look = synthetic_look(daylight=[0, 5, -7, 9, -80, 40, -50, 0], cool=[3, 0, -20, 60, -120, 60, -110, 0])

    def rows(self, look, branch='photo'):
        return np.array(look['parameters'][branch]['coefficients']['values'])

    def test_parameters_land_in_both_branches_and_the_file_stays_valid(self):
        terms = np.random.default_rng(1).uniform(-.5, .5, (16, 6))
        gains = daylight_gains(self.look) + [10, -20, 30, -40, 100, -60, 20, -80]
        grid = np.random.default_rng(2).integers(-64, 64, (3, 5, 9, 9))
        result = native_fit.write_back(self.look, terms, gains, self.neutral, grid)
        look_v2.validate(result)
        for branch in ('photo', 'live'):
            old, new = (value['parameters'][branch] for value in (self.look, result))
            for endpoint in new['matrices']['values']:
                np.testing.assert_array_equal(endpoint, np.rint(terms * 1024))
            np.testing.assert_array_equal(daylight_gains(result, branch), gains)
            self.assertEqual(new['gamma'], old['gamma'])
            np.testing.assert_array_equal(result['parameters']['grid'][branch], grid)

    def test_file_and_renderer_agree_on_what_the_gains_mean(self):
        """edit_bridge hands the file to the renderer; the gains must arrive unaltered."""
        gains = np.array([12., 24, -36, 48, 640, 560, 880, 700])
        result = native_fit.write_back(self.look, np.zeros((16, 6)), gains, self.neutral, self.empty)
        payload = edit_bridge.photo_payloads(result)['cc']
        base, daylight = (np.array(struct.unpack('<8h', payload[tag])) for tag in (0x7842, 0x7844))
        np.testing.assert_array_equal(base + daylight, gains)

    def test_unchanged_gains_leave_every_row_as_it_was(self):
        result = native_fit.write_back(self.look, np.zeros((16, 6)), daylight_gains(self.look), self.neutral, self.empty)
        np.testing.assert_array_equal(self.rows(result), self.rows(self.look))

    def test_gains_for_other_light_change_in_the_same_proportion(self):
        """As in Sony's looks at lower saturation. An unchanged difference would tint a look with small gains."""
        gains = daylight_gains(self.look)
        gains[4:] *= .5
        result = native_fit.write_back(self.look, np.zeros((16, 6)), gains, self.neutral, self.empty)
        np.testing.assert_allclose(self.rows(result)[:, 4:], self.rows(self.look)[:, 4:] / 2, atol=1)
        np.testing.assert_array_equal(self.rows(result)[:, :4], self.rows(self.look)[:, :4])

    def test_black_and_white_has_no_colour_in_any_light(self):
        gains = daylight_gains(self.look)
        gains[4:] = 0
        result = native_fit.write_back(self.look, np.zeros((16, 6)), gains, self.neutral, self.empty)
        self.assertFalse(np.any(self.rows(result)[:, 4:]))

    def test_shears_for_other_light_keep_their_difference(self):
        gains = daylight_gains(self.look) + [40, -30, 20, 10, 0, 0, 0, 0]
        result = native_fit.write_back(self.look, np.zeros((16, 6)), gains, self.neutral, self.empty)
        np.testing.assert_array_equal(self.rows(result)[1:], self.rows(self.look)[1:])
        self.assertFalse(np.array_equal(self.rows(result)[0], self.rows(self.look)[0]))

    def test_curve_stays_monotone_and_keeps_its_ends_for_any_tone(self):
        look = synthetic_look()
        for seed in range(6):
            tone = np.random.default_rng(seed).uniform(-1.5, 1.5, native_fit.TONE_POINTS)
            result = native_fit.write_back(look, np.zeros((16, 6)), daylight_gains(look), tone, self.empty)
            look_v2.validate(result)
            records = [r for b in ('photo', 'live') for r in result['parameters'][b]['gamma']['records']]
            for record in records:
                curve = native_codec.decode_gamma(bytes(record))['y']
                self.assertEqual((curve[0], curve[-1]), (0, CURVE_END))

    def test_out_of_range_values_are_limited(self):
        look = synthetic_look()
        result = native_fit.write_back(look, np.full((16, 6), 9.), np.array([90000., -90000] * 4),
                                       self.neutral, np.full((3, 5, 9, 9), 100))
        look_v2.validate(result)
        self.assertLessEqual(np.abs(self.rows(result)).max(), 32768)
        self.assertLessEqual(np.max(result['parameters']['photo']['matrices']['values']), 2047)
        self.assertEqual(np.max(result['parameters']['grid']['photo']), 63)


class SyntheticCamera:
    """Enough of CameraModel for a fit: neutral bridge, and a grid that shifts the output directly."""
    device = 'cpu'

    def bridge_nodes(self, size=129):
        axis = np.linspace(0, 255, size)
        nodes = np.stack(np.meshgrid(axis, axis, axis, indexing='ij'), -1).reshape(-1, 3)
        return list(torch.as_tensor(nodes, dtype=torch.float32).split(32768))

    def respond(self, base, grid):
        grid = torch.as_tensor(grid, dtype=torch.float32).reshape(3, 5, 9, 9)
        level = (base.mean(1) / 255 * 4).clamp(0, 3.999)
        low = level.detach().floor().long()
        layers = grid.mean((2, 3))
        shift = layers[:, low] * (1 - (level - low)) + layers[:, low + 1] * (level - low)
        return (base + shift.T / 4).clamp(0, 255)

    # Formal rendering as in CameraModel: chart -> 16 bit before the grid -> table -> 16 bit picture.
    bake = camera_model.CameraModel.bake
    sample = camera_model.CameraModel.sample


def synthetic_chart():
    """Linear values and hue index of made-up tiles; the last 60 are grey."""
    rng = np.random.default_rng(8)
    linear = np.concatenate([rng.uniform(20, 8183, (700, 3)), np.repeat(np.geomspace(20, 8183, 60)[:, None], 3, 1)])
    return linear, rng.integers(0, 1023, len(linear))


class OptimiseTests(unittest.TestCase):
    def setUp(self):
        linear, hue = synthetic_chart()
        x = np.array(native_codec.gamma_x(DIVISIONS)) / 4
        curve = (np.delete(x, 127), np.delete(16368 * np.minimum(x / 16384 * 2, 1) ** .45, 127))
        self.stage = native_fit.NativeStage(linear, hue, *curve)
        self.camera = SyntheticCamera()
        self.gains = torch.tensor([0., 0, 0, 0, 600, 600, 600, 600], dtype=torch.float64)
        self.terms = torch.zeros((16, 6), dtype=torch.float64)

    def picture(self, terms, gains, tone, grid):
        native = self.stage(terms, gains, tone) * (4 / 257)
        return (self.camera.respond(native, grid) / 255).numpy()

    def test_a_reachable_look_is_recovered(self):
        rng = np.random.default_rng(3)
        ring = np.arange(16) / 16 * 2 * np.pi
        terms = torch.tensor(np.outer(np.cos(ring), rng.uniform(-.15, .15, 6)) + rng.uniform(-.1, .1, 6))
        tone = torch.tensor(np.linspace(-.3, .1, native_fit.TONE_POINTS))
        target = self.picture(terms, self.gains * .55, tone, np.full((3, 5, 9, 9), 8.))
        before = metrics(np.rint(self.picture(self.terms, self.gains, tone * 0, np.zeros((3, 5, 9, 9))) * 65535), target)[0]
        fit = native_fit.optimise(self.camera, self.stage, self.terms, self.gains, target, steps=150, batch=400)
        after = metrics(np.rint(self.picture(*fit.parameters(), fit.grid) * 65535), target)[0]
        self.assertGreater(before['all']['mean'], 5)
        self.assertLess(after['all']['mean'], before['all']['mean'] / 4)

    def test_same_input_gives_the_same_result(self):
        target = np.random.default_rng(1).random((760, 3))
        first, second = (native_fit.optimise(self.camera, self.stage, self.terms, self.gains, target, steps=5, batch=200)
                         for _ in range(2))
        np.testing.assert_array_equal(first.grid, second.grid)
        for one, other in zip(first.parameters(), second.parameters()):
            self.assertTrue(torch.equal(one, other))

    def test_values_stay_inside_the_camera_format(self):
        target = np.zeros((760, 3))
        fit = native_fit.optimise(self.camera, self.stage, self.terms, self.gains, target, steps=60, batch=200, rate=.5)
        terms, gains, _ = fit.parameters()
        self.assertLess(float(terms.abs().max()), 2.0001)
        self.assertGreaterEqual(float(gains[4:].min()), 0)
        self.assertLessEqual(float(gains[4:].max()), 2040)
        self.assertTrue(np.all((fit.grid >= -64) & (fit.grid <= 63)))


class ChartCamera(SyntheticCamera):
    """Renders look files, so that a complete fit can be scored without Sony files."""

    def __init__(self, chart=None):
        self.chart = chart or synthetic_chart()

    def chart_stage(self, look, tiles):
        payload = edit_bridge.photo_payloads(look)
        axis, curve = (np.frombuffer(payload[key], '<i4') for key in ('gamma_axis', 'gamma'))
        linear, hue = self.chart
        stage = native_fit.NativeStage(linear[tiles], hue[tiles], axis / 128, curve / 16)
        terms = torch.tensor(look['parameters']['photo']['matrices']['values'][0], dtype=torch.float64) / 1024
        gains = torch.tensor(struct.unpack('<8h', payload['cc'][0x7842]), dtype=torch.float64)
        return stage, terms, gains

    def chart_native(self, look):
        stage, terms, gains = self.chart_stage(look, slice(None))
        neutral = torch.zeros(native_fit.TONE_POINTS, dtype=torch.float64)
        return stage(terms, gains, neutral).numpy().round().astype(np.uint16) << 2


class WholeFitTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.output = Path(folder.name)
        self.camera = ChartCamera()
        look = synthetic_look()
        table = self.camera.bake(look)
        picture = self.camera.sample(self.camera.chart_native(look), table) / 65535
        kinds = np.array(['dense'] * 700 + ['gray'] * 60)
        self.start = SimpleNamespace(look=look, table=table, picture=picture, kinds=kinds)
        self.target = np.clip(picture ** 1.2 * [1, .95, .8] + [0, 0, .05], 0, 1)
        self.stage = mock.patch.object(native_fit, 'chart_stage', side_effect=lambda model, *rest: model.chart_stage(*rest))
        self.stage.start()
        self.addCleanup(self.stage.stop)

    def fit(self, **options):
        return native_fit.fit(self.camera, self.start, self.target, self.output, name='Evening', steps=120, **options)

    def test_result_is_a_new_valid_look_that_is_much_closer_to_the_target(self):
        result = self.fit()
        self.assertLess(result['after']['all']['mean'], result['before']['all']['mean'] / 2)
        self.assertTrue(result['chart_candidate_qualified'])
        self.assertTrue(result['native_parameters_changed'])
        look = look_v2.parse((self.output / 'candidate.json').read_bytes())
        self.assertEqual(look['name'], 'Evening')
        self.assertNotEqual(look['id'], self.start.look['id'])
        self.assertEqual(look['parameters']['photo']['matrices'], look['parameters']['live']['matrices'])
        self.assertEqual(look['parameters']['grid']['photo'], look['parameters']['grid']['live'])

    def test_score_belongs_to_the_file_and_not_to_the_optimiser(self):
        result = self.fit()
        look = look_v2.parse((self.output / 'candidate.json').read_bytes())
        shown = self.camera.sample(self.camera.chart_native(look), self.camera.bake(look))
        self.assertEqual(result['after'], metrics(shown, self.target)[0])

    def test_a_stage_that_does_not_follow_the_renderer_stops_the_fit(self):
        broken = mock.patch.object(self.camera, 'chart_native', return_value=np.zeros((760, 3), np.uint16), create=True)
        with broken, self.assertRaisesRegex(RuntimeError, 'renderer'):
            self.fit()
        self.assertEqual(list(self.output.iterdir()), [])


class TileWeightTests(unittest.TestCase):
    """The chart holds few of the mild colours that fill photographs, and very many vivid ones."""

    def setUp(self):
        rng = np.random.default_rng(9)
        self.faces = np.array([.55, .42, .36]) + rng.uniform(-.01, .01, (12, 3))
        self.neon = np.array([.95, .1, .15]) + rng.uniform(-.02, .02, (3000, 3))

    def test_rare_mild_colours_count_more_than_crowded_vivid_ones(self):
        weight = native_fit.tile_weights(np.concatenate([self.faces, self.neon]))
        self.assertGreater(weight[:12].min(), 10 * weight[12:].mean())

    def test_every_colour_keeps_a_share(self):
        weight = native_fit.tile_weights(np.concatenate([self.faces, self.neon]))
        self.assertGreater(weight.min(), weight.mean() / 3)

    def test_a_fit_gives_faces_priority_when_it_cannot_serve_both(self):
        """Twelve mild tiles want to stay, 700 vivid tiles of the same hue want half their colour."""
        linear = np.concatenate([np.linspace(.5, 1.5, 12)[:, None] * [900, 640, 560], np.linspace(.4, 1.6, 700)[:, None] * [3000, 700, 500],
                                 np.repeat(np.geomspace(20, 8183, 60)[:, None], 3, 1)])
        camera = ChartCamera((linear, np.full(len(linear), 100)))
        look = synthetic_look()
        table = camera.bake(look)
        picture = camera.sample(camera.chart_native(look), table) / 65535
        kinds = np.array(['dense'] * 712 + ['gray'] * 60)
        target = picture.copy()
        target[12:712] = target[12:712] * .5 + target[12:712].mean(1, keepdims=True) * .5
        error = self.fitted_error(camera, SimpleNamespace(look=look, table=table, picture=picture, kinds=kinds), target)
        self.assertLess(error[:12].mean(), 3)  # 5 if all tiles count the same

    def test_a_fit_keeps_the_greys_neutral_when_other_tiles_of_the_same_colour_want_a_tint(self):
        linear = np.concatenate([np.linspace(600, 4000, 700)[:, None].repeat(3, 1), np.geomspace(20, 8183, 60)[:, None].repeat(3, 1)])
        camera = ChartCamera((linear, np.full(len(linear), 100)))
        look = synthetic_look()
        table = camera.bake(look)
        picture = camera.sample(camera.chart_native(look), table) / 65535
        target = picture.copy()
        target[:700] = np.clip(target[:700] * [1.06, 1., .9], 0, 1)
        error = self.fitted_error(camera, SimpleNamespace(
            look=look, table=table, picture=picture, kinds=np.array(['dense'] * 700 + ['gray'] * 60)), target)
        self.assertLess(error[700:].max(), 3)  # 7 if the greys count like the others

    def fitted_error(self, camera, start, target):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(
                native_fit, 'chart_stage', side_effect=lambda model, *rest: model.chart_stage(*rest)):
            native_fit.fit(camera, start, target, Path(folder), name='Weights', steps=150)
            with np.load(Path(folder) / 'paired_outputs.npz') as pairs:
                return pairs['candidate_deltaE'].copy()


class StartSaturationTests(unittest.TestCase):
    def setUp(self):
        self.picture = np.random.default_rng(5).random((4000, 3))
        self.grey = self.picture @ [.2126, .7152, .0722]

    def test_factor_follows_the_colour_that_a_target_keeps(self):
        self.assertAlmostEqual(native_fit.start_saturation(self.picture, self.picture), 1, places=2)
        faded = self.grey[:, None] + (self.picture - self.grey[:, None]) * .5
        self.assertAlmostEqual(native_fit.start_saturation(self.picture, faded), .5, delta=.1)

    def test_black_and_white_keeps_some_colour_for_the_channel_mix(self):
        """Without any colour difference the grid could not tell hues apart."""
        mono = np.repeat(self.grey[:, None], 3, 1)
        self.assertEqual(native_fit.start_saturation(self.picture, mono), native_fit.SATURATION_LIMITS[0])

    def test_extreme_targets_are_limited(self):
        inverted = np.clip(2 * self.grey[:, None] - self.picture, 0, 1)
        self.assertEqual(native_fit.start_saturation(self.picture, inverted), native_fit.SATURATION_LIMITS[0])


if __name__ == '__main__':
    unittest.main()
