"""The custom look pages answer 0 to events they do not use. Sony's own look page has to get the ones that report a state:
card and shutter notices, held keys, dials, connectors and the remote control."""
from __future__ import annotations

from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "native/custom-lut/page-events"
BUILDER = ROOT / "native/usb-ssd-recording/build_usb_ssd_ap_uxc.py"
COMPILER = shutil.which("cc")

LOOK_PAGE, EDIT_PAGE = 0xD9, 0xDA
KEY, TOUCH, WIDGET, REMOTE = 0, 1, 4, 5     # kinds of messages in process_event
GROUPS_FOR_SONY = {0x07, 0x09, 0x0A, 0x0B, 0x0C, 0x0E, 0x10, 0x11, 0x17, 0x18, 0x19, 0x24}      # 0x02ggnnnn, all of the group

FOR_SONY = {
    "end of the change to photo mode": 0x010001E9, "card 1 mounted": 0x01000145, "card 2 mounted": 0x01000146,
    "cards read": 0x01000208, "card inserted": 0x01000002, "card removed": 0x01000007, "photo written": 0x0100003E,
    "first notice": 0x01000000, "last notice": 0x01000379,
    "AF-ON pressed": 0x02170010, "AF-ON released": 0x02180010, "first held key released": 0x02180000,
    "last held key released": 0x02180020, "shutter button fully pressed": 0x02070000,
    "mode dial": 0x02240000, "still/movie switch": 0x02240003, "exposure dial": 0x02240006,
    "zoom lever of the lens let go": 0x02090000, "zoom ring let go": 0x020A0000, "zoom lever of a grip let go": 0x020B0000,
    "zoom on the connector let go": 0x020C0000, "zoom of a Bluetooth remote let go": 0x02110002, "zoom key let go": 0x02190002,
    "flash mounted": 0x020E0002, "HDMI plugged in": 0x020F0009, "light sensor": 0x020F000D, "first connector": 0x020F001E,
    "lens attached": 0x020F0045, "last connector": 0x020F00EF, "USB unplugged": 0x02100000,
    "remote half press": 0x0400004F, "remote release": 0x04000050, "remote setting": 0x040001F9,
}
FOR_THE_PAGE = {
    "up": 0x02010000, "OK": 0x0201000C, "MENU": 0x0201000F, "Fn": 0x02020000, "playback": 0x02020003, "delete": 0x02030000,
    "wheel": 0x02050001, "half press": 0x02060000, "half press released": 0x02060001,
    "timer": 0x020F0000, "widget": 0x020F0001, "power": 0x020F0005, "long press": 0x020F0008,
    "eye sensor": 0x020F000E, "eye sensor free": 0x020F000F, "display turned": 0x020F001D,
    "lens function ring": 0x020F00F0, "key that switches the key settings": 0x020F0106,
    "key that opens ISO": 0x02160046, "key that toggles AEL": 0x021A003C, "touch": 0x03010002,
    "no event": 0x20000001, "zero": 0, "all bits": 0xFFFFFFFF,
}

# argv: whose page (custom, sony), page number, event, Sony's answer. Prints the calls and the answer for process_event.
PROGRAM = """
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "look_page_events.c"
static int32_t answer; static const uint32_t *sent; static void *page_object[4];
static int32_t sony(const char *name, void *controller, const void *message, uint32_t event) {
    printf("%s %08x%s\\n", name, event, controller == page_object && message == sent ? "" : " with wrong arguments");
    return answer;
}
int32_t stock_look_page_event(void *c, const void *m, uint32_t event) { return sony("look page", c, m, event); }
int32_t stock_look_edit_page_event(void *c, const void *m, uint32_t event) { return sony("edit page", c, m, event); }
static int32_t custom_page_event(void *c, const void *m, uint32_t event) {
    (void)c; (void)m; printf("custom page again %08x\\n", event); return 0;
}
int main(int argc, char **argv) {
    uint32_t page = (uint32_t)strtoul(argv[2], 0, 0), message[8] = {3, 0, (uint32_t)strtoul(argv[3], 0, 0)};
    look_page_event_fn *table[4] = {0, 0, custom_page_event, 0};
    (void)argc; answer = (int32_t)strtol(argv[4], 0, 0); sent = message; page_object[0] = table;
    if (!strcmp(argv[1], "sony")) table[2] = page == 0xDA ? stock_look_edit_page_event : stock_look_page_event;
    printf("answer %u\\n", look_page_unused_event(page_object, message, page));
    return 0;
}
"""

