import platform
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / 'native/exposure-waveform-v2'
COMPILER = shutil.which('cc')

pytestmark = pytest.mark.skipif(
    not (COMPILER and sys.platform == 'linux' and platform.machine() == 'x86_64'),
    reason='needs a C compiler on x86-64 Linux')


@pytest.fixture(scope='module')
def program(tmp_path_factory):
    path = tmp_path_factory.mktemp('waveform') / 'exposure_waveform'
    subprocess.run([
        COMPILER, '-std=c11', '-O1', '-fpie', '-pie', '-fno-strict-aliasing', '-Wall', '-Wextra', '-Werror',
        f'-I{NATIVE}', str(ROOT / 'tests/native/exposure_waveform.c'), str(NATIVE / 'wfm2_cp.c'), '-o', str(path),
    ], check=True)
    return path


@pytest.mark.parametrize('check', [
    'waveform_runs_like_the_picture',
    'selfie_landscape_is_mirrored',
    'viewfinder_and_hdmi_are_not_mirrored',
    'selfie_portrait_swaps_the_directions',
    'portrait_marks_every_strip',
    'portrait_marks_every_row',
    'cropped_zones_do_not_count',
    'portrait_dots_cover_the_whole_picture',
    'portrait_draws_30_dots_per_column',
])
def test_exposure_waveform(program, check):
    result = subprocess.run([str(program), check], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
