"""Sony pauses the power-save timer (1 minute by default) while it records a movie. RAW recording has to do the same."""
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / 'native/cinemadng-raw-video'
SOURCES = ('cdng_ap_bridge.c', 'cdng_audio.c', 'cdng_gyro.c', 'cdng_format.c')
COMPILER = shutil.which('cc')
NEVER_REACHED = ('fsys_open_plt', 'fsys_write_plt', 'fsys_seek_plt', 'fsys_close_plt', 'fsys_remove_plt', 'cdng_memcpy_nt_neon', 'dlclose_plt',
                 'cdng_pack_b2r_u16_crop_to_12bit_neon', 'osal_dynamic_id', 'osal_valloc_msg_wait', 'osal_set_msg_src',
                 'osal_snd_msg', 'osal_rcv_msg_tmo', 'osal_free_msg')

# The real recording thread on a pretend camera. The event happens while the thread waits for the fifth picture.
PROGRAM = '''
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "cdng_ap_bridge.c"
static const char *event; static int looks, pauses;
static int is(const char *name) { return !strcmp(event, name); }
void native_power_save_timer_stop(const uint32_t *who, uint32_t *error) {
    *error = 0; pauses++;
    printf("pause %u%s\\n", *who, cdng_rec_active ? " too late" : "");
}
void native_power_save_timer_start(const uint32_t *who, uint32_t *error) {
    *error = 0; pauses--;
    printf("resume %u%s\\n", *who, cdng_rec_active || cdng_writer_created ? " too early" : cdng_rec_thread_alive ? "" : " too late");
}
const volatile uint32_t g_still_movie_switch = 1, g_direct_rec = 1;
const volatile uint32_t *native_ntsc_get(void) { return &g_direct_rec; }
int32_t fsys_mkdir_plt(const char *p) { (void)p; return 0; }
int og_live_movie_active(void) {
    if (!looks++) printf("recording%s\\n", pauses == 1 ? "" : " without a pause");
    if (looks == 5 && is("stopped")) cdng_rec_stop_req = 1;
    if (looks == 5 && is("switched off")) cdng_suspended = 1;
    return looks < 5 || !is("left movie mode");
}
int32_t fsys_get_drive_letter_plt(const char *p) { (void)p; return is("no card") || (looks >= 5 && is("card removed")) ? 0 : 'A'; }
uintptr_t previous_cp_movie_format(uintptr_t d, const void *in, uintptr_t n, uintptr_t cmd, void *out, uintptr_t m) {
    (void)d; (void)n; (void)cmd; (void)m;
    if (is("no answer from the image processor")) return 0;
    cdng_wr32(out, 0x40000001u); memcpy((uint8_t *)out + 4, (const uint8_t *)in + 4, 4); cdng_wr32((uint8_t *)out + 8, CDNG_IPC_OK);
    return 0;
}
void *dlsym_plt(void *h, const char *name) {
    (void)h;
    return !strcmp(name, "pthread_create") ? (void *)pthread_create : !strcmp(name, "pthread_join") ? (void *)pthread_join : 0;
}
int main(int argc, char **argv) {
    static uint8_t memory[CDNG_DMA_CTRL_BYTES];
    (void)argc; event = argv[1]; cdng_cp_ready = cdng_menu_enabled = 1;
    cdng_cfg_defaults(&cdng_cfg);
    for (int clip = 0; clip < 2; clip++) {
        if (!is("no memory")) { cdng_dma_va = memory; cdng_ap_phys = cdng_pcidma_fd = 1; cdng_dma_map_bytes = sizeof memory; }
        looks = 0; cdng_suspended = cdng_rec_stop_req = 0; cdng_rec_thread_alive = 1;
        cdng_rec_worker_thread(0);
        printf("finished%s\\n", pauses ? " and still paused" : "");
    }
    return 0;
}
'''

pytestmark = pytest.mark.skipif(
    not (COMPILER and sys.platform == 'linux' and platform.machine() == 'x86_64'),
    reason='needs a C compiler on x86-64 Linux')


def prepared(source):
    """The camera sources without their ARM instructions. Only one system call matters here: the request for memory."""
    source = re.sub(r'__asm__\s+volatile\s*\("svc #0"[^;]*"r"\(x5\)[^;]*;', 'x0 = (long)calloc(1, (size_t)x1);', source)
    source = re.sub(r'__asm__\s+volatile\s*\((?:[^()"]|"[^"]*"|\([^()]*\))*\)\s*;', ';', source)
    return '#include <stdlib.h>\n' + re.sub(r'(register\s+[\w\s]*\w+)\s+__asm__\("\w+"\)', r'\1', source)


@pytest.fixture(scope='module')
def camera(tmp_path_factory):
    folder = tmp_path_factory.mktemp('camera')
    for name in SOURCES:
        (folder / name).write_text(prepared((NATIVE / name).read_text(encoding='utf-8')), encoding='utf-8')
    (folder / 'program.c').write_text(PROGRAM, encoding='utf-8')
    (folder / 'rest.c').write_text(''.join(f'long {name}() {{ return -1; }}\n' for name in NEVER_REACHED), encoding='utf-8')
    subprocess.run([COMPILER, '-std=gnu11', '-O1', '-w', '-pthread', '-ffunction-sections', '-fdata-sections', '-Wl,--gc-sections',
                    f'-I{folder}', f'-I{NATIVE}', *(str(folder / name) for name in ('program.c', 'rest.c', *SOURCES[1:])),
                    '-o', str(folder / 'camera')], check=True)
    return folder / 'camera'


def record_twice(camera, event):
    output = subprocess.run([str(camera), event], stdout=subprocess.PIPE, check=True, timeout=60, universal_newlines=True).stdout
    return output.splitlines()


@pytest.mark.parametrize('event', ['stopped', 'switched off', 'card removed', 'left movie mode', 'no pictures'])
def test_timer_is_paused_while_recording(camera, event):
    """The number 1 belongs to RAW recording. Sony's functions use 0, e.g. to start the timer again when its length is changed in the menu."""
    assert record_twice(camera, event) == ['pause 1', 'recording', 'resume 1', 'finished'] * 2


@pytest.mark.parametrize('event', ['no card', 'no memory', 'no answer from the image processor'])
def test_failed_start_does_not_leave_the_timer_paused(camera, event):
    assert record_twice(camera, event) == ['pause 1', 'resume 1', 'finished'] * 2
