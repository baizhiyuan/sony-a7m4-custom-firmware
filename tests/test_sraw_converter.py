"""The .SRAW converter with files as they look on a full card, after a switched-off camera or when they are damaged. All are synthetic."""
import importlib.util
import io
import json
import os
import struct
import sys
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("numpy")
SOURCE = Path(__file__).resolve().parents[1] / "native/cinemadng-raw-video/sraw_to_cdng.py"
SOUND = bytes(range(1, 9)) * 48000  # two seconds
GYRO = struct.pack("<3I3hH4BI", 7, 0, 500, 0, 0, 0, 0, 1, 255, 0, 0, 0) + bytes(12)  # one sample inside of an .SRAW
NO_PICTURE = {
    "0 bytes": lambda data: b"",
    "only the header": lambda data: data[:4096],
    "first picture incomplete": lambda data: data[:4096 + 70],
    "only zeros": lambda data: bytes(len(data)),
    "header, then zeros": lambda data: data[:4096] + bytes(len(data) - 4096),
}
DAMAGED = {
    "first letter": lambda data: b"X" + data[1:],
    "version": lambda data: data[:8] + b"\4" + data[9:],
    "head of the first picture": lambda data: data[:4096] + b"X" + data[4097:],
}
OTHER_FORMAT = {
    "width": lambda data: data[:16] + b"\10" + data[17:],
    "height": lambda data: data[:20] + b"\10" + data[21:],
    "used width": lambda data: data[:24] + b"\2" + data[25:],
    "used height": lambda data: data[:28] + b"\1" + data[29:],
    "coding": lambda data: data[:48] + b"\6" + data[49:],
    "one smaller picture": lambda data: data[:16] + b"\2" + data[17:4096 + 8] + b"\10" + data[4096 + 9:4096 + 64 + 8],
}


@pytest.fixture(scope="module")
def convert():
    spec = importlib.util.spec_from_file_location("sraw_to_cdng_under_test", SOURCE)
    module = sys.modules[spec.name] = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def run(*arguments):
        return module.main([*map(str, arguments), "--workers", "1"])
    run.module = module
    yield run
    del sys.modules[spec.name]


def part(path, first=0, wav="", gyro=b""):
    """Two pictures of 4x2 pixels, all with the value of their number, and no index at the end."""
    head = bytearray(4096)
    struct.pack_into("<8s6I2Q4I", head, 0, b"A7M4SRAW", 3, 0, 4, 2, 4, 2, 16, 0, 16, 25, 1, 40000)
    struct.pack_into("<4I", head, 64, 4096, 64, 0, 512)
    struct.pack_into("<32s", head, 208, wav.encode())
    struct.pack_into("<4s2H", head, 416, b"ACRP", 0, 0)
    pictures = (struct.pack("<IIIHBBQQ32x", 0x334D5246, n, 16, len(gyro), bool(gyro), 0, 10**9 + n * 40_000_000, 0)
                + struct.pack("<8H", *[n] * 8) + gyro for n in (first, first + 1))
    path.write_bytes(bytes(head) + b"".join(pictures))


def sound(length, samples=SOUND):
    """A sound file as the camera writes it. The camera sets the length at the end of the recording, until then it is 0."""
    head = struct.pack("<4sI4s", b"RIFF", 4088 + length, b"WAVE") + struct.pack("<4sI602x", b"bext", 602)
    head += struct.pack("<4sIHHIIHH", b"fmt ", 16, 1, 2, 48000, 192000, 4, 16)
    head += struct.pack("<4sI3434x", b"JUNK", 3434) + struct.pack("<4sI", b"data", length)
    return head + samples


def damage(path, kind):
    path.write_bytes((NO_PICTURE | DAMAGED | OTHER_FORMAT)[kind](path.read_bytes()))


def make_unreadable(module, monkeypatch, name):
    """The card has a damaged spot. The error of the system does not say in which file."""
    parse = module.parse_sraw

    def read(path):
        if Path(path).name == name:
            raise OSError(5, "Input/output error")
        return parse(path)
    monkeypatch.setattr(module, "parse_sraw", read)


def set_number(path, offset, value):
    data = bytearray(path.read_bytes())
    struct.pack_into("<I", data, offset, value)
    path.write_bytes(data)


def files(folder):
    return sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file())


def pictures(folder):
    """The value of the last pixel of each picture."""
    return [struct.unpack("<H", path.read_bytes()[-2:])[0] for path in sorted(folder.glob("*.dng"))]


