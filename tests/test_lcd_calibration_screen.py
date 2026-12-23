"""Offline tests of the LCD calibration screen: how it treats Sony's exposure values, what it draws and how it is operated."""
from collections import Counter
import ctypes as C
from functools import lru_cache
import importlib.util
from pathlib import Path
import re
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOST = ROOT / "tests/native/dcal_ui_host.c"
SCREEN = ROOT / "native/display-color-calibration/ap_dcal_ui.c"
FONT = ROOT / "native/display-color-calibration/dcal_cjk_font.h"
FONT_TOOL = ROOT / "native/display-color-calibration/build_dcal_font.py"
CHINESE, TAIWANESE, ENGLISH = 25, 24, 0
RULER, DOCK, BOTTOM = 380, 420, 480
WHITE, GREY, AMBER, DARK, CURSOR = 0xF4F4F4FF, 0xA8A8A8FF, 0xFFB428FF, 0x1C1200FF, 0xFFA500FF
SWITCH_ON, SWITCH_OFF, BACK, OPEN, CLOSE = "\u25c9", "\u25ce", "\u2039", "\u25be", "\u25b4"
NAMES = {CHINESE: "色温 色调 饱和 对比 伽马 红 绿 蓝".split(), TAIWANESE: "色溫 色調 飽和 對比 伽瑪 紅 綠 藍".split(), ENGLISH: "Temp Tint Sat Con Gam R G B".split()}
PRESETS = {CHINESE: "自定义 D65标准 苹果风 冷白 高对比 低饱和".split(), TAIWANESE: "自訂 D65標準 蘋果風 冷白 高對比 低飽和".split(), ENGLISH: "Custom D65 Apple Cool Hi-Con Lo-Sat".split()}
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

    def tap(self, x, y):
        self.lib.host_touch(x, y)
        self.lib.host_release()

    def pixels(self):
        """Rows of the bitmap on the display; one number per pixel, red first and alpha last."""
        flat = memoryview(bytes(self.bitmaps[self.lib.host_shown()])[:self.bytes]).cast("I" if self.fmt == 2 else "H").tolist()
        return [flat[y * self.w:(y + 1) * self.w] for y in range(self.h)]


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


# --- what the screen draws -----------------------------------------------------------------------------------------
def ink(rows, x0, y0, x1, y1):
    """Box around everything in the area that differs from its most common colour, or None."""
    area = [row[x0:x1] for row in rows[y0:y1]]
    ground = Counter(c for row in area for c in row).most_common(1)[0][0]
    ys = [y for y, row in enumerate(area) if set(row) != {ground}]
    xs = [x for x, column in enumerate(zip(*area)) if set(column) != {ground}]
    return (x0 + xs[0], y0 + ys[0], x0 + xs[-1] + 1, y0 + ys[-1] + 1) if xs else None


