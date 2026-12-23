"""Method 20, "Level on Histogram": the switch lives in Sony's hidden setting 0x081d, whose factory value is 3."""
from __future__ import annotations

from collections import defaultdict
import importlib.util
import json
from pathlib import Path
import re
import struct

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOOKS = (ROOT / "native/exposure-waveform-v2/wfm2_ap_hooks.S").read_text("utf-8")
MENU = json.loads(
    (ROOT / "native/exposure-waveform-v2/reference-layout.json").read_text("utf-8")
)["ap"]["display_option_menu"]
STOCK = "stock"


def _builder():
    path = ROOT / "native/usb-ssd-recording/build_usb_ssd_ap_uxc.py"
    spec = importlib.util.spec_from_file_location("build_usb_ssd_ap_uxc_level", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(name: str, *, x0: int = 0, x1: int = 0, stored: int = 0):
    """Execute one of the short AArch64 functions; anything it hands back to Sony's code is reported as STOCK."""
    body = re.search(rf"^{name}:\n(.*?)^\.size {name}\b", HOOKS, re.S | re.M).group(1)
    lines = [line for line in (re.sub(r"/\*.*?\*/", "", raw).strip() for raw in body.splitlines()) if line]
    regs, flags, at = {"0": x0, "1": x1}, (0, 0), 0

    def value(text: str) -> int:
        return int(text[1:], 0) if text.startswith("#") else regs[text[1:]]

    conditions = {"eq": lambda a, b: a == b, "ne": lambda a, b: a != b, "lo": lambda a, b: a < b}
    while True:
        op, _, rest = lines[at].partition(" ")
        args = [part.strip() for part in rest.split(",")]
        at += 1
        if op == "ret":
            return regs["0"]
        if op.endswith(":"):
            continue
        if op == "cmp":
            flags = value(args[0]), value(args[1])
        elif op == "cset":
            regs[args[0][1:]] = int(conditions[args[1]](*flags))
        elif op == "mov":
            regs[args[0][1:]] = value(args[1])
        elif op == "adrp":
            assert args[1] == "wfm2_native_081d_val"
        elif op == "ldr":
            assert "wfm2_native_081d_val" in rest
            regs[args[0][1:]] = stored
        elif op.startswith("b."):
            if conditions[op[2:]](*flags):
                at = lines.index(args[0] + ":")
        elif op in ("add", "ldrb"):
            return STOCK
        else:
            raise AssertionError(f"{name}: unexpected instruction {lines[at - 1]!r}")


@pytest.mark.parametrize("entry, valid", [("waveform_toggle", {0, 1}), ("histogram_level_toggle", {0, 1, 3})])
def test_value_check_accepts_off_on_and_the_factory_value_only(entry, valid):
    # The camera checks every setting of a saved settings file. A refused value can refuse the whole file. A setting that
    # still has Sony's default check is skipped without a message, so the owner's saved choice would not come back.
    toggle = MENU[entry]
    assert toggle["factory_value"] in valid
    slot = int(toggle["validator_rela_va"], 16)
    assert slot in _builder().DISPLAY_OPTION_RELA, "this setting keeps the default check, a saved choice would be lost"
    default_check, check = _builder().DISPLAY_OPTION_RELA[slot]
    assert default_check == 0x0294FF0C
    assert {value for value in (*range(10), 0x7FFFFFFF, 0xFFFFFFFF) if _run(check, x0=value)} == valid


def test_factory_values_are_the_ones_sony_stores():
    assert MENU["waveform_toggle"]["factory_value"] == 1
    assert MENU["histogram_level_toggle"]["factory_value"] == 3


@pytest.mark.parametrize("stored, raw", [(0, 0), (1, 1), (3, 0)])
def test_menu_shows_on_only_for_on_and_off_for_the_factory_value(stored, raw):
    getter = _builder().DISPLAY_OPTION_RELA[0x059489F8 + 0x78][1]
    assert _run(getter, stored=stored) == raw


def test_menu_entry_is_never_greyed_out():
    # Sony greys the setting out while recording and with HDMI, USB power or Wi-Fi; the level stays useful there.
    disabled = _builder().DISPLAY_OPTION_RELA[0x059489F8 + 0xA8][1]
    assert _run(disabled) == 0


def test_both_options_can_be_chosen_in_every_state():
    # Sony also locks the single options. The number at +0x74 selects the function that reports the lock; 0x1086 = none.
    memory = defaultdict(int)

    def getva(va: int, size: int) -> bytes:
        return bytes(memory[va + i] for i in range(size))

    def putva(va: int, data: bytes) -> None:
        memory.update((va + i, byte) for i, byte in enumerate(data))

    on, off, entry = 0x04037770, 0x040377F0, 0x059489F8
    for va, fmt, *values in (  # Sony's records as far as the builder checks them
        (entry, "<I", 0x021C6D92), (entry + 0x0C, "<I", 0x021C6D7F), (entry + 0x2C, "<II", 1, 0x10000),
        (entry + 0x54, "<I", 9), (entry + 0x90, "<B", 1),
        (on + 0x08, "<I", 0x021C6213), (on + 0x10, "<I", 0x021C6D93), (on + 0x34, "<I", 0), (on + 0x74, "<H", 0x0AD8),
        (off + 0x08, "<I", 0x021C6211), (off + 0x10, "<I", 0x021C6D81), (off + 0x34, "<I", 1), (off + 0x74, "<H", 0x0AD9),
    ):
        putva(va, struct.pack(fmt, *values))

    _builder().patch_level_menu(getva, putva)

    assert getva(entry + 0x54, 4) == struct.pack("<I", 2)
    for option, raw in ((on, 1), (off, 0)):
        assert getva(option + 0x34, 4) == struct.pack("<I", raw)
        assert getva(option + 0x74, 2) == struct.pack("<H", 0x1086)


@pytest.mark.parametrize("hook, column", [("wfm2_evf_hist_disp_hook", 30), ("wfm2_lcd_hist_disp_hook", 5)])
def test_level_is_added_only_when_switched_on(hook, column):
    assert _run(hook, x1=column, stored=1) == 1
    assert _run(hook, x1=column, stored=3) == STOCK
    assert _run(hook, x1=column, stored=0) == STOCK
    assert _run(hook, x1=column + 1, stored=1) == STOCK


def test_level_follows_the_owners_choice_not_the_value_after_sonys_blocking_rules():
    # 0x07ff1a38 holds the value after Sony's rules: 0 while recording and with HDMI, USB power, Wi-Fi or USB host mode.
    # 0x07ff1a40 holds what the owner chose in the menu.
    assert _builder().LEVEL_CHOICE_VA == 0x07FF1A40
    assert int(MENU["histogram_level_toggle"]["native_val_va"], 16) == 0x07FF1A40


def test_the_build_uses_the_address_the_menu_patch_and_the_functions():
    # The tests above check the parts one by one. The build is only right if it uses them.
    source = (ROOT / "native/usb-ssd-recording/build_usb_ssd_ap_uxc.py").read_text("utf-8")
    assert '"wfm2_native_081d_val": LEVEL_CHOICE_VA,' in source
    assert "\n    patch_level_menu(getva, putva)\n" in source
    assert "\n        **DISPLAY_OPTION_RELA,\n" in source
