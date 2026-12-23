"""Read a .cube LUT and calculate the chart colours that it asks for.

A .cube file only maps colours, so the input that its author had in mind matters:
- picture: a finished Rec.709/sRGB picture. The LUT is applied to Sony's own Standard picture.
- slog3: S-Log3 footage in S-Gamut3.Cine. That signal is calculated from the camera's linear values.
"""
from array import array
from dataclasses import dataclass
import re

import numpy as np

INPUTS = ('picture', 'slog3')
MAX_SIZE = 256  # the limit in Adobe's Cube LUT Specification 1.0
MAX_VALUE = 2.  # colours are 0..1, some LUTs go a little further; more means integer code values
LOG_WORDS = {'log', 'logc', 'dlogm', 'applelog', 'canonlog', 'cinelog', 'filmlog', 'omlog', 'redlog', *(maker + 'log' for maker in 'cdfilmnrsvz')}

# sRGB code of 18 % reflection. Sony's Standard look and S-Log3 LUTs both put middle grey there.
GREY_CODE = 1.055 * .18 ** (1 / 2.4) - .055
# White-balanced linear RAW value at which the sensor clips.
PHOTO_WHITE = 8183.
# S-Log3 LUTs treat about six stops above middle grey as white, a photo ends after about 3.8.
# The highlights are extended from one stop above grey; otherwise white would turn out grey.
EXTEND_FROM, LOG_WHITE = 1., 6.


@dataclass(frozen=True)
class Cube:
    table: np.ndarray  # [red, green, blue, channel]
    low: np.ndarray
    high: np.ndarray
    title: str

    def apply(self, rgb):
        """Trilinear lookup of (n, 3) values; input outside the domain uses the edge."""
        last = len(self.table) - 1
        position = np.clip((np.asarray(rgb, float) - self.low) / (self.high - self.low), 0, 1) * last
        node = np.minimum(position.astype(int), last - 1)
        fraction = position - node
        result = np.zeros_like(position)
        for corner in np.ndindex(2, 2, 2):
            share = np.prod(np.where(corner, fraction, 1 - fraction), axis=1)
            red, green, blue = (node + corner).T
            result += share[:, None] * self.table[red, green, blue]
        return result


def _numbers(words, count, line):
    try:
        values = [float(word) for word in words]
    except ValueError:
        values = []
    if len(values) != count or not np.all(np.isfinite(values)):
        raise ValueError(f'The LUT file cannot be read at line {line}: {" ".join(words)[:60]!r}')
    return values


def read_cube(path):
    for encoding in ('utf-8-sig', 'gb18030', 'cp1252'):  # titles saved by Chinese and Western programs
        try:
            with open(path, encoding=encoding) as lines:
                return _parse(lines)
        except UnicodeDecodeError:
            continue
    raise ValueError('This is not a text .cube file.')


def _parse(lines):
    size, title, values = None, '', array('d')
    low, high = np.zeros(3), np.ones(3)
    for number, line in enumerate(lines, 1):
        words = line.split()
        if not words or words[0].startswith('#'):
            continue
        key = words[0].upper()
        if key == 'TITLE':
            title = line.strip()[5:].strip().strip('"')
        elif key == 'LUT_3D_SIZE':
            size = _numbers(words[1:], 1, number)[0]
        elif key == 'DOMAIN_MIN':
            low = np.array(_numbers(words[1:], 3, number))
        elif key == 'DOMAIN_MAX':
            high = np.array(_numbers(words[1:], 3, number))
        elif key == 'LUT_3D_INPUT_RANGE':
            bounds = _numbers(words[1:], 2, number)
            low, high = np.full(3, bounds[0]), np.full(3, bounds[1])
        elif key.startswith('LUT_1D'):
            raise ValueError('This file contains a 1D LUT. Export a plain 3D LUT (.cube) instead.')
        else:
            values.extend(_numbers(words, 3, number))
    if size is None or size != int(size) or not 2 <= size <= MAX_SIZE:
        raise ValueError(f'The file needs a line LUT_3D_SIZE with a size from 2 to {MAX_SIZE}.')
    size = int(size)
    if len(values) != 3 * size ** 3:
        raise ValueError(f'A {size}-point 3D LUT has {size ** 3} colours, this file has {len(values) // 3}.')
    if np.any(high <= low):
        raise ValueError('The input domain of the LUT is empty.')
    if max(values) > MAX_VALUE:
        raise ValueError(f'The LUT holds values up to {max(values):g}. Export it with colours from 0 to 1.')
    table = np.frombuffer(values).reshape(size, size, size, 3).transpose(2, 1, 0, 3)  # red is fastest in the file
    return Cube(table, low, high, title)


