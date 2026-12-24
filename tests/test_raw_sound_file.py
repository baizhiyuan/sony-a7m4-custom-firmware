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

# The real writer thread records 20 frames and 2.5 seconds of sound onto a pretend card. Most events happen while frame 10 is written.
PROGRAM = '''
#include <stddef.h>
static int cdng_read_prefix(const char *path, void *buf, size_t len);
#include "cdng_ap_bridge.c"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
void test_add_sound(uint32_t bytes); void test_add_gyro_data(uint32_t bytes);
enum { FRAMES = 20, FRAME = 4096, SOUND = 480000, GYRO = 1000 };
static struct { uint8_t data[1 << 20]; size_t size, pos; int used, closed; } files[FRAMES + 5];
static const char *event; static int present = 1, gone, dead, frames, sound_used_after_removal; static size_t gyro_bytes;
static size_t room = 100u << 20, sound_room = 100u << 20;
static uint8_t usb[24];  /* start of the state file that the USB SSD service keeps up to date */
static void ssd_goes_offline(uint8_t state, uint8_t flags) {
    const uint32_t magic[2] = { CDNG_USB_SSD_STATE_MAGIC, CDNG_USB_SSD_STATE_VER };
    memcpy(usb, magic, 8); usb[0x10] = 1; usb[0x11] = cdng_active_slot & 1u; usb[0x13] = state; usb[0x17] = flags;
}
static int cdng_read_prefix(const char *path, void *buf, size_t len) {
    if (strcmp(path, cdng_usb_state_path) || !usb[0x10]) return 0;
    memcpy(buf, usb, len); return 1;
}
int32_t fsys_get_drive_letter_plt(const char *p) { (void)p; return present ? 'A' : 0; }
int32_t fsys_open_plt(const char *p, void **h, uint32_t mode) {
    int i = strstr(p, ".WAV") ? 0 : strstr(p, ".gcsv") ? 1 : 2; (void)mode;
    while (i > 1 && files[i].used) i++;
    files[i].used = 1; *h = &files[i]; return 0;
}
int32_t fsys_write_plt(void *h, const void *b, uint32_t n) {
    int sound = h == &files[0]; size_t *left = sound ? &sound_room : &room;
    __typeof__(&files[0]) f = h; size_t grow = f->pos + n > f->size ? f->pos + n - f->size : 0;
    if (!sound && n == FRAME && ++frames == 10) {
        if (!strcmp(event, "card full")) room = 0;
        if (!strcmp(event, "full before the first second of sound")) room = sound_room = 0;
        if (!strcmp(event, "card stops working")) { dead = 1; test_add_sound(SOUND); }
        if (strstr(event, "switched off")) cdng_suspended = cdng_wring_abort = 1;
        if (!strcmp(event, "card removed")) present = 0;
        /* The service ejects an SSD also at power-off. As soon as an SSD is offline, Sony's driver refuses every write. */
        if (strstr(event, "SSD being ejected")) ssd_goes_offline(CDNG_USB_SSD_STATE_EJECTING, 0);
        if (!strcmp(event, "SSD unplugged")) ssd_goes_offline(CDNG_USB_SSD_STATE_EJECTING, CDNG_USB_SSD_FLAG_HW_DISCONN);
        if (!strcmp(event, "SSD ejected")) ssd_goes_offline(CDNG_USB_SSD_STATE_EJECTED, 0);
        if (!strcmp(event, "SSD fails")) { ssd_goes_offline(CDNG_USB_SSD_STATE_ERROR, 0); cdng_rec_active = 1; }
        if (!present || usb[0x10]) { gone = 1; test_add_sound(SOUND); }
        if (!strcmp(event, "no room for sound")) { sound_room = 0; test_add_sound(SOUND); }
    }
    if (gone && sound) sound_used_after_removal++;
    if (gone || dead || grow > *left) return -1;
    if (h == &files[1]) gyro_bytes += n;
    memcpy(f->data + f->pos, b, n); f->pos += n; f->size += grow; *left -= grow; return (int32_t)n;
}
int32_t fsys_seek_plt(void *h, int64_t o, int32_t w, uint64_t *out) {
    (void)w; if (gone && h == &files[0]) sound_used_after_removal++;
    ((__typeof__(&files[0]))h)->pos = (size_t)o; if (out) *out = (uint64_t)o; return gone ? -1 : 0;
}
int32_t fsys_close_plt(void *h) { ((__typeof__(&files[0]))h)->closed++; return 0; }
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
    if (!strcmp(event, "first 5 pictures refused")) { room = 0; cdng_wring_head = 5; }  /* 8 would end the recording */
    test_add_sound(strstr(event, "first second of sound") ? SOUND / 5 : SOUND);
    test_add_gyro_data(GYRO);
    cdng_writer_thread(0);
    fprintf(stderr, "%zu", gyro_bytes);
    fwrite(files[0].data, 1, files[0].size, stdout);
    if (sound_used_after_removal) return 3;
    if (usb[0x10] && !cdng_usb_ssd_ejected_for_slot(cdng_active_slot & 1u)) return 6;  /* recording would go on */
    if (files[0].used != files[0].closed) return 4;
    return files[0].used && !files[0].size ? 5 : 0;  /* 5: an empty file stays on the card */
}
'''
GYRO = '''
#include "cdng_gyro.c"
void test_add_gyro_data(uint32_t bytes) {
    static uint8_t ring[CDNG_GYRO_RING_BYTES];
    cdng_gyr_ring_base = ring; cdng_gyr_head = bytes;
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
        source = without_assembly((NATIVE / name).read_text(encoding='utf-8'))
        # PROGRAM supplies the state of the USB SSD through its own version of this function.
        source = source.replace('static int cdng_read_prefix(', 'static int cdng_read_prefix_on_the_camera(')
        (folder / name).write_text(source, encoding='utf-8')
    (folder / 'program.c').write_text(PROGRAM, encoding='utf-8')
    (folder / 'sound.c').write_text(SOUND, encoding='utf-8')
    (folder / 'gyro.c').write_text(GYRO, encoding='utf-8')
    subprocess.run([COMPILER, '-std=gnu11', '-O1', '-w', '-ffunction-sections', '-fdata-sections', '-Wl,--gc-sections',
                    f'-I{folder}', f'-I{NATIVE}',
                    *(str(folder / name) for name in ('program.c', 'sound.c', 'gyro.c', 'cdng_format.c')),
                    '-o', str(folder / 'recorder')], check=True)
    return folder / 'recorder'


def record(recorder, event, mode):
    """Returns the sound file."""
    return subprocess.run([str(recorder), event, mode], capture_output=True, check=True).stdout


def assert_complete(sound, seconds=2.5):
    assert len(sound) == 4096 + seconds * BYTES_PER_SECOND
    riff_bytes, data_bytes = struct.unpack_from('<I', sound, 4)[0], struct.unpack_from('<I', sound, 4092)[0]
    assert (riff_bytes, data_bytes) == (len(sound) - 8, len(sound) - 4096)


@pytest.mark.parametrize('mode', ['dng', 'sraw'])
@pytest.mark.parametrize('event', ['nothing', 'card full', 'switched off', 'no room for sound'])
def test_sound_file_states_its_length(recorder, event, mode):
    assert_complete(record(recorder, event, mode))


@pytest.mark.parametrize('mode', ['dng', 'sraw'])
@pytest.mark.parametrize('event', ['nothing', 'switched off'])
def test_sound_that_is_not_written_yet(recorder, event, mode):
    assert_complete(record(recorder, event + ' in the first second of sound', mode), seconds=0.5)


def test_refused_pictures_do_not_cost_the_sound(recorder):
    assert_complete(record(recorder, 'first 5 pictures refused', 'dng'))


@pytest.mark.parametrize('mode', ['dng', 'sraw'])
@pytest.mark.parametrize('event', ['full from the start', 'full before the first second of sound'])
def test_full_card_gets_no_empty_sound_file(recorder, event, mode):
    assert record(recorder, event, mode) == b''


@pytest.mark.parametrize('mode', ['dng', 'sraw'])
@pytest.mark.parametrize('event', ['card removed', 'card stops working', 'SSD being ejected', 'switched off, SSD being ejected',
                                   'SSD unplugged', 'SSD ejected', 'SSD fails'])
def test_lost_card(recorder, event, mode):
    """The sound file is closed once. After the camera has noticed the removal, nothing is written any more."""
    record(recorder, event, mode)


@pytest.mark.parametrize('mode', ['dng', 'sraw'])
def test_gyro_data_is_written_only_after_a_normal_stop(recorder, mode):
    def gyro_bytes(event):
        return int(subprocess.run([str(recorder), event, mode], capture_output=True, check=True).stderr)
    assert gyro_bytes('nothing') > 1000                      # header and data
    assert gyro_bytes('switched off') == gyro_bytes('card full') == 0
