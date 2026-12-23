"""Refusals before and after a Fastboot write, on synthetic data only."""
import hashlib
import io
from pathlib import Path
import shutil
import struct
import tarfile
import threading
from types import SimpleNamespace

import pytest

from a7m4 import engine as engine_module, patching, recover_sd, transport
from a7m4.common import ToolError, atomic_json, digest, read_json, sha256
from a7m4.demo import DemoTransport
from a7m4.engine import Engine, hardware_lock, validate_backup
from a7m4.transport import Fastboot, Partition, parse_partitions


def refused(code, call, *args, **kw):
    with pytest.raises(ToolError) as error:
        call(*args, **kw)
    assert error.value.code == code


@pytest.fixture
def ready(tmp_path):
    engine = Engine(transport=DemoTransport(), home=tmp_path / "home")
    engine.connect_backup(enter=False)
    return engine, engine.transport


def test_after_a_failed_write_nothing_else_can_be_prepared_or_written(ready):
    engine, device = ready
    other = engine.prepare("restore", partition="nflasha8")
    plan = engine.prepare("set_version", value="2.01")
    device.bad_readback = True
    refused("READBACK_MISMATCH", engine.apply, plan["plan_id"], plan["confirmation"])
    device.bad_readback = False
    for call in (lambda: engine.prepare("restore", partition="nflasha8"), lambda: engine.apply(other["plan_id"], other["confirmation"]), engine.inspect):
        refused("BACKUP_REQUIRED", call)


def test_nothing_else_runs_while_an_operation_is_active(ready):
    engine, _ = ready
    refusals = []

    def second_request(_):
        for call in (engine.inspect, engine.end_session):
            refused("BUSY", call)
            refusals.append(call)
    engine.callback = second_request
    engine.prepare("restore", partition="nflasha8")
    assert refusals and engine.status()["write_enabled"]


def test_partition_table_that_changed_after_the_backup_blocks_prepare_and_write(ready):
    engine, device = ready
    plan = engine.prepare("set_version", value="2.01")
    rows = device.partitions()
    moved = [Partition(p.name, p.start, p.sectors, "ext4") if p.name == "nflasha18" else p for p in rows]
    device.partitions = lambda: moved
    refused("DEVICE_CHANGED", engine.apply, plan["plan_id"], plan["confirmation"])
    refused("DEVICE_CHANGED", engine.prepare, "set_version", value="2.01")
    assert not device.writes


def test_every_image_is_compared_again_before_it_is_written(ready, tmp_path, monkeypatch):
    engine, device = ready
    plan = engine.prepare("set_version", value="2.01")
    dump = device.dump

    def dump_and_damage(*args, **options):
        dump(*args, **options)
        Path(plan["image"]).write_bytes(bytes(plan["size"]))
    with monkeypatch.context() as damaged:
        damaged.setattr(device, "dump", dump_and_damage)
        refused("ARTIFACT_INTEGRITY", engine.apply, plan["plan_id"], plan["confirmation"])
    monkeypatch.setattr(engine_module, "set_version", lambda image, value: (image[:-512], {}))
    refused("SIZE", engine.prepare, "set_version", value="2.01")
    device.images["nflasha8"] = bytes(65536)
    refused("STALE_SOURCE", engine.prepare, "restore", partition="nflasha8")
    other = Path(shutil.copytree(engine.backup, tmp_path / "other"))
    manifest = read_json(other / "manifest.json")
    last = max(manifest["partitions"], key=lambda row: row["start"])
    last["start"] += 8
    atomic_json(other / "manifest.json", manifest)
    refused("LAYOUT", engine.prepare, "restore", partition=last["name"], source_backup=other)
    refused("ACTION", engine.prepare, "format", partition="nflasha8")
    refused("KEY", engine.prepare, "unlock")
    assert not device.writes


def test_a_full_disk_is_noticed_before_the_camera_is_changed(ready, monkeypatch):
    engine, device = ready
    plan = engine.prepare("set_version", value="2.01")
    free = iter([1 << 40, 0])      # used up between the first check and the write
    monkeypatch.setattr(shutil, "disk_usage", lambda _: SimpleNamespace(free=next(free, 0)))
    refused("DISK_SPACE", engine.apply, plan["plan_id"], plan["confirmation"])
    refused("DISK_SPACE", engine.connect_backup, enter=False)
    assert not device.writes


