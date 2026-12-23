"""A backup or a write that failed or came out different is never kept or reported as done. Offline, in-memory camera."""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_rpc_worker_unit import FakeCameraSession, SOFTWARE, rpc_client, toolbox_engine
import service_session

OLD = b"\x11" * (300 * 1024)
NEW = OLD[:1024] + b"\x22" * 64 + OLD[1088:]
BAD = NEW[:-1] + b"\x99"  # a camera that ends up with something else than the plan
sha = lambda data: hashlib.sha256(data)
R = rpc_client.RESP_STRUCT
FIELD = dict(error=4, data_len=5, total=6, extra1=7, extra2=8, rollback=9, flags=10, sha_a=11, sha_b=12)


class FaultyCamera(FakeCameraSession):
    """The normal fake camera, but one reply is changed after the operation ran."""
    def __init__(self, op, final_p1=None, **reply):
        super().__init__(OLD, dat4_ver="6.02")
        self.fault, self.reply, self.final_p1 = op, reply, final_p1

    def _handle_rpc(self, raw):
        super()._handle_rpc(raw)
        if self.ops_seen[-1] != self.fault:
            return
        if self.final_p1 is not None:
            self.p1[:] = self.final_p1
        name = f"{self.job_dir}/resp"
        row = list(R.unpack(self.files[name]))
        for key, value in self.reply.items():
            row[FIELD[key]] = value
        self.files[name] = R.pack(*row)


def state(raw):
    ready = raw != OLD
    return dict(lineage="stock", trust_state="stock_key_version_true" if ready else "stock_key_gate",
                trust_label="x", bypass_ready=ready, p1_sha256=sha(raw).hexdigest())


def plan(raw, *_):
    window = dict(offset=1024, length=64, before_bytes=OLD[1024:1088], after_bytes=NEW[1024:1088],
                  before_sha256=sha(OLD[1024:1088]).digest(), after_sha256=sha(NEW[1024:1088]).digest())
    return dict(before=state(OLD), after=state(NEW), original_p1=OLD, candidate_p1=NEW, windows=[window],
                changed_bytes=64, no_change=False, source_desc="test")


COMMIT, DAT4 = rpc_client.OP_P1_COMMIT, rpc_client.OP_WRITE_DAT4
FAILED_COMMITS = {
    "write error": dict(error=-5),
    "rolled back": dict(rollback=1, final_p1=OLD),
    "rollback reported, everything else looks right": dict(rollback=2),
    "rollback not confirmed": dict(rollback=2, final_p1=BAD),
    "camera did not confirm the full hash": dict(flags=7),
    "camera reports another hash": dict(sha_b=sha(BAD).digest(), final_p1=BAD),
    "independent readback differs": dict(final_p1=BAD),
}
READ, HASH = rpc_client.OP_READ_BLOCK, rpc_client.OP_HASH_BLOCK
FAILED_READS = {
    "read error": (READ, dict(error=-5)),
    "block differs from the camera's hash": (READ, dict(sha_a=sha(BAD).digest())),
    "block has another length": (READ, dict(data_len=1)),
    "camera cannot hash the partition": (HASH, dict(error=-5)),
    "partition differs from the camera's hash": (HASH, dict(sha_a=sha(BAD).digest())),
}
FAILED_VERSIONS = {"write error, target 0.00": ("0.00", dict(error=-5, sha_a=bytes(32))),
                   "readback differs": ("6.00", dict(sha_a=b"\x02\x06\x01\x06".ljust(32, b"\0")))}


