"""The rules that decide whether a p1 may be written, run on a small synthetic p1. No Sony data, no camera."""
import hashlib
import json
from pathlib import Path
import struct
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
import zlib

SOFTWARE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(SOFTWARE / "app"), str(SOFTWARE / "app/workflow")]
for name, attribute in (("dissect.fat", "FATFS"), ("dissect.squashfs", "SquashFS"), ("elftools.elf.elffile", "ELFFile")):
    try:
        __import__(name)
    except ImportError:  # the source checkout has no image readers; the synthetic image does not need them
        sys.modules[name] = types.SimpleNamespace(**{attribute: None})
import product_integrity
import p1_patch_core as core

sha = lambda data: hashlib.sha256(data).hexdigest()
FAT, P1, BLOCK = 256 * 1024, 260 * 1024, 512
PLACES = {"boot": (512, 512), "boot/initrd.img": (1024, 128 * 1024), "p1chksum": (140 * 1024, 512),
          "dat1": (141 * 1024, 512), "boot/vmlinux.bin": (142 * 1024, 512)}
ZERO, ONE = bytes.fromhex("00008052c0035fd6"), bytes.fromhex("20008052c0035fd6")
SD, CC, KEY = "usr/lib/libsdfileinputupdaterapi.so", "usr/lib/libupdatercorecommon.so", "etc/VerificationKey.pem"


def replaced(data, *rows):
    out = bytearray(data)
    for offset, value in rows:
        out[offset:offset + len(value)] = value
    return bytes(out)


CC_OLD = replaced(bytes(54000), (53768, bytes.fromhex("13008012")), (53884, bytes.fromhex("f3c39f5a")))
CC_NEW = replaced(CC_OLD, (53768, bytes.fromhex("13008052")), (53884, bytes.fromhex("13008052")))
SD_OLD = replaced(bytes(45000), (44016, b"SIGCHECK"), (40916, b"VERCHECK"))
SD_NEW = replaced(SD_OLD, (44016, ZERO), (40916, ONE))


def initrd(contents, mode=0o644, links=()):
    return b"hsqs" + zlib.compress(json.dumps(dict(files={n: v.hex() for n, v in contents.items()}, mode=mode, links=links)).encode())


def image(contents=None, packed=None, dat1=b"device data", tail=b"tail", **kw):
    packed = packed or initrd(contents, **kw)
    kernel = b"kernel"
    sums = b"".join(hashlib.md5(v).hexdigest().encode() + b"  ./boot/" + n + b"\n" for v, n in ((kernel, b"vmlinux.bin"), (packed, b"initrd.img")))
    entry = b"INITRD  IMG" + bytes(17) + struct.pack("<I", len(packed))
    return replaced(bytes(P1), (PLACES["boot"][0], entry), (PLACES["boot/initrd.img"][0], packed), (PLACES["p1chksum"][0], sums),
                    (PLACES["dat1"][0], dat1), (PLACES["boot/vmlinux.bin"][0], kernel), (FAT, tail))


