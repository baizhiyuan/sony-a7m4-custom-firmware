"""Dark area outside the movie Aspect Marker of the Sony ILCE-7M4 (A7 IV, 6.02 layout), in appFw.so.

The marker only draws two thin lines. The view that draws them always hides a second pair of rectangles.
This patch lays that pair over the areas outside the lines. Its color comes from Sony's photo aspect mask:
black in 16 steps, chosen with Sony's own menu entry for it. Four kinds of change:
  - menu: the entry and its 16 levels belong to photos on other models, show them for movies on this one;
  - setting: it is marked as missing on this model, and eight rules lock it, among them all movie modes. Free it;
  - code: three short places in the marker view, see hooks.S;
  - helper: marker_mask.c, built into the unused space behind the first segment, which grows to cover it.

Zero external dependencies (parses ELF64 little-endian PT_LOAD program headers directly).
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import struct
from typing import NamedTuple

PT_LOAD, EXECUTABLE = 1, 1
SIZES_IN_HEADER = 32                        # p_filesz and p_memsz in a program header

SETTING = 0x647                             # opacity of the area outside the aspect marker, 0..15
ENTRY_VA = 0x0596F750                       # its menu entry
OPTIONS_VA, OPTION_SIZE = 0x04028BF0, 0x80  # the 16 options of this entry
SLIDER_SCREEN, LIST_SCREEN = 0xFC, 0x2ED    # no entry of this model uses the slider screen
MODELS = (1, 1, 1, 1, 1, 1, 1, 1, 0, 1, 1, 1, 0, 0, 1, 0, 0, 0, 0, 0)  # who gets them, the A7M4 is the last one
CHECK_VA, RELOCATION_VA = 0x056157B8, 0x0092A980  # pointer to the check of a stored value, its relocation entry
NOT_ON_THIS_MODEL, ALWAYS_VALID = 0x0294FF0C, 0x0294FF04
# What locks the setting. One record per camera state: pointer to its actions, and their count, which is 1 each time.
LOCKS = (
    (0x051AF560, 0x0444DC48), (0x051ABDF0, 0x04446918), (0x051ABDE0, 0x04446908),  # aspect ratio of photos
    (0x051EB040, 0x044A5F28), (0x051E6F80, 0x0449E268), (0x051F04C0, 0x044AD7B8),  # movie, S&Q and other modes
    (0x0521A910, 0x04506B30), (0x052266E0, 0x045163C8),                            # another state of the camera
)
LOCK_WHOLE_SETTING, SETTING_IN_RULES = 0x206, 0xCF9  # the action, and the number of the setting in these rules
COLORS_VA = 0x037E5B28                      # 16 color ids, black from clear to solid
CODE_VA, CODE_END = 0x018ACBB4, 0x018ACF24  # line setter and the two functions that place the lines
CODE_SHA256 = "403d9815aa804ce43c35ffc44e33e36fcb7e713e133a10c6a23adda9f3be4d31"  # stock

HELPER_VA = 0x050BC4E0
HELPER = bytes.fromhex(
    "ffc301d1887901b0f65705a9f44f06a9f303032af403022af50300aa16014fb9fe0b00f9fc6f02a9fa6703a9c8060051"
    "f85f04a91f39007108010054280840b91f050071ab000054280c40b91f010071f7d79f1a02000014f7031f2a7f220071"
    "8b0180520c018052ea079f1a8b018b9a183c805219508052e9031f2a2a586ab8e8031f2a2b686bb83a03981a5b39ffb0"
    "7ba32c916a050a0b2b0080524a01144b4a01096bfc030b2ae2d3971a7f220071ff7f00a9c1000054a200003601011d32"
    "e90300b9ea63012905000014c20000360101130be9e70029ea0f00b9647b76b803000014e4031f2a0101130be3030091"
    "e00315aa78c11f97eb031f2a28008052e903142aea031a2adcfc0737f44f46a9f65745a9f85f44a9fa6743a9fc6f42a9"
    "fe0b40f9ffc30191c0035fd6"
)


class Edit(NamedTuple):
    va: int
    stock: bytes
    new: bytes
    description: str


class Segment(NamedTuple):
    header: int
    flags: int
    offset: int
    va: int
    size: int
    memory: int


def _words(*values: int) -> bytes:
    return struct.pack(f"<{len(values)}I", *values)


def _entry() -> bytes:
    """The stock menu entry up to its setting number."""
    unused, any_state = 0xFFFFFFFF, 0x20000001
    return (_words(0x21C6189, unused, unused, 0x21C618A, unused, 0xCA4, any_state, any_state, SLIDER_SCREEN, 0x4CF)
            + bytes((1, 0)) + struct.pack("<21H", 1, *MODELS) + _words(16, OPTIONS_VA, 0, unused, SETTING))


def _option(level: int) -> bytes:
    """A stock option record."""
    titles = (*range(0x200A079, 0x200A071, -1), 0x200A568, 0x200A569, *range(0x200A562, 0x200A568))
    unused = 0xFFFFFFFF
    return (_words(0x5B3 + level, 0x5B3 + level, titles[level], unused, 0x21C6187, unused, 0x4CF, 1,
                   unused, unused, unused, unused, 0, level, SETTING, 0x4E21, 0x4E21) + struct.pack("<20H", *MODELS))


def _option_edits(level: int) -> tuple[Edit, Edit]:
    va = OPTIONS_VA + OPTION_SIZE * level
    return (Edit(va + 0x1C, b"\1\0", b"\0\1", f"menu: level {level} for movies instead of photos"),
            Edit(va + 0x6A, b"\0\0", b"\1\0", f"menu: level {level} on this model"))


_CHECK = struct.pack("<Q", NOT_ON_THIS_MODEL), struct.pack("<Q", ALWAYS_VALID)
EDITS = (
    Edit(ENTRY_VA + 0x20, _words(SLIDER_SCREEN), _words(LIST_SCREEN), "menu: open the entry as an ordinary list"),
    Edit(ENTRY_VA + 0x28, b"\1\0", b"\0\1", "menu: the entry for movies instead of photos"),
    Edit(ENTRY_VA + 0x52, b"\0\0", b"\1\0", "menu: the entry on this model"),
    *(edit for level in range(16) for edit in _option_edits(level)),
    Edit(RELOCATION_VA + 16, *_CHECK, "setting: exists on this model (address that the loader writes)"),
    Edit(CHECK_VA, *_CHECK, "setting: exists on this model (the same address in place)"),
    *(Edit(record + 8, struct.pack("<Q", 1), struct.pack("<Q", 0), f"setting: remove lock {number} of {len(LOCKS)}")
      for number, (record, _) in enumerate(LOCKS, 1)),
    Edit(0x018ACCA8, bytes.fromhex("c20088522241a0722100821a"), bytes.fromhex("221800112100821a2183811a"),
         "code: a color selector above 1 is a color id"),
    Edit(0x018ACD68, bytes.fromhex("e30315aa7302004be00317aa040080520200805201018052bf7f0829bf7f09298bffff97"),
         bytes.fromhex("7302004b820240b94200130b42080011e10314aae00317aa03018052d73de09409000014"),
         "code: lines on the left and right, darken the areas beside them"),
    Edit(0x018ACED0, bytes.fromhex("bf7f0829e30315aae00316aa040080520200805241018052"),
         bytes.fromhex("62120011e10314aae00316aa43018052803de0940b000014"),
         "code: lines above and below, darken the areas beyond them"),
)
# Stock records that hold an edit or that the helper reads. Everything in them has to match.
RECORDS = (
    (ENTRY_VA, _entry()),
    *((OPTIONS_VA + OPTION_SIZE * level, _option(level)) for level in range(16)),
    (RELOCATION_VA, struct.pack("<QQ", CHECK_VA, 0x403) + _CHECK[0]),
    (CHECK_VA, _CHECK[0] + bytes(16)),
    *((record, struct.pack("<QQ", actions, 1)) for record, actions in LOCKS),
    *((actions, _words(LOCK_WHOLE_SETTING, SETTING_IN_RULES, SETTING_IN_RULES)) for _, actions in LOCKS),
    (COLORS_VA, _words(*(0x2094000 + n for n in (0x54, 0x62, 0x65, 0x4C, 0x5E, 0x5B, 0x40, 0x5C,
                                                0x63, 0x69, 0x6A, 0x4A, 0x44, 0x46, 0x59, 0x52)))),
)


def parse_elf64_load_segments(raw: bytes) -> list[Segment]:
    if len(raw) < 64 or raw[:4] != b"\x7fELF":
        raise ValueError("Input is not an ELF file")
    if raw[4] != 2 or raw[5] != 1:
        raise ValueError("Expected 64-bit little-endian ELF (AArch64 appFw.so)")
    e_phoff = struct.unpack_from("<Q", raw, 32)[0]
    e_phentsize, e_phnum = struct.unpack_from("<HH", raw, 54)
    if e_phentsize < 56 or e_phoff + e_phentsize * e_phnum > len(raw):
        raise ValueError("Malformed ELF program header table")
    segments = []
    for header in range(e_phoff, e_phoff + e_phentsize * e_phnum, e_phentsize):
        kind, flags, offset, va, _, size, memory = struct.unpack_from("<IIQQQQQ", raw, header)
        if kind == PT_LOAD:
            segments.append(Segment(header, flags, offset, va, size, memory))
    if not segments:
        raise ValueError("No PT_LOAD segments found in ELF")
    if any(segment.offset + segment.size > len(raw) for segment in segments):
        raise ValueError("The input file is incomplete: a part that the camera loads is missing at its end")
    return segments


def va_to_file_offset(segments: list[Segment], va: int, size: int) -> int:
    for segment in segments:
        if segment.va <= va and va + size <= segment.va + segment.size:
            return segment.offset + (va - segment.va)
    raise ValueError(f"VA {va:#x} (size {size}) is not mapped by any PT_LOAD file range")


def _without_edits(raw: bytes, segments: list[Segment], va: int, size: int) -> bytes:
    """Current contents, with the stock bytes laid over every edited place."""
    offset = va_to_file_offset(segments, va, size)
    contents = bytearray(raw[offset:offset + size])
    for edit in EDITS:
        if va <= edit.va and edit.va + len(edit.stock) <= va + size:
            contents[edit.va - va:edit.va - va + len(edit.stock)] = edit.stock
    return bytes(contents)


def _state(current: bytes, stock: bytes, new: bytes) -> str:
    return "stock" if current == stock else "patched" if current == new else "unexpected"


def _row(raw: bytes, va: int, offset: int, stock: bytes, new: bytes, description: str) -> dict:
    return {"va": hex(va), "file_offset": hex(offset), "state": _state(raw[offset:offset + len(new)], stock, new),
            "original": stock.hex(), "new": new.hex(), "description": description}


def _helper_rows(raw: bytes, segments: list[Segment]) -> list[dict]:
    """The helper itself, and the size of the code segment in front of it."""
    home = max((s for s in segments if s.flags & EXECUTABLE and s.va <= HELPER_VA), key=lambda s: s.va + s.size,
               default=None)
    if home is None:
        raise ValueError("Unexpected contents: no code segment in front of the helper")
    end = HELPER_VA + len(HELPER)
    offset, file_end = home.offset + HELPER_VA - home.va, home.offset + end - home.va
    helper = _row(raw, HELPER_VA, offset, bytes(len(HELPER)), HELPER, "helper: marker_mask.c")
    grown = struct.pack("<QQ", end - home.va, end - home.va)
    size_offset = home.header + SIZES_IN_HEADER
    sizes = raw[size_offset:size_offset + len(grown)]
    size = _row(raw, home.va, size_offset, sizes, grown, "helper: size of the code segment that loads it")
    if sizes == grown:
        size["state"] = "patched"
    else:
        used_from = home.offset + home.size
        taken = any(s is not home and ((s.offset < file_end and used_from < s.offset + s.size)
                                       or (s.va < end and home.va + home.size < s.va + s.memory)) for s in segments)
        if home.size != home.memory or home.va + home.size > HELPER_VA or taken or any(raw[used_from:offset]):
            size["state"] = "unexpected"
    return [helper, size]


def inspect_appfw(raw: bytes) -> dict:
    """Compare every edit, and the records and functions around it, with the known contents."""
    segments = parse_elf64_load_segments(raw)
    edits = [_row(raw, edit.va, va_to_file_offset(segments, edit.va, len(edit.new)), *edit[1:]) for edit in EDITS]
    edits += _helper_rows(raw, segments)
    unexpected = [edit["va"] for edit in edits if edit["state"] == "unexpected"]
    unexpected += [hex(va) for va, stock in RECORDS if _without_edits(raw, segments, va, len(stock)) != stock]
    code = _without_edits(raw, segments, CODE_VA, CODE_END - CODE_VA)
    if hashlib.sha256(code).hexdigest() != CODE_SHA256:
        unexpected.append(hex(CODE_VA))
    states = {edit["state"] for edit in edits}
    status = "invalid" if unexpected else states.pop() if len(states) == 1 else "partial"
    return {"status": status, "sha256": hashlib.sha256(raw).hexdigest(), "unexpected": unexpected, "edits": edits}


def patch_appfw_bytes(raw: bytes) -> tuple[bytes, dict]:
    before = inspect_appfw(raw)
    if before["status"] != "stock":
        where = f" at {', '.join(before['unexpected'])}" if before["unexpected"] else ""
        raise ValueError(f"Unexpected contents{where}: status {before['status']}, expected stock; nothing written")
    out = bytearray(raw)
    for edit in before["edits"]:
        offset, new = int(edit["file_offset"], 16), bytes.fromhex(edit["new"])
        out[offset:offset + len(new)] = new
    result = bytes(out)
    after = inspect_appfw(result)
    if after["status"] != "patched" or len(result) != len(raw):
        raise RuntimeError("Post-patch verification failed")
    return result, {"input_sha256": before["sha256"], "output_sha256": after["sha256"], "bytes": len(result),
                    "edits": [{**edit, "original": old["original"]} for edit, old in zip(after["edits"], before["edits"])]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Darken the area outside the movie Aspect Marker of the A7M4 (6.02) in appFw.so.")
    parser.add_argument("--input", required=True, type=Path, help="Input appFw.so path")
    parser.add_argument("--output", type=Path, help="Output appFw.so path (must not exist)")
    parser.add_argument("--verify-only", action="store_true", help="Only check whether the input is already patched")
    parser.add_argument("--report", type=Path, help="Optional JSON report path")
    args = parser.parse_args(argv)

    if not args.verify_only:
        if not args.output:
            parser.error("--output is required unless --verify-only is set")
        if args.output.exists():
            parser.error(f"Refusing to overwrite existing output: {args.output}")

    if args.report and args.report.resolve() in {path.resolve() for path in (args.input, args.output) if path}:
        parser.error("--report must not name the input or the output file")

    raw = args.input.read_bytes()
    if args.verify_only:
        report = inspect_appfw(raw)
    else:
        patched, report = patch_appfw_bytes(raw)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_bytes(patched)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.report:
        args.report.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if report.get("status", "patched") == "patched" else 1


if __name__ == "__main__":
    raise SystemExit(main())
