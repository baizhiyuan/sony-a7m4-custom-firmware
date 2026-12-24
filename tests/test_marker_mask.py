"""Offline unit tests for method 25 (dark area outside the movie Aspect Marker). Synthetic data only, no Sony file."""
from __future__ import annotations

import ctypes
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import shutil
import struct
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOL_DIR = ROOT / "native" / "marker-mask"
GUIDE_DIR = ROOT / "methods" / "25-marker-mask"

CODE_VA, CODE_END = 0x018ACBB4, 0x018ACF24        # line setter and the two functions that place the lines
SETTER_VA, SIDE_LINES_VA, ACROSS_LINES_VA = 0x018ACCA8, 0x018ACD68, 0x018ACED0
COLORS_VA, COLOR_IDS = 0x037E5B28, (0x54, 0x62, 0x65, 0x4C, 0x5E, 0x5B, 0x40, 0x5C, 0x63, 0x69, 0x6A, 0x4A, 0x44, 0x46, 0x59, 0x52)
ENTRY_VA, OPTIONS_VA, OPTION_SIZE = 0x0596F750, 0x04028BF0, 0x80
CHECK_VA, RELOCATION_VA = 0x056157B8, 0x0092A980
NOT_ON_THIS_MODEL, ALWAYS_VALID = 0x0294FF0C, 0x0294FF04
# What locks the setting in Sony's code: record of one state of the camera -> its list of actions
LOCKS = {0x051AF560: 0x0444DC48, 0x051ABDF0: 0x04446918, 0x051ABDE0: 0x04446908, 0x051EB040: 0x044A5F28,
         0x051E6F80: 0x0449E268, 0x051F04C0: 0x044AD7B8, 0x0521A910: 0x04506B30, 0x052266E0: 0x045163C8}
LOCK_WHOLE_SETTING, SETTING_IN_RULES = 0x206, 0xCF9
HELPER_VA, DATA_START = 0x050BC4E0, 0x050BC648
LEVEL_VA = 0x07FEDF00
SETTING, A7M4 = 0x647, 19
MODELS = (1,) * 8 + (0,) + (1,) * 3 + (0, 0, 1) + (0,) * 5
TITLES = (*range(0x200A079, 0x200A071, -1), 0x200A568, 0x200A569, *range(0x200A562, 0x200A568))
NOP = bytes.fromhex("1f2003d5")


def words(*values: int) -> bytes:
    return struct.pack(f"<{len(values)}I", *values)


def option(level: int) -> bytes:
    unused = 0xFFFFFFFF
    fields = words(0x5B3 + level, 0x5B3 + level, TITLES[level], unused, 0x21C6187, unused, 0x4CF, 1, *[unused] * 4,
                   0, level, SETTING, 0x4E21, 0x4E21)
    return fields + struct.pack("<20H", *MODELS) + bytes(0x14)


def entry() -> bytes:
    unused = 0xFFFFFFFF
    return (words(0x21C6189, unused, unused, 0x21C618A, unused, 0xCA4, 0x20000001, 0x20000001, 0xFC, 0x4CF)
            + struct.pack("<BBH20H", 1, 0, 1, *MODELS)
            + words(16, OPTIONS_VA, 0, unused, SETTING))


