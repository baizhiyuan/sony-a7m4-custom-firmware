"""Every part of a long .SRAW clip needs its own file: the camera opens a new part with TRUNC, a repeated name wipes the older one."""
import importlib.util
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / 'native/cinemadng-raw-video'
COMPILER = shutil.which('cc')
PARTS = 1001
FUNCTIONS = ('cdng_fmt_dec', 'cdng_fmt_str', 'cdng_format_clip_name', 'cdng_fmt_clip_dir', 'cdng_format_sraw_stem',
             'cdng_fmt_sraw_part', 'cdng_format_sraw_path', 'cdng_rb_format_sraw_basename')
PROGRAM = '''
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
static char cdng_slot_drive(uint8_t slot) { return slot ? 'B' : 'A'; }
%s
int main(void) {
    for (uint32_t part = 0u; part < %du; part++) {
        char path[64] = "", name[16] = "";
        int ok = cdng_format_sraw_path(path, 0u, 0u, part);
        if (ok) cdng_rb_format_sraw_basename(name, 0u, part);
        printf("%%d,%%s,%%s\\n", ok, ok ? path : "", name);
    }
    return 0;
}
'''

pytestmark = pytest.mark.skipif(
    not (COMPILER and sys.platform == 'linux' and platform.machine() == 'x86_64'),
    reason='needs a C compiler on x86-64 Linux')


def functions(source):
    """The static file name functions of the camera program, exactly as they are in the source."""
    for name in FUNCTIONS:
        found = re.search(rf'^static [^\n;]*\b{name}\([^;{{]*\) \{{\n.*?^\}}\n', source, re.M | re.S)
        if found:
            yield found.group()


@pytest.fixture(scope='module')
def parts(tmp_path_factory):
    folder = tmp_path_factory.mktemp('names')
    code = '\n'.join(functions((NATIVE / 'cdng_ap_bridge.c').read_text(encoding='utf-8')))
    (folder / 'names.c').write_text(PROGRAM % (code, PARTS), encoding='utf-8')
    subprocess.run([COMPILER, '-std=c11', '-Wall', '-Wextra', '-Werror', '-fsanitize=address,undefined',
                    str(folder / 'names.c'), '-o', str(folder / 'names')], check=True)
    output = subprocess.run([str(folder / 'names')], capture_output=True, text=True, check=True).stdout
    return [line.split(',') for line in output.splitlines()]


def test_first_parts_keep_their_names(parts):
    assert parts[0] == ['1', 'A:/SONY_RAW/CDNG0001/C0001.SRAW', 'C0001.SRAW']
    assert [name for _, _, name in parts[1:100]] == [f'C0001_{part:02d}.SRAW' for part in range(1, 100)]


def test_no_part_reuses_the_name_of_an_older_part(parts):
    paths = [path for ok, path, _ in parts if ok == '1']
    assert len(paths) == len(set(paths)) == 1000


def test_both_writers_use_the_same_name(parts):
    assert all(path.rsplit('/', 1)[1] == name for ok, path, name in parts if ok == '1')


def test_recording_stops_when_no_name_is_left(parts):
    assert parts[1000] == ['0', '', '']


def test_converter_joins_the_parts_in_recording_order(parts):
    spec = importlib.util.spec_from_file_location('sraw_to_cdng', NATIVE / 'sraw_to_cdng.py')
    converter = sys.modules[spec.name] = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(converter)
    recorded = [Path(name) for ok, _, name in parts if ok == '1']
    assert converter._group_sraw_files_in_dir(recorded, stitch_rolls=True) == [('C0001', recorded)]