needs_compiler = pytest.mark.skipif(not (COMPILER and sys.platform == "linux" and platform.machine() == "x86_64"),
                                    reason="needs a C compiler on x86-64 Linux")


@pytest.fixture(scope="module")
def camera(tmp_path_factory):
    folder = tmp_path_factory.mktemp("look-page")
    (folder / "program.c").write_text(PROGRAM, encoding="utf-8")
    subprocess.run([COMPILER, "-std=c11", "-O1", "-Wall", "-Wextra", "-Werror", f"-I{FOLDER}", str(folder / "program.c"),
                    "-o", str(folder / "camera")], check=True)

    def run(whose, page, event, answer=1):
        return subprocess.run([str(folder / "camera"), whose, hex(page), hex(event), str(answer)], check=True, timeout=20,
                              stdout=subprocess.PIPE, universal_newlines=True).stdout.splitlines()
    return run


@needs_compiler
@pytest.mark.parametrize("page, name", [(LOOK_PAGE, "look page"), (EDIT_PAGE, "edit page")])
@pytest.mark.parametrize("event", FOR_SONY.values(), ids=FOR_SONY)
def test_sonys_page_gets_what_the_custom_page_does_not_use(camera, page, name, event):
    assert camera("custom", page, event) == [f"{name} {event:08x}", "answer 1"]


@needs_compiler
@pytest.mark.parametrize("page", [LOOK_PAGE, EDIT_PAGE])
@pytest.mark.parametrize("event", FOR_THE_PAGE.values(), ids=FOR_THE_PAGE)
def test_keys_of_the_list_and_touches_are_left_to_the_custom_page(camera, page, event):
    # The eye sensor and the display have already been passed on by the custom page, which answers 0 to them as well.
    assert camera("custom", page, event) == ["answer 0"]


@needs_compiler
def test_all_other_keys_and_sensors_are_left_to_the_custom_page(camera):
    def passed_on(event):
        return len(camera("custom", LOOK_PAGE, event)) > 1

    assert {group for group in range(0x100) if group != 0x0F and passed_on(0x02000000 | group << 16)} == GROUPS_FOR_SONY
    assert {number for number in range(0x120) if passed_on(0x020F0000 | number)} == {*range(0x09, 0x0E), *range(0x1E, 0xF0)}


@needs_compiler
@pytest.mark.parametrize("answer, seen", [(0, 0), (1, 1), (0x100, 0)])
def test_the_page_answers_what_sonys_page_answers(camera, answer, seen):
    # process_event only looks at the lowest 8 bits. Any other value stops the event before the pages below.
    assert camera("custom", LOOK_PAGE, 0x010001E9, answer)[-1] == f"answer {seen}"


@needs_compiler
@pytest.mark.parametrize("page", [LOOK_PAGE, EDIT_PAGE])
@pytest.mark.parametrize("event", [0x010001E9, 0x02180010])
def test_sonys_own_look_page_does_not_get_an_event_twice(camera, page, event):
    assert camera("sony", page, event) == ["answer 0"]


@needs_compiler
@pytest.mark.parametrize("page", [0x00, 0x0F, 0x36, 0xD8, 0xDB, 0x2D6, 0x351])
@pytest.mark.parametrize("event", [0x010001E9, 0x02180010])
def test_other_pages_are_left_alone(camera, page, event):
    assert camera("custom", page, event) == ["answer 0"]