def code(tool) -> bytes:
    contents = bytearray(NOP * ((CODE_END - CODE_VA) // 4))
    for edit in tool.EDITS:
        if CODE_VA <= edit.va < CODE_END:
            contents[edit.va - CODE_VA:edit.va - CODE_VA + len(edit.stock)] = edit.stock
    return bytes(contents)


@pytest.fixture(scope="module")
def shipped():
    return load()


def load():
    spec = importlib.util.spec_from_file_location("patch_marker_mask", TOOL_DIR / "patch_marker_mask.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def tool():
    """The tool, told to expect filler instead of Sony's instructions around its edits."""
    module = load()
    module.CODE_SHA256 = hashlib.sha256(code(module)).hexdigest()
    return module


def lock_pages() -> dict[tuple[int, int], dict[int, bytes]]:
    """(page, segment flags): contents"""
    pages: dict[tuple[int, int], dict[int, bytes]] = {}
    for record, actions in LOCKS.items():
        pages.setdefault((record & ~0xFFF, 6), {})[record] = struct.pack("<QQ", actions, 1)
        pages.setdefault((actions & ~0xFFF, 5), {})[actions] = words(LOCK_WHOLE_SETTING, *[SETTING_IN_RULES] * 2)
    return pages


def synthetic_appfw(tool, changes: dict[int, bytes] | None = None, first_segment_end: int = HELPER_VA,
                    extra_memory: int = 0, more_segments: tuple = ()) -> bytes:
    check = struct.pack("<Q", NOT_ON_THIS_MODEL)
    segments = [  # start, file size, flags, contents
        (0x0092A000, 0x1000, 5, {RELOCATION_VA: struct.pack("<QQ", CHECK_VA, 0x403) + check}),
        (0x018AC000, 0x1000, 5, {CODE_VA: code(tool)}),
        (0x037E5000, 0x1000, 5, {COLORS_VA: words(*(0x2094000 + n for n in COLOR_IDS))}),
        (0x04028000, 0x2000, 5, {OPTIONS_VA + OPTION_SIZE * i: option(i) for i in range(16)}),
        (0x050BB000, first_segment_end - 0x050BB000, 5, {}),
        *((page, 0x1000, flags, contents) for (page, flags), contents in lock_pages().items()),
        (0x05615000, 0x1000, 6, {CHECK_VA: check + bytes(16)}),
        (0x0596F000, 0x1000, 6, {ENTRY_VA: entry()}),
        *more_segments,
    ]
    header = bytearray(0x1000)
    header[:7] = b"\x7fELF\x02\x01\x01"
    struct.pack_into("<HHIQQQIHHHHHH", header, 16, 3, 183, 1, 0, 64, 0, 0, 64, 56, len(segments), 64, 0, 0)
    body = bytearray()
    for index, (start, size, flags, contents) in enumerate(segments):
        pages = bytearray(0x2000)
        for va, data in (*contents.items(), *(changes or {}).items()):
            if start <= va < start + len(pages):
                pages[va - start:va - start + len(data)] = data
        memory = size + (extra_memory if start == 0x050BB000 else 0)
        struct.pack_into("<IIQQQQQQ", header, 64 + 56 * index, 1, flags, len(header) + len(body), start, start,
                         size, memory, 0x1000)
        body += pages
    return bytes(header + body)


def loads(image: bytes) -> list[tuple[int, int, int, int, int]]:
    """(flags, offset, address, file size, memory size) of each segment"""
    count, = struct.unpack_from("<H", image, 56)
    rows = [struct.unpack_from("<IIQQQQQ", image, 64 + 56 * i) for i in range(count)]
    return [(flags, offset, va, size, memory) for _, flags, offset, va, _, size, memory in rows]


def read(image: bytes, va: int, size: int) -> bytes:
    for _, offset, start, length, _ in loads(image):
        if start <= va and va + size <= start + length:
            return image[offset + va - start:offset + va - start + size]
    raise AssertionError(f"{va:#x} is not loaded")


def u32(image: bytes, va: int) -> int:
    return struct.unpack("<I", read(image, va, 4))[0]


def branch(image: bytes, va: int) -> tuple[str, int]:
    word = u32(image, va)
    distance = (word & 0x3FFFFFF) - (0x4000000 if word & 0x2000000 else 0)
    return {0x05: "b", 0x25: "bl"}[word >> 26], va + 4 * distance


# The menu entry

def test_entry_appears_in_the_movie_menu_as_an_ordinary_list(tool):
    patched, _ = tool.patch_appfw_bytes(synthetic_appfw(tool))
    stock_entry, new_entry = entry(), read(patched, ENTRY_VA, len(entry()))
    assert new_entry[0x28:0x2A] == b"\0\1"           # photo, movie
    assert struct.unpack_from("<20H", new_entry, 0x2C)[A7M4] == 1
    assert struct.unpack_from("<I", new_entry, 0x20)[0] == 0x2ED
    same = [i for i in range(len(stock_entry)) if i not in (0x20, 0x21, 0x28, 0x29, 0x52)]
    assert [new_entry[i] for i in same] == [stock_entry[i] for i in same]


def test_all_sixteen_levels_appear(tool):
    patched, _ = tool.patch_appfw_bytes(synthetic_appfw(tool))
    for level in range(16):
        stock, new = option(level), read(patched, OPTIONS_VA + OPTION_SIZE * level, OPTION_SIZE)
        assert new[0x1C:0x1E] == b"\0\1" and struct.unpack_from("<20H", new, 0x44)[A7M4] == 1
        assert [i for i in range(OPTION_SIZE) if stock[i] != new[i]] == [0x1C, 0x1D, 0x6A]


def test_the_setting_is_no_longer_locked(tool):
    patched, _ = tool.patch_appfw_bytes(synthetic_appfw(tool))
    # The loader writes the pointer from the relocation entry, so both places have to agree.
    assert struct.unpack("<QQQ", read(patched, RELOCATION_VA, 24)) == (CHECK_VA, 0x403, ALWAYS_VALID)
    assert struct.unpack("<Q", read(patched, CHECK_VA, 8))[0] == ALWAYS_VALID
    # No state of the camera has an action left, and the lists that other code points to stay in place.
    records = {va: struct.unpack("<QQ", read(patched, va, 16)) for va in LOCKS}
    assert records == {va: (actions, 0) for va, actions in LOCKS.items()}


# The code

def test_both_line_functions_call_the_helper_and_carry_on_behind_the_replaced_part(tool):
    patched, _ = tool.patch_appfw_bytes(synthetic_appfw(tool))
    assert branch(patched, SIDE_LINES_VA + 4 * 7) == ("bl", HELPER_VA)
    assert branch(patched, SIDE_LINES_VA + 4 * 8) == ("b", 0x018ACDAC)
    assert branch(patched, ACROSS_LINES_VA + 4 * 4) == ("bl", HELPER_VA)
    assert branch(patched, ACROSS_LINES_VA + 4 * 5) == ("b", 0x018ACF10)
    # The replaced part also held one step of the line position. It has to stay.
    sub_w19_w19_w0 = 0x4B000273
    assert u32(synthetic_appfw(tool), SIDE_LINES_VA + 4) == u32(patched, SIDE_LINES_VA) == sub_w19_w19_w0


@pytest.mark.parametrize("first_segment_end", [HELPER_VA, 0x050BBA57])
def test_the_helper_is_loaded_as_code(tool, first_segment_end):
    stock = synthetic_appfw(tool, first_segment_end=first_segment_end)
    patched, _ = tool.patch_appfw_bytes(stock)
    assert HELPER_VA + len(tool.HELPER) <= DATA_START
    assert read(patched, HELPER_VA, len(tool.HELPER)) == tool.HELPER
    changed = [(old, new) for old, new in zip(loads(stock), loads(patched)) if old != new]
    assert len(changed) == 1
    (flags, offset, va, _, _), (*start, size, memory) = changed[0]
    assert start == [flags, offset, va] and flags == 5
    assert size == memory and va + size == HELPER_VA + len(tool.HELPER)


@pytest.fixture(scope="module")
def helper(tmp_path_factory):
    """The C source of the helper, built for this computer, with a recorder in place of Sony's setter."""
    compiler = shutil.which("cc")
    if not compiler:
        pytest.skip("needs a C compiler")
    folder = tmp_path_factory.mktemp("helper")
    (folder / "camera.c").write_text("""
        #include <stdint.h>
        const uint32_t existing_mask_colors[16] = {100,101,102,103,104,105,106,107,108,109,110,111,112,113,114,115};
        uint32_t existing_mask_level;
        int32_t calls[8][7], count;
        void existing_set_fill(void *view, int32_t child, int32_t visible, const int32_t *r, uint32_t color) {
            int32_t row[7] = {child, visible, r[0], r[1], r[2], r[3], (int32_t)color};
            (void)view;
            for (int i = 0; i < 7; i++) calls[count][i] = row[i];
            count++;
        }
        void start(uint32_t level) { existing_mask_level = level; count = 0; }
    """, encoding="utf-8")
    library = folder / "helper.so"
    subprocess.run([compiler, "-shared", "-fPIC", "-O1", "-Wall", "-Wextra", "-Werror", "-o", str(library),
                    str(TOOL_DIR / "marker_mask.c"), str(folder / "camera.c")], check=True)
    camera = ctypes.CDLL(str(library))

    def run(level: int, picture: tuple[int, int, int, int], second_line_end: int, pair: int) -> list[tuple[int, ...]]:
        camera.start(ctypes.c_uint32(level))
        camera.marker_mask(None, (ctypes.c_int32 * 4)(*picture), second_line_end, pair)
        rows = (ctypes.c_int32 * 7 * 8).in_dll(camera, "calls")
        return [tuple(rows[i]) for i in range(ctypes.c_int32.in_dll(camera, "count").value)]
    return run


MOVIE_PICTURE = (0, 60, 640, 360)


def test_areas_reach_from_the_lines_to_the_edges_of_the_screen(helper):
    # 4:3 in a 16:9 picture: lines at 78..82 and 558..562. 2.39:1: lines at 104..108 and 372..376.
    assert helper(15, MOVIE_PICTURE, 562, 8) == [(8, 1, 0, 0, 78, 480, 115), (9, 1, 562, 0, 78, 480, 115)]
    assert helper(15, MOVIE_PICTURE, 376, 10) == [(10, 1, 0, 0, 640, 104, 115), (11, 1, 0, 376, 640, 104, 115)]
    # A picture that does not start at the edge of the screen
    assert helper(1, (40, 0, 560, 480), 502, 8) == [(8, 1, 0, 0, 138, 480, 101), (9, 1, 502, 0, 138, 480, 101)]


def test_each_level_has_its_own_color(helper):
    for level in range(1, 16):
        assert {row[6] for row in helper(level, MOVIE_PICTURE, 562, 8)} == {100 + level}


@pytest.mark.parametrize("level", [0, 16, 0xFFFFFFFF])
def test_level_zero_and_unknown_levels_leave_only_the_lines(helper, level):
    for pair in (8, 10):
        assert helper(level, MOVIE_PICTURE, 376, pair) == [(pair, 0, 0, 0, 0, 0, 0), (pair + 1, 0, 0, 0, 0, 0, 0)]


@pytest.mark.parametrize("picture", [(0, 0, 0, 0), (0, 0, 640, 0), (0, 0, 0, 480)])
def test_no_area_as_long_as_the_picture_is_empty(helper, picture):
    assert [row[1] for pair in (8, 10) for row in helper(15, picture, 2, pair)] == [0] * 4


def test_no_area_when_the_lines_touch_the_edge_of_the_screen(helper):
    assert [row[1] for row in helper(15, (0, 0, 640, 480), 642, 8)] == [0, 0]
    assert [row[1] for row in helper(15, (0, 0, 640, 480), 480, 10)] == [0, 0]


# The tool

def test_only_the_listed_bytes_change(tool):
    stock = synthetic_appfw(tool)
    patched, summary = tool.patch_appfw_bytes(stock)
    listed = {int(edit["file_offset"], 16) + i for edit in summary["edits"] for i in range(len(edit["new"]) // 2)}
    assert len(patched) == len(stock)
    assert {i for i in range(len(stock)) if stock[i] != patched[i]} <= listed


@pytest.mark.parametrize("va, data", [
    (CODE_VA, b"\0"),                                  # another line setter
    (SETTER_VA + 0xC, b"\0"),                          # next to an edit
    (ACROSS_LINES_VA + 0x18, b"\0"),                   # a part that the new code jumps over
    (COLORS_VA + 60, b"\0"),                           # other colors
    (ENTRY_VA, b"\0"), (ENTRY_VA + 0x64, b"\0"),       # another menu entry
    (OPTIONS_VA + OPTION_SIZE * 9 + 0x34, b"\0"),      # another option
    (0x051EB040, b"\0"), (0x051EB048, b"\2"),          # another lock, one more action
    (0x044A5F28, b"\0"), (0x044A5F2C, b"\0"),          # another action, another setting
    (RELOCATION_VA, b"\0"), (CHECK_VA, b"\0"),         # another pointer
    (HELPER_VA + 8, b"\1"),                            # the space is taken
])
def test_refuses_other_contents(tool, va, data, tmp_path):
    source, target = tmp_path / "appFw.so", tmp_path / "out.so"
    source.write_bytes(synthetic_appfw(tool, {va: data}))
    with pytest.raises(ValueError, match="Unexpected"):
        tool.main(["--input", str(source), "--output", str(target)])
    assert not target.exists()


@pytest.mark.parametrize("layout", [
    {"changes": {0x050BBB00: b"\1"}, "first_segment_end": 0x050BBA57},     # other data between segment and helper
    {"extra_memory": 0x200},                                               # the segment goes on in memory
    {"first_segment_end": HELPER_VA + 0x10},                               # the segment already covers the space
    {"more_segments": ((HELPER_VA + 0x80, 0x20, 6, {}),)},                 # another segment is loaded there
])
def test_refuses_when_the_space_for_the_helper_is_in_use(tool, layout):
    with pytest.raises(ValueError, match="Unexpected contents"):
        tool.patch_appfw_bytes(synthetic_appfw(tool, **layout))


def test_refuses_an_incomplete_file(tool):
    image = synthetic_appfw(tool)
    end = max(offset + size for _, offset, _, size, _ in loads(image))
    assert tool.inspect_appfw(image[:end])["status"] == "stock"
    with pytest.raises(ValueError, match="incomplete"):
        tool.patch_appfw_bytes(image[:end - 1])


def test_reports_stock_patched_and_partial_files(tool):
    stock = synthetic_appfw(tool)
    patched, _ = tool.patch_appfw_bytes(stock)
    partial = synthetic_appfw(tool, {ENTRY_VA + 0x52: b"\1"})
    assert [tool.inspect_appfw(image)["status"] for image in (stock, patched, partial)] == ["stock", "patched", "partial"]
    for image in (patched, partial):
        with pytest.raises(ValueError, match="Unexpected"):
            tool.patch_appfw_bytes(image)


def test_command_line_never_overwrites(tool, tmp_path):
    source, target, report = tmp_path / "appFw.so", tmp_path / "new" / "appFw.so", tmp_path / "report.json"
    source.write_bytes(synthetic_appfw(tool))
    assert tool.main(["--input", str(source), "--verify-only"]) == 1
    assert tool.main(["--input", str(source), "--output", str(target), "--report", str(report)]) == 0
    assert tool.main(["--input", str(target), "--verify-only"]) == 0
    assert json.loads(report.read_text("utf-8"))["output_sha256"] == hashlib.sha256(target.read_bytes()).hexdigest()
    before = target.read_bytes()
    for output in (source, target):
        with pytest.raises(SystemExit):
            tool.main(["--input", str(source), "--output", str(output)])
    assert target.read_bytes() == before and source.read_bytes() == synthetic_appfw(tool)


@pytest.mark.parametrize("report", ["appFw.so", "out.so"])
def test_the_report_never_replaces_a_firmware_file(tool, tmp_path, report):
    source, target = tmp_path / "appFw.so", tmp_path / "out.so"
    source.write_bytes(synthetic_appfw(tool))
    with pytest.raises(SystemExit):
        tool.main(["--input", str(source), "--output", str(target), "--report", str(tmp_path / report)])
    assert source.read_bytes() == synthetic_appfw(tool) and not target.exists()


def reached(code: bytes, start: int) -> set[int]:
    """Addresses outside the code that it calls, or builds from an adrp and the add or ldr that uses it."""
    found, pages = set(), {}
    for index, (word,) in enumerate(struct.iter_unpack("<I", code)):
        here, base, low = start + 4 * index, word >> 5 & 31, word >> 10 & 0xFFF
        if word >> 26 == 0x25:  # bl
            found.add(here + 4 * ((word & 0x3FFFFFF ^ 0x2000000) - 0x2000000))
        elif word & 0x9F000000 == 0x90000000:  # adrp
            page = (word >> 5 & 0x7FFFF) << 2 | word >> 29 & 3
            pages[word & 31] = (here & ~0xFFF) + ((page ^ 0x100000) - 0x100000 << 12)
        elif base in pages and word & 0xFFC00000 in (0x91000000, 0xB9400000):  # add, ldr w
            found.add(pages.pop(base) + low * (1 if word >> 24 == 0x91 else 4))
    return found


def test_the_built_helper_uses_the_addresses_of_the_linker_script(shipped):
    script = (TOOL_DIR / "marker_mask.ld").read_text("utf-8")
    symbols = {name: int(va, 16) for name, va in re.findall(r"^(existing_\w+) = (0x[0-9a-f]+);", script, re.M)}
    assert symbols == {"existing_set_fill": CODE_VA, "existing_mask_colors": COLORS_VA, "existing_mask_level": LEVEL_VA}
    assert reached(shipped.HELPER, HELPER_VA) == set(symbols.values())


def test_manifest_sources_and_guides_match_the_tool(shipped):
    manifest = json.loads((TOOL_DIR / "reference-layout.json").read_text("utf-8"))
    assert (ROOT / manifest["patcher"]).is_file()
    listed = [(int(p["va"], 16), p["original_hex"], p["patched_hex"]) for p in manifest["patches"]]
    assert listed == [(e.va, e.stock.hex(), e.new.hex()) for e in shipped.EDITS]
    assert manifest["stock_code"]["sha256"] == shipped.CODE_SHA256
    helper = manifest["helper"]
    assert (int(helper["va"], 16), helper["bytes"]) == (HELPER_VA, len(shipped.HELPER))
    assert helper["sha256"] == hashlib.sha256(shipped.HELPER).hexdigest()
    for name, digest in helper["sources"].items():
        text = (TOOL_DIR / name).read_bytes().replace(b"\r\n", b"\n")
        assert hashlib.sha256(text).hexdigest() == digest, f"{name} changed: build the helper again"
    options = range(OPTIONS_VA, OPTIONS_VA + 16 * OPTION_SIZE)
    single = [va for va, *_ in listed if va not in options] + [HELPER_VA]
    repeated = {OPTIONS_VA + (va - OPTIONS_VA) % OPTION_SIZE for va, *_ in listed if va in options}
    for guide in ("README.md", "README.en.md"):
        text = (GUIDE_DIR / guide).read_text("utf-8")
        assert all(f"`0x{va:08X}`" in text for va in single)
        assert all(f"`0x{va:08X} + 0x80 × n`" in text for va in repeated)