class CommitVerification(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="m4-commit-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.enter(self.new_data_folder())
        self.tpl = (SOFTWARE / "app/rpc_worker/libJit_template.so").read_bytes()
        (self.root / "backup.bin").write_bytes(NEW)
        for module in (toolbox_engine, service_session):
            for name, fake in (("inspect_p1", state), ("plan_bypass", plan), ("plan_restore", plan)):
                self.enter(patch.object(module, name, side_effect=fake))
            self.enter(patch.object(module, "operation_path", return_value=self.root / "runs"))
        self.enter(patch.object(toolbox_engine, "backups_root", return_value=self.root))
        self.enter(patch.object(toolbox_engine.flow_state, "PRIVATE", self.root / "workflow"))
        self.enter(patch.object(toolbox_engine.flow_state, "POINTER", self.root / "workflow/flow.json"))
        self.enter(patch("standalone_usb_restore.require_clear", return_value=None))

    def enter(self, context):
        context.start()
        self.addCleanup(context.stop)

    def new_data_folder(self):
        """Nothing is written outside of the test folder, and one failed write leaves nothing behind for the next run."""
        return patch.dict(os.environ, M4_TOOL_DATA_ROOT=tempfile.mkdtemp(prefix="data-", dir=self.root))

    def provider(self, camera):
        class Provider:
            def check(self): return dict(passed=True)
            def preflight(self, folder): pass
            def bind(self, folder): pass
            @contextmanager
            def session(self, folder): yield camera
        return Provider

    def agent(self, run, camera, *args, **kw):
        return run(*args, auto_restore_usb=False, provider_factory=self.provider(camera), template_bytes=self.tpl, **kw)

    def desktop(self, camera, action, *args):
        manager = service_session.ServiceManager(provider_factory=self.provider(camera), template_bytes=self.tpl)
        manager.enter_service()
        return getattr(manager, action)(*args)

    def assert_no_result(self):
        self.assertEqual([p for p in self.root.rglob("result.json") if '"p1"' in p.read_text("utf-8") or '"dat4"' in p.read_text("utf-8")], [])
        flow = [p.read_text("utf-8") for p in self.root.glob("workflow/flows/*/*.json")]
        self.assertFalse([t for t in flow if '"ready_for_camera_install": true' in t or '"COMPLETE"' in t])

    def control(self, run):
        """The same run without a fault succeeds, and assert_no_result would see its result."""
        self.assertIs(run(FakeCameraSession(OLD, dat4_ver="6.02")).get("passed"), True)
        with self.assertRaises(AssertionError):
            self.assert_no_result()
        for path in [*self.root.rglob("result.json"), *self.root.glob("workflow/flows/*/*.json")]:
            path.unlink()

    def p1_runs(self):
        return dict(
            oneclick=lambda c: self.agent(toolbox_engine.run_oneclick, c),
            patch=lambda c: self.agent(toolbox_engine.run_patch_p1, c),
            restore=lambda c: self.agent(toolbox_engine.run_restore_p1, c, self.root / "backup.bin"),
            desktop_patch=lambda c: self.desktop(c, "patch_p1"),
            desktop_restore=lambda c: self.desktop(c, "restore_p1", str(self.root / "backup.bin")))

    def test_a_backup_that_was_read_wrong_is_not_kept_and_nothing_is_written(self):
        for run_name, run in self.p1_runs().items():
            for fault, (op, reply) in FAILED_READS.items():
                with self.subTest(run=run_name, fault=fault):
                    camera = FaultyCamera(op, **reply)
                    with self.assertRaises(Exception):
                        run(camera)
                    self.assertIn(op, camera.ops_seen)
                    self.assertNotIn(COMMIT, camera.ops_seen)
                    self.assertNotIn(DAT4, camera.ops_seen)
                    self.assertEqual(bytes(camera.p1), OLD)
                    self.assertEqual(list(self.root.rglob("p1_*.bin")), [])
                    self.assert_no_result()

    def test_a_p1_write_the_camera_did_not_confirm_is_never_reported_as_done(self):
        for run_name, run in self.p1_runs().items():
            with self.subTest(run=run_name, fault=None):
                self.control(run)
            for fault, reply in FAILED_COMMITS.items():
                with self.subTest(run=run_name, fault=fault), self.new_data_folder():
                    with self.assertRaises(Exception):
                        run(FaultyCamera(COMMIT, **reply))
                    self.assert_no_result()

    def test_a_version_write_the_camera_did_not_confirm_is_never_reported_as_done(self):
        for fault, (target, reply) in FAILED_VERSIONS.items():
            for name, run in dict(agent=lambda c: self.agent(toolbox_engine.run_set_version, c, target),
                                  desktop=lambda c: self.desktop(c, "set_version", target)).items():
                with self.subTest(run=name, fault=fault):
                    self.control(run)
                    camera = FaultyCamera(DAT4, **reply)
                    with self.assertRaises(Exception):
                        run(camera)
                    self.assertIn(DAT4, camera.ops_seen)
                    self.assert_no_result()


if __name__ == "__main__":
    unittest.main(verbosity=2)