def follow(hook, kind, page_answer, sony_answer=1):
    """Follows a hook of look_page_events.S instruction by instruction and knows only the few it uses. Registers hold names,
    so a mixed-up register gives the wrong name. An address has to move in a 64-bit register (x), a number in a 32-bit one (w).
    Returns where the hook goes on, the registers and the calls of the C function."""
    source = re.sub(r"/\*.*?\*/", "", (FOLDER / "look_page_events.S").read_text(encoding="utf-8"), flags=re.S)
    code = [line.split() for line in source.replace(",", " ").splitlines() if line.strip()]
    kept = {"20": "copy of the message", "21": "message", "23": "page object address", "24": "page number address"}
    memory = {"message": kind, "page object address": "page object", "page number address": "page number"}
    register, calls, equal = {**kept, "0": page_answer}, [], None
    addresses = {"copy of the message", "message", "page object"}

    def jump(label):                        # "2f" is the next label 2, every number is used once in the file
        label = [re.sub(r"^(\d+)f$", r"\1", label) + ":"]
        return code.index(label) if label in code else None

    at = jump(hook)
    while True:
        at += 1
        name, *values = code[at]
        number = [value.strip("[]")[1:] for value in values]
        if name.endswith(":"):
            continue
        if name == "uxtb":
            register[number[0]] = register[number[1]] & 0xFF
        elif name == "mov":
            register[number[0]] = register[number[1]]
            assert values[0][0] == values[1][0] == ("x" if register[number[0]] in addresses else "w")
        elif name == "ldr":
            assert len(values) == 2 and values[1].startswith("[x")       # no offset
            register[number[0]] = memory[register[number[1]]]
            assert values[0][0] == ("x" if register[number[0]] in addresses else "w")
        elif name == "cmp":
            equal = register[number[0]] == int(number[1])
        elif name == "bl":
            assert values == ["look_page_unused_event"]
            calls.append(tuple(register[n] for n in "012"))
            register = {n: value for n, value in register.items() if int(n) > 18}     # the C function may use x0 - x18
            register["0"] = sony_answer
        else:
            taken = {"b": lambda: True, "cbz": lambda: register[number[0]] == 0, "cbnz": lambda: register[number[0]] != 0,
                     "b.eq": lambda: equal, "b.ne": lambda: not equal}[name]()
            if taken and jump(values[-1]) is None:
                assert {n: value for n, value in register.items() if int(n) > 18} == kept
                return values[-1], register, calls
            at = jump(values[-1]) if taken else at


@pytest.mark.parametrize("page_answer, used", [(1, 1), (0x1FF, 0xFF)])
@pytest.mark.parametrize("hook, answer_in, goes_on", [("look_page_input_hook", "3", "look_page_input_cont"),
                                                      ("look_page_notice_hook", "0", "look_page_notice_cont")])
def test_an_event_the_page_used_stays_with_the_page(hook, answer_in, goes_on, page_answer, used):
    place, register, calls = follow(hook, KEY, page_answer)
    assert (place, register[answer_in], calls) == (goes_on, used, [])


@pytest.mark.parametrize("page_answer", [0, 0x100])
@pytest.mark.parametrize("sony_answer", [0, 1])
@pytest.mark.parametrize("hook, kind, answer_in, message", [
    ("look_page_input_hook", KEY, "3", "copy of the message"), ("look_page_input_hook", REMOTE, "3", "message"),
    ("look_page_notice_hook", 3, "0", "message")])
def test_an_unused_event_goes_on_with_the_message_the_page_got(hook, kind, answer_in, message, sony_answer, page_answer):
    place, register, calls = follow(hook, kind, page_answer, sony_answer)
    assert place == hook.replace("_hook", "_cont")
    assert calls == [("page object", message, "page number")]
    assert register[answer_in] == sony_answer


@pytest.mark.parametrize("kind", [TOUCH, 2, WIDGET])
def test_touches_and_widgets_do_not_leave_the_page(kind):
    place, register, calls = follow("look_page_input_hook", kind, 0)
    assert (place, register["3"], calls) == ("look_page_input_cont", 0, [])


def test_the_build_connects_both_hooks_after_the_call_of_the_page():
    # 0x01F05B48 and 0x01F05D54 call the page. It checks the return address of these calls, so the calls stay as they are.
    builder = BUILDER.read_text(encoding="utf-8")
    lines = [line.strip() for line in builder.splitlines()]
    roots = builder.split("gc_roots = [", 1)[1].split("]", 1)[0]
    for hook in ('(0x01F05B4C, "031c0053", "look_page_input_hook", False),',
                 '(0x01F05D58, "001c0053", "look_page_notice_hook", False),'):
        assert hook in lines and hook.split(", ")[2] in roots
    for name, address in (("stock_look_page_event", "0x01AAC9D4"), ("stock_look_edit_page_event", "0x01AAD05C"),
                          ("look_page_input_cont", "0x01F05B50"), ("look_page_notice_cont", "0x01F05D5C")):
        assert f'"{name}": {address},' in lines
    for name in ("look_page_events.c", "look_page_events.S"):
        assert f'(PAGE_EVENTS_DIR / "{name}", "{name}", COMPILE_FLAGS, PAGE_EVENTS_DIR),' in lines
