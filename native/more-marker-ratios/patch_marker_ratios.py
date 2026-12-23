"""More ratios for the movie Aspect Marker of the Sony ILCE-7M4 (A7 IV, 6.02 layout), in appFw.so.

Sony's drawing code, menu records and texts already know 9:16, 4:5, 1:1, 17:9, 1.91:1, 2:1 and 2.39:1.
They are only switched off for this model, in two read-only tables:
  - every menu option has one switch per camera model;
  - every setting has a list of the values this model accepts. A value that is missing there is
    greyed out in the menu, and a saved settings file that holds it is refused.

Mode "more" turns the seven ratios on in both tables. Mode "16-9" lets the entry 15:9 (1.67:1, almost
the same as the entry 1.66:1) show and draw 16:9. Mode "all" does both. Sony's own 16:9 entry depends
on a licence and stays as it is. Only data changes, no instruction.

Zero external dependencies (parses ELF64 little-endian PT_LOAD program headers directly).
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import struct
from typing import NamedTuple

PT_LOAD = 1
MODES = ("all", "more", "16-9")

SETTING = 0x64A                             # Marker Display -> Aspect Marker
RECORDS_VA, RECORD_SIZE = 0x04011070, 0x80  # its 16 menu options
TITLE, AFTER_HELP, SWITCH = 0x08, 0x14, 0x6A  # offsets in a record; SWITCH is the u16 of this model
ACCEPTED_VA = 0x04ABA890                    # one byte per marker value 0..16
SHAPES_VA = 0x037FA114                      # jump table of the drawing code, marker value 1..15

# Switches of the 19 other models, for the options this model lacks and for those it has
LACKED = (1,) * 6 + (0,) * 3 + (1,) * 10
OFFERED = (1,) * 8 + (0,) + (1,) * 10
# ratio: (position in the menu, marker value, title text, help text)
NEW_RATIOS = {
    "9:16": (1, 0x1, 0x021C6199, 0x021C6186),
    "4:5": (2, 0x2, 0x021C6197, 0x021C6184),
    "1:1": (3, 0x3, 0x0200A113, 0x021C617C),
    "17:9": (9, 0x8, 0x021C618F, 0x021C617B),
    "1.91:1": (12, 0xB, 0x021C6192, 0x021C617F),
    "2:1": (13, 0xC, 0x021C6193, 0x021C6180),
    "2.39:1": (15, 0xE, 0x021C6195, 0x021C6182),
}
FIFTEEN_NINE = (7, 0x7, 0x021C618D, 0x021C6179)
SIXTEEN_NINE_TITLE, SIXTEEN_NINE_HELP = 0x021C618E, 0x021C617A


class Edit(NamedTuple):
    group: str
    va: int
    stock: bytes
    new: bytes
    description: str


def _record_va(position: int) -> int:
    return RECORDS_VA + RECORD_SIZE * position


def _record(position: int, value: int, title: int, help_text: int, models: tuple[int, ...]) -> bytes:
    """A stock option record up to the switch of this model."""
    option, unused = 0x5C7 + position, 0xFFFFFFFF
    return struct.pack("<17I19H", option, option, title, unused, help_text, unused, 0x4CF, 0x100,
                       unused, unused, unused, unused, 0, value, SETTING, 0x4E21, 0x4E21, *models)


def _texts(title: int, help_text: int) -> bytes:
    return struct.pack("<3I", title, 0xFFFFFFFF, help_text)


EDITS = (
    *(Edit("more", _record_va(position) + SWITCH, b"\0\0", b"\1\0", f"show {ratio} in the menu")
      for ratio, (position, *_) in NEW_RATIOS.items()),
    Edit("more", ACCEPTED_VA, bytes.fromhex("0100000001010101000101000001000000"),
         bytes.fromhex("0101010101010101010101010101010000"), "accept the values of the seven ratios"),
    Edit("16-9", _record_va(FIFTEEN_NINE[0]) + TITLE, _texts(*FIFTEEN_NINE[2:]),
         _texts(SIXTEEN_NINE_TITLE, SIXTEEN_NINE_HELP), "name the entry 15:9 16:9"),
    Edit("16-9", SHAPES_VA, bytes.fromhex("0006090b0e1114171a1d202325282b"),
         bytes.fromhex("0006090b0e112b171a1d202325282b"), "draw 16:9 for this entry"),
)
_FIFTEEN_NINE_RECORD = _record(*FIFTEEN_NINE, OFFERED)
# Unchanged bytes that show that the edits hit the right records: (group, va, bytes)
CONTEXT = (
    *(("more", _record_va(fields[0]), _record(*fields, LACKED)) for fields in NEW_RATIOS.values()),
    ("16-9", _record_va(FIFTEEN_NINE[0]), _FIFTEEN_NINE_RECORD[:TITLE]),
    ("16-9", _record_va(FIFTEEN_NINE[0]) + AFTER_HELP, _FIFTEEN_NINE_RECORD[AFTER_HELP:] + b"\1\0"),
)


def parse_elf64_load_segments(raw: bytes) -> list[tuple[int, int, int]]:
    """Return list of (vaddr, offset, filesz) for all PT_LOAD segments in an ELF64 LE binary."""
    if len(raw) < 64 or raw[:4] != b"\x7fELF":
        raise ValueError("Input is not an ELF file")
    if raw[4] != 2 or raw[5] != 1:
        raise ValueError("Expected 64-bit little-endian ELF (AArch64 appFw.so)")
    e_phoff = struct.unpack_from("<Q", raw, 32)[0]
    e_phentsize, e_phnum = struct.unpack_from("<HH", raw, 54)
    if e_phentsize < 56 or e_phoff + e_phentsize * e_phnum > len(raw):
        raise ValueError("Malformed ELF program header table")
    loads: list[tuple[int, int, int]] = []
    for i in range(e_phnum):
        off = e_phoff + i * e_phentsize
        if struct.unpack_from("<I", raw, off)[0] == PT_LOAD:
            p_offset, p_vaddr, _p_paddr, p_filesz = struct.unpack_from("<QQQQ", raw, off + 8)
            loads.append((p_vaddr, p_offset, p_filesz))
    if not loads:
        raise ValueError("No PT_LOAD segments found in ELF")
    if any(p_offset + p_filesz > len(raw) for _, p_offset, p_filesz in loads):
        raise ValueError("The input file is incomplete: a part that the camera loads is missing at its end")
    return loads


def va_to_file_offset(loads: list[tuple[int, int, int]], va: int, size: int) -> int:
    for p_vaddr, p_offset, p_filesz in loads:
        if p_vaddr <= va and va + size <= p_vaddr + p_filesz:
            return p_offset + (va - p_vaddr)
    raise ValueError(f"VA {va:#x} (size {size}) is not mapped by any PT_LOAD file range")


def inspect_appfw(raw: bytes, mode: str = "all") -> dict:
    """Compare every edit of this mode, and the bytes around it, with the known contents."""
    loads = parse_elf64_load_segments(raw)
    groups = MODES[1:] if mode == "all" else (mode,)
    unexpected = []
    for group, va, expected in CONTEXT:
        offset = va_to_file_offset(loads, va, len(expected))
        if group in groups and raw[offset:offset + len(expected)] != expected:
            unexpected.append(hex(va))
    edits = []
    for edit in EDITS:
        if edit.group not in groups:
            continue
        offset = va_to_file_offset(loads, edit.va, len(edit.stock))
        current = raw[offset:offset + len(edit.stock)]
        state = "stock" if current == edit.stock else "patched" if current == edit.new else "unexpected"
        if state == "unexpected":
            unexpected.append(hex(edit.va))
        edits.append({"group": edit.group, "va": hex(edit.va), "file_offset": hex(offset), "state": state,
                      "original": edit.stock.hex(), "new": edit.new.hex(), "description": edit.description})
    states = {edit["state"] for edit in edits}
    status = "invalid" if unexpected else states.pop() if len(states) == 1 else "partial"
    return {"status": status, "mode": mode, "sha256": hashlib.sha256(raw).hexdigest(),
            "unexpected": unexpected, "edits": edits}


def patch_appfw_bytes(raw: bytes, mode: str = "all") -> tuple[bytes, dict]:
    before = inspect_appfw(raw, mode)
    if before["status"] != "stock":
        where = f" at {', '.join(before['unexpected'])}" if before["unexpected"] else ""
        raise ValueError(f"Unexpected contents{where}: status {before['status']}, expected stock; nothing written")
    out = bytearray(raw)
    for edit in before["edits"]:
        offset, new = int(edit["file_offset"], 16), bytes.fromhex(edit["new"])
        out[offset:offset + len(new)] = new
    result = bytes(out)
    after = inspect_appfw(result, mode)
    if after["status"] != "patched" or len(result) != len(raw):
        raise RuntimeError("Post-patch verification failed")
    return result, {"mode": mode, "input_sha256": before["sha256"], "output_sha256": after["sha256"],
                    "bytes": len(result), "edits": after["edits"]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Add ratios to the movie Aspect Marker of the A7M4 (6.02) in appFw.so.")
    parser.add_argument("--input", required=True, type=Path, help="Input appFw.so path")
    parser.add_argument("--output", type=Path, help="Output appFw.so path (must not exist)")
    parser.add_argument("--mode", choices=MODES, default="all",
                        help="more: seven ratios; 16-9: the entry 15:9 becomes 16:9; all: both (default)")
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
        report = inspect_appfw(raw, args.mode)
    else:
        patched, report = patch_appfw_bytes(raw, args.mode)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_bytes(patched)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.report:
        args.report.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if report.get("status", "patched") == "patched" else 1


if __name__ == "__main__":
    raise SystemExit(main())
