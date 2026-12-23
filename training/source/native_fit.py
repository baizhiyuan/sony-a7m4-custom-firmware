"""Fit all colour parameters of a look together, starting from Sony's own Standard look.

fit_grid.py moves the grid around a look that is already close. This module also fits the
matrix, the colour gains and the tone curve, so it needs no finished look to start from.
Gradients come from a torch copy of the native colour stage. The renderer in third_party
stays the judge: it checks the copy first and renders the exported integers at the end.
"""
import copy
import time

import numpy as np
import torch
import support as w
import torch_color
from color_math import lab
from edit_bridge import GAIN_ORDER, GAIN_SCALE, photo_payloads
from fit_grid import differentiable_lab, export

# Linear values and picture codes of the native stage are 14 bit; look files store the curve times 8.
FULL = 16383
CURVE_SCALE = 8
MATRIX_SCALE = 1024
# The tone change is a smooth factor on the curve, given at these points of the square root of its value.
TONE_POINTS = 13
TONE_AXIS = np.linspace(60 ** .5, FULL ** .5, TONE_POINTS)
# Limits of the fields: matrix terms signed 12 bit, shears signed 11 bit, gains unsigned 11 bit.
TERM_LIMITS = (-2., 2047 / MATRIX_SCALE)
GAIN_LIMITS = ([-1000.] * 4 + [0.] * 4, [1000.] * 4 + [2040.] * 4)
# A black-and-white target still starts with some colour: the grid needs it to tell hues apart.
SATURATION_LIMITS = (.25, 1.6)
SAMPLES = 24000
STEPS = 800
# Weight of a chart tile: colours become rarer in photographs with their chroma, but none is ignored.
COMMON_CHROMA = 25.
VIVID_SHARE = .2
LEAST_WEIGHT = .6
MOST_WEIGHT = 60.
LAB_CELL = (10, 12, 12)
# Greys and the ColorChecker count at least this much in the error: a tint shows there first.
REFERENCE_WEIGHT = 3.
# Mean difference between the torch copy and the renderer, of 16383. Real looks give 2 to 6.
STAGE_TOLERANCE = 20


class NativeStage:
    """Matrix, tone curve, colour gains and YCC conversion for a list of colours.

    linear: white-balanced RAW values before the matrix. hue: their index 0..1023.
    curve: knots of the tone curve (linear value, picture code). The remaining arguments
    are the fixed parts that the renderer reads from the RAW.
    """

    def __init__(self, linear, hue, curve_x, curve_y, *, luma=(19, 38, 7), area=None, suppress=None,
                 ylut=None, y_offset=0., y_gain=1., device='cpu'):
        self.tensor = lambda value: torch.as_tensor(np.asarray(value, np.float64), device=device)
        hue = np.asarray(hue).astype(int)
        sector, share = hue // 64, hue % 64 / 64
        sectors = np.zeros((len(hue), 16))
        sectors[np.arange(len(hue)), sector] = 1 - share
        sectors[np.arange(len(hue)), (sector + 1) % 16] = share
        self.linear, self.sectors = self.tensor(linear), self.tensor(sectors)
        self.curve_x, self.curve_y = self.tensor(curve_x), self.tensor(curve_y)
        root = np.sqrt(np.asarray(curve_y, float))
        self.tone_basis = self.tensor(np.stack([np.interp(root, TONE_AXIS, unit) for unit in np.eye(TONE_POINTS)], 1))
        self.luma = [value / 64 for value in luma]
        self.area = None if area is None else [float(value) for value in area]
        self.suppress = None if suppress is None else [float(value) for value in suppress]
        self.ylut = None if ylut is None else self.tensor(ylut)
        self.y_offset, self.y_gain = float(y_offset), float(y_gain)

    def matrix(self, terms, linear, sectors):
        mix = sectors @ terms
        own = linear
        first, second = linear[:, [1, 0, 0]], linear[:, [2, 2, 1]]
        a, b = mix[:, ::2], mix[:, 1::2]
        straight = own + a * (own - first) + b * (own - second)
        square = -(a * (own ** 2 - first ** 2) + b * (own ** 2 - second ** 2)) / (FULL + 1)
        return (straight + square.clamp_min(0)).clamp(0, FULL)  # the renderer ignores a negative square part

    def tone(self, value, tone):
        """Interpolated curve lookup. The last knot stays, so clipped highlights remain neutral."""
        curve = self.curve_y * torch.exp(self.tone_basis @ tone)
        curve = torch.cat([curve[:-1].clamp(max=self.curve_y[-1].item()), self.curve_y[-1:]])
        at = (torch.searchsorted(self.curve_x, value.detach(), right=True) - 1).clamp(0, len(curve) - 2)
        share = (value - self.curve_x[at]) / (self.curve_x[at + 1] - self.curve_x[at])
        return curve[at] + share * (curve[at + 1] - curve[at])

    def __call__(self, terms, gains, tone, tiles=slice(None)):
        """14-bit RGB before the grid. Gains are in renderer order and units (1/1024 shear, 1/512 gain)."""
        red, green, blue = self.tone(self.matrix(terms, self.linear[tiles], self.sectors[tiles]).contiguous(), tone).unbind(1)
        y = self.luma[0] * red + self.luma[1] * green + self.luma[2] * blue
        rg, bg = red - green, blue - green
        cr = rg + torch.where(bg < 0, gains[2], gains[0]) / 1024 * bg
        cb = bg + torch.where(rg < 0, gains[3], gains[1]) / 1024 * rg
        cr = (cr * torch.where(cr < 0, gains[7], gains[5]) / 1024).clamp(-8192, 8191)
        cb = (cb * torch.where(cb < 0, gains[6], gains[4]) / 1024).clamp(-8192, 8191)
        if self.area is not None:
            p = self.area
            edges = [((p[i] + cr) * p[k] + (p[i + 1] + cb) * p[k + 2]).clamp_min(0) for i, k in ((0, 4), (0, 5), (2, 8), (2, 9))]
            nearest = torch.stack(edges).amin(0)
            cr, cb = cr + nearest * p[12], cb + nearest * p[13]
        if self.suppress is not None:
            shadow, highlight, shadow_slope, highlight_slope = self.suppress
            loss = (shadow - y).clamp_min(0) * shadow_slope + (y - highlight).clamp_min(0) * highlight_slope
            keep = (255 - loss / 4096).clamp(0, 255) / 256
            cr, cb = cr * keep, cb * keep
        if self.ylut is not None:
            at = y.detach().clamp(0, FULL - 1).long()
            y = self.ylut[at] + (y - at) * (self.ylut[at + 1] - self.ylut[at])
        y = ((y - self.y_offset) * self.y_gain + self.y_offset).clamp(0, FULL)
        return torch.stack([y + 1.402 * cr, y - .7141 * cr - .3441 * cb, y + 1.772 * cb], 1).clamp(0, FULL)


