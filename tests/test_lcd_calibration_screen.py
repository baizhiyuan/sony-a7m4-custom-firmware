"""Offline tests of the LCD calibration screen: how it treats Sony's exposure values, what it draws and how it is operated."""
from collections import Counter
import ctypes as C
from functools import lru_cache
import importlib.util
import json
import os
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
TOP = (0, 94, 190, 330, 471, 640)  # back, on/off, preset, profile, compare
WHITE, GREY, AMBER, GREEN, RED, DARK, CURSOR = 0xF4F4F4FF, 0xA8A8A8FF, 0xFFB428FF, 0x40DA7CFF, 0xFF6E64FF, 0x1C1200FF, 0xFFA500FF
SWITCH_ON, SWITCH_OFF, LAMP_ON, LAMP_OFF, BACK, OPEN, CLOSE = "\u25c9", "\u25ce", "\u25cf", "\u25cb", "\u2039", "\u25be", "\u25b4"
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
    folder = tmp_path_factory.mktemp("dcal")
    compiler = next((c for c in ("cc", "gcc", "clang") if shutil.which(c)), None)
    if compiler is None:
        pytest.skip("no C compiler")
    build = [compiler, "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror", "-shared", *([] if os.name == "nt" else ["-fPIC"])]
    (folder / "try.c").write_text("int answer(void) { return 42; }\n", encoding="utf-8")
    try:
        subprocess.run([*build, str(folder / "try.c"), "-o", str(folder / "try.so")], check=True, capture_output=True)
        assert C.CDLL(str(folder / "try.so")).answer() == 42
    except (subprocess.CalledProcessError, OSError, AttributeError) as error:
        pytest.skip(f"{compiler} cannot build a library for this Python: {error}")
    subprocess.run([*build, str(HOST), "-o", str(folder / "screen.so")], check=True)
    return C.CDLL(str(folder / "screen.so"))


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


def test_values_are_hidden_again_while_the_presets_are_listed(camera):
    cam = camera().start_calibration()
    cam.lib.host_choose(0, 1)
    cam.lib.host_sony_sets_row(VISIBLE)
    cam.frame()
    assert cam.lib.host_flag(1) == 1 and cam.row == HIDDEN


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


def test_the_two_sony_functions_have_the_same_address_in_source_and_layout():
    source = dict(re.findall(r"(\w+)\([^;]*\); */\* appFw\.so (0x\w+) \*/", SCREEN.read_text(encoding="utf-8")))
    layout = json.loads((SCREEN.parent / "reference-layout.json").read_text(encoding="utf-8"))
    assert source == {name: address for address, name in layout["ap"]["sony_functions"].items()} and len(source) == 2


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


def in_top_bar(rows, text, slot):
    return read(rows, text, TOP[slot] + 2, 0, TOP[slot + 1], 52)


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
    values = {-50: "-50", -7: "-7", 0: "±0", 4: "+4", 50: "+50", 12: "+12", -19: "-19", 8: "+8"}
    for i, value in enumerate(values):
        cam.lib.host_set(i, value)
    cam.frame()
    rows = cam.pixels()
    for i, (value, text) in enumerate(values.items()):
        colours = (DARK, DARK) if i == 0 else (WHITE, AMBER if value else GREY)
        assert read(rows, NAMES[language][i], *cell(i)[:1], DOCK, cell(i)[1], 452) == colours[0], i
        assert read(rows, text, cell(i)[0], 450, cell(i)[1], BOTTOM) == colours[1], i


@pytest.mark.parametrize("language, title, switch, preset, profile, compare, comparing, reset", [
    (CHINESE, "校色", "开关", "预设", "配置文件", "按住对比原色", "对比原色中", "重置"),
    (TAIWANESE, "校色", "開關", "預設", "配置文件", "按住對比原色", "對比原色中", "重設"),
    (ENGLISH, "Cal", ("On", "Off"), "Preset", "Profile", "Hold raw", "Raw preview", "Reset")])
