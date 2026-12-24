"""Offline unit tests for method 21 (more aspect-marker ratios). Synthetic data only, no Sony file."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import struct

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOL_DIR = ROOT / "native" / "more-marker-ratios"
GUIDE_DIR = ROOT / "methods" / "21-more-marker-ratios"

RECORDS_VA, RECORD_SIZE = 0x04011070, 0x80
A7M4_SWITCH = 0x44 + 2 * 19
ALLOWED_VA, ALLOWED = 0x04ABA890, bytes.fromhex("0100000001010101000101000001000000")
SHAPES_VA, SHAPES = 0x037FA114, bytes.fromhex("0006090b0e1114171a1d202325282b")
SETTING = 0x64A
# name: value, option id, title text, help text, shown on the A7M4
OPTIONS = {
    "Off": (0x0, 0x5C7, 0x0200A00F, 0x021C6188, 1),
    "9:16": (0x1, 0x5C8, 0x021C6199, 0x021C6186, 0),
    "4:5": (0x2, 0x5C9, 0x021C6197, 0x021C6184, 0),
    "1:1": (0x3, 0x5CA, 0x0200A113, 0x021C617C, 0),
    "4:3": (0x4, 0x5CB, 0x021C6196, 0x021C6183, 1),
    "13:9": (0x5, 0x5CC, 0x021C618B, 0x021C6177, 1),
    "14:9": (0x6, 0x5CD, 0x021C618C, 0x021C6178, 1),
    "15:9": (0x7, 0x5CE, 0x021C618D, 0x021C6179, 1),
    "16:9": (0xF, 0x5CF, 0x021C618E, 0x021C617A, 0),
    "17:9": (0x8, 0x5D0, 0x021C618F, 0x021C617B, 0),
    "1.66:1": (0x9, 0x5D1, 0x021C6190, 0x021C617D, 1),
    "1.85:1": (0xA, 0x5D2, 0x021C6191, 0x021C617E, 1),
    "1.91:1": (0xB, 0x5D3, 0x021C6192, 0x021C617F, 0),
    "2:1": (0xC, 0x5D4, 0x021C6193, 0x021C6180, 0),
    "2.35:1": (0xD, 0x5D5, 0x021C6194, 0x021C6181, 1),
    "2.39:1": (0xE, 0x5D6, 0x021C6195, 0x021C6182, 0),
}
NEW_RATIOS = ("9:16", "4:5", "1:1", "17:9", "1.91:1", "2:1", "2.39:1")


@pytest.fixture(scope="module")
def tool():
    spec = importlib.util.spec_from_file_location("patch_marker_ratios", TOOL_DIR / "patch_marker_ratios.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def record_va(name: str) -> int:
    return RECORDS_VA + RECORD_SIZE * list(OPTIONS).index(name)


def record(name: str) -> bytes:
    value, option_id, title, help_text, shown = OPTIONS[name]
    others = [1] * 8 + [0] + [1] * 10 if shown else [1] * 6 + [0] * 3 + [1] * 10
    return struct.pack("<17I20H20x", option_id, option_id, title, 0xFFFFFFFF, help_text, 0xFFFFFFFF, 0x4CF, 0x100,
                       *[0xFFFFFFFF] * 4, 0, value, SETTING, 0x4E21, 0x4E21, *others, shown)


def synthetic_appfw(changes: dict[int, bytes] | None = None) -> bytes:
    segments = {
        0x037FA000: {SHAPES_VA: SHAPES},
        0x04011000: {record_va(name): record(name) for name in OPTIONS},
        0x04ABA000: {ALLOWED_VA: ALLOWED},
    }
    header = bytearray(0x1000)
    header[:7] = b"\x7fELF\x02\x01\x01"
    struct.pack_into("<HHIQQQIHHHHHH", header, 16, 3, 183, 1, 0, 64, 0, 0, 64, 56, len(segments), 64, 0, 0)
    body = bytearray()
    for index, (start, contents) in enumerate(segments.items()):
        page = bytearray(0x1000)
        for va, data in (*contents.items(), *(changes or {}).items()):
            if start <= va < start + len(page):
                page[va - start:va - start + len(data)] = data
        struct.pack_into("<IIQQQQQQ", header, 64 + 56 * index, 1, 5, len(header) + len(body), start, start,
                         len(page), len(page), 0x1000)
        body += page
    return bytes(header + body)


def read(image: bytes, va: int, size: int) -> bytes:
    for index in range(3):
        offset, start = struct.unpack_from("<QQ", image, 64 + 56 * index + 8)
        if start <= va < start + 0x1000:
            return image[offset + va - start:offset + va - start + size]
    raise AssertionError(hex(va))


def shown(image: bytes, name: str) -> int:
    return struct.unpack("<H", read(image, record_va(name) + A7M4_SWITCH, 2))[0]


def test_more_ratios_appear_in_the_menu_and_their_values_are_allowed(tool):
    patched, _ = tool.patch_appfw_bytes(synthetic_appfw(), mode="more")
    assert [name for name in OPTIONS if shown(patched, name)] == [name for name in OPTIONS if name != "16:9"]
    allowed = read(patched, ALLOWED_VA, len(ALLOWED))
    # A value that is shown but not allowed would be greyed out, and a settings file that holds it could not be loaded.
    assert {OPTIONS[name][0] for name in OPTIONS if shown(patched, name)} == {i for i, ok in enumerate(allowed) if ok}


def test_sixteen_nine_takes_the_place_of_fifteen_nine(tool):
    patched, _ = tool.patch_appfw_bytes(synthetic_appfw(), mode="16-9")
    shapes = read(patched, SHAPES_VA, len(SHAPES))
    assert shapes[OPTIONS["15:9"][0] - 1] == SHAPES[OPTIONS["16:9"][0] - 1]
    assert [i for i in range(len(SHAPES)) if shapes[i] != SHAPES[i]] == [OPTIONS["15:9"][0] - 1]
    title, _, help_text = struct.unpack("<3I", read(patched, record_va("15:9") + 8, 12))
    assert (title, help_text) == OPTIONS["16:9"][2:4]
    # The option that Sony ties to a licence stays hidden.
    assert shown(patched, "16:9") == 0 and read(patched, ALLOWED_VA, len(ALLOWED)) == ALLOWED


def test_both_parts_change_only_the_listed_bytes(tool):
    stock = synthetic_appfw()
    patched, summary = tool.patch_appfw_bytes(stock)
    assert len(patched) == len(stock)
    listed = {int(edit["file_offset"], 16) + i for edit in summary["edits"] for i in range(len(edit["new"]) // 2)}
    assert {i for i in range(len(stock)) if stock[i] != patched[i]} <= listed
    assert len([i for i in range(len(stock)) if stock[i] != patched[i]]) == 7 + 7 + 1 + 2


@pytest.mark.parametrize("va, data", [
    (record_va("9:16"), b"\0"),                                  # another option id
    (record_va("1:1") + 8, b"\0"),                               # another title
    (record_va("2:1") + 0x34, b"\7"),                            # another value
    (record_va("4:5") + 0x38, b"\0"),                            # another setting
    (record_va("17:9") + 0x44, b"\0"),                           # another list of models
    (ALLOWED_VA + 16, b"\1"),                                    # another list of allowed values
    (SHAPES_VA, b"\1"),                                          # another drawing function
])
def test_refuses_other_contents(tool, va, data, tmp_path):
    source, target = tmp_path / "appFw.so", tmp_path / "out.so"
    source.write_bytes(synthetic_appfw({va: data}))
    with pytest.raises(ValueError, match="Unexpected"):
        tool.main(["--input", str(source), "--output", str(target)])
    assert not target.exists()


def test_refuses_an_incomplete_file(tool):
    with pytest.raises(ValueError, match="incomplete"):
        tool.patch_appfw_bytes(synthetic_appfw()[:-1])


def test_reports_the_state_of_each_part(tool):
    stock = synthetic_appfw()
    more, _ = tool.patch_appfw_bytes(stock, mode="more")
    both, _ = tool.patch_appfw_bytes(more, mode="16-9")
    assert both == tool.patch_appfw_bytes(stock)[0]
    states = [[tool.inspect_appfw(image, mode)["status"] for mode in ("more", "16-9", "all")]
              for image in (stock, more, both, synthetic_appfw({ALLOWED_VA: b"\0"}))]
    assert states == [["stock"] * 3, ["patched", "stock", "partial"], ["patched"] * 3,
                      ["invalid", "stock", "invalid"]]
    with pytest.raises(ValueError, match="Unexpected"):
        tool.patch_appfw_bytes(both)


def test_command_line_never_overwrites(tool, tmp_path):
    source, target, report = tmp_path / "appFw.so", tmp_path / "new" / "appFw.so", tmp_path / "report.json"
    source.write_bytes(synthetic_appfw())
    assert tool.main(["--input", str(source), "--verify-only"]) == 1
    assert tool.main(["--input", str(source), "--output", str(target), "--report", str(report)]) == 0
    assert tool.main(["--input", str(target), "--verify-only"]) == 0
    assert len(json.loads(report.read_text("utf-8"))["edits"]) == 10
    before = target.read_bytes()
    for output in (source, target):
        with pytest.raises(SystemExit):
            tool.main(["--input", str(source), "--output", str(output)])
    assert target.read_bytes() == before and source.read_bytes() == synthetic_appfw()


@pytest.mark.parametrize("report", ["appFw.so", "out.so"])
def test_the_report_never_replaces_a_firmware_file(tool, tmp_path, report):
    source, target = tmp_path / "appFw.so", tmp_path / "out.so"
    source.write_bytes(synthetic_appfw())
    with pytest.raises(SystemExit):
        tool.main(["--input", str(source), "--output", str(target), "--report", str(tmp_path / report)])
    assert source.read_bytes() == synthetic_appfw() and not target.exists()


def test_manifest_and_guides_describe_the_same_edits(tool):
    manifest = json.loads((TOOL_DIR / "reference-layout.json").read_text("utf-8"))
    assert (ROOT / manifest["patcher"]).is_file()
    listed = [(p["group"], int(p["va"], 16), p["original_hex"], p["patched_hex"]) for p in manifest["patches"]]
    assert listed == [(e.group, e.va, e.stock.hex(), e.new.hex()) for e in tool.EDITS]
    for guide in ("README.md", "README.en.md"):
        text = (GUIDE_DIR / guide).read_text("utf-8")
        assert all(name in text for name in (*NEW_RATIOS, "16:9"))
        assert all(f"0x{va:08X}" in text for _, va, _, _ in listed)
