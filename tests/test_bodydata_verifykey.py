"""Behaviour tests for tools/bodydata_verifykey using a small synthetic container (no Sony data)."""
import hashlib
import io
import json
from pathlib import Path
import struct
import tarfile
import zlib

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
import pytest

from tools.bodydata_verifykey import cli, config, fdat, keys, pipeline, squash, verify

SECTOR = 512
INITRD = b"hsqs" + bytes(300)


def fat12_image(initrd=INITRD, sectors=128):
    """One-sector clusters: 2 = /boot, 3 = p1chksum, 4 = initrd.img, 5 = vmlinux.bin."""
    image = bytearray(sectors * SECTOR)
    struct.pack_into("<HBHBHHBHH", image, 11, SECTOR, 1, 1, 2, 64, sectors, 0xF8, 1, 32)
    fat = bytearray(SECTOR)
    for cluster in range(6):  # every chain is a single, terminated cluster
        offset = cluster + cluster // 2
        value = struct.unpack_from("<H", fat, offset)[0]
        struct.pack_into("<H", fat, offset, value | (0xFFF << (4 * (cluster & 1))))
    image[SECTOR:3 * SECTOR] = fat * 2
    root, data = 3 * SECTOR, 7 * SECTOR

    def entry(offset, name, attribute, cluster, content=b""):
        image[offset:offset + 12] = name + bytes([attribute])
        struct.pack_into("<HI", image, offset + 26, cluster, len(content))
        if content:
            start = data + (cluster - 2) * SECTOR
            image[start:start + len(content)] = content

    vmlinux = b"synthetic-kernel"
    manifest = "".join(hashlib.md5(blob).hexdigest() + "\n" for blob in (initrd, vmlinux)).encode()
    entry(root, b"BOOT       ", 0x10, 2)
    entry(root + 32, b"P1CHKSUM   ", 0x20, 3, manifest)
    entry(data, b"INITRD  IMG", 0x20, 4, initrd)
    entry(data + 32, b"VMLINUX BIN", 0x20, 5, vmlinux)
    return bytes(image)


def tar_bytes(members):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        for name, content in members:
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