@pytest.fixture
def card(tmp_path):
    """Three clips."""
    for name in ("C0001", "C0002", "C0003"):
        folder = tmp_path / "SONY_RAW" / name.replace("C", "CDNG")
        folder.mkdir(parents=True)
        part(folder / f"{name}.SRAW", wav=f"{name}.WAV")
        (folder / f"{name}.WAV").write_bytes(sound(len(SOUND)))
    return tmp_path / "SONY_RAW"


def test_all_clips_of_a_card(convert, card, tmp_path, capsys):
    assert convert(card, "-o", tmp_path / "out") == 0
    assert files(tmp_path / "out") == [f"CDNG000{n}/C000{n}{end}" for n in (1, 2, 3) for end in (".wav", "_000001.dng", "_000002.dng")]
    assert pictures(tmp_path / "out" / "CDNG0003") == [0, 1]
    assert capsys.readouterr().err == ""


def test_hidden_files_of_macos_are_no_clips(convert, card, tmp_path, capsys):
    """macOS may add a ._ file next to a file that it copies to an exFAT drive."""
    for path in [path for path in card.rglob("*") if path.is_file()]:
        path.with_name(f"._{path.name}").write_bytes(b"\0\5\x16\7" + bytes(4092))
    assert convert(card, "-o", tmp_path / "out") == 0
    assert files(tmp_path / "out") == [f"CDNG000{n}/C000{n}{end}" for n in (1, 2, 3) for end in (".wav", "_000001.dng", "_000002.dng")]
    assert capsys.readouterr().err == ""


def test_hidden_files_of_macos_are_neither_sound_nor_gyro(convert, card, tmp_path):
    clip = card / "CDNG0001"
    (clip / "C0001.WAV").rename(clip / "Take 7.WAV")
    (clip / "Take 7.gcsv").write_text("GYROFLOW IMU LOG\nt,gx,gy,gz\n0,1,2,3\n")
    for name in ("._Take 7.WAV", "._Take 7.gcsv"):
        (clip / name).write_bytes(b"\0\5\x16\7" + bytes(4092))
    assert convert(clip, "-o", tmp_path / "both") == 0
    assert files(tmp_path / "both") == ["C0001.gcsv", "C0001.wav", "C0001_000001.dng", "C0001_000002.dng"]
    assert (tmp_path / "both" / "C0001.wav").read_bytes() == sound(len(SOUND))
    (clip / "Take 7.WAV").unlink()
    assert convert(clip, "-o", tmp_path / "hidden only") == 0
    assert files(tmp_path / "hidden only") == ["C0001.gcsv", "C0001_000001.dng", "C0001_000002.dng"]
    for name in ("Take 7.WAV", "Take 8.WAV"):  # nobody knows which one belongs to the clip
        (clip / name).write_bytes(sound(4))
    assert convert(clip, "-o", tmp_path / "two") == 0
    assert files(tmp_path / "two") == ["C0001.gcsv", "C0001_000001.dng", "C0001_000002.dng"]


@pytest.mark.parametrize("kind", NO_PICTURE | DAMAGED)
def test_unreadable_clip_does_not_stop_the_others(convert, card, tmp_path, capsys, kind):
    damage(card / "CDNG0002" / "C0002.SRAW", kind)
    assert convert(card, "-o", tmp_path / "out") == 1
    assert files(tmp_path / "out") == [f"CDNG000{n}/C000{n}{end}" for n in (1, 3) for end in (".wav", "_000001.dng", "_000002.dng")]
    assert "C0002.SRAW" in capsys.readouterr().err


@pytest.mark.parametrize("offset, value", [(56, 2**32 - 1), (16, 8)], ids=["frame rate", "width of the picture"])
def test_clip_that_fails_during_the_conversion_does_not_stop_the_others(convert, card, tmp_path, capsys, offset, value):
    for folder in card.iterdir():  # the clips have the same name, only the folder shows which one is meant
        for path in list(folder.iterdir()):
            path.rename(folder / f"C0001{path.suffix}")
    set_number(card / "CDNG0002" / "C0001.SRAW", offset, value)
    assert convert(card, "-o", tmp_path / "out") == 1
    assert pictures(tmp_path / "out" / "CDNG0001") == pictures(tmp_path / "out" / "CDNG0003") == [0, 1]
    message, summary = capsys.readouterr().err.splitlines()
    assert str(card / "CDNG0002" / "C0001") in message and str(card / "CDNG0002" / "C0001") in summary and "1 of 3" in summary


