"""The USB SSD builder must not drop the recording lock without saying so.

The menu and the daemon refuse to change the SSD slot while a movie is being
recorded. That lock depends on four hooked calls in the input appFw.so. All data
here is synthetic: a few branch instructions at the addresses the builder reads.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
BUILDER = ROOT / "native" / "usb-ssd-recording" / "build_usb_ssd_ap_uxc.py"

FULL_LOG_SET = (0x93A1070, (0x93A14D8, 0x93A15C0, 0x93A1634, 0x93A16A8))
LEAN_SET = (0x93A026C, (0x93A06DC, 0x93A0750, 0x93A07C4, 0x93A0838))
UNKNOWN_SET = (0x93A0F00, (0x93A06DC, 0x93A0750, 0x93A07C4, 0x93A0838))  # not a released build


def _load_builder():
    spec = importlib.util.spec_from_file_location("usb_ssd_builder_lock_test", BUILDER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


builder = _load_builder()


class _Section:
    def data(self) -> bytes:
        return b""


class _Elf:
    def get_section_by_name(self, name: str) -> _Section:
        assert name == ".rela.dyn"
        return _Section()


def _discover(callback: int, call_sites: tuple[int, ...], **options):
    """Run the real discovery on an image that holds only the branches it reads."""
    branches = {
        0x1922420: 0x1922500,
        0x50BBEC4: 0x50BBF00,
        0x1C0EC78: 0x1C0ED00,
        **{pc: callback for pc in call_sites},
    }
    raw, loads = b"", []
    for pc, target in branches.items():
        loads.append((len(raw), pc, 4))
        raw += builder.encode_branch(pc, target, True)
    return builder.discover_chain_targets(raw, _Elf(), loads, **options)


@pytest.mark.parametrize("callback, call_sites", [FULL_LOG_SET, LEAN_SET])
def test_supported_builds_get_all_four_recording_hooks(callback, call_sites):
    chain, sites = _discover(callback, call_sites)
    assert chain["main_trace_mpr_callback"] == callback
    assert tuple(sites) == call_sites


@pytest.mark.parametrize("callback, call_sites", [
    UNKNOWN_SET,
    (LEAN_SET[0], LEAN_SET[1][:3]),
    (LEAN_SET[0], ()),
], ids=["moved-callback", "one-call-missing", "no-calls"])
def test_unknown_build_is_refused(callback, call_sites):
    with pytest.raises(ValueError, match="--allow-no-recording-lock"):
        _discover(callback, call_sites)


def test_unknown_build_without_lock_needs_an_explicit_choice():
    chain, sites = _discover(*UNKNOWN_SET, allow_no_recording_lock=True)
    assert sites == []
    assert chain["main_trace_mpr_callback"] == 0x1922274


@pytest.mark.parametrize("extra, expected", [([], False), (["--allow-no-recording-lock"], True)])
def test_command_line_passes_the_choice_on(tmp_path, extra, expected):
    with patch.object(builder, "resolve_zig", return_value="zig"), \
         patch.object(builder, "patch_appfw", return_value={}) as patch_appfw:
        assert builder.main(["--input-appfw", str(tmp_path / "appFw.so"), *extra]) == 0
    assert patch_appfw.call_args.kwargs == {"allow_no_recording_lock": expected}
