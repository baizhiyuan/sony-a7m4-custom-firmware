"""Switching the camera off during a RAW recording, and the USB SSD menu during a RAW recording.
The camera sources run on the PC with a pretend clock, recording thread and USB SSD service."""
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

NATIVE = Path(__file__).resolve().parents[1] / 'native'
COMPILER = shutil.which('cc')
COMMON = '''
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
extern char events[200];
extern int now_ms;
void event(const char *text);
void time_passes(int ms);           /* what the other threads do meanwhile */
void start_recording(int ms_left);  /* the frames in memory need this time after a stop request */
void stop_recording(void);
void service_works(void);
void raw_code_at_power_off(void);   /* Sony's sequence comes here before the camera processor goes off */
'''
RAW = COMMON + '''
static void cdng_sleep_ns(long ns);
#include "cdng_ap_bridge.c"
static int ms_to_write;
static void cdng_sleep_ns(long ns) { time_passes(ns / 1000000 ? ns / 1000000 : 1); }
void cdng_audio_request_stop(void) {}
void cdng_audio_ring_free(void) {}
void cdng_gyro_ring_free(void) {}
void start_recording(int ms_left) { cdng_rec_stop_req = 0; cdng_rec_active = cdng_rec_thread_alive = 1; ms_to_write = ms_left; }
void stop_recording(void) { cdng_rec_stop_req = 1; time_passes(ms_to_write + 1); }
void raw_code_at_power_off(void) { ap_cdng_on_power_on(); }
void time_passes(int ms) {
    for (; ms > 0; ms--) {
        now_ms++;
        service_works();
        int cut_off = cdng_suspended || cdng_wring_abort;  /* the recording thread drops the frames in memory */
        if (!cdng_rec_thread_alive || (!cut_off && (!cdng_rec_stop_req || ms_to_write-- > 0))) continue;
        event(cut_off ? "recording cut off" : "recording complete");
        cdng_rec_active = cdng_rec_thread_alive = 0;
    }
}
'''
USB = COMMON + '''
#include "usb_ssd_ap.c"
char events[200];
int now_ms;
static usb_ssd_state_t service = { USB_SSD_STATE_MAGIC, USB_SSD_STATE_VERSION };
void event(const char *text) { strcat(strcat(events, *events ? ", " : ""), text); }
void service_works(void) {
    if (service.cmd_ack_seq == service.cmd_seq) return;
    event(service.cmd_op == USB_SSD_CMD_SUSPEND ? "SSD off" : service.cmd_op == USB_SSD_CMD_SET_SLOT ? "slot changed" : "SSD ejected");
    service.cmd_ack_seq = service.cmd_seq;
}
long raw_syscall4(long nr, long a, long b, long c, long d) {
    if (nr == SYS_nanosleep) time_passes(((usb_timespec_t *)a)->tv_nsec / 1000000);
    return 0;
}
long raw_syscall6(long nr, long a, long b, long c, long d, long e, long f) { return -1; }
void stock_sequence_power_off_run(void *self) { event("Sony"); raw_code_at_power_off(); }

int main(int argc, char **argv) {
    g_state = &service;
    service.enabled = service.media_online = strcmp(argv[2], "card") != 0;
    if (!strcmp(argv[1], "menu")) {
        start_recording(0);
        if (strcmp(argv[2], "recording")) { stop_recording(); *events = 0; }
        printf("%d%d:", usb_menu_045d_disabled(), usb_menu_045c_disabled());
        usb_menu_045d_set(0); time_passes(1); usb_menu_045d_commit(0xd6c); time_passes(1);
        usb_menu_045c_set(1); time_passes(1); usb_menu_045c_commit(0xd66); time_passes(1);
    } else {
        if (atoi(argv[1])) start_recording(atoi(argv[1]));
        usb_power_off_run_hook(0);
        printf("%d ms:", now_ms / 100 * 100);
    }
    printf("%s", events);
    return 0;
}
'''

pytestmark = pytest.mark.skipif(
    not (COMPILER and sys.platform == 'linux' and platform.machine() == 'x86_64'),
    reason='needs a C compiler on x86-64 Linux')


def without_assembly(source):
    """The camera source without its ARM instructions (system calls, memory barriers); the tests do not need them."""
    source = re.sub(r'__asm__\s+volatile\s*\((?:[^()"]|"[^"]*"|\([^()]*\))*\)\s*;', ';', source)
    return re.sub(r'(register\s+[\w\s]*\w+)\s+__asm__\("\w+"\)', r'\1', source)


@pytest.fixture(scope='module')
def camera(tmp_path_factory):
    folder = tmp_path_factory.mktemp('camera')
    source = without_assembly((NATIVE / 'cinemadng-raw-video/cdng_ap_bridge.c').read_text(encoding='utf-8'))
    source = source.replace('static void cdng_sleep_ns(', 'static void cdng_sleep_ns_on_the_camera(')
    (folder / 'cdng_ap_bridge.c').write_text(source, encoding='utf-8')
    source = (NATIVE / 'usb-ssd-recording/usb_ssd_ap.c').read_text(encoding='utf-8')
    source = re.sub(r'static inline long (raw_syscall\d)\(([^)]*)\)\n\{.*?\n\}\n', r'long \1(\2);\n', source, flags=re.S)
    (folder / 'usb_ssd_ap.c').write_text(without_assembly(source), encoding='utf-8')
    (folder / 'raw.c').write_text(RAW, encoding='utf-8')
    (folder / 'usb.c').write_text(USB, encoding='utf-8')
    subprocess.run([COMPILER, '-std=gnu11', '-O1', '-w', '-ffunction-sections', '-fdata-sections',
                    '-Wl,--gc-sections,--unresolved-symbols=ignore-all', f'-I{folder}', f'-I{NATIVE / "cinemadng-raw-video"}',
                    f'-I{NATIVE / "usb-ssd-recording"}', str(folder / 'raw.c'), str(folder / 'usb.c'), '-o', str(folder / 'camera')], check=True)

    def run(*arguments):
        return subprocess.run([str(folder / 'camera'), *arguments], capture_output=True, text=True, timeout=20, check=True).stdout
    return run


@pytest.mark.parametrize('media, events', [
    ('card', 'recording complete, Sony'),
    ('SSD', 'recording complete, SSD off, Sony'),
])
def test_recording_is_completed_before_the_media_go_off(camera, media, events):
    assert camera('700', media) == f'700 ms:{events}'


def test_power_off_does_not_wait_for_ever(camera):
    assert camera('60000', 'SSD') == '2000 ms:SSD off, Sony, recording cut off'


@pytest.mark.parametrize('media, events', [('card', 'Sony'), ('SSD', 'SSD off, Sony')])
def test_power_off_without_a_recording_is_not_delayed(camera, media, events):
    assert camera('0', media) == f'0 ms:{events}'


def test_usb_menu_is_locked_while_recording(camera):
    assert camera('menu', 'recording') == '11:'
    assert camera('menu', 'afterwards') == '00:SSD ejected, SSD ejected, slot changed, slot changed'
