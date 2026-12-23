"""The WAV converter must keep producing exactly the bytes of the released version.

The expected hashes come from the converter before its speed-up (upstream d6d8d1c).
The C file is compiled for the computer that runs the test; no camera is involved.
"""
import ctypes
import hashlib
from pathlib import Path
import shutil
import struct
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKER = ROOT / "native/custom-sounds/worker"
EXAMPLES = ROOT / "examples/custom-sounds"
STAGING, GUARD = 153600, 64
COMPILER = next((path for path in map(shutil.which, ("cc", "gcc", "clang")) if path), None)
pytestmark = pytest.mark.skipif(COMPILER is None, reason="needs a C compiler on this computer")

EXAMPLE_HASHES = {
    "DAGOU.WAV": "ab2ca74e4fa4ebca",
    "JIAO.WAV": "5a733d1b63b8cd2f",
    "YEAH.WAV": "e6ea9abe2a0f501b",
}
# (rate, bits, channels, frames, free bytes behind the result, volume step)
SYNTHETIC_HASHES = {
    (8000, 8, 1, 900, None, 5): "77463f726048bf20",
    (11025, 16, 2, 2000, None, 10): "1c00b68bae04aec9",
    (22050, 24, 1, 3000, None, 1): "a43a0dca7463b2f6",
    (24000, 16, 1, 2400, None, 5): "f9bef2e941689ea2",
    (32000, 32, 2, 3200, None, 7): "6cd4f3fcb2f52c16",
    (44100, 16, 2, 120, None, 5): "fd1b47e5a32b051c",
    (44100, 16, 1, 4410, 0, 5): "e94839134887b0c9",
    (44100, 24, 2, 8820, None, 3): "ca201e0664dfb49e",
    (48000, 16, 2, 4800, 5, 5): "a90dc37266945f6f",
    (96000, 24, 2, 9600, None, 5): "c8b3987d728c4f83",
    (192000, 32, 1, 9600, None, 10): "d4277330e096bb23",
    (47999, 16, 2, 2000, None, 5): "f728b013ce50ffdb",
    (12345, 16, 1, 1, None, 5): "1433de81f05a7b99",
    (44100, 16, 1, 220500, None, 5): "93a8536b690e7d7e",
}


class Format(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint32) for name in (
        "channels", "sample_rate", "bits_per_sample", "block_align", "data_offset", "data_bytes", "frames")]


@pytest.fixture(scope="module")
def convert(tmp_path_factory):
    folder = tmp_path_factory.mktemp("converter")
    stub = folder / "stub.c"  # the RIFF parser is not used by this entry point
    stub.write_text("int ss_parse_wav(const void *a, unsigned long n, void *f) { (void)a; (void)n; (void)f; return 2; }\n")
    library = folder / "converter.so"
    subprocess.run([COMPILER, "-shared", "-fPIC", "-O2", "-std=c11", "-fno-builtin", "-Dmemset=ss_memset",
                    "-Dmemcmp=ss_memcmp", f"-I{WORKER / 'include'}", str(WORKER / "src/convert.c"), str(stub),
                    "-o", str(library)], check=True)
    function = ctypes.CDLL(str(library)).csnd_pcm_f0_volume

    def run(sound, pcm, volume, room=None):
        encoded = -(-(-(-sound.frames * 24000 // sound.sample_rate)) // 31) * 32
        capacity = STAGING if room is None else encoded + GUARD + room
        output = ctypes.create_string_buffer(b"\x5a" * (capacity + 32), capacity + 32)
        info = (ctypes.c_uint32 * 8)()
        assert function(pcm, len(pcm), ctypes.byref(sound), output, capacity, info, volume) == 0
        assert output.raw[capacity:] == b"\x5a" * 32, "wrote behind the output buffer"
        assert output.raw[encoded:capacity] == bytes(capacity - encoded), "working data left behind the result"
        return hashlib.sha256(output.raw[:capacity] + bytes(info)).hexdigest()[:16]
    return run


def read_wav(path):
    raw = path.read_bytes()
    position, sound = 12, None
    while position + 8 <= len(raw):
        tag, size = struct.unpack_from("<4sI", raw, position)
        body = raw[position + 8:position + 8 + size]
        if tag == b"fmt ":
            _, channels, rate, _, align, bits = struct.unpack_from("<HHIIHH", body)
            sound = Format(channels, rate, bits, align)
        elif tag == b"data":
            sound.data_bytes, sound.frames = len(body), len(body) // sound.block_align
            return sound, body
        position += 8 + size + size % 2
    raise ValueError(path.name)


def synthetic(rate, bits, channels, frames):
    size = frames * channels * bits // 8
    pcm = hashlib.shake_256(repr((rate, bits, channels)).encode()).digest(size)
    return Format(channels, rate, bits, channels * bits // 8, 0, size, frames), pcm


@pytest.mark.parametrize("name", sorted(EXAMPLE_HASHES))
def test_example_sounds_are_unchanged(convert, name):
    sound, pcm = read_wav(EXAMPLES / name)
    assert convert(sound, pcm, 5) == EXAMPLE_HASHES[name]


@pytest.mark.parametrize("case", sorted(SYNTHETIC_HASHES, key=repr), ids=str)
def test_other_formats_and_full_buffers_are_unchanged(convert, case):
    rate, bits, channels, frames, room, volume = case
    assert convert(*synthetic(rate, bits, channels, frames), volume, room) == SYNTHETIC_HASHES[case]