def test_clip_without_an_output_folder_does_not_stop_the_others(convert, card, tmp_path, capsys):
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "CDNG0002").write_bytes(b"a file is in the way")
    assert convert(card, "-o", tmp_path / "out") == 1
    assert pictures(tmp_path / "out" / "CDNG0001") == pictures(tmp_path / "out" / "CDNG0003") == [0, 1]
    assert "C0002" in capsys.readouterr().err


@pytest.mark.parametrize("kind", NO_PICTURE | DAMAGED)
def test_info_shows_the_readable_clips(convert, card, capsys, kind):
    damage(card / "CDNG0002" / "C0002.SRAW", kind)
    assert convert(card, "--info") == 1
    shown = capsys.readouterr()
    assert [clip["clip_name"] for clip in json.loads(shown.out)] == ["C0001", "C0003"]
    assert "C0002.SRAW" in shown.err


def test_info_shows_the_other_clips_when_a_file_cannot_be_opened(convert, card, capsys):
    (card / "CDNG0002" / "C0002.SRAW").unlink()
    try:
        (card / "CDNG0002" / "C0002.SRAW").symlink_to("missing")
    except OSError:
        pytest.skip("links need more rights here")
    assert convert(card, "--info") == 1
    assert [clip["clip_name"] for clip in json.loads(capsys.readouterr().out)] == ["C0001", "C0003"]


@pytest.fixture
def long_clip(card):
    """Three parts with two pictures each."""
    clip = card / "CDNG0001"
    part(clip / "C0001_01.SRAW", first=2)
    part(clip / "C0001_02.SRAW", first=4)
    return clip


def test_clip_with_several_parts(convert, long_clip, tmp_path, capsys):
    assert convert(long_clip, "-o", tmp_path / "out") == 0
    assert pictures(tmp_path / "out") == [0, 1, 2, 3, 4, 5]
    assert convert(long_clip / "C0001_01.SRAW", "--no-stitch", "-o", tmp_path / "one part") == 0
    assert pictures(tmp_path / "one part") == [2, 3]
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("first_pictures, wrong_parts", [
    ({"": 0, "_02": 4}, ["C0001_02.SRAW"]),
    ({"": 0, "_01": 202, "_02": 4}, ["C0001_01.SRAW", "C0001_02.SRAW"]),
    ({"": 0, "_01": 2, "_02": 0}, ["C0001_02.SRAW"]),
], ids=["part is missing", "part was overwritten", "part of another recording"])
def test_parts_that_do_not_follow_each_other_are_mentioned(convert, card, tmp_path, capsys, first_pictures, wrong_parts):
    clip = card / "CDNG0001"
    for name, first in first_pictures.items():
        part(clip / f"C0001{name}.SRAW", first=first)
    for arguments in ([clip, "-o", tmp_path / "out"], [clip, "--info"]):
        assert convert(*arguments) == 0
        messages = capsys.readouterr().err.splitlines()
        assert len(messages) == len(wrong_parts)
        assert all(message.startswith(f"[WARN] {clip / name} ") for message, name in zip(messages, wrong_parts))
    assert pictures(tmp_path / "out") == [number for first in first_pictures.values() for number in (first, first + 1)]


@pytest.mark.parametrize("kind", NO_PICTURE)
def test_last_part_without_a_picture_is_skipped(convert, long_clip, tmp_path, capsys, kind):
    clip = long_clip
    damage(clip / "C0001_02.SRAW", kind)
    assert convert(clip, "-o", tmp_path / "out") == 0
    assert pictures(tmp_path / "out") == [0, 1, 2, 3]
    shown = capsys.readouterr()
    assert "C0001_02.SRAW" in shown.err and "2 part(s)" in shown.out
    assert convert(clip, "--info") == 0
    assert [(len(info["parts"]), info["frames"]) for info in json.loads(capsys.readouterr().out)] == [(2, 4)]


@pytest.mark.parametrize("kind", [*DAMAGED, *OTHER_FORMAT, "card"])
def test_last_part_that_may_hold_pictures_is_reported(convert, long_clip, tmp_path, capsys, monkeypatch, kind):
    """The parts before it are converted, but nobody may think that this is the whole clip."""
    clip = long_clip
    if kind == "card":
        make_unreadable(convert.module, monkeypatch, "C0001_02.SRAW")
    else:
        damage(clip / "C0001_02.SRAW", kind)
    assert convert(clip, "-o", tmp_path / "out") == 1
    assert pictures(tmp_path / "out") == [0, 1, 2, 3]
    assert (tmp_path / "out" / "C0001.wav").exists() and "C0001_02.SRAW" in capsys.readouterr().err
    assert convert(clip, "--info") == 1
    shown = capsys.readouterr()
    assert [info["frames"] for info in json.loads(shown.out)] == [4] and "C0001_02.SRAW" in shown.err