def test_the_buttons_say_what_they_do(camera, language, title, switch, preset, profile, compare, comparing, reset):
    cam = camera(language=language).start_calibration()
    rows = cam.pixels()
    for slot, texts in enumerate(((BACK, title), (switch[0],), (preset, OPEN), (), (compare,))):
        assert [in_top_bar(rows, text, slot) for text in texts] == [WHITE] * len(texts), slot
    assert in_top_bar(rows, SWITCH_ON, 1) == GREEN
    assert in_top_bar(rows, profile, 3) == GREY  # no profile on the memory card
    assert read(rows, reset, 506, RULER, 640, DOCK) == WHITE
    cam.key("delete")
    assert in_top_bar(cam.pixels(), comparing, 4) == AMBER
    cam.tap(TOP[1] + 40, 28)  # off; the cursor moves there
    cam.frame()
    assert in_top_bar(cam.pixels(), SWITCH_OFF, 1) == in_top_bar(cam.pixels(), switch[1], 1) == DARK
    cam.key("enter")
    assert in_top_bar(cam.pixels(), SWITCH_ON, 1) == DARK
    cam.key("enter")
    cam.key("down")
    rows = cam.pixels()
    assert in_top_bar(rows, SWITCH_OFF, 1) == in_top_bar(rows, switch[1], 1) == GREY


def test_the_name_of_the_active_preset_stands_out(camera):
    cam = camera().start_calibration()
    cam.lib.host_choose(1, 0)
    cam.frame()
    rows = cam.pixels()
    assert in_top_bar(rows, "D65标准", 2) == in_top_bar(rows, OPEN, 2) == AMBER
    assert CURSOR not in rows[54][TOP[2]:TOP[3]]  # the line below it is for the open list
    cam.key("up")
    for _ in range(2):
        cam.key("right")
    assert in_top_bar(cam.pixels(), "D65标准", 2) == DARK  # on the cursor


def test_the_lamp_shows_whether_the_profile_of_the_card_is_in_use(camera):
    """By its shape as well: many people cannot tell green from red."""
    cam = camera().start_calibration()
    assert in_top_bar(cam.pixels(), LAMP_OFF, 3) == RED  # no profile on the card
    cam.key("wheel")
    cam.key("menu")
    cam.lib.host_import()
    rows = cam.start_calibration().pixels()
    assert in_top_bar(rows, LAMP_ON, 3) == GREEN and in_top_bar(rows, "配置文件", 3) == WHITE
    cam.key("wheel")
    rows = cam.pixels()
    assert in_top_bar(rows, LAMP_OFF, 3) == RED and in_top_bar(rows, "配置文件", 3) == WHITE
    cam.tap(TOP[3] + 40, 28)  # back to the profile; the cursor moves there
    cam.frame()
    rows = cam.pixels()
    assert in_top_bar(rows, LAMP_ON, 3) == in_top_bar(rows, "配置文件", 3) == DARK and cam.lib.host_value(0) == 1