def expects_log(cube):
    """True if neutral tones pass through the LUT as log footage needs it.

    Log puts black at about 9 %, so these LUTs are flat below that. Then they rise steeply
    and keep middle grey (41 % in S-Log3) in the middle. A few print film LUTs do the same;
    asking once too often is better than a wrong look. F-Log and Apple Log put grey lower and are missed,
    so names_log() looks at the name as well.
    """
    floor, black, dark, grey, bright = cube.apply(np.repeat([[0], [.093], [.25], [.41], [.6]], 3, axis=1)).mean(1)
    return bool(black - floor <= .045 and bright - dark >= .43 and grey >= .36)


def names_log(text):
    """True if a title or file name mentions log footage: 'S-Log3 to 709', 'AppleLog', 'LogC4', but not 'Analog'."""
    return any(word.lower() in LOG_WORDS for word in re.findall('[A-Z]?[a-z]+|[A-Z]+(?![a-z])', text))


def _primaries_to_xyz(primaries, white=(.3127, .3290)):
    columns = np.array([[x / y, 1, (1 - x - y) / y] for x, y in primaries]).T
    x, y = white
    return columns * np.linalg.solve(columns, [x / y, 1, (1 - x - y) / y])


SRGB_TO_XYZ = _primaries_to_xyz([(.64, .33), (.30, .60), (.15, .06)])
SGAMUT3_CINE_TO_XYZ = _primaries_to_xyz([(.766, .275), (.225, .800), (.089, -.087)])
# XYZ (D65) to ILCE-7M4 sensor colour, as in LibRaw and Adobe DNG Converter.
_XYZ_TO_SENSOR = np.array([[.7460, -.2365, -.0588], [-.5687, 1.3442, .2474], [-.0624, .1156, .6584]])
# White balance makes neutral colours equal in all channels, so the matrix is scaled to keep them neutral.
SENSOR_TO_XYZ = np.linalg.inv(_XYZ_TO_SENSOR) * (_XYZ_TO_SENSOR @ SRGB_TO_XYZ.sum(1))


def slog3(reflection):
    """Sony's S-Log3 curve; 0.18 is middle grey, the result is 0..1."""
    x = np.asarray(reflection, float)
    log = (420 + np.log10(np.maximum(x + .01, 1e-9) / .19) * 261.5) / 1023
    return np.where(x >= .01125, log, (x * (171.2102946929 - 95) / .01125 + 95) / 1023)


def slog3_signal(linear, grey):
    """S-Log3/S-Gamut3.Cine for white-balanced linear sensor values; grey is the value of middle grey."""
    xyz = np.asarray(linear, float) @ SENSOR_TO_XYZ.T
    stops = np.log2(np.maximum(xyz[:, 1], 1e-3) / grey)
    end = np.log2(PHOTO_WHITE / grey)
    above = np.clip(stops - EXTEND_FROM, 0, end - EXTEND_FROM)
    extension = (LOG_WHITE - end) * (above / (end - EXTEND_FROM)) ** 2
    xyz = xyz * (.18 / grey * 2 ** extension)[:, None]
    return slog3(xyz @ np.linalg.inv(SGAMUT3_CINE_TO_XYZ).T)


def middle_grey(picture, linear):
    """Linear value that Sony's Standard picture shows as 18 % grey, from the neutral tiles."""
    neutral = np.flatnonzero(np.ptp(linear, axis=1) == 0)
    order = neutral[np.argsort(linear[neutral, 0])]
    tone = np.maximum.accumulate(picture[order].mean(1))
    return float(np.interp(GREY_CODE, tone, linear[order, 0]))


def chart_target(cube, picture, linear, kind):
    """Encoded sRGB target for every chart tile.

    picture: Sony's Standard picture of the tiles, 0..1. linear: their white-balanced sensor values.
    """
    if kind == 'picture':
        target = cube.apply(picture)
    elif kind == 'slog3':
        target = cube.apply(slog3_signal(linear, middle_grey(picture, linear)))
    else:
        raise ValueError('Unknown LUT input: ' + str(kind))
    return np.clip(target, 0, 1)
