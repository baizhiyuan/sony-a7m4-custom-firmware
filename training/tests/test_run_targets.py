"""Command line: LUT targets, and fits that start from Sony's Standard. The model itself is replaced."""
from pathlib import Path
from types import SimpleNamespace
import contextlib
import io
import json
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS.parent / 'source'), str(TESTS.parent), str(TESTS)]
import camera_model
import fit_grid
import look_v2
import native_fit
import run
import sony_standard
from test_cube_target import log_to_display, write
from test_native_fit import synthetic_look


class RunTargetTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        (self.folder / 'charts').mkdir()
        (self.folder / 'charts/dataset.json').write_text(json.dumps(dict(dataset_id='made-up')))
        (self.folder / 'model.json').write_text('{}')
        self.output = self.folder / 'out'
        linear = np.repeat(np.linspace(0, 8183, 9)[:, None], 3, 1)
        self.standard = SimpleNamespace(picture=np.clip(linear / 8183, 0, 1), linear=linear, look=synthetic_look())
        self.model = SimpleNamespace(assets=self.folder, path=self.folder / 'model.json', identity={},
                                     check_defaults=lambda native: None, chart_native=lambda native: 'native chart')
        self.loaded = self.patch(camera_model, 'CameraModel', return_value=self.model)
        self.started = self.patch(sony_standard, 'Standard', return_value=self.standard)
        self.photo = self.folder / 'photo.ARW'
        self.photo.write_bytes(b'one photo of the user')
        self.whole = self.patch(native_fit, 'fit', return_value={})
        self.grid_only = self.patch(fit_grid, 'fit', return_value={})
        self.cube = write(self.folder, lambda rgb: 1 - rgb, name='Night walk.cube')
        self.seed = self.folder / 'seed.json'
        self.seed.write_bytes(look_v2.encode(synthetic_look()))

    def patch(self, target, name, **options):
        patcher = mock.patch.object(target, name, **options)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def run_command(self, *arguments, action='fit-chart', photo=True):
        command = ['run.py', action, '--assets', str(self.folder), '--device', 'cpu', '--output', str(self.output),
                   *(['--raw', str(self.photo)] if photo else []), *map(str, arguments)]
        self.printed, self.notes = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, 'argv', command), contextlib.redirect_stdout(self.printed), contextlib.redirect_stderr(self.notes):
            run.main()

    def refused(self, *arguments, action='fit-chart', photo=True):
        with self.assertRaises(SystemExit) as stopped:
            self.run_command(*arguments, action=action, photo=photo)
        self.assertEqual(stopped.exception.code, 2)
        self.assertFalse(self.output.exists())
        return self.notes.getvalue().splitlines()[-1]  # the lines before it list all options

    def saved(self, name):
        return json.loads((self.output / name).read_text('utf8'))

    def test_a_lut_alone_is_enough_for_a_fit(self):
        self.run_command('--target-cube', self.cube)
        (model, standard, target, output), options = self.whole.call_args
        self.assertIs(model, self.model)
        self.assertIs(standard, self.standard)
        np.testing.assert_allclose(target, 1 - self.standard.picture, atol=1e-6)
        self.assertEqual(output, self.output.resolve())
        self.assertEqual(options, dict(name='Night walk', steps=native_fit.STEPS, qualification='aggregate'))
        self.grid_only.assert_not_called()
        info = self.saved('target.json')
        self.assertEqual((info['kind'], info['input'], info['size']), ('cube', 'picture', 5))
        self.assertEqual(Path(info['file']['path']).name, 'Night walk.cube')

    def test_standard_comes_from_the_photo_and_the_receipt_names_it(self):
        self.run_command('--target-cube', self.cube)
        self.assertEqual(self.started.call_args.args, (self.model, self.photo))
        start = self.saved('receipt.json')['native']
        self.assertIn('Standard', start['source'])
        self.assertEqual(Path(start['raw']['path']).name, 'photo.ARW')

    def test_a_missing_photo_is_explained_before_anything_is_loaded(self):
        for arguments, action in ((('--target-cube', self.cube), 'fit-chart'), (('--film', 'CC'), 'fit-chart'),
                                  (('--target-cube', self.cube, '--native', self.seed), 'fit-chart'),
                                  (('--target-cube', self.cube, '--native', self.seed), 'render-chart')):
            with self.subTest(arguments=arguments[0::2], action=action):
                message = self.refused(*arguments, action=action, photo=False)
                self.assertIn('--raw', message)
                self.assertIn('ILCE-7M4', message)
        self.loaded.assert_not_called()

    def test_a_photo_that_cannot_be_used_is_explained(self):
        self.started.side_effect = ValueError('This photo is from an ILCE-7RM5.')
        self.assertIn('--raw: This photo is from an ILCE-7RM5.', self.refused('--target-cube', self.cube))

    def test_fitting_only_the_grid_of_a_look_needs_no_photo(self):
        film = self.folder / 'charts/fuji_targets.npz'
        np.savez(film, CC=np.zeros((9, 3)))
        self.run_command('--film', 'CC', '--native', self.seed, photo=False)
        self.grid_only.assert_called_once()
        self.started.assert_not_called()

    def test_options_reach_the_fit(self):
        self.run_command('--target-cube', self.cube, '--name', 'Mine', '--steps', 7, '--qualification', 'per-colour',
                         '--target-notes', 'from a friend')
        self.assertEqual(self.whole.call_args.kwargs, dict(name='Mine', steps=7, qualification='per-colour'))
        self.assertEqual(self.saved('target.json')['recipe_notes'], 'from a friend')

    def test_a_given_look_still_keeps_its_own_parameters(self):
        self.run_command('--target-cube', self.cube, '--native', self.seed)
        self.whole.assert_not_called()
        options = self.grid_only.call_args.kwargs
        self.assertEqual((options['steps'], options['trust'], options['qualification']), (1800, 16, 'per-colour'))
        self.assertTrue(options['new_identity'])
        self.assertEqual(Path(self.saved('receipt.json')['native']['path']).name, 'seed.json')

    def test_log_lut_needs_a_decision_before_anything_is_loaded(self):
        log = write(self.folder, log_to_display, size=33, name='log.cube')
        message = self.refused('--target-cube', log)
        self.assertIn('--cube-input slog3', message)
        self.loaded.assert_not_called()

    def test_a_name_that_mentions_log_needs_a_decision_too(self):
        """Some log LUTs have the tones of a strong look for finished pictures."""
        for name, head in (('F-Log to 709.cube', ''), ('clean.cube', 'TITLE "AppleLog_Rec709"')):
            with self.subTest(name=name):
                cube = write(self.folder, lambda rgb: rgb, name=name, head=head)
                self.assertIn('--cube-input slog3', self.refused('--target-cube', cube))
        self.loaded.assert_not_called()
        self.run_command('--target-cube', cube, '--cube-input', 'picture')
        self.whole.assert_called_once()

    def test_the_console_says_which_input_was_assumed(self):
        self.run_command('--target-cube', self.cube)
        self.assertIn('finished Rec.709/sRGB picture', self.notes.getvalue())
        self.assertIn('--cube-input', self.notes.getvalue())

    def test_the_console_shows_the_remaining_error_and_warns_when_it_is_large(self):
        for mean, p95, warned in ((.5212, 1.84, False), (2.9, 7.9, False), (3.1, 5., True), (2., 8.1, True)):
            with self.subTest(mean=mean, p95=p95):
                self.output = self.folder / f'{mean}-{p95}'
                self.whole.return_value = dict(after=dict(all=dict(mean=mean, p95=p95)))
                self.run_command('--target-cube', self.cube)
                summary = json.loads(self.printed.getvalue())
                self.assertEqual(summary['chart_deltaE00'], dict(mean=round(mean, 2), p95=round(p95, 2)))
                self.assertEqual('differs' in self.notes.getvalue(), warned)

    def test_input_can_be_chosen(self):
        log = write(self.folder, log_to_display, size=33, name='log.cube')
        for kind, brightness in (('slog3', .46), ('picture', None)):
            with self.subTest(kind=kind):
                self.output = self.folder / kind
                self.run_command('--target-cube', log, '--cube-input', kind)
                self.assertEqual(self.saved('target.json')['input'], kind)
                if brightness:
                    grey = np.interp(8183 * look_grey(), self.standard.linear[:, 0], self.whole.call_args.args[2][:, 0])
                    self.assertAlmostEqual(grey, brightness, delta=.05)

    def test_unreadable_lut_is_explained_before_anything_is_loaded(self):
        self.cube.write_text('LUT_3D_SIZE 3\n0 0 0\n')
        self.assertIn('27 colours', self.refused('--target-cube', self.cube))
        self.assertIn('No such file', self.refused('--target-cube', self.folder / 'missing.cube'))
        self.loaded.assert_not_called()

    def test_options_that_do_not_fit_together(self):
        for arguments, action, message in (
                (('--cube-input', 'slog3'), 'fit-chart', '--target-cube'),
                (('--target-cube', self.cube, '--trust', '8'), 'fit-chart', '--trust'),
                (('--target-cube', self.cube), 'render-chart', '--native'),
                (('--target-cube', self.cube), 'render', 'Target options'),
                (('--target-cube', self.cube, '--film', 'CC'), 'fit-chart', 'not allowed'),
                (('--target-cube', self.cube, '--steps', '0'), 'fit-chart', '--steps')):
            with self.subTest(arguments=arguments[0::2], action=action):
                self.assertIn(message, self.refused(*arguments, action=action))

    def test_long_file_name_is_cut_to_what_the_camera_can_hold(self):
        for stem, name in (('滤镜' * 20, '滤镜' * 10 + '滤'), ('a' + '镜' * 21, 'a' + '镜' * 20), ('b' * 63, 'b' * 63)):
            with self.subTest(stem=stem):
                self.output = self.folder / f'out-{stem[0]}'
                self.run_command('--target-cube', write(self.folder, lambda rgb: rgb, name=stem + '.cube'))
                self.assertEqual(self.whole.call_args.kwargs['name'], name)

    def test_file_name_without_a_usable_character_is_replaced(self):
        for stem in (' ', 'tab\there'):
            options = SimpleNamespace(name=None, target_cube=Path(stem + '.cube'))
            self.assertEqual(run.look_name(None, options, look_v2), 'My look')


def look_grey():
    """Middle grey as a share of white in the made-up Standard picture, which is linear here."""
    import cube_target
    return cube_target.GREY_CODE


if __name__ == '__main__':
    unittest.main()
