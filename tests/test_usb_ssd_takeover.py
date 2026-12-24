"""A USB drive takes the place of the memory card in its slot. For the camera that is the same as pulling the card out,
so the drive has to wait until nothing is written to the card any more.
The service (native/usb-ssd-recording/usb_ssd_daemon.c) runs here on the PC in a folder that stands for the camera."""
import mmap
import platform
import re
import shutil
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest

NATIVE = Path(__file__).resolve().parents[1] / 'native/usb-ssd-recording'
COMPILER = shutil.which('cc')
OTHER, SLOT_2, SLOT_1 = 0, 1, 2                              # /nondev/rm1, rm2, rm3 (usb_ssd_slot_to_rm_index)
WAITING, READY, EJECTING, EJECTED = 1, 3, 4, 5               # usb_ssd_state_e
TARGET_SLOT, USB_STATE, MEDIA_ONLINE, FLAGS, SPEED = 0x11, 0x13, 0x14, 0x17, 0x1C            # usb_ssd_state_t
LAST_ERRNO, OPEN_COUNT, RECORDING, CARD_WRITES = 0x2C, 0xB8, 0xBC, 0xD8
HW_DISCONNECTED = 1

pytestmark = pytest.mark.skipif(sys.platform != 'linux' or not COMPILER, reason='needs a C compiler on Linux')


@pytest.fixture(scope='module')
def program(tmp_path_factory):
    path = tmp_path_factory.mktemp('service') / 'usb_ssd_daemon'
    subprocess.run([COMPILER, '-std=gnu11', '-O1', '-w', str(NATIVE / 'usb_ssd_daemon.c'), '-o', str(path)], check=True)
    return path