def test_backup_plan_write_and_rescue_wait_for_the_camera_lock(ready, tmp_path, monkeypatch):
    engine, device = ready
    plan, results = engine.prepare("set_version", value="2.01"), []

    def attempt():
        for call in (lambda: engine.connect_backup(enter=False), lambda: engine.apply(plan["plan_id"], plan["confirmation"]), engine.reboot):
            try:
                results.append(call())
            except ToolError as error:
                results.append(error.code)
    with hardware_lock():  # another toolkit window
        thread = threading.Thread(target=attempt)
        thread.start()
        thread.join(timeout=10)
    assert results == ["BUSY"] * 3 and not device.writes

    def busy():
        raise ToolError("BUSY", "another window")
    touched = lambda *_, **__: pytest.fail("the camera was used without the lock")
    for name, value in dict(hardware_lock=busy, check_resources=dict, recover=touched, check_connection=touched).items():
        monkeypatch.setattr(recover_sd, name, value)
    for option in ([], ["--check-connection"]):
        refused("BUSY", recover_sd.main, [*option, "--sessions", str(tmp_path / "sessions")])


def test_edited_backup_is_not_a_restore_source(ready):
    engine, _ = ready
    folder, original = engine.backup, read_json(engine.backup / "manifest.json")
    rows = lambda **change: [{**p, **change} if p["name"] == "nflasha8" else p for p in original["partitions"]]
    (folder / "other.bin").write_bytes((folder / "nflasha8.bin").read_bytes())
    for code, manifest in (("BACKUP", {**original, "partitions": rows(file="other.bin")}),
                           ("BACKUP_INTEGRITY", {**original, "binding": {**original["binding"], "boot0_sha256": "0" * 64}}),
                           ("BACKUP_INCOMPLETE", {**original, "complete": False}),
                           ("BACKUP_INCOMPLETE", {**original, "device": {"product": "ILCE-7CM2"}})):
        atomic_json(folder / "manifest.json", manifest)
        refused(code, validate_backup, folder)
    atomic_json(folder / "manifest.json", {**original, "created": 0})      # valid, but not the backup of this session
    refused("BACKUP_INTEGRITY", engine.prepare, "set_version", value="2.01")
    atomic_json(folder / "manifest.json", original)
    (folder / "nflasha8.bin").unlink()
    refused("BACKUP", validate_backup, folder)


def table(**change):
    rows = {p.name: [p.name, f"{p.start:08x}", f"{p.sectors:08x}", p.kind] for p in DemoTransport().partitions()}
    for name, value in change.items():
        rows[name] = value
    return "\n".join(" ".join(row) for row in rows.values())


def test_partition_rows_that_cannot_be_backed_up_are_refused():
    parse_partitions(table())
    inside = next(p.start for p in DemoTransport().partitions() if p.name == "nflasha8") + 1
    for start, sectors in (("0", "10"), ("00f00000", "00000000"), ("fffffff0", "00000100"), (f"{inside:08x}", "00000001")):
        refused("PARTITION_TABLE", parse_partitions, table(nflasha16=["nflasha16", start, sectors, "fat"]))


def fastboot(monkeypatch, *devices, get_staged=None, product="ILCE-7M4"):
    def run(args, **_):
        if args[1] == "devices":
            return "".join(f"{d}\tfastboot\n" for d in devices).encode()
        if "getvar" in args:
            return f"product: {product}\n".encode()
        if "get_staged" in args and get_staged is not None:
            Path(args[-1]).write_bytes(get_staged)
        return b"OKAY"
    monkeypatch.setattr(transport, "run", run)
    return Fastboot(SimpleNamespace(get=lambda name: name))


@pytest.mark.parametrize("product", ["ILCE-7CM2", "ILCE-7M4K", "ILCE-7M3", ""])
def test_another_camera_model_is_refused(monkeypatch, product):
    refused("MODEL", fastboot(monkeypatch, "A", product=product).select)


def test_only_one_unchanged_device_is_accepted(monkeypatch):
    refused("DEVICE_COUNT", fastboot(monkeypatch, "A", "A").select)
    device = fastboot(monkeypatch, "A")
    device.select()
    device.devices = lambda: ["B"]
    refused("DEVICE_CHANGED", device.select)
    refused("NOT_CONNECTED", fastboot(monkeypatch, "A").command, "flash", "nflasha2", "x")


def test_short_reads_and_wrong_images_are_refused(monkeypatch, tmp_path):
    device = fastboot(monkeypatch, "A", get_staged=bytes(100))
    device.serial = "A"
    refused("SHORT_READ", device.dump, Partition("nflasha2", 0, 1, "fat"), tmp_path / "out.bin")
    assert not (tmp_path / "out.bin").exists()
    (tmp_path / "old.bin").write_bytes(b"earlier backup")
    refused("EXISTS", device.dump, Partition("nflasha2", 0, 1, "fat"), tmp_path / "old.bin")
    (tmp_path / "image").write_bytes(bytes(512))
    refused("BOOT_READ_ONLY", device.flash, Partition("nflashaB0", 0, 1, "raw"), tmp_path / "image")
    refused("SIZE", device.flash, Partition("nflasha2", 0, 2, "fat"), tmp_path / "image")