@lru_cache(None)
def font():
    """code -> (width, height, left, top, advance, levels 0..3 row by row), read from the table that the camera uses"""
    text = FONT.read_text(encoding="utf-8")
    table = re.findall(r"\{ 0x(\w+)u,\s*(\d+)u,\s*(\d+)u,\s*(\d+)u,\s*(-?\d+),\s*(-?\d+),\s*(\d+)u \}", text)
    data = bytes(int(b, 16) for b in re.findall(r"0x(\w\w),", text[text.index("dcal_glyph_bits["):]))
    glyphs = {}
    for code, at, w, h, left, top, advance in ((int(row[0], 16), *map(int, row[1:])) for row in table):
        glyphs[chr(code)] = w, h, left, top, advance, [data[at + i // 4] >> 2 * (i % 4) & 3 for i in range(w * h)]
    return glyphs


@lru_cache(None)
def shape(text):
    """Pixels that belong to a text entirely and pixels that do not belong to it at all, from its top left corner."""
    full, free, x = [], [], 0
    for char in text:
        w, h, left, top, advance, levels = font()[char]
        for i, level in enumerate(levels):
            if level in (0, 3):
                (full if level else free).append((x + left + i % w, top + i // w))
        x += advance
    x0, y0 = min(x for x, _ in full), min(y for _, y in full)
    return [(x - x0, y - y0) for x, y in full], [(x - x0, y - y0) for x, y in free]


def read(rows, text, x0, y0, x1, y1):
    """Colour of the text if exactly this text is written in the area, otherwise None."""
    full, free = shape(text)
    wide, high = max(x for x, _ in full), max(y for _, y in full)
    for y in range(y0, y1 - high):
        for x in range(x0, x1 - wide):
            colour = rows[y + full[0][1]][x + full[0][0]]
            if all(rows[y + b][x + a] == colour for a, b in full) and all(rows[y + b][x + a] != colour for a, b in free if y + b < y1 and x0 <= x + a < x1):
                return colour
    return None


def tallest_line(rows, x0, x1):
    """Height of the tallest line of nearly white text in this part of the dock."""
    white = ["#" if any(c & 255 == 255 and min(c >> 24, c >> 16 & 255, c >> 8 & 255) >= 200 for c in row[x0:x1]) else " " for row in rows[DOCK - 40:]]
    return max(map(len, "".join(white).split()), default=0)


def cell(i):
    return i * 80 + 2, (i + 1) * 80


def font_tool():
    spec = importlib.util.spec_from_file_location("build_dcal_font", FONT_TOOL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_font_has_every_letter_the_screen_uses(library):
    letters = font_tool().letters(SCREEN.read_text(encoding="utf-8"))
    assert {"色", "溫", "T", "p", "9", "+", "-", "±"} <= letters
    assert sorted(c for c in letters if not library.host_has_letter(ord(c))) == []


@pytest.mark.parametrize("language, least", [(CHINESE, 21), (TAIWANESE, 21), (ENGLISH, 17)])
def test_names_are_large_enough_to_read(camera, language, least):
    rows = camera(language=language).start_calibration().pixels()
    assert min(tallest_line(rows, *cell(i)) for i in range(1, 8)) >= least  # the selected first cell has another colour


@pytest.mark.parametrize("language", [CHINESE, TAIWANESE, ENGLISH])
def test_the_dock_shows_every_name_and_value(camera, language):
    cam = camera(language=language).start_calibration()
    values = {-30: "-30", -7: "-7", 0: "±0", 4: "+4", 30: "+30", 12: "+12", -19: "-19", 8: "+8"}
    for i, value in enumerate(values):
        cam.lib.host_set(i, value)
    cam.frame()
    rows = cam.pixels()
    for i, (value, text) in enumerate(values.items()):
        colours = (DARK, DARK) if i == 0 else (WHITE, AMBER if value else GREY)
        assert read(rows, NAMES[language][i], *cell(i)[:1], DOCK, cell(i)[1], 452) == colours[0], i
        assert read(rows, text, cell(i)[0], 450, cell(i)[1], BOTTOM) == colours[1], i


@pytest.mark.parametrize("language, switch, compare, comparing, reset, title", [
    (CHINESE, "开关", "按住对比原色", "对比原色中", "重置", "校色"), (TAIWANESE, "開關", "按住對比原色", "對比原色中", "重設", "校色"),
    (ENGLISH, ("On", "Off"), "Hold raw", "Raw preview", "Reset", "Cal")])
def test_the_buttons_say_what_they_do(camera, language, switch, compare, comparing, reset, title):
    cam = camera(language=language).start_calibration()
    rows = cam.pixels()
    assert read(rows, BACK, 0, 0, 70, 56) == read(rows, title, 40, 0, 140, 56) == WHITE
    assert read(rows, SWITCH_ON, 142, 0, 210, 56) == read(rows, switch[0], 180, 0, 250, 56) == WHITE
    assert read(rows, OPEN, 340, 0, 450, 56) == WHITE and read(rows, compare, 452, 0, 640, 56) == WHITE
    assert read(rows, reset, 506, RULER, 640, DOCK) == WHITE
    cam.key("delete")
    assert read(cam.pixels(), comparing, 452, 0, 640, 56) == AMBER
    cam.tap(200, 28)  # off; the cursor moves there
    cam.key("down")
    rows = cam.pixels()
    assert read(rows, SWITCH_OFF, 142, 0, 210, 56) == read(rows, switch[1], 180, 0, 250, 56) == GREY


@pytest.mark.parametrize("language", [CHINESE, TAIWANESE, ENGLISH])
def test_the_drawer_lists_the_presets_and_marks_the_active_one(camera, language):
    cam = camera(language=language).start_calibration()
    cam.lib.host_choose(3, 1)
    cam.frame()
    rows = cam.pixels()
    for i, name in enumerate(PRESETS[language]):
        assert read(rows, name, i * 640 // 6 + 2, 56, (i + 1) * 640 // 6, 104) == (AMBER if i == 3 else WHITE), name
    assert read(rows, PRESETS[language][3], 252, 0, 420, 52) == read(rows, CLOSE, 340, 0, 450, 52) == AMBER


def test_the_ruler_names_the_selected_setting_even_while_it_is_dragged(camera):
    cam = camera().start_calibration()
    cam.tap(3 * 80 + 40, DOCK + 30)
    rows = cam.pixels()
    assert read(rows, "对比", 0, RULER, 90, DOCK) == WHITE and read(rows, "±0", 100, RULER, 164, DOCK) == GREY
    cam.lib.host_touch(334, RULER + 20)
    cam.lib.host_drag(334 - 9 * 11, RULER + 20)
    rows = cam.pixels()
    assert read(rows, "对比", 0, RULER, 90, DOCK) == WHITE and read(rows, "+11", 90, RULER, 164, DOCK) == AMBER


def test_there_is_always_exactly_one_cursor(camera):
    cam = camera().start_calibration()
    fields = [(x + 2, 2) for x in (0, 140, 250, 450)] + [(i * 640 // 6 + 2, 58) for i in range(6)]
    fields += [(506, RULER + 2)] + [(i * 80 + 2, DOCK + 2) for i in range(8)]
    seen = set()
    for key in ["right"] * 9 + ["up"] + ["right"] * 3 + ["left", "enter"] + ["right"] * 6 + ["enter", "left"]:
        cam.key(key)
        rows = cam.pixels()
        filled = [i for i, (x, y) in enumerate(fields) if rows[y][x] == CURSOR]
        assert len(filled) == 1, key
        seen.add(filled[0])
    assert seen == set(range(len(fields)))


def test_the_selected_setting_stays_marked_while_the_cursor_is_elsewhere(camera):
    cam = camera().start_calibration()
    cam.key("up")
    rows = cam.pixels()
    assert [rows[BOTTOM - 1][i * 80 + 40] == CURSOR for i in range(8)] == [True] + [False] * 7
    assert read(rows, "色温", 0, DOCK, 80, 452) == AMBER


def test_the_edge_of_a_letter_is_a_mix_of_text_and_background(camera):
    rows = camera().start_calibration().pixels()
    w, h, left, top, _, levels = font()["红"]
    x0, y0 = next((x, y) for y in range(DOCK, 452) for x in range(402, 480 - w)
                  if all((rows[y + i // w][x + i % w] == WHITE) == (level == 3) for i, level in enumerate(levels)))
    ground = rows[DOCK + 1][404]
    for i, level in enumerate(levels):
        pixel = rows[y0 + i // w][x0 + i % w]
        for shift in (24, 16, 8, 0):
            was, wanted = ground >> shift & 255, WHITE >> shift & 255
            assert abs((pixel >> shift & 255) - (was + (wanted - was) * level / 3)) <= 1.5


def test_text_is_the_same_in_the_smaller_pixel_format(camera):
    rows = camera(fmt=1).start_calibration().pixels()
    assert read(rows, "校色", 40, 0, 140, 56) == 0xFFFF and read(rows, "±0", 82, 450, 160, BOTTOM) == 0xAAAF


def test_every_value_is_shown_below_its_name(camera):
    cam = camera(mode=PLAYBACK).start_calibration()
    before = cam.pixels()
    cam.lib.host_set(3, -17)
    cam.frame()
    after = cam.pixels()
    changed = {(x, y) for y in range(cam.h) for x in range(cam.w) if before[y][x] != after[y][x]}
    x0, x1 = cell(3)
    assert changed and all(x0 <= x < x1 and 450 <= y < BOTTOM for x, y in changed)


def assert_clear_of_edges(rows, y0, y1, cells):
    for x0, x1 in cells:
        left, _, right, _ = ink(rows, x0 + 2, y0, x1, y1)
        assert left >= x0 + 4 and right <= x1 - 3, (x0, y0)


@pytest.mark.parametrize("language", [CHINESE, TAIWANESE, ENGLISH])
def test_text_keeps_clear_of_the_edges_of_its_cell(camera, language):
    cam = camera(language=language, mode=PLAYBACK).start_calibration()
    for i in range(8):
        cam.lib.host_set(i, -30)
    cam.key("up")  # focus on the top bar, so that no cell of the dock is filled
    cam.lib.host_choose(1, 1)
    cam.frame()
    rows = cam.pixels()
    assert_clear_of_edges(rows, DOCK + 4, BOTTOM - 4, [(i * 80, i * 80 + 80) for i in range(1, 8)])
    assert_clear_of_edges(rows, 60, 100, [(i * 640 // 6, (i + 1) * 640 // 6) for i in range(6)])
    assert_clear_of_edges(rows, 6, 50, [(140, 250), (450, 640)])
    for preset in range(6):
        cam.lib.host_choose(preset, 0)
        cam.frame()
        assert_clear_of_edges(cam.pixels(), 6, 50, [(250, 450)])


@pytest.mark.parametrize("fmt", [1, 2])
@pytest.mark.parametrize("size", [(640, 480), (720, 480), (320, 240), (1024, 768), (1920, 1080)])
def test_other_bitmaps_are_filled_without_writing_past_their_end(camera, size, fmt):
    cam = camera(size=size, fmt=fmt).start_calibration()
    cam.lib.host_choose(1, 1)
    cam.key("right")
    cam.frame()
    assert all(bytes(b)[cam.bytes:] == b"\xa5" * 64 for b in cam.bitmaps) and cam.lib.host_locks() == 0
    shown = bytes(cam.bitmaps[cam.lib.host_shown()])[:cam.bytes]
    line = cam.bytes // cam.h
    assert not any(shown[line * (cam.h * 108 // 480):line * (cam.h * RULER // 480)])  # the picture stays free
    assert all(any(shown[line * y:line * (y + 1)]) for y in (0, cam.h * 107 // 480, cam.h * RULER // 480, cam.h - 1))


def test_the_picture_between_the_bars_is_left_to_sony(camera):
    cam = camera().start_calibration()
    cam.lib.host_set_hud(0x33)
    cam.frame()
    assert {c for row in cam.pixels()[108:RULER] for c in row} == {0x33333333}


def test_only_the_ruler_stays_while_it_is_dragged(camera):
    cam = camera().start_calibration()
    cam.lib.host_touch(334, RULER + 20)
    cam.lib.host_drag(300, RULER + 20)
    rows = cam.pixels()
    assert not any(map(any, rows[:56] + rows[DOCK:])) and any(rows[RULER + 20])
    cam.lib.host_release()
    assert any(cam.pixels()[DOCK + 20])


def test_the_bars_are_dark_enough_for_white_text_on_a_white_photo(camera):
    cam = camera().start_calibration()
    cam.key("up")  # so that no cell of the dock is filled
    rows = cam.pixels()
    for y0, y1 in ((0, 56), (RULER, DOCK), (DOCK, BOTTOM - 4)):
        ground = Counter(c for row in rows[y0:y1] for c in row).most_common(1)[0][0]
        assert ground >> 8 == 0 and ground & 255 >= 160, y0


def test_a_line_separates_the_fields(camera):
    cam = camera().start_calibration()
    cam.lib.host_choose(1, 1)
    cam.key("up")
    rows = cam.pixels()
    for y, places in ((28, (140, 250, 450)), (80, [i * 640 // 6 for i in range(1, 6)]), (400, (164, 502)), (440, range(80, 640, 80))):
        for x in places:
            assert rows[y][x] not in (rows[y][x - 1], rows[y][x + 1]) and rows[y][x] >> 8 & 255 > 0, (x, y)


@pytest.mark.parametrize("value", [0, 7, -30])
def test_the_scale_has_one_mark_every_nine_pixels(camera, value):
    cam = camera().start_calibration()
    cam.lib.host_set(0, value)
    cam.frame()
    row = cam.pixels()[RULER + 20]
    ground, middle = row[170], 334
    marks = {}
    for step in range(-30, 31):
        x = middle + 9 * (step - value)
        colour = CURSOR if step == 0 else 0xE4E4E4FF if step % 5 == 0 else 0x969696FF
        marks |= {x: colour} if step % 5 else {x - 1: colour, x: colour}
    marks = {x: colour for x, colour in marks.items() if 173 <= x <= 494} | dict.fromkeys(range(middle - 1, middle + 2), 0xFFFFFFFF)
    assert {x: row[x] for x in range(168, 500) if row[x] != ground} == marks


# --- operation -----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("i", range(8))
def test_tapping_a_name_or_its_value_selects_it(camera, i):
    for y in (DOCK + 1, DOCK + 15, BOTTOM - 1):
        cam = camera().start_calibration()
        cam.tap(i * 80 + 40, y)
        assert cam.lib.host_selected() == i


def test_tapping_beside_the_ruler_pointer_changes_the_value(camera):
    for y in (RULER, DOCK - 1):
        cam = camera().start_calibration()
        cam.tap(420, y)
        cam.tap(420, y)
        cam.tap(240, y)
        assert cam.lib.host_value(0) == 1


def test_dragging_the_ruler_turns_it_like_a_wheel(camera):
    cam = camera().start_calibration()
    cam.lib.host_touch(334, RULER + 20)
    cam.lib.host_drag(334 - 45, RULER + 20)
    cam.lib.host_release()
    assert cam.lib.host_value(0) == 5


def test_the_picture_just_above_the_ruler_compares_with_the_original(camera):
    cam = camera().start_calibration()
    cam.lib.host_touch(334, RULER - 1)
    assert cam.lib.host_flag(3) == 1
    cam.lib.host_release()
    assert cam.lib.host_flag(3) == 0


def test_values_are_saved_on_leaving_and_read_again(camera):
    cam = camera().start_calibration()
    cam.key("right")
    for _ in range(4):
        cam.key("wheel")
    cam.key("menu")
    cam.start_calibration()
    assert [cam.lib.host_value(i) for i in range(8)] == [0, 4, 0, 0, 0, 0, 0, 0]
