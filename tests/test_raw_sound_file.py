"""The .WAV of a RAW recording must state its real length, also when the card is full or the camera is switched off."""
import platform
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / 'native/cinemadng-raw-video'
SOURCES = ('cdng_ap_bridge.c', 'cdng_audio.c', 'cdng_gyro.c', 'cdng_format.c')
COMPILER = shutil.which('cc')
BYTES_PER_SECOND = 192000

# The real writer thread records 20 frames onto a pretend card. Something happens while frame 10 is written.
PROGRAM = '''
#include "cdng_ap_bridge.c"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
extern uint8_t test_sound_ring[]; void test_add_sound(uint32_t bytes);
enum { FRAMES = 20, FRAME = 4096, SOUND = 480000 };
static struct { uint8_t data[1 << 20]; size_t size, pos; int used; } files[FRAMES + 4];
static const char *event; static int present = 1, frames, sound_used_after_removal;
static size_t room = 100u << 20, sound_room = 100u << 20;
int32_t fsys_get_drive_letter_plt(const char *p) { (void)p; return present ? 'A' : 0; }
int32_t fsys_open_plt(const char *p, void **h, uint32_t mode) {
    int i = strstr(p, ".WAV") ? 0 : 1; (void)mode;
    while (i && files[i].used) i++;
    files[i].used = 1; *h = &files[i]; return 0;
}
int32_t fsys_write_plt(void *h, const void *b, uint32_t n) {
    int sound = h == &files[0]; size_t *left = sound ? &sound_room : &room;
    __typeof__(&files[0]) f = h; size_t grow = f->pos + n > f->size ? f->pos + n - f->size : 0;
    if (!sound && n == FRAME && ++frames == 10) {
        if (!strcmp(event, "card full")) room = 0;
        if (!strcmp(event, "switched off")) cdng_suspended = cdng_wring_abort = 1;
        if (!strcmp(event, "card removed")) { present = 0; test_add_sound(SOUND); }
        if (!strcmp(event, "no room for sound")) { sound_room = 0; test_add_sound(SOUND); }
    }
    if (!present && sound) sound_used_after_removal++;
    if (!present || grow > *left) return -1;
    memcpy(f->data + f->pos, b, n); f->pos += n; f->size += grow; *left -= grow; return (int32_t)n;
}
int32_t fsys_seek_plt(void *h, int64_t o, int32_t w, uint64_t *out) {
    (void)w; if (!present && h == &files[0]) sound_used_after_removal++;
    ((__typeof__(&files[0]))h)->pos = (size_t)o; if (out) *out = (uint64_t)o; return present ? 0 : -1;
}
int32_t fsys_close_plt(void *h) { (void)h; return 0; }
int32_t fsys_remove_plt(const char *p) { (void)p; return 0; }
int32_t fsys_mkdir_plt(const char *p) { (void)p; return 0; }
void *dlsym_plt(void *h, const char *name) { (void)h; (void)name; return 0; }
void cdng_memcpy_nt_neon(void *d, const void *s, uint32_t n) { memcpy(d, s, n); }
int main(int argc, char **argv) {
    static uint8_t ring[CDNG_SCRATCH_BYTES + FRAMES * FRAME], header[4096], index[1 << 16], gyro[1 << 16];
    (void)argc; event = argv[1];
    cdng_session_compress = strcmp(argv[2], "sraw") ? CDNG_COMPRESS_NONE : CDNG_COMPRESS_RDC6;
    cdng_sraw_hdr_va = header; cdng_sraw_idx_va = index; cdng_sraw_gyr_stage_va = gyro;
    cdng_wring_base = ring; cdng_wring_len = sizeof ring; cdng_wring_slot_stride = FRAME; cdng_wring_slots = FRAMES;
    for (int i = 0; i < FRAMES; i++) {
        snprintf(cdng_wring_meta[i].path, 64, "A:/SONY_RAW/CDNG0001/F%07d.DNG", i + 1);
        cdng_wring_meta[i].total_bytes = FRAME;
    }
    cdng_wring_head = FRAMES; cdng_wring_eos = 1;
    if (!strcmp(event, "full from the start")) room = 0;
    test_add_sound(SOUND);
    cdng_writer_thread(0);
    fwrite(files[0].data, 1, files[0].size, stdout);
    return sound_used_after_removal ? 3 : 0;
}
'''
SOUND = '''
#include "cdng_audio.c"
static uint8_t ring[CDNG_AUDIO_RING_BYTES];
void test_add_sound(uint32_t bytes) {
    cdng_aud_ring_base = ring; cdng_aud_aud0_us = cdng_aud_vid0_us = 1u;
    for (uint32_t i = 0; i < bytes; i++) ring[cdng_aud_head++ & CDNG_AUDIO_RING_MASK] = (uint8_t)(i * 31u + 7u);
}
'''

pytestmark = pytest.mark.skipif(
    not (COMPILER and sys.platform == 'linux' and platform.machine() == 'x86_64'),
    reason='needs a C compiler on x86-64 Linux')


def without_assembly(source):
    """The camera sources without their ARM instructions (system calls, memory barriers); the tests do not need them."""
    source = re.sub(r'__asm__\s+volatile\s*\((?:[^()"]|"[^"]*"|\([^()]*\))*\)\s*;', ';', source)
    return re.sub(r'(register\s+[\w\s]*\w+)\s+__asm__\("\w+"\)', r'\1', source)


@pytest.fixture(scope='module')
def recorder(tmp_path_factory):
    folder = tmp_path_factory.mktemp('recorder')
    for name in SOURCES:
        (folder / name).write_text(without_assembly((NATIVE / name).read_text(encoding='utf-8')), encoding='utf-8')
    (folder / 'program.c').write_text(PROGRAM, encoding='utf-8')
    (folder / 'sound.c').write_text(SOUND, encoding='utf-8')
    subprocess.run([COMPILER, '-std=gnu11', '-O1', '-w', '-ffunction-sections', '-fdata-sections', '-Wl,--gc-sections',
                    f'-I{folder}', f'-I{NATIVE}',
                    *(str(folder / name) for name in ('program.c', 'sound.c', 'cdng_gyro.c', 'cdng_format.c')),
                    '-o', str(folder / 'recorder')], check=True)
    return folder / 'recorder'


@pytest.mark.parametrize('mode', ['dng', 'sraw'])
@pytest.mark.parametrize('event', ['nothing', 'card full', 'switched off', 'no room for sound'])
def test_sound_file_states_its_length(recorder, event, mode):
    sound = subprocess.run([str(recorder), event, mode], stdout=subprocess.PIPE, check=True).stdout
    riff_bytes, data_bytes = struct.unpack_from('<I', sound, 4)[0], struct.unpack_from('<I', sound, 4092)[0]
    assert data_bytes == len(sound) - 4096 == 2.5 * BYTES_PER_SECOND
    assert riff_bytes == len(sound) - 8


@pytest.mark.parametrize('mode', ['dng', 'sraw'])
def test_removed_card_is_not_used_again(recorder, mode):
    assert subprocess.run([str(recorder), 'card removed', mode], stdout=subprocess.PIPE).returncode == 0


@pytest.mark.parametrize('mode', ['dng', 'sraw'])
def test_no_sound_file_without_a_picture(recorder, mode):
    assert subprocess.run([str(recorder), 'full from the start', mode], stdout=subprocess.PIPE, check=True).stdout == b''
