"""Offline tests of the LCD calibration screen: how it treats Sony's exposure values."""
import ctypes as C
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOST = ROOT / "tests/native/dcal_ui_host.c"
PLAYBACK, LIVE_VIEW = 4, 1
VISIBLE, HIDDEN = 0, 1
MENU_SCREEN = 0x2D4
KEY = dict(menu=0x0201000F, menu_off=0x02010010, up=0x02010000, down=0x02010003, left=0x02010006, right=0x02010009,
           enter=0x0201000C, delete=0x02030000, play=0x02020003, fn=0x02020000, shutter=0x02070000, record=0x02150012,
           power_off=0x020F0005, dial=0x02240000, wheel=0x02050000, wheel_back=0x02050001)


@pytest.fixture(scope="session")
def library(tmp_path_factory):
    compiler = next((c for c in ("cc", "gcc", "clang") if shutil.which(c)), None)
    if compiler is None:
        pytest.skip("no C compiler")
    out = tmp_path_factory.mktemp("dcal") / "screen.so"
    subprocess.run([compiler, "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror", "-shared", "-fPIC", str(HOST), "-o", str(out)], check=True)
    return C.CDLL(str(out))


class Camera:
    """The stand-in camera of dcal_ui_host.c."""

    def __init__(self, lib, mode=LIVE_VIEW, language=25, size=(640, 480), fmt=2):
        self.lib, (self.w, self.h), self.fmt = lib, size, fmt
        self.bytes = self.w * self.h * (4 if fmt == 2 else 2)
        self.bitmaps = [C.create_string_buffer(b"\xa5" * (self.bytes + 64), self.bytes + 64) for _ in range(2)]
        lib.host_start(self.bitmaps[0], self.bitmaps[1], self.w, self.h, fmt, mode, language)

    def start_calibration(self):
        self.key("enter")  # the choice in Sony's menu; from here on the screen knows Sony's screen manager
        self.lib.port_dcal_menu_set_val(0)
        self.lib.host_frame()
        assert self.is_open
        return self

    is_open = property(lambda self: self.lib.host_flag(0) == 1)
    row = property(lambda self: self.lib.host_row_mode())

    def key(self, name):
        self.lib.host_key(KEY[name])

    def frame(self):
        self.lib.host_frame()


@pytest.fixture
def camera(library):
    return lambda **options: Camera(library, **options)


# --- Sony's exposure values, which the camera processor draws above every other layer -------------------------------
def test_live_view_values_are_hidden_while_the_screen_is_open(camera):
    cam = camera().start_calibration()
    assert cam.row == HIDDEN


@pytest.mark.parametrize("way_out", ["menu", "play", "fn", "shutter", "record", "power_off", "dial"])
def test_every_way_out_shows_the_values_again(camera, way_out):
    cam = camera().start_calibration()
    cam.key(way_out)
    assert not cam.is_open and cam.row == VISIBLE


def test_leaving_with_the_back_button_shows_the_values_again(camera):
    cam = camera().start_calibration()
    cam.lib.host_touch(40, 28)
    assert not cam.is_open and cam.row == VISIBLE


def test_leaving_by_a_change_of_mode_shows_the_values_again(camera):
    cam = camera().start_calibration()
    cam.lib.host_set_mode(PLAYBACK)
    cam.frame()
    assert not cam.is_open and cam.row == VISIBLE


def test_values_are_hidden_again_after_sony_rearranged_its_screens(camera):
    cam = camera().start_calibration()
    cam.lib.host_sony_sets_row(VISIBLE)
    cam.frame()
    assert cam.is_open and cam.row == HIDDEN


def test_the_wish_of_another_sony_screen_is_kept_for_later(camera):
    cam = camera().start_calibration()
    cam.lib.host_sony_sets_row(2)
    cam.frame()
    cam.key("menu")
    assert not cam.is_open and cam.row == 2


@pytest.mark.parametrize("leave", [lambda cam: cam.key("menu"), lambda cam: (cam.lib.host_set_mode(PLAYBACK), cam.frame())], ids=["key", "change of mode"])
def test_leaving_keeps_what_the_next_sony_screen_has_just_set(camera, leave):
    cam = camera().start_calibration()
    cam.lib.host_sony_sets_row(2)
    leave(cam)
    assert not cam.is_open and cam.row == 2


def test_an_opened_sony_menu_keeps_its_own_setting(camera):
    cam = camera().start_calibration()
    cam.lib.host_menu(MENU_SCREEN)
    cam.lib.host_sony_sets_row(HIDDEN)
    cam.frame()
    assert not cam.is_open and cam.row == HIDDEN


def test_values_that_were_hidden_before_are_shown_at_the_end(camera):
    """Whoever hid them may be gone by then, and values that stay away would be the worse mistake."""
    cam = camera().start_calibration()
    cam.lib.host_sony_sets_row(2)  # first use: another screen had asked for mode 2
    cam.frame()
    cam.key("menu")
    cam.lib.host_sony_sets_row(HIDDEN)  # second use: already hidden
    cam.start_calibration()
    cam.key("menu")
    assert not cam.is_open and cam.row == VISIBLE


def test_the_switch_is_not_used_again_while_nothing_changes(camera):
    cam = camera().start_calibration()
    for _ in range(5):
        cam.frame()
        cam.key("wheel")
    assert cam.lib.host_row_calls() == 1


def test_playback_has_no_exposure_values_and_is_left_alone(camera):
    cam = camera(mode=PLAYBACK).start_calibration()
    cam.lib.host_sony_sets_row(HIDDEN)
    cam.frame()
    cam.key("menu")
    assert not cam.is_open and cam.row == HIDDEN and cam.lib.host_row_calls() == 0