@pytest.mark.parametrize("kind", ["only the header", "width", "card"])
def test_unreadable_part_in_the_middle_is_an_error(convert, long_clip, tmp_path, capsys, monkeypatch, kind):
    """Without it, the pictures after it would come too early."""
    clip = long_clip
    if kind == "card":
        make_unreadable(convert.module, monkeypatch, "C0001_01.SRAW")
    else:
        damage(clip / "C0001_01.SRAW", kind)
    assert convert(clip, "-o", tmp_path / "out") == 1
    assert "C0001_01.SRAW" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def test_output_into_the_folder_of_the_clip(convert, card, capsys):
    clip = card / "CDNG0001"
    (clip / "C0001.WAV").rename(clip / "C0001.wav")  # for Windows, macOS and memory cards the same name
    gyro = b"GYROFLOW IMU LOG\nt,gx,gy,gz\n0,1,2,3\n"
    (clip / "C0001.gcsv").write_bytes(gyro)
    assert convert(clip, "-o", clip) == 0
    assert files(clip) == ["C0001.SRAW", "C0001.gcsv", "C0001.wav", "C0001_000001.dng", "C0001_000002.dng"]
    assert (clip / "C0001.wav").read_bytes() == sound(len(SOUND)) and (clip / "C0001.gcsv").read_bytes() == gyro
    assert capsys.readouterr().err == ""


def test_output_into_the_folder_of_the_clip_does_not_hide_a_missing_length(convert, card, capsys):
    clip = card / "CDNG0001"
    (clip / "C0001.WAV").unlink()
    (clip / "C0001.wav").write_bytes(sound(0))
    assert convert(clip, "-o", clip) == 0
    assert (clip / "C0001.wav").read_bytes() == sound(0)
    message = capsys.readouterr().err
    assert "c0001.wav" in message.lower() and "2.00 s" in message


def test_sound_with_the_name_of_the_clip_belongs_to_it(convert, tmp_path):
    """Two cards in one folder. One C0001 was renamed, but its header still names the sound of the other one."""
    folder = tmp_path / "all"
    folder.mkdir()
    for name, samples in (("C0001", SOUND), ("Take 2", SOUND[::-1])):
        part(folder / f"{name}.SRAW", wav="C0001.WAV")
        (folder / f"{name}.WAV").write_bytes(sound(len(SOUND), samples))
    assert convert(folder, "-o", tmp_path / "out") == 0
    assert [path.read_bytes()[-len(SOUND):] for path in sorted((tmp_path / "out").rglob("*.wav"))] == [SOUND, SOUND[::-1]]
    (folder / "Take 2.WAV").rename(folder / "Take 3.WAV")  # only the picture was renamed
    assert convert(folder / "Take 2.SRAW", "-o", tmp_path / "header") == 0
    assert (tmp_path / "header" / "Take 2.wav").read_bytes()[-len(SOUND):] == SOUND


def test_other_sound_in_the_folder_of_the_clip_is_never_replaced(convert, card, capsys):
    clip = card / "CDNG0001"
    if (clip / "C0001.wav").exists():
        pytest.skip("C0001.WAV and C0001.wav are the same file here")
    (clip / "C0001.wav").write_bytes(b"edited")
    assert convert(clip, "-o", clip) == 0
    assert (clip / "C0001.wav").read_bytes() == b"edited" and (clip / "C0001.WAV").read_bytes() == sound(len(SOUND))
    assert "C0001.wav" in capsys.readouterr().err


def test_second_run_with_write_protected_files(convert, card, tmp_path):
    clip = card / "CDNG0001"
    (clip / "C0001.gcsv").write_text("GYROFLOW IMU LOG\nt,gx,gy,gz\n0,1,2,3\n")
    for name in ("C0001.WAV", "C0001.gcsv"):
        os.utime(clip / name, (1_700_000_000, 1_700_000_000))
        (clip / name).chmod(0o444)
    for _ in range(2):
        assert convert(clip, "-o", tmp_path / "out") == 0
        for name in ("C0001.wav", "C0001.gcsv"):
            assert (tmp_path / "out" / name).stat().st_mtime == 1_700_000_000