# --- updater unlock and official restore on a synthetic nflasha1 ---

def library(body=b"original", tail=b""):
    """Smallest AArch64 library with one exported verifyKey function."""
    code, name = body.ljust(16, b"\0"), patching.SYMBOL.encode()
    strings, names = b"\0" + name + b"\0", b"\0.dynsym\0.dynstr\0.shstrtab\0"
    symbols = bytes(24) + struct.pack("<IBBHQQ", 1, 0x12, 0, 1, 128, len(code))
    data, offsets = bytes(128) + code, []
    for part in (symbols, strings, names):
        offsets.append(len(data))
        data += part
    section = lambda name, kind, off, size, link, entry: struct.pack("<IIQQQQIIQQ", name, kind, 0, 0, off, size, link, 0, 1, entry)
    table = bytes(64) + section(1, 11, offsets[0], 48, 2, 24) + section(9, 3, offsets[1], len(strings), 0, 0) + section(17, 3, offsets[2], len(names), 0, 0)
    start = len(data)
    data += table + tail
    header = b"\x7fELF\2\1\1" + bytes(9) + struct.pack("<HHIQQQIHHHHHH", 3, 183, 1, 0, 64, start, 0, 64, 56, 1, 64, 4, 3)
    load = struct.pack("<IIQQQQQQ", 1, 5, 0, 0, 0, len(data), len(data), 4096)
    return (header + load).ljust(128, b"\0") + data[128:]


def squash(files, head):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return head + out.getvalue()


HEAD = b"hsqs" + bytes(8) + struct.pack("<I", 131072) + bytes(4) + struct.pack("<6H", 1, 0, 0, 0, 4, 0) + bytes(24) + b"\xff" * 8 + bytes(32)


