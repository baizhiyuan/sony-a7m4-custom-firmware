"""Sony's own Standard look as a start for a fit, read from a RAW photo of the user.

Every ARW carries the tables of Sony's creative looks, so nothing of them is stored in this
repository. They belong to the sensor: the supplied chart is an ILCE-7RM5 file and holds
other matrices and gains than the ILCE-7M4 has. Any ILCE-7M4 photo will do.
"""
import base64
import copy
import struct
import uuid

import numpy as np
import support as w
from edit_bridge import GAIN_ORDER, GAIN_SCALE

GAIN_ROWS = ('0x7842', '0x7844', '0x7845')  # base, difference for daylight, difference for cool light
TABLES = ('0x780f', '0x7805', '0x7806', *GAIN_ROWS)  # matrix, tone curve, colour gains


def _numbers(tags, key):
    return np.array([int(value) for value in str(tags[key]).split()])


def _matrix(tags):
    blob = base64.b64decode(str(tags['0x780f']).removeprefix('base64:'))
    return np.array(struct.unpack('<96h', blob[24:216])).reshape(6, 16)


def _photo(raw):
    """Camera name, and the tables of Standard if it is an ILCE-7M4."""
    import arw_looks
    import sr2
    data = sr2.file_bytes(str(raw))
    first = sr2.ifd(data, struct.unpack_from('<I', data, 4)[0])
    camera = first[0x0110][1]
    if camera != w.fmt.MODEL:
        return camera, None
    exif = sr2.ifd(data, first[0x8769][1][0])
    start = struct.unpack('<I', exif[0x927c][2])[0]
    notes = sr2.ifd(data, start + 12 if data[start:start + 4] == b'SONY' else start)
    saturation = notes[0x2005][1][0]
    if abs(saturation) > 9:
        raise ValueError('The camera has no such saturation')
    standard = arw_looks.look_ifds(str(raw))['Standard']
    tables = {key: str(standard[key]) for key in TABLES}
    _matrix(tables)
    for key in GAIN_ROWS:  # the camera multiplies the four gains of every row by 1 + saturation / 16
        values = _numbers(tables, key).reshape(8)
        values[4:] = 2 * np.rint(values[4:] / (1 + saturation / 16) / 2)
        tables[key] = ' '.join(map(str, values))
    return camera, tables


def read_tables(raw):
    """The tables of Standard in an ILCE-7M4 photo, as they are at saturation 0."""
    try:
        camera, tables = _photo(raw)
    except (struct.error, LookupError, AssertionError, TypeError, ValueError):
        raise ValueError('This is not an ARW photo as the camera writes it.') from None
    if tables is None:
        raise ValueError(f'This photo is from an {camera}. Its colour tables do not fit the {w.fmt.MODEL}.')
    return tables


def look_from_tags(template, tags, name='Sony Standard'):
    """Look file with the matrix, colour gains and tone curve of one Sony look, and an empty grid.

    The reverse of edit_bridge.photo_payloads(). Sony makes Standard and Neutral 5 % brighter and
    their highlights flatter (tags 0x780e and 0x780d). A look has no field for that; the fit makes up for it.
    """
    matrix = (_matrix(tags)[:, np.arange(16) ^ 1].T / 4).round().astype(int).tolist()
    rows = []
    for key in GAIN_ROWS:
        values, row = _numbers(tags, key), [0] * 8
        for value, index, scale in zip(values, GAIN_ORDER, GAIN_SCALE):
            if value % scale:
                raise ValueError('A look cannot hold half a unit of colour gain: ' + key)
            row[index] = int(value) // scale
        rows.append(row)
    result = copy.deepcopy(template)
    result.update(id=str(uuid.uuid5(uuid.UUID(template['id']), name)), name=name, author='Sony', description='',
                  provenance=dict(source='Creative look tables of an ILCE-7M4 RAW'))
    axis, curve = _numbers(tags, '0x7805'), _numbers(tags, '0x7806') / 2
    for key in ('photo', 'live'):
        branch = result['parameters'][key]
        branch['matrices']['values'] = [copy.deepcopy(matrix) for _ in range(3)]
        branch['coefficients']['values'] = copy.deepcopy(rows)
        branch['gamma']['records'] = [_with_curve(record, axis, curve) for record in branch['gamma']['records']]
        result['parameters']['grid'][key] = np.zeros((3, 5, 9, 9), int).tolist()
    return w.fmt.seal(result)


def _with_curve(record, axis, curve):
    old = w.native.decode_gamma(bytes(record))
    points = np.array(w.native.gamma_x(old['divisions']))
    if not np.array_equal(axis, 32 * np.delete(points, 127)):  # the RAW leaves out one of the 129 points
        raise ValueError('The tone curve of this RAW uses another axis than the look format.')
    y = np.rint(np.interp(points, axis / 32, curve)).astype(int)
    metadata = bytearray(bytes.fromhex(old['metadata_hex']))
    metadata[16:20] = int(y[-1]).to_bytes(4, 'little')
    return list(w.native.encode_gamma({**old, 'y': y.tolist(), 'metadata_hex': bytes(metadata).hex()}))


class Standard:
    """Sony's Standard on the chart: the first guess of a fit and the input picture of a LUT."""

    def __init__(self, model, raw):
        import sony_render as R
        tables = read_tables(raw)
        self.look = look_from_tags(model.anchor, tables)
        self.table = model.bake(self.look)
        with np.load(model.assets / 'charts/sony_input.npz', allow_pickle=False) as inputs:
            self.kinds = inputs['kind'].copy()
        chart, front, sscs = model.chart_inputs()
        self.linear = front.astype(float)
        # Rendered with Sony's own record, so it includes the brightness that the look file has to leave out.
        looks = R.load_looks(str(chart))
        looks = {**looks, 'Standard': {**looks['Standard'], **tables}}
        native = R.Look('Standard', looks, fade=0, use_rust=False).render(
            front[:, None, :], pointwise=True, sscs=sscs, strip=0)[:, 0]
        self.picture = model.sample(native.astype(np.uint16) << 2, self.table) / 65535