@pytest.mark.parametrize("language", [CHINESE, TAIWANESE, ENGLISH])
def test_the_drawer_lists_the_presets_and_marks_the_active_one(camera, language):
    cam = camera(language=language).start_calibration()
    cam.lib.host_choose(3, 1)
    cam.frame()
    rows = cam.pixels()
    for i, name in enumerate(PRESETS[language]):
        assert read(rows, name, i * 640 // 6 + 2, 56, (i + 1) * 640 // 6, 104) == (AMBER if i == 3 else WHITE), name
    assert in_top_bar(rows, PRESETS[language][3], 2) == in_top_bar(rows, CLOSE, 2) == AMBER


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
    fields = [(x + 2, 2) for x in TOP[:5]] + [(i * 640 // 6 + 2, 58) for i in range(6)]
    fields += [(506, RULER + 2)] + [(i * 80 + 2, DOCK + 2) for i in range(8)]
    seen = set()
    for key in ["right"] * 9 + ["up"] + ["right"] * 4 + ["left"] * 2 + ["enter"] + ["right"] * 6 + ["enter", "left"]:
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
    assert in_top_bar(rows, "校色", 0) == 0xFFFF and read(rows, "±0", 82, 450, 160, BOTTOM) == 0xAAAF


def test_every_value_is_shown_below_its_name(camera):
    cam = camera(mode=PLAYBACK).start_calibration()
    before = cam.pixels()
    cam.lib.host_set(3, -17)
    cam.frame()
    after = cam.pixels()
    changed = {(x, y) for y in range(cam.h) for x in range(cam.w) if before[y][x] != after[y][x]}
    x0, x1 = cell(3)
    assert changed and all(x0 <= x < x1 and 450 <= y < BOTTOM for x, y in changed)


def test_name_and_value_have_their_own_lines(camera):
    def lines(text, y):
        letters = [font()[c] for c in text]
        return y + min(top for _, _, _, top, *_ in letters), y + max(top + h for _, h, _, top, *_ in letters)

    rows = camera(mode=PLAYBACK).start_calibration().pixels()
    for i in range(1, 8):
        x0, x1 = cell(i)
        name, value = lines(NAMES[CHINESE][i], DOCK + 3), lines("±0", DOCK + 32)
        assert ink(rows, x0, DOCK, x1, name[1] + 1)[1:4:2] == name and ink(rows, x0, value[0] - 1, x1, BOTTOM)[1:4:2] == value, i


def test_a_symbol_keeps_its_distance_from_the_text(camera):
    rows = camera().start_calibration().pixels()
    for slot in (0, 1, 2, 3):
        x0, _, x1, _ = ink(rows, TOP[slot] + 2, 6, TOP[slot + 1], 50)
        empty = [all(rows[y][x] == rows[8][TOP[slot] + 4] for y in range(6, 50)) for x in range(x0, x1)]
        widest = max(len(run) for run in "".join(" x"[free] for free in empty).split())
        assert 8 <= widest <= 16, slot


def assert_clear_of_edges(rows, y0, y1, cells):
    for x0, x1 in cells:
        left, _, right, _ = ink(rows, x0 + 2, y0, x1, y1)
        assert left >= x0 + 4 and right <= x1 - 3, (x0, y0)


@pytest.mark.parametrize("language", [CHINESE, TAIWANESE, ENGLISH])
def test_text_keeps_clear_of_the_edges_of_its_cell(camera, language):
    cam = camera(language=language, mode=PLAYBACK).start_calibration()
    for i in range(8):
        cam.lib.host_set(i, -50)
    cam.key("up")  # focus on the top bar, so that no cell of the dock is filled
    cam.lib.host_choose(1, 1)
    cam.frame()
    rows = cam.pixels()
    assert_clear_of_edges(rows, DOCK + 4, BOTTOM - 4, [(i * 80, i * 80 + 80) for i in range(1, 8)])
    assert_clear_of_edges(rows, 60, 100, [(i * 640 // 6, (i + 1) * 640 // 6) for i in range(6)])
    assert_clear_of_edges(rows, 6, 50, [TOP[1:3], TOP[3:5], TOP[4:6]])
    for preset in range(6):
        cam.lib.host_choose(preset, 0)
        cam.frame()
        assert_clear_of_edges(cam.pixels(), 6, 50, [TOP[2:4]])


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


@pytest.mark.parametrize("fmt", [1, 2])
def test_a_letter_that_does_not_fit_into_the_bitmap_is_left_out(camera, fmt):
    cam = camera(fmt=fmt)
    empty = bytes(cam.bitmaps[0])
    for x, y in ((-3, 100), (630, 100), (100, -6), (100, 470), (1 << 20, 100), (100, 1 << 20)):
        cam.lib.host_letter(x, y)
        assert bytes(cam.bitmaps[0]) == empty, (x, y)
    cam.lib.host_letter(100, 100)
    assert bytes(cam.bitmaps[0]) != empty


def test_the_picture_between_the_bars_is_left_to_sony(camera):
    cam = camera().start_calibration()
    cam.lib.host_set_hud(0x33)
    cam.frame()
    assert {c for row in cam.pixels()[108:RULER] for c in row} == {0x33333333}
    assert {c for row in cam.pixels()[56:108] for c in row} <= {0, 0x33333333}  # nothing but the open list covers this part
    cam.lib.host_choose(0, 1)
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
    for y, places in ((28, TOP[1:5]), (80, [i * 640 // 6 for i in range(1, 6)]), (400, (164, 502)), (440, range(80, 640, 80))):
        for x in places:
            assert rows[y][x] not in (rows[y][x - 1], rows[y][x + 1]) and rows[y][x] >> 8 & 255 > 0, (x, y)


@pytest.mark.parametrize("value", [0, 7, -50])
def test_the_scale_has_one_mark_every_nine_pixels(camera, value):
    cam = camera().start_calibration()
    cam.lib.host_set(0, value)
    cam.frame()
    row = cam.pixels()[RULER + 20]
    ground, middle = row[170], 334
    marks = {}
    for step in range(-50, 51):
        x = middle + 9 * (step - value)
        colour = CURSOR if step == 0 else 0xE4E4E4FF if step % 5 == 0 else 0x969696FF
        marks |= {x: colour} if step % 5 else {x - 1: colour, x: colour}
    marks = {x: colour for x, colour in marks.items() if 173 <= x <= 494} | dict.fromkeys(range(middle - 1, middle + 2), 0xFFFFFFFF)
    assert {x: row[x] for x in range(168, 500) if row[x] != ground} == marks


# --- operation -----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("i", range(8))
def test_tapping_a_name_or_its_value_selects_it(camera, i):
    for x in (i * 80, i * 80 + 40, i * 80 + 79):
        for y in (DOCK, DOCK + 15, BOTTOM - 1):
            cam = camera().start_calibration()
            cam.tap((i + 1) % 8 * 80 + 40, DOCK + 15)
            cam.tap(x, y)
            assert cam.lib.host_selected() == i


@pytest.mark.parametrize("i, field", enumerate(["back", "switch", "preset", "profile", "compare"]))
def test_the_fields_of_the_top_bar_take_touches_from_edge_to_edge(camera, i, field):
    for x in (TOP[i], TOP[i + 1] - 1):
        cam = camera().start_calibration()
        cam.lib.host_touch(x, 28)
        done = dict(back=not cam.is_open, preset=cam.lib.host_flag(1) == 1, switch=cam.lib.host_flag(2) == 1, compare=cam.lib.host_flag(3) == 1)
        assert [name for name, happened in done.items() if happened] == ([] if field == "profile" else [field])


def test_tapping_beside_the_ruler_pointer_changes_the_value(camera):
    for y in (RULER, DOCK - 1):
        cam = camera().start_calibration()
        cam.tap(420, y)
        cam.tap(420, y)
        cam.tap(240, y)
        assert cam.lib.host_value(0) == 1


@pytest.mark.parametrize("x, values", [(0, (0, 3)), (164, (0, 3)), (165, (4, 3)), (503, (6, 3)), (504, (0, 0)), (639, (0, 0))])
def test_the_fields_beside_the_ruler_reset_one_or_all_settings(camera, x, values):
    cam = camera().start_calibration()
    cam.lib.host_set(0, 5)
    cam.lib.host_set(1, 3)
    cam.tap(x, RULER + 20)
    assert (cam.lib.host_value(0), cam.lib.host_value(1)) == values


@pytest.mark.parametrize("i", range(6))
def test_the_listed_presets_take_taps_from_edge_to_edge(camera, i):
    inside = [x for x in range(640) if x * 6 // 640 == i]
    for x in (inside[0], inside[-1]):
        cam = camera().start_calibration()
        cam.lib.host_choose((i + 1) % 6, 1)
        cam.tap(x, 80)
        assert cam.lib.host_flag(4) == i and cam.lib.host_flag(1) == 0


@pytest.mark.parametrize("y, preset", [(56, 3), (107, 3), (108, 0)])
def test_the_open_list_takes_taps_down_to_its_last_line(camera, y, preset):
    cam = camera().start_calibration()
    cam.lib.host_choose(0, 1)
    cam.tap(3 * 640 // 6 + 20, y)
    assert cam.lib.host_flag(4) == preset and cam.lib.host_flag(1) == 0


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