def fat(files):
    """FAT12, 4 KiB clusters, one BOOT folder; every file gets 16 KiB of spare room."""
    cluster, image, table, root, boot, number = 4096, bytearray(400 * 4096), bytearray(b"\xf8\xff\xff".ljust(1536, b"\0")), b"", b"", 2
    start = 512 + 2 * 1536 + 1024  # boot sector, two tables, 32 root entries

    def store(data, room):
        nonlocal number
        first, count = number, (len(data) + room + cluster - 1) // cluster
        for c in range(first, first + count):
            value, off = (0xfff if c == first + count - 1 else c + 1), c * 3 // 2
            old = struct.unpack_from("<H", table, off)[0]
            struct.pack_into("<H", table, off, old & 0xf | value << 4 if c & 1 else old & 0xf000 | value)
        image[start + (first - 2) * cluster:start + (first - 2) * cluster + len(data)] = data
        number += count
        return first
    row = lambda name, attr, first, size: name.encode() + bytes([attr]) + bytes(14) + struct.pack("<HI", first, size)
    for name, data in files.items():
        entry = row(name.split("/")[-1], 0x20, store(data, 16384), len(data))
        root, boot = (root, boot + entry) if "/" in name else (root + entry, boot)
    root += row("BOOT       ", 0x10, store(boot, 0), 0)
    struct.pack_into("<HBHBHHBHHHII", image, 11, 512, 8, 1, 2, 32, 0, 0xf8, 3, 32, 2, 0, (len(image)) // 512)
    image[510:512] = b"\x55\xaa"
    image[512:2048] = image[2048:3584] = table
    image[3584:3584 + len(root)] = root
    return bytes(image)


@pytest.fixture
def updater(tmp_path, monkeypatch):
    """patching.Updater with stand-ins for the two SquashFS programs and a synthetic 'official' release."""
    official, own = (Path(patching.new_keypair(tmp_path / n)["public_key"]).read_bytes() for n in ("sony", "own"))
    good = library()
    offset, size = patching.elf_function(good)
    monkeypatch.setattr(patching, "profiles", lambda: {"official_keys": [patching.public_key(official)[1]],
                                                       "functions": {n: [digest(good[offset:offset + size])] for n in patching.LIBS}})
    env = SimpleNamespace(own=own, official=official, rebuild=lambda data: data)

    def run(args, *, cwd, stdout=None, stdin=None, **_):
        if "sqfs2tar" in args[0]:
            stdout.write(Path(cwd, args[-1]).read_bytes()[len(HEAD):])
        else:
            Path(cwd, "new.img").write_bytes(HEAD + env.rebuild(stdin.read()))
    monkeypatch.setattr(patching, "run", run)
    env.tool = patching.Updater(SimpleNamespace(get=lambda name: name))

    def image(key=official, kernel=b"kernel", sums=None, head=HEAD, **changed):
        files = {patching.KEY_PATH: key, "etc/version": b"6.02", **{"usr/lib/" + n: good for n in patching.LIBS}}
        files.update({name.replace("__", "/"): data for name, data in changed.items()})
        packed = squash({n: d for n, d in files.items() if d is not None}, head)
        text = b"%s  ./boot/initrd.img\n" % hashlib.md5(packed).hexdigest().encode()
        return fat({"boot/INITRD  IMG": packed, "boot/VMLINUX BIN": kernel, "P1CHKSUM   ": sums(text) if sums else text})
    env.image = image
    return env


def test_unlock_then_official_restore_of_the_same_release(updater):
    base = updater.image()
    unlocked, evidence = updater.tool.unlock(base, updater.own)
    state = updater.tool.inspect(unlocked)
    assert all(row["patched"] for row in state["libraries"]) and not state["official"] and len(evidence["libraries"]) == 4
    updater.tool.validate_official_restore(unlocked, base)


def test_unlock_refuses_everything_that_is_not_an_official_updater(updater):
    unlock, image = updater.tool.unlock, updater.image
    other = library(b"next firmware")
    refused("KEY", unlock, image(), updater.official)
    refused("OFFICIAL_BASE_REQUIRED", unlock, image(key=updater.own), updater.own)
    refused("OFFICIAL_BASE_REQUIRED", unlock, image(**{"usr__lib__" + patching.LIBS[0]: other}), updater.own)
    refused("UNSUPPORTED_UPDATER", patching.patch_library, other, patching.LIBS[0])
    refused("UPDATER", unlock, image(**{"usr__lib__" + patching.LIBS[0]: None}), updater.own)
    refused("CHECKSUM", unlock, image(sums=lambda text: b"0" * 32 + text[32:]), updater.own)
    refused("CHECKSUM", unlock, image(sums=lambda text: text * 2), updater.own)


def test_updater_with_a_wrong_checksum_is_not_accepted_as_official(updater):
    wrong = updater.image(sums=lambda text: b"0" * 32 + text[32:])
    refused("CHECKSUM", updater.tool.inspect, wrong)
    refused("CHECKSUM", updater.tool.validate_official_restore, updater.image(), wrong)


def test_unlock_counts_the_patched_libraries_itself(updater, monkeypatch):
    monkeypatch.setattr(updater.tool, "inspect", lambda image: {"official": True})
    refused("PATCH", updater.tool.unlock, updater.image(**{"usr__lib__" + patching.LIBS[0]: None}), updater.own)


def test_unlock_refuses_weak_keys_and_unknown_filesystems(updater):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    modulus = serialization.load_pem_public_key(updater.own).public_numbers().n
    for exponent, n in ((3, modulus), (65537, (1 << 1023) | 1)):
        weak = rsa.RSAPublicNumbers(exponent, n).public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        refused("KEY", updater.tool.unlock, updater.image(), weak)
    for code, offset, value in (("SQUASHFS", 0, b"hsqx"), ("SQUASHFS", 20, b"\x04"), ("SQUASHFS_XATTR", 56, bytes(8))):
        refused(code, updater.tool.inspect, updater.image(head=HEAD[:offset] + value + HEAD[offset + len(value):]))
    for name in ("../etc/passwd", "/etc/passwd", "usr/../../x"):
        refused("TAR", updater.tool.inspect, updater.image(**{name.replace("/", "__"): b"x"}))


def test_unlock_refuses_a_rebuilt_filesystem_that_lost_or_changed_a_file(updater):
    updater.rebuild = lambda data: data.replace(b"6.02", b"6.99")
    refused("SQUASHFS_VERIFY", updater.tool.unlock, updater.image(), updater.own)


def test_official_restore_refuses_another_firmware_release(updater):
    unlocked, _ = updater.tool.unlock(updater.image(), updater.own)
    restore = updater.tool.validate_official_restore
    refused("OFFICIAL_VERSION_MISMATCH", restore, unlocked, updater.image(kernel=b"older kernel"))
    refused("OFFICIAL_VERSION_MISMATCH", restore, unlocked, updater.image(etc__version=b"6.01"))
    refused("NO_OFFICIAL_BACKUP", restore, unlocked, updater.image(key=updater.own))
    refused("UNSUPPORTED_UPDATER", restore, updater.image(**{"usr__lib__" + patching.LIBS[0]: library(b"unknown patch")}), updater.image())