class Stream:
    block_size = BLOCK

    def __init__(self, raw, name):
        start, length = PLACES[name]
        self._runlist = [(start // BLOCK, length // BLOCK)]
        self.data = raw[start:start + length]
        if name == "boot/initrd.img":
            self.data = self.data[:struct.unpack_from("<I", raw, PLACES["boot"][0] + 28)[0]]
        elif name != "boot":
            self.data = self.data.rstrip(b"\0")

    def read(self): return self.data


class SyntheticFat:
    first_data_sector, sector_size, total_sectors = 0, BLOCK, FAT // BLOCK

    def __init__(self, raw): self.raw = raw
    def get(self, name): return types.SimpleNamespace(open=lambda: Stream(self.raw, name))


def read_image(raw):
    """Stands in for the FAT and SquashFS readers; the rules under test are the project's own."""
    raw = bytes(raw)
    fat = SyntheticFat(raw)
    files = {n: fat.get(n).open().read() for n in PLACES if n != "boot"}
    packed = files["boot/initrd.img"]
    if hashlib.md5(packed).hexdigest().encode() not in files["p1chksum"]:
        raise ValueError("p1chksum mismatch")
    value = json.loads(zlib.decompress(packed[4:]))
    contents = {n: bytes.fromhex(v) for n, v in value["files"].items()}
    user = contents[KEY] == b"project key" or "patched" in contents
    libraries = {n: dict(patched=user) for n in ("libupdaterapi.so", "libseninputupdaterapi.so", "libuudfileinputupdaterapi.so")}
    libraries["libsdfileinputupdaterapi.so"] = dict(patched=user, sha256=sha(contents[SD]), version_bypass=contents[SD] == SD_NEW)
    if contents.get("mixed"):
        libraries["libupdaterapi.so"]["patched"] = not user
    inventory = {n: dict(mode=value["mode"], bytes=len(v), sha256=sha(v)) for n, v in contents.items()}
    report = dict(fat_bytes=FAT, key_sha256=sha(contents[KEY]), libraries=libraries, initrd_sha256=sha(packed), p1chksum_valid=True,
                  files={n: sha(v) for n, v in files.items()})
    return report, fat, packed, inventory, contents, value["links"]


def files(sd=SD_OLD, cc=CC_OLD, key=b"official key", **more):
    return {SD: sd, CC: cc, KEY: key, "etc/other": b"other", **more}


class P1Rules(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="m4-p1-rules-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.enter(patch.object(product_integrity, "pinned", lambda relative: sha((SOFTWARE / relative).read_bytes())))
        self.enter(patch.object(core, "_ADAPTER_CACHE", {}))
        for name, value in dict(P1_BYTES=P1, FAT_BYTES=FAT).items():
            self.enter(patch.object(core, name, value))
        for lineage, key in (("stock", b"official key"), ("user", b"project key")):
            adapter = core._load_adapter(lineage)
            before = {"stock": "stock_key_gate", "user": "user_key_gate"}[lineage]
            adapter.STATES = {sha(SD_OLD): (before, False, None, sha(CC_OLD)), sha(SD_NEW): (adapter.GOOD_STATE, True, 1, sha(CC_NEW))}
            adapter.SD_SOURCE_SHA, adapter.SD_GOOD_SHA, adapter.CC_SOURCE_SHA, adapter.CC_GOOD_SHA = sha(SD_OLD), sha(SD_NEW), sha(CC_OLD), sha(CC_NEW)
            adapter.P1_BYTES, adapter.FAT_BYTES, adapter.low.FAT_BYTES, adapter.KEY_SHA = P1, FAT, FAT, sha(key)
            adapter.helper.inspect_bytes = read_image
            adapter.helper.rebuild_initrd = lambda packed, changes, work: initrd({**read_image(image(packed=packed))[4], **changes})
        self.stock, self.user = core._load_adapter("stock"), core._load_adapter("user")
        self.old, self.new = image(files()), image(files(SD_NEW, CC_NEW))

    def enter(self, context):
        context.start()
        self.addCleanup(context.stop)

    def refused(self, message, call, *args):
        with self.assertRaisesRegex((ValueError, OSError), message):
            call(*args)

    def test_reviewed_images_are_planned_and_restored_exactly(self):
        self.assertEqual([core.inspect_p1(raw)["bypass_ready"] for raw in (self.old, self.new)], [False, True])
        plan = core.plan_bypass(self.old, self.root / "plan")
        self.assertEqual(plan["candidate_p1"], self.new)
        self.assertEqual(replaced(self.old, *((w["offset"], w["after_bytes"]) for w in plan["windows"])), self.new)
        back = core.plan_restore(self.new, self.old, self.root / "back")
        self.assertEqual(back["candidate_p1"], self.old)
        self.assertEqual(core.inspect_p1(image(files(key=b"project key")))["trust_state"], "user_key_gate")

    def test_every_unreviewed_library_is_refused_in_both_lineages(self):
        for adapter in (self.stock, self.user):
            for name, entry in adapter.PROFILE["libraries"].items():
                with self.subTest(adapter=adapter.GOOD_STATE, library=name):
                    self.refused("Unknown updater library", adapter.library_state, b"next firmware", entry)

    def test_unreviewed_image_is_refused(self):
        cases = {"key": files(key=b"somebody else"), "own key from the Fastboot tool": files(key=b"somebody else", patched=b"1"),
                 "mixed libraries": files(mixed=b"1"), "mixed libraries, project key": files(key=b"project key", mixed=b"1"),
                 "signature patched, version not": files(SD_NEW, CC_OLD), "unknown core": files(SD_OLD, CC_OLD + b"x"),
                 "unknown SD library": files(SD_OLD + b"x")}
        for name, contents in cases.items():
            for call in (core.inspect_p1, lambda raw: core.plan_bypass(raw, self.root / name), lambda raw: core.plan_restore(self.new, raw, self.root)):
                with self.subTest(name):
                    self.refused("已(安全)?拒绝", call, image(contents))
        for raw in (self.old[:-512], self.old + bytes(512), self.old[:FAT]):
            self.refused("需要完整", core.inspect_p1, raw)
            self.refused("full .*p1 is required", self.stock.inspect_bytes, raw)

    def both(self):
        """An unchanged p1 and the files of its reviewed candidate, for both keys."""
        return [(adapter, image(files(key=key)), files(SD_NEW, CC_NEW, key))
                for adapter, key in ((self.stock, b"official key"), (self.user, b"project key"))]

    def test_candidate_may_only_change_the_two_reviewed_libraries(self):
        for adapter, old, good in self.both():
            with self.subTest(lineage=adapter.GOOD_STATE):
                new = image(good)
                cases = {"Unlisted initrd content": image({**good, "etc/other": b"changed"}), "metadata or links": image(good, mode=0o755),
                         "SquashFS metadata": image(good, links=[["a", "b"]]), "Device data": image(good, dat1=b"other device"),
                         "physical partition tail": image(good, tail=b"liat"), "Change outside existing FAT": replaced(new, (900, b"x")),
                         "Unlisted FAT bytes": replaced(new, (200 * 1024, b"x")), "version Boolean": old}
                self.assertGreater(adapter.verify_patch_semantics(old, new)["window_count"], 0)
                for message, candidate in cases.items():
                    with self.subTest(message):
                        self.refused(message, adapter.verify_patch_semantics, old, candidate)
                self.refused("full .*p1 is required", adapter.inspect_bytes, old[:-512])
                self.refused("Mixed SD/core", adapter.inspect_bytes, image({**good, CC: CC_OLD}))

    def test_saved_plan_is_refused_after_any_change(self):
        for adapter, old, _ in self.both():
            with self.subTest(lineage=adapter.GOOD_STATE):
                folder = self.root / adapter.GOOD_STATE
                folder.mkdir()
                source = folder / "p1.bin"
                source.write_bytes(old)
                self.refused("SHA-256 mismatch", adapter.prepare, source, "0" * 64, folder / "wrong")
                bundle = folder / "bundle"
                adapter.prepare(source, sha(old), bundle)
                record = bundle / "bundle.json"
                saved = record.read_text("utf-8")
                for key, value in dict(schema="x", key_sha256="x", adapter_sources={}, restore_role="x", changed_bytes=1,
                                       status="NO_CHANGE_NEEDED", original="p1_candidate.bin", candidate="p1_original.bin").items():
                    record.write_text(json.dumps({**json.loads(saved), key: value}), "utf-8")
                    with self.subTest(key):
                        self.refused("bundle|evidence differs|status differs", adapter.load_bundle, bundle)
                record.write_text(saved, "utf-8")
                (bundle / "p1_candidate.bin").write_bytes(old)
                self.refused("SHA-256 mismatch", adapter.load_bundle, bundle)

    def test_plan_without_the_full_bypass_is_refused(self):
        real = core.inspect_p1
        with patch.object(core, "inspect_p1", lambda raw, **options: {**real(raw, **options), "bypass_ready": False}):
            self.refused("未达到 4 点", core.plan_bypass, self.old, self.root / "plan")

    def test_restore_refuses_files_that_do_not_fit_or_are_not_a_p1(self):
        self.refused("无法识别所选备份文件", core.plan_restore, self.new, b"picture", self.root)
        # Incompressible, so it is really larger than the 128 KiB the camera reserved for it.
        filler = b"".join(hashlib.sha256(bytes([n % 256, n // 256])).digest() for n in range(4200))
        self.refused("超过现有 FAT 分配空间", core.plan_restore, self.new, initrd(files(big=filler)), self.root)

    def test_window_limits_of_the_camera_writer(self):
        size = core.MAX_WINDOW_BYTES
        old, new = bytes(4 * size), b"\1" * (4 * size)
        spans = [dict(offset=0, length=4 * size)]
        self.assertEqual(len(core._build_windows(old, new, spans)), 4)
        with patch.object(core, "MAX_WINDOWS", 3):
            self.refused("安全上限", core._build_windows, old, new, spans)
        with patch.object(core, "MAX_STAGE_BYTES", 6 * size):
            self.refused("安全上限", core._build_windows, old, new, spans)


if __name__ == "__main__":
    unittest.main(verbosity=2)
