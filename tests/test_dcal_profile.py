"""Offline tests of the LCD calibration: an imported profile survives the switches on the screen and a damaged file on the card."""
import ctypes as C
import importlib.util
import os
from pathlib import Path
import shutil
import struct
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "native/display-color-calibration"
ENABLE, MATRIX, GAMMA, GAIN, BYPASS = 0x01, 0x02, 0x08, 0x10, 0x20
SATURATION = 2
D65 = 1
REQUEST = 0x31514344  # DCAL_REQ_MAGIC in dcal_common.h
PHOTO, SWITCH, BACK = (320, 200), (200, 20), (50, 20)

spec = importlib.util.spec_from_file_location("dcal_calibrate", SOURCE / "dcal_calibrate.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)


@pytest.fixture(scope="session")
def program(tmp_path_factory):
    compiler = next((c for c in ("cc", "gcc", "clang") if shutil.which(c)), None)
    if compiler is None or os.name == "nt":
        pytest.skip("needs a C compiler and POSIX file functions")
    out = tmp_path_factory.mktemp("dcal") / "camera.so"
    subprocess.run([compiler, "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror", "-shared", "-fPIC", "-I", str(ROOT / "native/open-gate/src/ap"),
                    str(ROOT / "tests/native/dcal_profile_host.c"), "-o", str(out)], check=True)
    return out


def measured(red=250):
    """A profile as `dcal_calibrate.py fit-xyz` makes it. The eight sliders cannot express its matrix and curves."""
    curve = [1024 + 3 * i for i in range(49)]
    return dict(flags=ENABLE | MATRIX | GAMMA | GAIN, gain_q8=[red, 256, 230], mtx2=[540, -20, -8, 6, 500, 6, -2, -30, 544], gamma=[curve, curve[::-1], curve])


def used(profile):
    """Only the parts of a profile that its flags switch on."""
    parts = dict(gain_q8=GAIN, mtx2=MATRIX, gamma=GAMMA)
    return dict(flags=profile["flags"], **{name: profile[name] for name, flag in parts.items() if profile["flags"] & flag})


def as_file(profile, **options):
    return tool.pack_dcal_file(profile, tool.default_profile(), **options)


class Camera:
    """The stand-in camera of dcal_profile_host.c."""

    def __init__(self, program, folder):
        self.program, self.folder, self.starts = program, folder, 0
        for name in ("setting", "tmp_wbshd", "A/PRIVATE/DCAL", "B/PRIVATE/DCAL"):
            (folder / name).mkdir(parents=True)
        self.card, self.setting = folder / "A/PRIVATE/DCAL/dcal.bin", folder / "setting/dcal.bin"
        self.start()

    def start(self):
        """A cold start. Each copy of the program gets its own fresh memory."""
        self.starts += 1
        copy = shutil.copy(self.program, self.folder / f"camera{self.starts}.so")
        self.lib = C.CDLL(str(copy))
        self.lib.host_boot(str(self.folder).encode())
        self.wait(1)

    def wait(self, seconds):
        self.lib.host_wait(int(seconds * 50))

    def insert(self, content):
        self.card.write_bytes(content)
        self.wait(4)

    def use(self, profile):
        self.insert(as_file(profile))
        assert not self.card.exists() and self.processor() == profile
        return profile

    def processor(self):
        """What the camera processor uses for the screen."""
        raw = C.create_string_buffer(340)
        self.lib.host_cp(raw)
        flags, *rest = struct.unpack_from("<I3H9h147H", raw)
        return dict(flags=flags, gain_q8=rest[:3], mtx2=rest[3:12], gamma=[rest[12 + 49 * c:61 + 49 * c] for c in range(3)])

    def stored(self):
        """What the camera loads at the next start."""
        profile = tool.unpack_dcal_file(self.setting.read_bytes())["lcd"]
        profile.pop("name")
        return profile

    def open_screen(self):
        self.lib.host_open()
        self.wait(0.1)

    def press(self, place):
        self.lib.host_touch(*place)
        self.wait(0.1)

    def let_go(self):
        self.lib.host_release()
        self.wait(0.1)

    def tap(self, place):
        self.press(place)
        self.let_go()


@pytest.fixture
def camera(program, tmp_path):
    return Camera(program, tmp_path)


# --- The switches of the calibration screen ------------------------------------------------------------------------
def test_holding_the_photo_shows_the_original_colours_and_letting_go_the_imported_profile(camera):
    profile = camera.use(measured())
    camera.open_screen()
    camera.press(PHOTO)
    assert camera.processor()["flags"] & BYPASS
    camera.let_go()
    assert camera.processor() == profile


def test_switching_off_and_on_again_stores_the_imported_profile_unchanged(camera):
    profile = camera.use(measured())
    camera.open_screen()
    camera.tap(SWITCH)
    assert camera.processor()["flags"] & BYPASS
    camera.tap(SWITCH)
    camera.tap(BACK)
    assert camera.processor() == profile
    assert camera.stored() == profile


def test_an_imported_profile_stays_switched_off_after_a_restart_and_can_be_switched_on_again(camera):
    profile = camera.use(measured())
    camera.open_screen()
    camera.tap(SWITCH)
    camera.tap(BACK)
    camera.start()
    assert camera.processor()["flags"] & BYPASS
    camera.open_screen()
    assert camera.lib.host_switched_off() == 1
    camera.tap(SWITCH)
    assert camera.processor() == profile


def test_a_profile_that_was_built_as_disabled_can_be_switched_on(camera):
    profile = measured()
    camera.insert(as_file(profile, master_enable=0))
    assert camera.processor()["flags"] == 0
    camera.open_screen()
    assert camera.lib.host_switched_off() == 1
    camera.tap(PHOTO)
    assert camera.processor()["flags"] in (0, profile["flags"] | BYPASS), "comparing must not switch it on"
    camera.tap(SWITCH)
    assert camera.processor() == profile
    camera.tap(BACK)
    camera.start()
    assert camera.processor() == profile, "after a restart"


@pytest.mark.parametrize("change", [lambda lib: lib.host_adjust(SATURATION, 5), lambda lib: lib.host_preset(D65)], ids=["slider", "preset"])
def test_a_slider_or_preset_replaces_the_whole_imported_profile(camera, change):
    old = camera.use(measured(red=251))  # the red slider can only show 250 or 252
    camera.open_screen()
    change(camera.lib)
    camera.wait(0.1)
    shown = used(camera.processor())
    assert all(shown.get(part) != old[part] for part in ("gain_q8", "mtx2", "gamma"))
    camera.lib.host_sleep_and_wake()
    camera.wait(1)
    assert used(camera.processor()) == shown, "after sleep"
    camera.tap(BACK)
    assert used(camera.stored()) == shown


def test_the_screen_knows_that_a_profile_from_the_sliders_is_not_an_imported_one(camera):
    camera.open_screen()
    camera.lib.host_adjust(SATURATION, 5)
    camera.tap(BACK)
    from_sliders = camera.setting.read_bytes()
    camera.use(measured())
    camera.open_screen()
    camera.tap(BACK)

    camera.insert(from_sliders)
    camera.open_screen()
    camera.tap(SWITCH)
    camera.tap(BACK)
    camera.start()
    camera.open_screen()
    assert camera.lib.host_switched_off() == 1 and camera.lib.host_value(SATURATION) == 5


def test_reset_forgets_the_imported_profile(camera):
    camera.use(measured())
    camera.open_screen()
    camera.lib.host_reset()
    camera.wait(0.1)
    camera.tap(PHOTO)
    assert camera.processor()["flags"] == 0 and not camera.setting.exists()


# --- Files on the memory card --------------------------------------------------------------------------------------
DAMAGED = {
    "one byte changed": lambda good: good[:100] + bytes([good[100] ^ 1]) + good[101:],
    "wrong checksum": lambda good: good[:12] + bytes(4) + good[16:],
    "text file": lambda good: b"This is not a calibration.\n" * 27,
    "longer text file": lambda good: b"This is not a calibration.\n" * 900,
    "cut off": lambda good: good[:400],
}


@pytest.mark.parametrize("kind", DAMAGED)
def test_a_damaged_file_on_the_card_changes_nothing(camera, kind):
    profile = camera.use(measured())
    camera.insert(DAMAGED[kind](as_file(measured(red=128))))
    assert camera.processor() == profile and camera.stored() == profile

    camera.lib.host_sleep_and_wake()
    camera.wait(1)
    assert camera.processor() == profile, "after sleep"

    camera.open_screen()
    camera.tap(PHOTO)
    assert camera.processor() == profile, "after comparing"


def test_a_new_profile_is_used_only_after_the_camera_processor_accepted_it(camera):
    old, new = camera.use(measured()), measured(red=200)
    camera.lib.host_cp_answers(0)
    camera.insert(as_file(new))
    assert camera.card.exists() and camera.processor() == old

    camera.lib.host_cp_answers(1)
    camera.lib.host_sleep_and_wake()
    camera.wait(0.5)
    assert camera.processor() == old, "until the next try"
    camera.wait(4)
    assert not camera.card.exists()
    assert camera.processor() == new and camera.stored() == new


def compare(camera):
    camera.tap(PHOTO)


def off_and_on(camera):
    camera.tap(SWITCH)
    camera.tap(SWITCH)


@pytest.mark.parametrize("action", [compare, off_and_on])
def test_a_file_that_arrives_while_the_screen_is_open_is_imported_after_it_closes(camera, action):
    camera.use(measured())
    new = measured(red=200)
    camera.open_screen()
    camera.insert(as_file(new))
    action(camera)
    camera.tap(BACK)
    camera.wait(4)
    assert not camera.card.exists() and camera.processor() == new and camera.stored() == new

    camera.lib.host_sleep_and_wake()
    camera.wait(1)
    assert camera.processor() == new, "after sleep"


@pytest.mark.parametrize("action", [compare, off_and_on])
def test_a_reset_file_that_arrives_while_the_screen_is_open_works_after_it_closes(camera, action):
    camera.use(measured())
    camera.open_screen()
    marker = camera.card.with_name("dcal_reset.txt")
    marker.write_bytes(b"")
    camera.wait(4)
    action(camera)
    camera.tap(BACK)
    camera.wait(4)
    assert not marker.exists() and not camera.setting.exists() and camera.processor()["flags"] == 0

    camera.lib.host_sleep_and_wake()
    camera.wait(1)
    assert camera.processor()["flags"] == 0, "after sleep"


# --- The tool on the computer --------------------------------------------------------------------------------------
def test_a_profile_saved_with_the_tool_is_used_after_sleep(camera):
    camera.use(measured())
    new = measured(red=200)
    (camera.folder / "tmp_wbshd/dcal_save.bin").write_bytes(as_file(new))
    (camera.folder / "tmp_wbshd/dcal.req").write_bytes(struct.pack("<6I", REQUEST, 1, 1, 0, tool.DCAL_AP_SAVE_TMP_SETTING, 0))
    camera.wait(0.1)
    assert camera.processor() == new and camera.stored() == new

    camera.lib.host_sleep_and_wake()
    camera.wait(1)
    assert camera.processor() == new