def write_container(path, private_key, members):
    """Sign a minimal UFU container holding members; return its plaintext stream."""
    archive = tar_bytes(members)
    header = bytearray(512)
    header[:8] = b"UDTRFIRM"
    struct.pack_into("<III", header, 48, 512, len(archive), 0)
    struct.pack_into("<I", header, 8, zlib.crc32(bytes(header[12:])))
    plain = bytes(header) + archive
    count = -(-len(plain) // config.FRAME_PAYLOAD)
    final_size = len(plain) - (count - 1) * config.FRAME_PAYLOAD
    frames = fdat.pack_frames(plain, count, count - 1, final_size, True)
    iv = bytes(range(16))
    cipher = Cipher(algorithms.AES(config.KEY_AES), modes.ECB()).encryptor().update(frames[:512])
    cipher += Cipher(algorithms.AES(config.KEY_K8), modes.CBC(iv)).encryptor().update(frames[512:])
    signature = fdat.RsaSigner(private_key).sign_digest(hashlib.sha256(cipher + iv).digest())
    body = config.UFU_MAGIC
    for tag, content in ((b"DATV", b"0100"), (b"PROV", b"0100"), (b"UDID", b"0100"),
                         (b"FDAT", cipher + iv + signature)):
        body += struct.pack(">I4s", len(content), tag) + content
    path.write_bytes(body + struct.pack(">I4sI", 4, b"DEND", zlib.crc32(body)))
    return plain


def write_dat(path, private_key, nflasha1=None, before=b"x" * 5000, with_updater=True):
    members = [("0000_before", before)]
    if with_updater:
        nflasha1 = nflasha1 or fat12_image()
        checksum = b"0,%08x,0,dev/nflasha1,\n" % zlib.crc32(nflasha1)
        members += [(config.NF1_MEMBER, nflasha1), (config.SUM_MEMBER, checksum)]
    write_container(path, private_key, members + [("0999_after", b"y" * 600)])
    return path


def write_pair(folder, private_key):
    private, public = folder / "own-private.pem", folder / "own-public.pem"
    private.write_bytes(private_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    public.write_bytes(keys.public_pem_of(private_key))
    return str(private), str(public)


def initrd_tar(public_pem, entry=config.STUB):
    # smallest header elfpatch accepts; without a section table it uses the known offsets
    libraries = [(name, b"\x7fELF\x02\x01".ljust(offset, b"\0") + entry)
                 for name, offset in config.KNOWN_VK_OFFSETS.items()]
    return tar_bytes(libraries + [(config.PEM_MEMBER, public_pem)])


@pytest.fixture(scope="module")
def published_key():
    return keys.load_private(config.DEFAULT_PRIV_PEM)


@pytest.fixture(scope="module")
def own_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def without_tools(monkeypatch, tmp_path):
    monkeypatch.setattr(squash, "resolve_tools_dir", lambda root=None: str(tmp_path / "no-tools"))


@pytest.fixture
def unpacked(monkeypatch):
    """Stand in for the external sqfs2tar program; returns a setter for the initrd content."""
    def use(archive):
        monkeypatch.setattr(squash.SquashTools, "sqfs2tar", lambda self, image, timeout=300: archive)
    return use


def status(report):
    return {check["id"]: check["status"] for check in report["checks"]}


def quiet(path, **options):
    return verify.verify(str(path), log=lambda *_: None, **options)


# ---------- squashfs-tools-ng lookup ----------

def test_tools_registered_as_documented_are_found(tmp_path, monkeypatch):
    monkeypatch.delenv("A7M4_SQUASHFS_DIR", raising=False)
    monkeypatch.setattr(squash.shutil, "which", lambda name: None)
    registered = tmp_path / "vendor" / "local" / "squashfs"  # layout in docs/setup.md
    registered.mkdir(parents=True)
    for name in squash.TOOL_FILES:
        (registered / name).write_bytes(b"synthetic")
    assert squash.resolve_tools_dir(str(tmp_path / "tools" / "bodydata_verifykey")) == str(registered)


# ---------- verify: what was not checked must not count as passed ----------

def test_complete_verification_passes(tmp_path, published_key, unpacked, capsys):
    unpacked(initrd_tar(keys.public_pem_of(published_key)))
    path = write_dat(tmp_path / "good.dat", published_key)
    report = quiet(path)
    assert report["ok"] is True and report["skipped"] == []
    assert set(status(report).values()) == {"ok"}
    assert cli.main(["verify", "--dat", str(path)]) == 0
    assert "结论：全部通过" in capsys.readouterr().out


def test_missing_tools_report_incomplete_instead_of_pass(tmp_path, published_key, without_tools, capsys):
    path = write_dat(tmp_path / "unchecked.dat", published_key)
    saved = tmp_path / "report.json"
    assert cli.main(["verify", "--dat", str(path), "--report", str(saved)]) == cli.EXIT_INCOMPLETE
    output = capsys.readouterr().out
    assert "结论：未完成" in output and "结论：全部通过" not in output
    report = json.loads(saved.read_text("utf-8"))
    assert report["ok"] is False and report["skipped"] == ["C9", "C6"]


def test_fast_mode_reports_incomplete_instead_of_pass(tmp_path, published_key, unpacked, capsys):
    unpacked(initrd_tar(keys.public_pem_of(published_key)))
    path = write_dat(tmp_path / "good.dat", published_key)
    assert status(quiet(path, deep=False))["C3"] == "skip"
    assert cli.main(["verify", "--dat", str(path), "--fast"]) == cli.EXIT_INCOMPLETE
    assert "结论：全部通过" not in capsys.readouterr().out


def test_checksums_that_need_no_tools_still_run_without_them(tmp_path, published_key, without_tools):
    checks = status(quiet(write_dat(tmp_path / "unchecked.dat", published_key)))
    assert (checks["C10"], checks["C11"]) == ("ok", "ok")


def test_package_without_updater_fails(tmp_path, published_key, without_tools):
    path = write_dat(tmp_path / "no-updater.dat", published_key, with_updater=False)
    assert status(quiet(path))["C9"] == "fail"
    assert cli.main(["verify", "--dat", str(path)]) == cli.EXIT_FAILED


def test_unpatched_verifykey_fails_even_when_other_checks_are_skipped(tmp_path, published_key, unpacked):
    archive = initrd_tar(b"not a key", entry=bytes.fromhex("fd7bb2a9") + bytes(4))
    unpacked(archive.replace(config.PEM_MEMBER.encode(), b"etc/OtherMemberName.pe"))
    path = write_dat(tmp_path / "unpatched.dat", published_key)
    checks = status(quiet(path))
    assert (checks["C9"], checks["C6"]) == ("fail", "skip")
    assert cli.main(["verify", "--dat", str(path)]) == cli.EXIT_FAILED


# ---------- verify --source ----------

def test_source_with_another_frame_count_fails(tmp_path, published_key, unpacked):
    unpacked(initrd_tar(keys.public_pem_of(published_key)))
    path = write_dat(tmp_path / "output.dat", published_key)
    other = write_dat(tmp_path / "other.dat", published_key, before=b"x" * 50000)
    report = quiet(path, source=str(other))
    assert status(report)["C12"] == "fail" and report["ok"] is False


def test_source_with_the_same_content_passes(tmp_path, published_key, unpacked):
    unpacked(initrd_tar(keys.public_pem_of(published_key)))
    path = write_dat(tmp_path / "output.dat", published_key)
    checks = status(quiet(path, source=str(path)))
    assert checks["C12"] == "ok"


def changed_outside(report):
    return next(check for check in report["checks"] if check["id"] == "C12")


@pytest.mark.parametrize("position", [0, -1])
def test_change_at_the_edges_of_nflasha1_is_inside_the_expected_range(
        tmp_path, published_key, unpacked, position):
    unpacked(initrd_tar(keys.public_pem_of(published_key)))
    image = bytearray(fat12_image())
    source = write_dat(tmp_path / "source.dat", published_key, bytes(image))
    image[position] ^= 0xFF
    output = write_dat(tmp_path / "output.dat", published_key, bytes(image))
    check = changed_outside(quiet(output, source=str(source)))
    assert check["status"] == "ok", check["detail"]


def test_change_just_before_nflasha1_is_reported_at_its_real_offset(tmp_path, published_key, unpacked):
    unpacked(initrd_tar(keys.public_pem_of(published_key)))
    source = write_dat(tmp_path / "source.dat", published_key, before=b"x" * 5120)
    output = write_dat(tmp_path / "output.dat", published_key, before=b"x" * 5119 + b"z")
    check = changed_outside(quiet(output, source=str(source)))
    # 512 B header + 512 B TAR header + 5,119 unchanged bytes
    assert check["status"] == "fail" and "%#x" % (512 + 512 + 5119) in check["detail"]


def test_comparison_counts_every_changed_byte_across_blocks(tmp_path, published_key):
    # The comparison reads 4,096 frames at a time; this stream needs two blocks.
    block = 4096 * config.FRAME_PAYLOAD
    before = bytearray(block + 300_000)
    data = 512 + 512                                         # package header + TAR header
    ranges = [(data + 1000, 5000), (block - 50, 100), (block + 200_000, 10)]
    changed = [*range(data + 900, data + 1100), data + 5999, data + 6000,
               *range(block - 60, block + 60, 3), block + 200_009, block + 200_010]
    source = write_dat(tmp_path / "source.dat", published_key, before=bytes(before))
    for offset in changed:
        before[offset - data] ^= 0x5A
    output = write_dat(tmp_path / "output.dat", published_key, before=bytes(before))
    expected = [offset for offset in changed if any(lo <= offset < lo + size for lo, size in ranges)]
    assert verify._compare_plain(str(source), str(output), ranges) == {
        "inside": len(expected), "outside": len(changed) - len(expected),
        "first_outside": data + 900,
        "first_frame": changed[0] // config.FRAME_PAYLOAD,
        "last_frame": changed[-1] // config.FRAME_PAYLOAD,
    }


def test_comparison_of_identical_packages_finds_nothing(tmp_path, published_key):
    path = str(write_dat(tmp_path / "same.dat", published_key))
    assert verify._compare_plain(path, path, [(0, 10)]) == {
        "inside": 0, "outside": 0, "first_outside": 0, "first_frame": None, "last_frame": None}


# ---------- own keys ----------

def test_verify_with_only_an_own_public_key_ignores_the_published_private_key(tmp_path, own_key, unpacked):
    _, public = write_pair(tmp_path, own_key)
    unpacked(initrd_tar(Path(public).read_bytes()))
    path = write_dat(tmp_path / "own.dat", own_key)
    report = quiet(path, pub_pem=public)
    assert "C14" not in status(report) and status(report)["C7"] == "ok"
    assert report["ok"] is True


def test_verify_with_only_an_own_private_key_ignores_the_published_public_key(tmp_path, own_key, unpacked):
    private, public = write_pair(tmp_path, own_key)
    unpacked(initrd_tar(Path(public).read_bytes()))
    report = quiet(write_dat(tmp_path / "own.dat", own_key), priv_pem=private)
    assert "C7" not in status(report) and status(report)["C14"] == "ok"


def test_verify_without_keys_still_rejects_a_foreign_signature(tmp_path, own_key, unpacked):
    unpacked(initrd_tar(keys.public_pem_of(own_key)))
    checks = status(quiet(write_dat(tmp_path / "own.dat", own_key)))
    assert (checks["C7"], checks["C14"]) == ("fail", "fail")


def test_build_with_only_an_own_private_key_embeds_the_matching_public_key(
        tmp_path, published_key, own_key, unpacked, monkeypatch):
    private, public = write_pair(tmp_path, own_key)
    unpacked(initrd_tar(keys.public_pem_of(published_key)))
    embedded = []

    def repack(self, archive, timeout=300):
        embedded.append(pipeline.tarutil.get(archive, config.PEM_MEMBER))
        return b"hsqs" + bytes([1]) * 300

    monkeypatch.setattr(squash.SquashTools, "tar2sqfs", repack)
    source = write_dat(tmp_path / "source.dat", published_key)
    output = tmp_path / "output.dat"
    pipeline.build(str(source), str(output), priv_pem=private, log=lambda *_: None)
    assert embedded == [Path(public).read_bytes()]
    checks = status(quiet(output, pub_pem=public))
    assert (checks["C7"], checks["C10"], checks["C11"]) == ("ok", "ok", "ok")


def test_build_refuses_a_pair_that_does_not_match(tmp_path, published_key, own_key):
    private, _ = write_pair(tmp_path, own_key)
    source = write_dat(tmp_path / "source.dat", published_key)
    with pytest.raises(pipeline.BuildError, match="不配对"):
        pipeline.build(str(source), str(tmp_path / "output.dat"), priv_pem=private,
                       pub_pem=config.DEFAULT_PUB_PEM, log=lambda *_: None)


def test_build_refuses_a_public_key_path_that_does_not_exist(tmp_path, published_key, own_key):
    private, _ = write_pair(tmp_path, own_key)
    source = write_dat(tmp_path / "source.dat", published_key)
    with pytest.raises(pipeline.BuildError, match="找不到密钥文件"):
        pipeline.build(str(source), str(tmp_path / "output.dat"), priv_pem=private,
                       pub_pem=str(tmp_path / "typo.pem"), log=lambda *_: None)