def chart_stage(model, look, tiles):
    """The stage of a look for these chart tiles, with the look's own terms and gains."""
    import native_frontend as E
    import sony_look
    import sony_render as R
    import sony_sscs
    raw, front, sscs = model.chart_inputs()
    with E.selected_record(raw, look, 'endpoint0-legacy', 'fixed'):
        renderer = R.Look('Standard', R.load_looks(str(raw)), fade=0, use_rust=False)
    columns = (np.ascontiguousarray(front[tiles][:, None, channel]) for channel in range(3))
    planes = [plane.astype(np.float32) for plane in sony_sscs.sscs_int(*columns, sscs)]
    hue = sony_look.hue_index(planes, planes, sony_look.load_static_tables()[0], 0)[:, 0]
    payload = photo_payloads(look)
    axis, curve = (np.frombuffer(payload[key], '<i4') for key in ('gamma_axis', 'gamma'))
    stage = NativeStage(np.concatenate(planes, 1), np.minimum(np.trunc(hue), 1023), axis / 128, curve / 16,
                        luma=renderer.luma, area=None if renderer.area_comp is None else renderer.area_comp[0],
                        suppress=renderer.cs, ylut=renderer.ylut[0x8000:0x8000 + FULL + 1].astype(np.int16).view(np.uint16),
                        y_offset=renderer.yoff, y_gain=renderer.ygain, device=model.device)
    terms = np.array(look['parameters']['photo']['matrices']['values'][0]) / MATRIX_SCALE
    # The renderer drops the lowest bits of the gains.
    gains = [int(value) // unit * unit for value, unit in zip(renderer.ycc_params, [4] * 4 + [8] * 4)]
    return stage, stage.tensor(terms), stage.tensor(gains)


class Bridge:
    """Interpolated copy of model.bridge(); reading the table is far faster than calculating it."""

    def __init__(self, model, size=129):
        self.size = size
        self.table = torch.cat(list(model.bridge_nodes(size)))

    def __call__(self, rgb):
        last = self.size - 1
        position = (rgb.to(torch.float32) * (last / 255)).clamp(0, last)
        node = position.detach().floor().clamp(0, last - 1)
        share = position - node
        node = node.long() @ torch.tensor([self.size ** 2, self.size, 1], device=rgb.device)
        result = 0
        for r, g, b in np.ndindex(2, 2, 2):
            weight = torch.where(torch.tensor([r, g, b], device=rgb.device) > 0, share, 1 - share).prod(1)
            result = result + weight[:, None] * self.table[node + int(r * self.size ** 2 + g * self.size + b)]
        return result


class Fit:
    """Start values plus the changes that the optimiser found."""

    def __init__(self, terms, gains, device):
        self.start_terms, self.start_gains = terms, gains
        self.terms = torch.zeros_like(terms, requires_grad=True)
        self.gains = torch.zeros_like(gains, requires_grad=True)
        self.shape = torch.zeros(TONE_POINTS - 1, dtype=torch.float64, device=device, requires_grad=True)
        self.values = torch.zeros((3, 5, 9, 9), dtype=torch.float32, device=device, requires_grad=True)
        self.low, self.high = (torch.tensor(limit, dtype=torch.float64, device=device) for limit in GAIN_LIMITS)
        self.history = []

    def current(self):
        terms = (self.start_terms + self.terms).clamp(*TERM_LIMITS)
        gains = torch.minimum(torch.maximum(self.start_gains + self.gains * 400, self.low), self.high)
        return terms, gains, torch.cat([self.shape, self.shape.new_zeros(1)])

    def parameters(self):
        return tuple(value.detach() for value in self.current())

    @property
    def grid(self):
        return self.values.detach().round().clamp(-64, 63).to(torch.int16).cpu().numpy()


def optimise(model, stage, terms, gains, target, *, weight=None, steps=STEPS, batch=4096, rate=.012, grid_rate=1.2, random_seed=1701):
    """Adam on random parts of the chart. weight says how much each tile counts; without it all count the same."""
    fit = Fit(terms, gains, terms.device)
    bridge = Bridge(model)
    wanted = differentiable_lab(torch.as_tensor(np.asarray(target, float) * 255, device=terms.device))
    weight = torch.as_tensor(np.ones(len(wanted)) if weight is None else weight, dtype=torch.float64, device=terms.device)
    optimizer = torch.optim.Adam([dict(params=[fit.terms, fit.gains, fit.shape], lr=rate), dict(params=[fit.values], lr=grid_rate)])
    schedule = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, steps)
    order = np.random.default_rng(random_seed)
    for step in range(steps):
        tiles = torch.as_tensor(np.sort(order.choice(len(wanted), min(batch, len(wanted)), replace=False)), device=terms.device)
        optimizer.zero_grad(set_to_none=True)
        matrix, colour, tone = fit.current()
        grid = fit.values
        if step > steps // 2:  # the file stores integers
            grid = grid + (grid.round() - grid).detach()
        shown = differentiable_lab(model.respond(bridge(stage(matrix, colour, tone, tiles) * (4 / 257)), grid).to(torch.float64))
        error = torch_color.de00(shown, wanted[tiles])
        share = weight[tiles]
        worst = torch.topk(error * share, max(1, len(tiles) // 20)).values
        loss = (error.square() * share).sum() / share.sum() + .3 * worst.square().mean()
        # Neighbouring hues, tones and grid nodes change together; no parameter moves without a gain.
        ring = torch.cat([matrix, matrix[:2]])
        loss = loss + .2 * ring.diff(n=2, dim=0).square().mean() + .05 * (fit.terms.square().mean() + fit.gains.square().mean())
        loss = loss + 20 * tone.diff(n=2).square().mean()
        loss = loss + .0001 * sum(grid.diff(n=2, dim=axis).square().mean() for axis in (1, 2, 3)) + .001 * (grid / 64).square().mean()
        loss.backward()
        optimizer.step()
        schedule.step()
        with torch.no_grad():
            fit.values.clamp_(-64, 63)
        if step == 0 or (step + 1) % 100 == 0 or step + 1 == steps:
            fit.history.append(dict(step=step + 1, loss=float(loss.detach()), mean_DE=float(error.detach().mean())))
    return fit


def write_back(look, terms, gains, tone, grid):
    """New look with these parameters in both branches. gains are those for daylight, in renderer order and units."""
    result = copy.deepcopy(look)
    matrix = np.rint(np.asarray(terms) * MATRIX_SCALE).astype(int).clip(-2048, 2047).tolist()
    grid = np.asarray(grid).astype(int).clip(-64, 63).tolist()
    for name in ('photo', 'live'):
        branch = result['parameters'][name]
        branch['matrices']['values'] = [copy.deepcopy(matrix) for _ in range(3)]
        branch['coefficients']['values'] = _with_gains(branch['coefficients']['values'], gains)
        branch['gamma']['records'] = [_retoned(record, tone) for record in branch['gamma']['records']]
        result['parameters']['grid'][name] = copy.deepcopy(grid)
    return w.fmt.seal(result)


def _with_gains(rows, gains):
    """The base row and the differences for daylight and for cool light, changed so that daylight gets these gains.

    The differences of the four gains keep their proportion, as in Sony's own tables at a lower
    saturation. Unchanged, they would take too much colour from a soft look and tint a black-and-white one.
    """
    rows = np.array(rows)
    for position, (gain, index, scale) in enumerate(zip(gains, GAIN_ORDER, GAIN_SCALE)):
        wanted, before = round(float(gain) / scale), rows[0, index] + rows[1, index]
        if position >= 4 and before:  # the first four are shears, which the gains scale anyway
            rows[:, index] = np.rint(rows[:, index] * (wanted / before))
        rows[0, index] = wanted - rows[1, index]
    return rows.clip(-32768, 32767).tolist()


def _retoned(record, tone):
    curve = w.native.decode_gamma(bytes(record))
    y = np.asarray(curve['y'], float)
    shaped = y * np.exp(np.interp(np.sqrt(y / CURVE_SCALE), TONE_AXIS, np.append(np.asarray(tone, float)[:-1], 0)))
    shaped[-1] = y[-1]
    shaped = np.maximum.accumulate(np.rint(shaped).clip(0, y[-1])).astype(int)
    return list(w.native.encode_gamma({**curve, 'y': shaped.tolist()}))


def start_saturation(picture, target):
    """Share of the start look's colour that the target keeps, measured on mild colours."""
    shown, wanted = lab(np.asarray(picture)), lab(np.asarray(target))
    chroma = np.hypot(shown[:, 1], shown[:, 2])
    use = (chroma > 5) & (chroma < 45) & (wanted[:, 0] > 10) & (wanted[:, 0] < 95)
    if not use.any():
        return 1.
    kept = (shown[use, 1:] * wanted[use, 1:]).sum() / (chroma[use] ** 2).sum()
    return float(np.clip(kept, *SATURATION_LIMITS))


def tile_weights(picture):
    """How much each chart tile counts, judged by the chart's picture in Sony's Standard.

    The chart fills the colour cube evenly, photographs do not. Of its 99,372 tiles only about 50 lie
    within 20 % of a face in shade, and an even fit leaves faces pale. So a tile counts by how common
    its colour is in photographs, divided by the number of tiles in the same cell of Lab space.
    """
    shown = lab(np.asarray(picture))
    _, cell, crowd = np.unique(np.floor(shown / LAB_CELL).astype(int), axis=0, return_inverse=True, return_counts=True)
    common = np.exp(-np.hypot(shown[:, 1], shown[:, 2]) / COMMON_CHROMA) + VIVID_SHARE
    weight = common / crowd[cell.ravel()]
    weight = np.minimum(weight / weight.mean(), MOST_WEIGHT)
    return np.maximum(weight / weight.mean(), LEAST_WEIGHT)


def chosen_tiles(kinds, weight, random_seed=1701):
    """A random part of the chart, plus the greys and the ColorChecker four times each, and how much each counts.

    One half of a tile's weight goes into the choice and one half into the error.
    """
    share = np.sqrt(weight)
    reference = np.isin(kinds, ('gray', 'colorchecker24'))
    order = np.random.default_rng(random_seed)
    chosen = np.sort(order.choice(len(kinds), min(SAMPLES, len(kinds)), replace=False, p=share / share.sum()))
    tiles = np.concatenate([chosen, np.repeat(np.flatnonzero(reference), 4)])
    return tiles, np.where(reference, np.maximum(share, REFERENCE_WEIGHT), share)[tiles]


def fit(model, standard, target, output, *, name, steps=STEPS, qualification='aggregate'):
    """Write a look that shows the chart as in target. Sony's Standard is the start and the baseline."""
    started = time.monotonic()
    seed = standard.look
    native16 = model.chart_native(seed)
    tiles, weight = chosen_tiles(standard.kinds, tile_weights(standard.picture))
    stage, terms, gains = chart_stage(model, seed, tiles)
    copied = stage(terms, gains, stage.tensor(np.zeros(TONE_POINTS))).cpu().numpy()
    difference = np.abs(copied - (native16[tiles] >> 2)).mean()
    if difference > STAGE_TOLERANCE:
        raise RuntimeError(f'The torch copy of the colour stage does not follow the renderer (mean difference {difference:.0f} of {FULL}).')
    start = gains.clone()
    start[4:] *= start_saturation(standard.picture, target)
    found = optimise(model, stage, terms, start, target[tiles], weight=weight, steps=steps)
    matrix, colour, tone = (value.cpu().numpy() for value in found.parameters())
    candidate = write_back(seed, matrix, colour, tone, found.grid)
    return export(model, seed, candidate, model.chart_native(candidate), model.sample(native16, standard.table), target, output,
                  name=name, history=found.history, started=started, qualification=qualification, new_identity=True)
