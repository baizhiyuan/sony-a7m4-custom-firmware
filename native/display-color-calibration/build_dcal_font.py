#!/usr/bin/env python3
"""Write dcal_cjk_font.h: the letters and symbols of the in-camera LCD calibration screen.

    python native/display-color-calibration/build_dcal_font.py --font NotoSansSC-Medium.otf

The letters are collected from the texts in ap_dcal_ui.c, so run this again after changing a text. It needs Pillow
and Noto Sans SC Medium 2.004 (https://github.com/notofonts/noto-cjk, SIL Open Font License 1.1).
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
LINES = 26                 # height of a letter in lines of the 640x480 layer
SQUEEZE = 8 / 9            # the panel stretches 640 columns to 720
FINE = 8                   # drawing scale before averaging down to pixels
SYMBOLS = {                # code -> (width, height, polygons or circles) in lines; a leading "-" cuts out
    0x2039: (10, 17, [("line", [(8, 1.5), (1.8, 8.5), (8, 15.5)], 2.6)]),                                   # back
    0x25BE: (14, 8, [("area", [(0, 0), (14, 0), (7, 8)])]),                                                 # open
    0x25B4: (14, 8, [("area", [(7, 0), (14, 8), (0, 8)])]),                                                 # close
    0x25C9: (38, 20, [("pill", 0, 0, 38, 20), ("-pill", 20.5, 2.5, 35.5, 17.5)]),                           # switch, on
    0x25CE: (38, 20, [("pill", 0, 0, 38, 20), ("-pill", 2.2, 2.2, 35.8, 17.8), ("pill", 5, 5, 15, 15)]),    # switch, off
    0x25CF: (13, 13, [("pill", 0, 0, 13, 13)]),                                                             # lamp, on
    0x25CB: (13, 13, [("pill", 0, 0, 13, 13), ("-pill", 2.6, 2.6, 10.4, 10.4)]),                            # lamp, off
}


def letters(source: str) -> set[str]:
    """Every character in the texts of the C source, and the characters of a signed number."""
    source = re.sub(r"/\*.*?\*/|//[^\n]*|#include[^\n]*|__asm__.*?;", "", source, flags=re.S)
    texts = re.findall(r'"((?:[^"\\\n]|\\.)*)"', source)
    plain = (re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m[1], 16)), text) for text in texts)
    return set("0123456789+-\u00b1").union(*(text.encode("latin-1").decode("utf-8") for text in plain))


def average(image, width: int, height: int):
    from PIL import Image

    small = image.crop((0, 0, round(width * FINE / SQUEEZE), height * FINE)).resize((width, height), Image.Resampling.BOX)
    return [[round(small.getpixel((x, y)) * 3 / 255) for x in range(width)] for y in range(height)]


def trimmed(rows, left: int, top: int):
    """Leave out the empty border; returns (left, top, rows)."""
    ys = [y for y, row in enumerate(rows) if any(row)]
    if not ys:
        return 0, 0, []
    xs = [x for x in range(len(rows[0])) if any(row[x] for row in rows)]
    return left + xs[0], top + ys[0], [row[xs[0]:xs[-1] + 1] for row in rows[ys[0]:ys[-1] + 1]]


def draw_letter(font, first_line: float, char: str):
    from PIL import Image, ImageDraw

    margin = 3
    advance = round(font.getlength(char) / FINE * SQUEEZE)
    image = Image.new("L", ((LINES + 4 * margin) * FINE * 2, (LINES + 2 * margin) * FINE))
    ImageDraw.Draw(image).text((margin * FINE / SQUEEZE, margin * FINE - first_line), char, font=font, fill=255)
    return (advance, *trimmed(average(image, advance + 2 * margin, LINES + 2 * margin), -margin, -margin))


def draw_symbol(width: float, height: float, parts):
    from PIL import Image, ImageDraw

    image = Image.new("L", (int(width + 4) * FINE, int(height + 2) * FINE))
    pen = ImageDraw.Draw(image)
    for kind, *data in parts:
        value = 0 if kind.startswith("-") else 255
        if kind == "area":
            pen.polygon([(x * FINE, y * FINE) for x, y in data[0]], fill=value)
        elif kind == "line":
            points, thick = [(x * FINE, y * FINE) for x, y in data[0]], data[1] * FINE
            pen.line(points, fill=value, width=round(thick), joint="curve")
            for x, y in points:
                pen.ellipse((x - thick / 2, y - thick / 2, x + thick / 2, y + thick / 2), fill=value)
        else:
            x0, y0, x1, y1 = (v * FINE for v in data)
            pen.rounded_rectangle((x0, y0, x1 - 1, y1 - 1), radius=(y1 - y0) / 2, fill=value)
    columns = round((width + 1) * SQUEEZE)
    return (columns, *trimmed(average(image, columns, int(height) + 1), 0, 0))


def build(font_path: Path, source: str) -> str:
    from PIL import ImageFont

    font = ImageFont.truetype(str(font_path), LINES * FINE)
    if font.getname() != ("Noto Sans SC", "Medium"):
        raise SystemExit(f"expected Noto Sans SC Medium, got {' '.join(font.getname())}")
    chinese = [c for c in letters(source) if ord(c) >= 0x4E00]
    first_line = min(font.getbbox(c)[1] for c in chinese)
    glyphs = {ord(c): draw_letter(font, first_line, c) for c in letters(source)}
    glyphs.update({code: draw_symbol(*shape) for code, shape in SYMBOLS.items()})

    table, data = [], bytearray()
    for code, (advance, left, top, rows) in sorted(glyphs.items()):
        flat = [level for row in rows for level in row]
        table.append(f"    {{ 0x{code:04x}u, {len(data):5}u, {len(rows[0]) if rows else 0:2}u, {len(rows):2}u, {left:2}, {top:2}, {advance:2}u }}, /* {chr(code)} */")
        flat += [0] * (-len(flat) % 4)
        data += bytes(sum(level << (2 * i) for i, level in enumerate(flat[k:k + 4])) for k in range(0, len(flat), 4))
    dump = "\n".join("    " + "".join(f"0x{b:02x}," for b in data[k:k + 24]) for k in range(0, len(data), 24))
    return HEADER.format(count=len(table), size=len(data), table="\n".join(table), dump=dump)


HEADER = """\
/* Letters and symbols of the LCD calibration screen: Noto Sans SC Medium, 26 lines high, 8/9 as wide because the
 * panel stretches the 640x480 layer to 720x480. Two bits per pixel say how much of the pixel is covered (0..3).
 * Written by build_dcal_font.py from the texts in ap_dcal_ui.c. Sorted by code, no pointers, no heap.
 * Noto Sans SC 2.004: Copyright 2014-2021 Adobe (http://www.adobe.com/), SIL Open Font License 1.1, see OFL.txt. */
#ifndef DCAL_CJK_FONT_H
#define DCAL_CJK_FONT_H
#include <stdint.h>

#define DCAL_GLYPHS {count}u

typedef struct {{
    uint16_t code;     /* Unicode */
    uint16_t at;       /* first byte in dcal_glyph_bits */
    uint8_t  w, h;
    int8_t   left, top;
    uint8_t  advance;
}} dcal_glyph_t;

static const dcal_glyph_t dcal_glyphs[DCAL_GLYPHS] = {{
{table}
}};

static const uint8_t dcal_glyph_bits[{size}] = {{
{dump}
}};

#endif /* DCAL_CJK_FONT_H */
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--font", type=Path, required=True, help="NotoSansSC-Medium.otf")
    parser.add_argument("--output", type=Path, default=HERE / "dcal_cjk_font.h")
    args = parser.parse_args()
    text = build(args.font, (HERE / "ap_dcal_ui.c").read_text(encoding="utf-8"))
    args.output.write_text(text, encoding="utf-8", newline="\n")
    print(f"{args.output}: {len(text)} characters")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