def test_gyro_files_of_the_camera_are_never_replaced(convert, card, tmp_path, capsys):
    """The .GCV is complete, the .gcsv is not."""
    clip = card / "CDNG0001"
    complete, incomplete = (b"GYROFLOW IMU LOG\nt,gx,gy,gz\n0,1,2,3\n500,1,2," + end for end in (b"3\n", b"-"))
    (clip / "C0001.gcsv").write_bytes(incomplete)
    (clip / "C0001.GCV").write_bytes(complete)
    assert convert(clip, "-o", tmp_path / "out") == 0
    assert (tmp_path / "out" / "C0001.gcsv").read_bytes() == complete
    assert capsys.readouterr().err == ""
    assert convert(clip, "-o", clip) == 0
    assert (clip / "C0001.gcsv").read_bytes() == incomplete and (clip / "C0001.GCV").read_bytes() == complete
    shown = capsys.readouterr()
    assert "C0001.gcsv" in shown.err and "gcsv=c0001.gcv" in shown.out.lower()


@pytest.mark.parametrize("options, last_line", [([], "500,1,2,-"), (["--gyro-source", "inline"], "500,1,2,3\n")], ids=["incomplete file", "own wish"])
def test_gyro_file_of_the_camera_is_never_replaced(convert, card, tmp_path, capsys, options, last_line):
    clip = card / "CDNG0001"
    part(clip / "C0001.SRAW", gyro=GYRO)
    camera = b"GYROFLOW IMU LOG\nt,gx,gy,gz\n0,1,2,3\n" + last_line.encode()
    (clip / "C0001.gcsv").write_bytes(camera)
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "C0001.gcsv").write_bytes(camera)  # from an earlier conversion
    assert convert(clip, "-o", tmp_path / "out", *options) == 0
    assert (tmp_path / "out" / "C0001.gcsv").read_bytes() != camera  # made from the .SRAW
    assert capsys.readouterr().err == ""
    assert convert(clip, "-o", clip, *options) == 0
    assert (clip / "C0001.gcsv").read_bytes() == camera
    assert "C0001.gcsv" in capsys.readouterr().err


def test_missing_length_of_the_sound_is_added_to_the_copy(convert, card, tmp_path, capsys):
    recording = card / "CDNG0001" / "C0001.WAV"
    recording.write_bytes(sound(0) + b"\1")  # the last sample is incomplete
    os.utime(recording, (1_700_000_000, 1_700_000_000))
    recording.chmod(0o444)  # like files of a write-protected card
    assert convert(recording.parent, "-o", tmp_path / "out") == 0
    copy = tmp_path / "out" / "C0001.wav"
    assert copy.read_bytes() == sound(len(SOUND)) + b"\1"
    with wave.open(str(copy)) as file:
        assert file.getnframes() == 2 * 48000 and file.readframes(2 * 48000) == SOUND
    assert copy.stat().st_mtime == 1_700_000_000
    assert recording.read_bytes() == sound(0) + b"\1"
    assert "2.00 s" in capsys.readouterr().out


def test_missing_length_of_a_very_long_sound(convert):
    """The length field has 32 bits. More than 4 GiB of sound follow, but the file must stay readable."""
    head = sound(0)[:12] + b"LIST\3\0\0\0abc\0" + sound(0)[12:]  # other programs also write chunks with an odd length
    recording = SimpleNamespace(stat=lambda: SimpleNamespace(st_size=5 << 30), open=lambda mode: io.BytesIO(head))
    start, samples, seconds = convert.module._missing_wav_length(recording)
    assert start == 4100 and samples % 4 == 0 and 4 << 30 > start + samples > (4 << 30) - 65536 and seconds == samples / 192000


COMPLETE, EMPTY = sound(len(SOUND)), sound(0, b"")


@pytest.mark.parametrize("content", [
    COMPLETE, COMPLETE[:4] + bytes(4) + COMPLETE[8:], sound(4), EMPTY, EMPTY[:4] + bytes(4) + EMPTY[8:], EMPTY[:4] + struct.pack("<I", 4100) + EMPTY[8:] + b"LIST\4\0\0\0INFO",
    sound(0, b"\1\2\3"), sound(0).replace(b"fmt ", b"what"), sound(0).replace(b"RIFF", b"RF64"), sound(0).replace(b"WAVE", b"AVI "),
    sound(0)[:4000], b"RIFF", b"",
], ids=["complete", "complete, but no RIFF length", "shorter length", "no sample", "no sample and no length at all", "no sample, but a text after it", "part of a sample",
        "unknown format", "other kind of file", "video", "part of the header", "4 bytes", "0 bytes"])
def test_other_sound_files_are_copied_unchanged(convert, card, tmp_path, content):
    recording = card / "CDNG0001" / "C0001.WAV"
    recording.write_bytes(content)
    assert convert(recording.parent, "-o", tmp_path / "out") == 0
    assert (tmp_path / "out" / "C0001.wav").read_bytes() == content
