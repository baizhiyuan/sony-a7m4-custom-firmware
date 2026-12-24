"""Writes to the USB drive (native/usb-ssd-recording/media_common_hook.c) while the drive does not answer for a while.
The camera source runs on the PC with a pretend kernel and drive; all data is made up."""
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

NATIVE = Path(__file__).resolve().parents[1] / 'native/usb-ssd-recording'
COMPILER = shutil.which('cc')
PROGRAM = r'''
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "camera.c"

#define CHECK(x) do { if (!(x)) { printf("line %d: %s\n", __LINE__, #x); return 1; } } while (0)
#define WRITE_BYTES (4u << 20)
#define WRITES 8

/* The kernel and the drive. A request takes its data from the caller's memory when it finishes, as the real drive does. */
static struct { uint64_t data, from, bytes; int64_t to, ready_ms; enum { FREE, RUNNING, FINISHED } state; } request[128];
static int64_t clock_ms, busy_until_ms;
static uint8_t drive[WRITES * WRITE_BYTES];

static int running(void) {
    int count = 0;
    for (int i = 0; i < 128; i++) count += request[i].state == RUNNING;
    return count;
}
static long submit(usb_iocb_t **list, long count) {
    for (long n = 0; n < count; n++) {
        int i = 0;
        while (request[i].state != FREE) i++;
        request[i].data = list[n]->aio_data; request[i].from = list[n]->aio_buf; request[i].bytes = list[n]->aio_nbytes;
        request[i].to = list[n]->aio_offset; request[i].ready_ms = clock_ms + 3 * (n + 1); request[i].state = RUNNING;
    }
    return count;
}
static long wait_for(long least, long most, usb_io_event_t *event, const usb_timespec_t *limit) {
    int64_t end = clock_ms + limit->tv_nsec / 1000000;
    for (long found = 0;; clock_ms++) {
        for (int i = 0; i < 128 && clock_ms >= busy_until_ms; i++) {
            if (request[i].state == RUNNING && request[i].ready_ms <= clock_ms) {
                memcpy(drive + request[i].to, (void *)request[i].from, request[i].bytes);
                request[i].state = FINISHED;
            }
        }
        for (int i = 0; i < 128 && found < most; i++) {
            if (request[i].state == FINISHED) {
                event[found].data = request[i].data; event[found].res = (int64_t)request[i].bytes;
                request[i].state = FREE; found++;
            }
        }
        if (found >= least || clock_ms >= end) return found;
    }
}
long raw_syscall4(long nr, long a, long b, long c, long d) {
    return nr == SYS_io_submit ? submit((usb_iocb_t **)c, b) : 0;
}
long raw_syscall6(long nr, long a, long b, long c, long d, long e, long f) {
    return nr == SYS_io_getevents ? wait_for(b, c, (usb_io_event_t *)d, (const usb_timespec_t *)e) : 0;
}

void mcmn_drv_default_updatestatus(void *devctrl, uint32_t a1) { (void)devctrl; (void)a1; }

static usb_ssd_state_t service = { USB_SSD_STATE_MAGIC, USB_SSD_STATE_VERSION };
static uint8_t device[0x1000], root[0x400];
static uint8_t *memory;

static uint32_t save(int number, char content) {
    usb_iovec_t part = { memory, WRITE_BYTES };
    memset(memory, content, WRITE_BYTES);
    return usb_cmn_writev(device, &part, 1, (uint64_t)number * WRITE_BYTES / 512u, WRITE_BYTES / 512u);
}
static int is_saved(int number, char content) {
    for (uint32_t i = 0; i < WRITE_BYTES; i++) if (drive[number * WRITE_BYTES + i] != (uint8_t)content) return 0;
    return 1;
}
static void stall(void) {
    busy_until_ms = clock_ms + 2000;
}

int main(int argc, char **argv) {
    service.enabled = service.media_online = service.target_rm_index = service.cc_lane = 1;
    g_state = &service;
    g_usb_aio_ctx[1] = 1;
    *(uint8_t **)(device + 0x80) = root; *(uint32_t *)(root + 0x244) = 1;                  /* card slot */
    *(int32_t *)(device + 0x98) = 5; *(uint64_t *)(device + 0xb0) = 512;                   /* open file, bytes per sector */
    if (posix_memalign((void **)&memory, 4096, WRITE_BYTES)) return 2;
    int raw = strcmp(argv[1], "raw") == 0;

    CHECK(save(0, 'a') == MCMN_OK && running() == 0 && is_saved(0, 'a'));
    stall();
    CHECK(save(1, 'b') == MCMN_ERR_IO && running() == 4);                                  /* given up after 1.5 s */
    clock_ms = busy_until_ms;
    if (raw) {
        *(uint32_t *)(device + 0x67c) = 1;                                                 /* RAW recording: writes run in the background */
        CHECK(usb_cmn_dng_pin_ctl(1, memory, WRITE_BYTES) == 0);
        CHECK(save(2, 'c') == MCMN_OK);
        CHECK(usb_cmn_dng_wait_buf(1, memory, WRITE_BYTES) == 0 && running() == 0 && is_saved(2, 'c'));
        return 0;
    }
    for (int number = 2; number < WRITES; number++) {
        CHECK(save(number, 'a' + number) == MCMN_OK);
        CHECK(running() == 0 && is_saved(number, 'a' + number));                           /* the caller may use its memory again now */
    }
    return 0;
}
'''

pytestmark = pytest.mark.skipif(
    not (COMPILER and sys.platform == 'linux' and platform.machine() == 'x86_64'),
    reason='needs a C compiler on x86-64 Linux')


@pytest.fixture(scope='module')
def camera(tmp_path_factory):
    folder = tmp_path_factory.mktemp('camera')
    source = (NATIVE / 'media_common_hook.c').read_text(encoding='utf-8')
    source = re.sub(r'static inline long (raw_syscall\d)\(([^)]*)\)\n\{.*?\n\}\n', r'long \1(\2);\n', source, flags=re.S)
    (folder / 'camera.c').write_text(source[:source.index('/* Fixed-offset .text.upin_abi')], encoding='utf-8')  # ARM code follows
    (folder / 'program.c').write_text(PROGRAM, encoding='utf-8')
    subprocess.run([COMPILER, '-std=gnu11', '-O1', '-w', '-ffunction-sections', '-Wl,--gc-sections,--unresolved-symbols=ignore-all',
                    f'-I{NATIVE}', str(folder / 'program.c'), '-o', str(folder / 'camera')], check=True)
    return folder / 'camera'


@pytest.mark.parametrize('kind', ['movie', 'raw'])
def test_writes_after_the_drive_did_not_answer_are_complete(camera, kind):
    result = subprocess.run([str(camera), kind], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