class Camera:
    def __init__(self, program, root):
        self.program, self.root = program, root
        for folder in ('setting', 'tmp_wbshd', 'mock', 'sys/bus/platform/devices', 'sys/bus/usb/devices',
                       'sys/devices/platform/soc/f1080000.usbs/f10c0000.usb/power', 'sys/devices/platform/soc/f1080000.usbs/power'):
            (root / folder).mkdir(parents=True)
        self.plug(False)
        self.service = subprocess.Popen([program, '--mock-root', root, 'daemon'], stderr=subprocess.DEVNULL)

    def switch_on(self):
        shared = self.root / 'tmp_wbshd/usb_ssd_state.bin'
        self.wait_for(lambda: shared.exists() and shared.stat().st_size == 512)
        with shared.open('r+b') as file:
            self.memory = mmap.mmap(file.fileno(), 512)
        self.command('enable')

    def put(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def plug(self, plugged=True):
        disk = self.root / 'sys/block/sda'
        if plugged:
            self.put('dev/sda', '')
            self.put('sys/block/sda/size', '1953525168\n')
            self.put('mock/beets_cc', 'CC1\n')
        elif disk.exists():
            shutil.rmtree(disk)
        self.put('proc/udm/fusb', f'readouts:\n  vbus[USB_OTG_VBUS_PORT1] ={int(plugged)}\nextcon drd=0(host=1)\n'
                                  'extcon typec orientation=0(flipped=1)\nextcon typec ss_operation=1(enable=1)\n')

    def command(self, *words):
        subprocess.run([self.program, '--mock-root', self.root, *words], check=True, stdout=subprocess.DEVNULL)

    def write_card(self, card):
        number, = struct.unpack_from('<I', self.memory, CARD_WRITES + 4 * card)
        struct.pack_into('<I', self.memory, CARD_WRITES + 4 * card, number + 1)

    def record(self, running):
        struct.pack_into('<I', self.memory, RECORDING, int(running))

    def set_speed(self, mbps):
        self.put('sys/bus/usb/devices/1-1/idVendor', '0bda\n')
        self.put('sys/bus/usb/devices/1-1/speed', f'{mbps}\n')

    def speed(self):
        return struct.unpack_from('<I', self.memory, SPEED)[0]

    def drive_is_in_use(self):
        return self.memory[MEDIA_ONLINE] == 1

    def wait_for(self, condition, seconds=10, pause=0.01):
        end = time.monotonic() + seconds
        while not condition():
            assert time.monotonic() < end, 'nothing happened'
            if pause:
                time.sleep(pause)

    def write_for(self, seconds, card):
        """Keep the card busy and tell whether the drive replaced it meanwhile. Photos follow each other with pauses."""
        end = time.monotonic() + seconds
        while time.monotonic() < end and not self.drive_is_in_use():
            self.write_card(card)
            time.sleep(0.25)
        return self.drive_is_in_use()


@pytest.fixture
def camera(program, tmp_path):
    camera = Camera(program, tmp_path)
    try:
        camera.switch_on()
        yield camera
    finally:
        camera.service.kill()
        camera.service.wait(10)


def test_drive_replaces_an_idle_card(camera):
    camera.plug()
    camera.wait_for(camera.drive_is_in_use)
    assert camera.memory[USB_STATE] == READY


@pytest.mark.parametrize('slot, card', [('1', SLOT_1), ('2', SLOT_2)])
def test_drive_waits_while_the_card_is_written(camera, slot, card):
    camera.command('slot', slot)
    camera.write_card(card)
    camera.plug()
    assert not camera.write_for(1, card)
    assert camera.memory[USB_STATE] == READY                 # found, but the card is still in use
    camera.wait_for(camera.drive_is_in_use)


def test_drive_waits_for_the_end_of_a_recording_that_writes_rarely(camera):
    """Slow motion at one picture per second leaves long pauses between two writes."""
    camera.record(True)
    camera.write_card(SLOT_1)
    camera.plug()
    camera.wait_for(lambda: camera.memory[USB_STATE] == READY)
    time.sleep(1)
    assert not camera.drive_is_in_use()
    camera.record(False)
    camera.wait_for(camera.drive_is_in_use)


def test_drive_waits_until_a_new_recording_shows_its_card(camera):
    """The camera reports the start of a recording before it writes the first data."""
    camera.record(True)
    camera.plug()
    camera.wait_for(lambda: camera.memory[USB_STATE] == READY)
    time.sleep(1)
    assert not camera.drive_is_in_use()
    camera.write_card(SLOT_2)
    camera.wait_for(camera.drive_is_in_use)                  # the recording goes to the other slot


def test_photo_taken_before_a_recording_in_the_other_slot_does_not_hold_the_drive_back(camera):
    camera.write_card(SLOT_1)
    time.sleep(1)
    camera.record(True)
    camera.write_card(SLOT_2)
    camera.plug()
    camera.wait_for(camera.drive_is_in_use)


@pytest.mark.parametrize('card', [SLOT_2, OTHER])
def test_recording_elsewhere_does_not_hold_the_drive_back(camera, card):
    camera.record(True)
    camera.write_card(card)
    camera.plug()
    assert camera.write_for(10, card)


def test_drive_waits_for_the_card_of_a_newly_chosen_slot(camera):
    camera.plug()
    camera.wait_for(camera.drive_is_in_use)
    camera.write_card(SLOT_2)
    camera.command('slot', '2')
    assert camera.memory[TARGET_SLOT] == 1
    assert not camera.write_for(1, SLOT_2)
    camera.wait_for(camera.drive_is_in_use)


def test_drive_found_during_a_recording_gets_its_full_speed_before_it_is_used(camera):
    """The second try after a slow USB 2.0 connection is not made while the camera records."""
    camera.set_speed(480)
    camera.record(True)
    camera.write_card(SLOT_1)
    camera.plug()
    camera.wait_for(lambda: camera.memory[USB_STATE] == READY)
    assert camera.speed() == 480
    camera.set_speed(10000)                                  # what the second try will find
    camera.record(False)
    camera.wait_for(camera.drive_is_in_use)
    assert camera.speed() == 10000


def test_waiting_drive_can_be_pulled_or_ejected(camera):
    camera.write_card(SLOT_1)
    camera.plug()
    assert not camera.write_for(0.8, SLOT_1)
    camera.plug(False)
    seen = set()
    def waiting():
        # A RAW recording on the card ends if the slot looks ejected or disconnected. The card is still there.
        seen.add((camera.memory[USB_STATE], camera.memory[FLAGS] & HW_DISCONNECTED))
        return camera.memory[USB_STATE] == WAITING
    camera.wait_for(waiting, pause=0)
    assert not {state for state, _ in seen} & {EJECTING, EJECTED} and not any(gone for _, gone in seen)
    camera.plug()
    assert not camera.write_for(0.8, SLOT_1)
    camera.command('eject')
    assert camera.memory[USB_STATE] == EJECTED and not camera.drive_is_in_use()


def test_card_is_free_again_after_the_drive_was_pulled(camera):
    """RAW recording refuses the slot while the drive counts as disconnected. That has to end when nothing of the drive is open."""
    def disconnected():
        return bool(camera.memory[FLAGS] & HW_DISCONNECTED or struct.unpack_from('<i', camera.memory, LAST_ERRNO)[0])

    for still_open, seconds in ((0, 0.3), (1, 1)):           # a take on the drive gets time to notice, open files are left alone
        camera.plug()
        camera.wait_for(camera.drive_is_in_use)
        camera.memory[OPEN_COUNT] = still_open
        camera.plug(False)
        camera.wait_for(lambda: camera.memory[USB_STATE] == WAITING)
        time.sleep(seconds)
        assert disconnected()
        camera.memory[OPEN_COUNT] = 0
        camera.wait_for(lambda: not disconnected())
        assert camera.memory[USB_STATE] == WAITING and not camera.drive_is_in_use()


PROGRAM = r'''
#include <stdio.h>
#include "camera.c"

static int passed_on;
void orig_accesslog_start(void *entry, uint32_t device, uint64_t lba, uint64_t count, uint32_t kind) {
    passed_on += entry == (void *)1 && lba == 2 && count == 3;
}
int main(void) {
    static usb_ssd_state_t service = { USB_SSD_STATE_MAGIC, USB_SSD_STATE_VERSION };
    /* read, write, flush, write and flush; the same in the background; bits 14 and 15 tell how the memory is aligned */
    static const uint32_t kinds[] = { 0x0000, 0x0001, 0x0002, 0x0003, 0x0080, 0x0081, 0x0082, 0x8000, 0x8001, 0x4000, 0x4001 };
    usb_cmn_accesslog_start_hook((void *)1, 3, 2, 3, 1);                               /* the service does not run yet */
    g_state = &service;
    for (uint32_t device = 1; device <= 3; device++)
        for (uint32_t n = 0; n < device; n++)
            for (unsigned k = 0; k < sizeof(kinds) / sizeof(*kinds); k++)
                usb_cmn_accesslog_start_hook((void *)1, device, 2, 3, kinds[k]);
    usb_cmn_accesslog_start_hook((void *)1, 0, 2, 3, 1);                               /* not a card slot */
    usb_cmn_accesslog_start_hook((void *)1, 4, 2, 3, 1);
    usb_cmn_accesslog_start_hook((void *)1, 0x401, 2, 3, 1);
    usb_cmn_accesslog_start_hook((void *)1, 0xffff, 2, 3, 1);
    unsigned other = 0;
    for (unsigned i = 0; i < sizeof(service.reserved); i++) other |= service.reserved[i];
    printf("%u %u %u %u %d\n", service.card_writes[0], service.card_writes[1], service.card_writes[2], other, passed_on);
    return 0;
}
'''


@pytest.mark.skipif(platform.machine() != 'x86_64', reason='the ARM instructions are cut out for the PC')
def test_driver_counts_the_writes_of_every_card(tmp_path):
    source = (NATIVE / 'media_common_hook.c').read_text(encoding='utf-8')
    source = re.sub(r'static inline long (raw_syscall\d)\(([^)]*)\)\n\{.*?\n\}\n', r'static long \1(\2) { return -1; }\n', source, flags=re.S)
    (tmp_path / 'camera.c').write_text(source[:source.index('/* Fixed-offset .text.upin_abi')], encoding='utf-8')
    (tmp_path / 'program.c').write_text(PROGRAM, encoding='utf-8')
    subprocess.run([COMPILER, '-std=gnu11', '-O1', '-w', '-ffunction-sections', '-Wl,--gc-sections,--unresolved-symbols=ignore-all',
                    f'-I{NATIVE}', str(tmp_path / 'program.c'), '-o', str(tmp_path / 'program')], check=True)
    result = subprocess.run([str(tmp_path / 'program')], check=True, capture_output=True, text=True)
    assert result.stdout.split() == ['5', '10', '15', '0', str(1 + 6 * 11 + 4)]


def test_the_build_connects_the_counter():
    builder = (NATIVE / 'build_usb_ssd_media.py').read_text(encoding='utf-8')
    place, replaced = 0x2907C, '450200b0'                    # "adrp x5, <page>", repeated behind the hook with the same page
    assert (f'(0x{place:X}, bytes.fromhex("{replaced}"), syms["usb_cmn_accesslog_start_hook"], '
            '"mcmn_drv_log_recordaccesslog_start"),') in builder
    word, = struct.unpack('<I', bytes.fromhex(replaced))
    pages = (word >> 5 & 0x7FFFF) << 2 | word >> 29 & 3
    assert f'"stock_accesslog_page": 0x{(place >> 12) + pages << 12:X},' in builder
