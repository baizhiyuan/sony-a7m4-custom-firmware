"""What the user reads when the p1 write was requested but its result never arrived. Simulated camera, no device."""
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import sys
import tempfile
import time
import tkinter.font
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

SOFTWARE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(SOFTWARE / "tests"), str(SOFTWARE / "app"), str(SOFTWARE / "app/workflow"), str(SOFTWARE / "app/ui")]
import agent_api
import backend_bridge
from diagnostics import describe
import p1_patch_core
import p1_reminder
import rpc_client
import service_session
import toolbox_engine
from test_rpc_worker_unit import FakeCameraSession
from test_window_layout_unit import WindowCase
from user_provider import CommunicationNotReady

OLD = b"\x11" * 4096
NEW = OLD[:1024] + b"\x22" * 64 + OLD[1088:]


def state(raw):
    return dict(trust_state="stock_key_gate", trust_label="test", lineage="stock", bypass_ready=raw == NEW,
                p1_sha256=hashlib.sha256(raw).hexdigest())


def plan(raw, *_):
    before, after = OLD[1024:1088], NEW[1024:1088]
    window = dict(offset=1024, length=64, before_bytes=before, after_bytes=after,
                  before_sha256=hashlib.sha256(before).digest(), after_sha256=hashlib.sha256(after).digest())
    return dict(original_p1=OLD, candidate_p1=NEW, windows=[window], changed_bytes=64, no_change=raw == NEW,
                before=state(raw), after=state(NEW), source_desc="test", lineage="stock")


class Camera(FakeCameraSession):
    """Carries out the write by itself. `fault` is what the PC meets once the request (or a staged file) is sent."""

    ANSWERS = {  # sequence number (None: the one of the request), error, rollback, flags
        "refused": (0, -22, 0, 0),
        "busy": (None, -16, 0, 0),
        "not started": (None, -84, 0, 0),
        "rolled back": (None, -5, 1, 0),
        "rollback failed": (None, -5, 2, 0),
        "busy, rollback failed": (None, -16, 2, 0),
        "closing failed": (None, -5, 0, 8),  # after everything was written and checked
        "other hash": (None, 0, 0, 8),
        "readback refused": (0, -22, 0, 0),
    }

    def __init__(self, fault=None, moment="req", watch=lambda moment: None):
        super().__init__(OLD)
        self.fault, self.moment, self.sent, self.watch = fault, moment, False, watch
        self.wire = SimpleNamespace(healthy=True)  # usb_session sends the stop command only over a healthy wire
        self.steps, self.old_answer = [], None

    def _select(self, path):
        if self.sent and self.fault == "cable":
            raise OSError(19, "No such device (it may have been disconnected)")
        super()._select(path)

    def _handle_libjit_load(self, blob):
        if self.fault == "program cannot start":
            raise RuntimeError("the camera is busy")
        super()._handle_libjit_load(blob)

    def _read_selected(self, maximum):
        if self.sent and self.selected.endswith("/resp"):
            if self.fault == "old answer first" and self.old_answer:
                answer, self.old_answer = self.old_answer, None
                return answer
            if self.fault == "silence":
                raise type("Missing", (RuntimeError,), dict(status=rpc_client.MISSING_STATUS))()
            if self.fault == "too long":
                return b"\0" * (maximum + 1)
            if self.fault == "Ctrl+C":
                raise KeyboardInterrupt
        return super()._read_selected(maximum)

    def _jiritsu(self, command, body):
        staged = f"{self.job_dir}/p1_table" in self.files
        if command == 16 and (staged or self.selected.endswith("/w0000")):
            self.watch("request" if staged else "preparation")
        answer = super()._jiritsu(command, body)
        if command == 16 and self.selected.endswith("/" + self.moment) and (staged or self.moment != "req"):
            self.sent = True
            if self.fault == "bad answer":
                return b"?"
        return answer

    def _handle_rpc(self, raw):
        request, answer = rpc_client.REQ_STRUCT.unpack(raw), f"{self.job_dir}/resp"
        now = bytes(self.p1) == NEW if self.fault == "readback refused" else f"{self.job_dir}/p1_table" in self.files
        if self.fault not in self.ANSWERS or not now or request[3] == rpc_client.OP_EXIT:
            self.old_answer = self.files.get(answer, self.old_answer)
            super()._handle_rpc(raw)
            missing = {("p1 mounted", rpc_client.OP_PING): 2, ("not checked", rpc_client.OP_P1_COMMIT): 8}.get((self.fault, request[3]))
            if missing:
                fields = list(rpc_client.RESP_STRUCT.unpack(self.files[answer]))
                fields[10] &= ~missing
                self.files[answer] = rpc_client.RESP_STRUCT.pack(*fields)
            return
        self.expected_seq = request[2] + 1
        sequence, error, rollback, flags = self.ANSWERS[self.fault]
        self.files[answer] = rpc_client.RESP_STRUCT.pack(
            rpc_client.RESP_MAGIC, self.nonce, request[2] if sequence is None else sequence, request[3], error,
            0, 0, 0, 0, rollback, flags, bytes(32), bytes(32), bytes(40))


def provider(camera):
    class Provider:
        def check(self): return dict(passed=True)
        def preflight(self, folder):
            camera.steps.append("preflight")
            if camera.fault == "left in service mode":
                raise CommunicationNotReady("the normal USB identity is missing")
        def bind(self, folder): camera.steps.append("bind")
        def restore(self, folder, confirmation): return "VERIFIED"
        @contextmanager
        def session(self, folder):
            camera.steps.append("session")
            yield camera
    return Provider


class P1WriteOutcome(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="m4-p1-outcome-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()  # the temporary folder may have a short name (RUNNER~1), data_root() has the long one
        (self.root / "backup.bin").write_bytes(OLD)
        self.template = (SOFTWARE / "app/rpc_worker/libJit_template.so").read_bytes()
        self.options = dict(auto_restore_usb=False, template_bytes=self.template)
        data = patch.dict(os.environ, M4_TOOL_DATA_ROOT=str(self.root / "state"))
        data.start()
        self.addCleanup(data.stop)
        self.reminder = p1_reminder.path(rpc_client.ROOT)
        self.assertTrue(self.reminder.is_relative_to(self.root))
        no_waiting = SimpleNamespace(time=time.time, sleep=Mock(side_effect=AssertionError("this test would wait for minutes")))
        clock = patch.object(p1_reminder, "time", no_waiting)
        clock.start()
        self.addCleanup(clock.stop)

    def remind(self, seconds_ago=0):
        p1_reminder.write(self.reminder)
        os.utime(self.reminder, (time.time() - seconds_ago,) * 2)

    def next_connection_waits(self):
        lines = []
        clock = SimpleNamespace(time=time.time, sleep=lambda _: os.utime(self.reminder, (0, 0)))
        with patch.object(p1_reminder, "time", clock):
            p1_reminder.wait(self.reminder, lines.append, lambda done, total, label: None)
        return bool(lines)

    @contextmanager
    def small_p1(self, progress=lambda done, total, label: None):
        """The real workflow with a p1 of 4096 bytes, in a temporary folder."""
        root = self.root
        (root / "backups").mkdir(exist_ok=True)
        with patch.object(toolbox_engine, "backups_root", return_value=root / "backups"), \
             patch.object(toolbox_engine, "operation_path", side_effect=lambda name: root / name), \
             patch.object(service_session, "operation_path", side_effect=lambda name: root / name), \
             patch.object(toolbox_engine.flow_state, "PRIVATE", root / "workflow"), \
             patch.object(toolbox_engine.flow_state, "POINTER", root / "workflow/flow.json"), \
             patch("standalone_usb_restore.require_clear", return_value=None), \
             patch.object(toolbox_engine, "inspect_p1", side_effect=state), \
             patch.object(service_session, "inspect_p1", side_effect=state), \
             patch.object(rpc_client, "inspect_p1", side_effect=state), \
             patch.object(toolbox_engine, "plan_bypass", side_effect=plan), \
             patch.object(service_session, "plan_bypass", side_effect=plan), \
             patch.object(toolbox_engine, "plan_restore", side_effect=plan), \
             patch.object(service_session, "plan_restore", side_effect=plan), \
             patch.object(toolbox_engine, "emit_progress", side_effect=progress), \
             patch("builtins.print"):
            yield

    def commit(self, camera):
        self.seconds = iter(range(100000))
        with self.assertRaises(Exception) as caught:
            with rpc_client.WorkerClient.bootstrap(camera, template_bytes=self.template, on_log=lambda _: None,
                                                   sleep=lambda _: None, clock=lambda: next(self.seconds)) as client:
                client.commit_p1_windows(OLD, NEW, plan(OLD)["windows"])
        return caught.exception

    def assert_keeps_the_camera_on(self, error):
        for words in ("可能仍在写入", "保持", "开机", "不要取出电池", "不要开始固件更新", "重新进入服务模式", "M4 相机工具的窗口", "原来的软件目录"):
            self.assertIn(words, str(error))
        found = describe(error)
        self.assertEqual(found["code"], "P1_WRITE_RESULT_UNKNOWN")
        self.assertIn("不要取出电池", found["message"])
        self.assertIn("重新进入服务模式", found["next_step"])

    def test_lost_result_tells_the_user_to_leave_the_camera_on(self):
        for fault in ("cable", "silence", "bad answer", "too long", "Ctrl+C"):
            with self.subTest(fault=fault):
                camera = Camera(fault)
                error = self.commit(camera)
                self.assertEqual(bytes(camera.p1), NEW)  # the camera did finish, the PC just does not know it
                self.assert_keeps_the_camera_on(error)
                self.assertIsNotNone(error.__cause__)
                self.assertFalse(camera.wire.healthy)  # no stop command: it could interrupt the write
                self.assertEqual(next(self.seconds) > 180, fault == "silence")  # how long it waited for the answer

    def test_clear_answers_keep_their_own_message(self):
        camera = Camera("refused")
        self.assertRegex(str(self.commit(camera)), "拒绝了不完整的 RPC 请求")
        self.assertEqual(bytes(camera.p1), OLD)

    def test_an_old_answer_is_not_taken_for_the_new_one(self):
        camera = Camera("old answer first")
        with rpc_client.WorkerClient.bootstrap(camera, template_bytes=self.template, on_log=lambda _: None) as client:
            client.ping()
            client.commit_p1_windows(OLD, NEW, plan(OLD)["windows"])
        self.assertIsNone(camera.old_answer)
        self.assertEqual(bytes(camera.p1), NEW)

    def test_mounted_p1_is_not_called_an_earlier_write(self):
        camera = Camera("p1 mounted")
        error = self.commit(camera)
        self.assertIsInstance(error, rpc_client.RpcRequestRefused)
        for words in ("挂载", "没有写入", "重启相机"):
            self.assertIn(words, str(error))
        self.assertNotIn("上一次写入", str(error))
        self.assertFalse(self.reminder.exists())
        self.assertNotIn(rpc_client.OP_P1_COMMIT, camera.ops_seen)
        self.assertFalse([name for name in camera.files if name.endswith(("/w0000", "/p1_table"))])  # nothing was prepared

    def test_failed_rollback_says_that_p1_may_be_half_written(self):
        """There was no lost cable and no power loss, but p1 is damaged. The camera must stay on until somebody can help."""
        for fault in ("rollback failed", "busy, rollback failed"):
            with self.subTest(fault=fault):
                error = str(self.commit(Camera(fault)))
                for words in ("自动回滚未完全确认", "只写了一半", "保持相机开机", "不要开始固件更新", "全部 p1 备份", "项目反馈"):
                    self.assertIn(words, error)

    def test_a_second_request_during_the_first_write_says_so(self):
        camera = Camera("busy")
        error = str(self.commit(camera))
        for words in ("上一次写入", "本次没有写入", "保持开机", "不要取出电池", "5 分钟"):
            self.assertIn(words, error)
        self.assertEqual(bytes(camera.p1), OLD)

    def test_write_that_was_checked_is_not_called_missing(self):
        error = str(self.commit(Camera("closing failed")))
        self.assertIn("已写入并核对", error)
        self.assertNotIn("尚未执行", error)

    def test_reminder_exists_from_the_request_until_a_clear_answer(self):
        """The window, the agent and the command line share the file. It is also there after a crash of the computer."""
        confirmed = (None, "refused", "not started", "rolled back")
        finished = ("rollback failed", "busy, rollback failed", "closing failed", "other hash", "not checked")  # p1 may be damaged, but nobody writes any more
        for fault in (*confirmed, *finished, "busy", "cable", "silence", "bad answer", "Ctrl+C"):
            with self.subTest(fault=fault):
                found = {}
                camera = Camera(fault, watch=lambda moment: found.setdefault(moment, self.reminder.exists()))
                if fault:
                    self.commit(camera)
                else:
                    with rpc_client.WorkerClient.bootstrap(camera, template_bytes=self.template, on_log=lambda _: None) as client:
                        client.commit_p1_windows(OLD, NEW, plan(OLD)["windows"])
                self.assertEqual(found, dict(preparation=False, request=True))
                self.assertEqual(self.reminder.exists(), fault not in confirmed)
                if fault == "cable":
                    self.assertIn(p1_reminder.NEXT_STEP, self.reminder.read_text("utf-8"))  # for a user who finds the file
                may_still_write = fault not in (*confirmed, *finished)
                self.assertEqual(camera.wire.healthy, not may_still_write)  # may the session end the service mode?
                self.assertEqual(self.next_connection_waits(), may_still_write)
                self.reminder.unlink(missing_ok=True)
        self.commit(Camera("cable", moment="w0000"))
        self.assertFalse(self.reminder.exists())

    def test_reminder_is_on_the_disk_before_the_request(self):
        """The computer itself may stop as well, not only the program."""
        flushed = {}
        with patch("os.fsync", wraps=os.fsync) as fsync:
            self.commit(Camera("cable", watch=lambda moment: flushed.setdefault(moment, fsync.call_count)))
        self.assertEqual(flushed, dict(preparation=0, request=1))

    def test_nothing_is_written_if_the_reminder_cannot_be_saved(self):
        full = OSError(28, "No space left on device")

        def assert_not_written(error, camera):
            self.assertIsInstance(error, rpc_client.RpcRequestRefused)
            self.assertIn("没有写入", str(error))
            self.assertEqual(bytes(camera.p1), OLD)

        with patch("os.fsync", side_effect=full):
            assert_not_written(self.commit(camera := Camera()), camera)
        self.assertFalse(self.reminder.exists())  # no empty file: nobody has to wait or to check anything
        with self.small_p1(), patch.object(p1_reminder, "write", side_effect=full), self.assertRaises(Exception) as caught:
            toolbox_engine.run_oneclick(provider_factory=provider(camera := Camera()), **self.options)
        assert_not_written(caught.exception, camera)
        with self.small_p1():
            self.assertIs(toolbox_engine.flow_state.load()["firmware_written"], False)
        self.remind()
        with patch("os.fsync", side_effect=full):
            assert_not_written(self.commit(camera := Camera()), camera)
        self.assertTrue(self.reminder.exists())  # it is from an earlier write
        self.reminder.unlink()
        self.reminder.mkdir()  # a folder with this name
        assert_not_written(self.commit(camera := Camera()), camera)

    def test_a_reminder_that_cannot_be_removed_is_only_reported(self):
        self.reminder.mkdir(parents=True)
        with patch("builtins.print") as shown:
            p1_reminder.remove(self.reminder)
        self.assertIn(str(self.reminder), shown.call_args.args[0])

    def test_connection_lost_before_the_request_does_not_claim_a_write(self):
        camera = Camera("cable", moment="w0000")
        self.assertRegex(str(self.commit(camera)), "No such device")
        self.assertEqual(bytes(camera.p1), OLD)

    def test_next_run_with_a_damaged_p1_says_what_to_do(self):
        """A half-written p1 fits no known firmware. It must not look like somebody else's firmware only."""
        damaged = SimpleNamespace(inspect_bytes=Mock(side_effect=ValueError("p1chksum")))
        with patch.object(p1_patch_core, "_load_adapter", return_value=damaged), self.assertRaises(ValueError) as caught:
            p1_patch_core.inspect_p1(bytes(p1_patch_core.P1_BYTES))
        for words in ("可能仍在写入", "保持开机", "断过电", "自动回滚未完全确认", "不要开始固件更新", "全部 p1 备份", "p1chksum"):
            self.assertIn(words, str(caught.exception))

    def test_damaged_backup_does_not_accuse_the_camera(self):
        healthy = bytes(p1_patch_core.P1_BYTES)

        def inspect_bytes(raw):
            if raw != healthy:
                raise ValueError("p1chksum")
            return (dict(trust_state="stock_key_gate", key_sha256="", initrd_sha256="", p1chksum_valid=True),) + (None,) * 5

        adapter = SimpleNamespace(GOOD_STATE="stock_key_version_true", helper=None, low=None, inspect_bytes=inspect_bytes)
        for size in (p1_patch_core.P1_BYTES, p1_patch_core.FAT_BYTES):
            with self.subTest(size=size), patch.object(p1_patch_core, "_load_adapter", return_value=adapter), \
                 self.assertRaises(ValueError) as caught:
                p1_patch_core.plan_restore(healthy, b"\1" * size, self.root / "plan")
            self.assertIn("p1chksum", str(caught.exception))
            for words in ("相机", "断过电", "写了一半"):
                self.assertNotIn(words, str(caught.exception))

    def ways(self, on_progress=lambda done, total, label: None):
        """All five ways to write p1: name -> function that gets the camera."""
        backup = self.root / "backup.bin"

        def window(action):
            def run(camera):
                manager = self.manager(camera, on_progress=on_progress)
                manager.enter_service()
                action(manager)
            return run

        return dict(
            window_patch=window(lambda manager: manager.patch_p1()),
            window_restore=window(lambda manager: manager.restore_p1(str(backup))),
            command_patch=lambda camera: toolbox_engine.run_patch_p1(provider_factory=provider(camera), **self.options),
            command_restore=lambda camera: toolbox_engine.run_restore_p1(backup, provider_factory=provider(camera), **self.options),
            one_click=lambda camera: toolbox_engine.run_oneclick(provider_factory=provider(camera), **self.options),
        )

    def manager(self, camera, **options):
        return service_session.ServiceManager(provider_factory=provider(camera), template_bytes=self.template, **options)

    def test_every_way_to_write_shows_the_warning(self):
        labels = []
        report = lambda done, total, label: labels.append(label)
        with self.small_p1(progress=report):
            for name, run in self.ways(report).items():
                with self.subTest(way=name):
                    labels.clear()
                    with self.assertRaises(Exception) as caught:
                        run(Camera("cable"))
                    self.assert_keeps_the_camera_on(caught.exception)
                    self.assertIn("请勿断电拔线", labels[-1])
                    self.assertTrue(self.reminder.exists())
                    self.remind(seconds_ago=301)  # the next one comes later
                    run(Camera())
                    self.assertFalse(self.reminder.exists())

    def test_a_new_connection_waits_until_the_camera_has_finished(self):
        """The camera program goes on writing without the PC. Do not disturb it, and do not read p1 while it is changing."""
        for way in ("window", "command line"):
            # Below 0: a disk may round the time of a file up or have its own clock. -9999: the clock of the computer was changed.
            for seconds_ago, waits in ((100, 200), (299, 1), (300, 0), (9999, 0), (-2, 302), (-9999, 0)):
                with self.subTest(way=way, seconds_ago=seconds_ago):
                    now, camera, seen, lines = [time.time()], Camera(), [], []
                    self.remind(seconds_ago=0)
                    now[0] = self.reminder.stat().st_mtime + seconds_ago

                    def sleep(seconds):
                        self.assertEqual((camera.steps, camera.files), ([], {}))  # there is no connection yet
                        now[0] += seconds

                    report = lambda done, total, label: seen.append((done, total, label))
                    clock = SimpleNamespace(time=lambda: now[0], sleep=sleep)
                    with self.small_p1(progress=report), patch.object(p1_reminder, "time", clock):
                        if way == "window":
                            self.manager(camera, on_progress=report, on_line=lines.append).enter_service()
                        else:
                            toolbox_engine.run_inspect(read_p1=False, provider_factory=provider(camera), **self.options)
                            lines = [call.args[0] for call in print.call_args_list]  # small_p1 has replaced it
                    waited = [row for row in seen if "保持开机" in row[2]]
                    self.assertEqual([int(re.search(r"(\d+) 秒", label)[1]) for _, _, label in waited], [min(left, 300) for left in range(waits, 0, -1)])
                    self.assertTrue(all(done + int(re.search(r"(\d+) 秒", label)[1]) == total for done, total, label in waited))
                    self.assertEqual(any("可能仍在写入 p1，请保持开机" in line for line in lines), waits > 0)  # why it waits
                    self.assertTrue(self.reminder.exists())  # p1 was not read

    def test_reminder_ends_when_p1_was_read_and_recognised(self):
        def read_in_window(camera):
            manager = self.manager(camera)
            manager.enter_service()
            manager.refresh_info(read_p1=True)

        def read_from_command_line(camera):
            toolbox_engine.run_inspect(provider_factory=provider(camera), **self.options)

        unknown = Mock(side_effect=ValueError("p1chksum"))
        for read in (read_in_window, read_from_command_line):
            with self.subTest(read=read.__name__), self.small_p1():
                self.remind(seconds_ago=301)
                camera = Camera()
                with patch.object(service_session, "inspect_p1", unknown), patch.object(toolbox_engine, "inspect_p1", unknown), \
                     patch.object(rpc_client, "inspect_p1", unknown), self.assertRaisesRegex(ValueError, "p1chksum"):
                    read(camera)
                self.assertTrue(self.reminder.exists())
                read(Camera())
                self.assertFalse(self.reminder.exists())

    def test_agent_sends_its_user_to_the_window(self):
        """The agent cannot send the write again, and it must not ask for normal USB while p1 is not confirmed."""
        def task(flow=None, status=None, silent=0, **pending):
            value = dict(job="0" * 32, firmware_written=None, status=status, message="old text")
            value["updated_utc"] = (datetime.now(timezone.utc) - timedelta(seconds=silent)).isoformat()
            if flow:
                agent_api.finish(SimpleNamespace(save=lambda value: None, source=self.root), value, flow)
            if pending:
                agent_api.ask(value, **pending)
            return value

        with self.small_p1(), self.assertRaises(rpc_client.P1WriteResultUnknown):
            toolbox_engine.run_oneclick(provider_factory=provider(Camera("cable")), **self.options)
        with self.small_p1():
            lost = toolbox_engine.flow_state.load()
        self.assertIsNone(lost["firmware_written"])  # nobody knows yet
        self.assertIs(lost["firmware_write_attempted"], True)
        self.assertEqual(lost["diagnostic"]["code"], "P1_WRITE_RESULT_UNKNOWN")
        restore = dict(kind="restore", message="restore USB?", answers=["restore-usb"])
        waiting = {  # the answers that the agent offers once the window has read p1
            "lost result": (task(lost), None),
            "later task cannot connect": (task(dict(phase="CONNECTION_STOPPED")), ["restore-usb"]),
            "later task cannot read p1": (task(dict(phase="READ_REJECTED_COMPLETE")), ["restore-usb"]),
            "USB must be plugged in again": (task(dict(phase="USB_RESTORE_REPLUG", firmware_write_attempted=True), silent=61), ["usb-replugged"]),
            "new task to restore USB": (task(**restore), ["restore-usb"]),
            "USB was restored": (task(dict(phase="USB_RESTORE_COMPLETE")), None),
            "program died during the write": (dict(task(status="RUNNING", silent=61), firmware_write_attempted=True), None),
            "earlier task was complete": (task(dict(phase="COMPLETE", ready_for_camera_install=True, normal_usb_restored=True)), None),
        }
        self.assertTrue(self.reminder.exists())
        for name, (value, _) in waiting.items():
            with self.subTest(name):
                shown = agent_api.public(value)
                self.assertEqual((shown["firmware_written"], shown["pending"], len(shown["commands"])), (None, None, 1))
                self.assertEqual(shown["status"], "FINISHED" if name in ("USB was restored", "earlier task was complete") else "STOPPED")
                self.assertIs(shown["ready_for_camera_install"] or False, False)
                self.assertNotIn("重启相机", shown["message"])
                for words in ("可能仍在写入", "不要取出电池", "M4 相机工具的窗口", "不会重发"):
                    self.assertIn(words, shown["message"])
        self.assertIn("普通 USB 连接已恢复", agent_api.public(waiting["USB was restored"][0])["message"])
        others = {
            "write is going on": task(status="RUNNING", silent=5),
            "administrator is asked": task(status="DISPATCHING", silent=61),
            "the record has no time": {key: item for key, item in task(status="RUNNING").items() if key != "updated_utc"},
        }
        reads_p1_itself = {
            "Windows must be restarted": task(dict(phase="WINDOWS_RESTART_REQUIRED")),
            "new task to write": task(kind="write", message="start?", answers=["approve-write"]),
        }
        for name, value in reads_p1_itself.items():
            with self.subTest(name):
                shown = agent_api.public(value)
                self.assertRegex(shown["message"], "可能仍在写入.*M4 相机工具的窗口.*" + re.escape(value["message"]))
                self.assertEqual(shown["pending"], dict(value["pending"], message=shown["message"]))
                self.assertEqual(len(shown["commands"]), 1 + len(value["pending"]["answers"]))
        with_reminder = {name: agent_api.public(value) for name, value in others.items()}
        p1_reminder.remove(self.reminder)
        for name, value in others.items():
            with self.subTest(name):
                self.assertEqual(with_reminder[name], agent_api.public(value))
        for name, value in reads_p1_itself.items():
            with self.subTest(name, after="p1 was read in the window"):
                self.assertEqual(agent_api.public(value)["message"], value["message"])
        for name, (value, answers) in waiting.items():
            with self.subTest(name, after="p1 was read in the window"):
                shown = agent_api.public(value)
                self.assertNotIn("可能仍在写入", json.dumps(shown, ensure_ascii=False))
                self.assertEqual((shown["pending"] or {}).get("answers"), answers)
                if answers:
                    self.assertEqual((shown["status"], shown["message"]), ("WAITING_USER", value["message"]))
        for name in ("lost result", "program died during the write"):
            shown = agent_api.public(waiting[name][0])
            self.assertEqual(shown["status"], "STOPPED", name)
            self.assertRegex(shown["message"], "窗口.*不会重发")
        for progress in (dict(), dict(firmware_write_attempted=True, firmware_written=True)):  # not tried yet, or written and confirmed
            self.assertEqual(agent_api.public(dict(task(status="RUNNING", silent=61), **progress))["status"], "RUNNING")
        shown = agent_api.public(waiting["earlier task was complete"][0])
        self.assertIs(shown["ready_for_camera_install"], True)
        self.assertIn("重启相机", shown["message"])

    def test_record_of_the_task_says_unknown_only_if_nobody_knows(self):
        """`firmware_written`: true, false, or null for unknown."""
        cases = [(Camera(fault), False) for fault in ("refused", "busy", "not started", "rolled back")]
        cases += [(Camera(fault), None) for fault in ("cable", "rollback failed", "closing failed")]
        cases += [(Camera("cable", moment="w0000"), False), (Camera(), True), (Camera("readback refused"), True)]
        with self.small_p1():
            for camera, expected in cases:
                with self.subTest(fault=camera.fault, moment=camera.moment):
                    self.reminder.unlink(missing_ok=True)  # of the case before: this one would wait
                    during = {}
                    camera.watch = lambda moment: during.setdefault(moment, toolbox_engine.flow_state.load()["firmware_written"])
                    try:
                        toolbox_engine.run_oneclick(provider_factory=provider(camera), **self.options)
                    except Exception as error:
                        self.assertIsNotNone(camera.fault, error)
                    self.assertIs(toolbox_engine.flow_state.load()["firmware_written"], expected)
                    # what stays on the disk if the computer itself stops at this moment
                    self.assertEqual(during.pop("preparation"), False)
                    self.assertEqual(during, {} if camera.moment == "w0000" else {"request": None})

    def test_service_mode_is_kept_only_while_the_camera_may_still_write(self):
        """The stop command could interrupt the write. Afterwards the command line needs it to be able to connect again."""
        def window(camera):
            manager = self.manager(camera)
            manager.enter_service()
            try:
                manager.patch_p1()
            finally:
                manager.shutdown()
                self.assertFalse(manager.active)

        def command_line(camera):
            toolbox_engine.run_patch_p1(provider_factory=provider(camera), **self.options)

        for run in (window, command_line):
            for fault, kept in ((None, False), ("busy", True), ("rollback failed", False)):
                with self.subTest(way=run.__name__, fault=fault), self.small_p1():
                    camera = Camera(fault)
                    with self.assertRaises(rpc_client.RpcProtocolError) if fault else nullcontext():
                        run(camera)
                    self.assertTrue(camera.exit_called)  # its own worker program ends in any case
                    self.assertIs(camera.wire.healthy, not kept)
                    self.reminder.unlink(missing_ok=True)
        camera = Camera("program cannot start")
        with self.small_p1(), self.assertRaisesRegex(RuntimeError, "busy"):
            self.manager(camera).enter_service()
        self.assertFalse(camera.wire.healthy)

    def test_command_line_says_that_the_window_can_connect(self):
        """The lost write leaves the camera in service mode. To plug the cable in again does not help."""
        for run in (toolbox_engine.run_inspect, toolbox_engine.run_oneclick):
            for unconfirmed in (False, True):
                with self.subTest(way=run.__name__, unconfirmed=unconfirmed), self.small_p1():
                    if unconfirmed:
                        self.remind(seconds_ago=301)
                    with self.assertRaisesRegex(CommunicationNotReady, "the normal USB identity is missing") as caught:
                        run(provider_factory=provider(Camera("left in service mode")), **self.options)
                    for words in ("不要取出电池", "M4 相机工具的窗口"):
                        self.assertEqual(words in str(caught.exception), unconfirmed)
                    if run is toolbox_engine.run_oneclick:
                        self.assertEqual(toolbox_engine.flow_state.load()["phase"], "CONNECTION_STOPPED")
                    self.reminder.unlink(missing_ok=True)

    def test_task_that_does_not_read_p1_mentions_the_unconfirmed_write(self):
        """It works as usual, but its own advice ("restart the camera") must not hide the warning."""
        def set_version(camera):
            return toolbox_engine.run_set_version("6.00", provider_factory=provider(camera), template_bytes=self.template)

        def inspect(camera):
            return toolbox_engine.run_inspect(provider_factory=provider(camera), template_bytes=self.template)

        with self.small_p1():
            usual = set_version(Camera())
            self.assertNotIn("p1_warning", usual)
            self.remind(seconds_ago=301)
            camera = Camera()
            result = set_version(camera)
            for words in ("没有得到确认", "不要取出电池", "不要开始固件更新", "toolbox-inspect"):
                self.assertIn(words, result["p1_warning"])
            self.assertEqual(result.keys() - {"p1_warning"}, usual.keys())
            self.assertTrue(result["normal_usb_restored"])
            self.assertTrue(camera.wire.healthy)
            self.assertNotIn("p1_warning", inspect(Camera()))
            self.assertFalse(self.reminder.exists())

    def test_restoring_usb_after_a_lost_result_really_ends_service_mode(self):
        """The user was asked and has confirmed. The connection of the lost write cannot send anything any more."""
        for fault in (None, "cable", "silence"):
            with self.subTest(fault=fault), self.small_p1():
                camera, stops = Camera(fault), []
                usb = SimpleNamespace(service_device_count=lambda: 1, stop_existing_service=lambda folder: stops.append(folder) or True)
                manager = self.manager(camera, usb_session_mod=usb, standalone_restore=lambda: dict(phase="USB_RESTORE_COMPLETE"))
                manager.enter_service()
                ticks = iter(range(100000))
                manager.client._clock, manager.client._sleep = lambda: next(ticks), lambda _: None
                with self.assertRaises(rpc_client.P1WriteResultUnknown) if fault else nullcontext():
                    manager.patch_p1()
                self.assertTrue(manager.recover_usb()["exited_service"])
                self.assertEqual((camera.wire.healthy, len(stops)), (False, 1) if fault else (True, 0))  # sent once in any case
                self.assertEqual(self.reminder.exists(), bool(fault))  # p1 was not checked
                usb.stop_existing_service = lambda folder: False
                self.assertFalse(manager.recover_usb()["exited_service"])
                self.reminder.unlink(missing_ok=True)

    def test_background_process_that_dies_while_writing_gives_the_same_warning(self):
        for writing in (True, False):
            with self.subTest(writing=writing):
                if writing:
                    self.remind()
                bridge = backend_bridge.ServiceBridge(events=queue.Queue(), private=self.root, validate=False)
                bridge.busy, bridge._pending_cmd, bridge.service_active = True, "patch_p1", True
                bridge._read_loop(SimpleNamespace(stdout=Mock(__iter__=lambda _: iter(())), wait=lambda: 1))
                event, result = bridge.events.get_nowait()
                self.assertEqual((event, result["phase"], bridge.service_active), ("finished", "FAILED", False))
                self.assertIn("意外退出", result["summary"])
                for words in ("不要取出电池", "先不要恢复 USB"):
                    self.assertEqual(words in result["summary"], writing)
                self.assertEqual("或「恢复 USB」" in result["summary"], not writing)
                self.reminder.unlink(missing_ok=True)


class P1WriteOutcomeInTheWindow(WindowCase):
    def setUp(self):
        super().setUp()
        self.reminder = p1_reminder.path(self.simple_app.bridge.ROOT)
        self.open_app()

    def open_app(self, screen=(1920, 1080)):
        with patch.object(self.simple_app.App, "_load_local_backups_sync"):  # it creates the data folder
            super().open_app(screen)
        self.app._load_local_backups_sync = lambda: None
        self.jobs.start, self.jobs.shutdown = Mock(), Mock()

    def close_app(self, answer=True):
        """Returns the text of the question, or None if the window closed without one."""
        with patch.object(self.simple_app.messagebox, "askokcancel", return_value=answer) as ask:
            super().close_app()
        self.preselected = ask.call_args.kwargs["default"] if ask.called else None  # the answer to the Enter key
        return ask.call_args.args[1] if ask.called else None

    def finished(self, **result):
        for event in (("finished", dict(dict(action="patch_p1", phase="FAILED"), **result)), ("idle", None)):
            self.jobs.events.put(event)
        self.app.poll()
        self.root.update()

    def lose_the_result(self):
        p1_reminder.write(self.reminder)  # the background process does this before it sends the request
        error = rpc_client.P1WriteResultUnknown()
        self.finished(summary=str(error), diagnostic=error.diagnostic)
        return str(error)

    def recognise_p1(self):
        p1_reminder.remove(self.reminder)
        self.finished(phase="SUCCESS", summary="", result=dict(active=True, p1=dict(trust_label="已就绪", p1_sha256="0" * 64)))

    def assertWarned(self, warned=True):
        status = self.app.service_status_var.get()
        for words in ("保持", "开机", "不要取出电池", "不要更新固件"):
            (self.assertIn if warned else self.assertNotIn)(words, status)

    def test_warning_stays_until_p1_was_read_and_recognised(self):
        self.assertWarned(False)
        self.lose_the_result()
        self.app.driver_blocked = True  # Windows must be restarted as well: the camera is more important
        self.finished(summary="连接已断开")
        self.assertWarned()
        self.app.driver_blocked = False
        for action, summary, active, next_step in (
            ("recover_usb", "普通 USB 连接已恢复。", False, "请重新进入服务模式，再点「检测 p1 状态」"),
            ("enter_service", "已进入服务模式。", True, "请点「检测 p1 状态」"),
        ):
            self.finished(action=action, phase="SUCCESS", summary=summary, result=dict(active=active))
            self.assertWarned()
            self.assertIn(summary + next_step, self.app.result.get())
        self.recognise_p1()
        self.assertWarned(False)
        self.assertNotIn("检测 p1 状态", self.app.result.get())

    def test_warning_survives_a_restart_of_the_program(self):
        ready = self.app.result.get()
        self.lose_the_result()
        self.open_app()
        self.assertWarned()
        for words in ("上次", "保持相机开机", "进入服务模式", "检测 p1 状态"):
            self.assertIn(words, self.app.result.get())
        with patch.object(self.simple_app.messagebox, "askokcancel", return_value=False) as ask:
            self.app.recover_usb()
        self.assertEqual((ask.call_count, self.jobs.start.call_count), (1, 0))
        self.recognise_p1()
        self.open_app()
        self.assertWarned(False)
        self.assertEqual(self.app.result.get(), ready)

    def test_open_window_notices_the_write_of_another_program(self):
        """An agent task that lost the result sends its user to the window, which may be open already."""
        p1_reminder.write(self.reminder)
        with patch.object(self.simple_app.messagebox, "askokcancel", return_value=False) as ask:
            self.app.recover_usb()
        self.assertEqual((ask.call_count, self.jobs.start.call_count), (1, 0))
        self.assertIsNotNone(self.close_app(answer=False))
        self.app.poll()
        self.assertWarned()
        p1_reminder.remove(self.reminder)  # another window or an agent task has read p1
        self.app.poll()
        self.assertWarned(False)
        self.assertIsNone(self.close_app())

    def test_closing_asks_first_while_the_camera_may_still_write(self):
        self.assertIsNone(self.close_app())
        self.open_app()
        self.lose_the_result()
        question = self.close_app(answer=False)
        for words in ("可能仍在写入", "保持相机开机", "不要取出电池", "不要更新固件"):
            self.assertIn(words, question)
        self.assertFalse(self.app.closed)
        self.assertEqual(self.preselected, "cancel")
        self.jobs.busy = True  # the next step is running: nobody can close the window, whatever the answer would be
        with patch.object(self.simple_app.messagebox, "showinfo") as told:
            self.assertIsNone(self.close_app())
        self.assertEqual((told.call_count, self.app.closed), (1, False))
        self.jobs.busy = False
        self.jobs.shutdown.assert_not_called()
        self.assertIsNotNone(self.close_app())
        self.assertTrue(self.app.closed)
        self.jobs.shutdown.assert_called_once_with()

    def test_restoring_usb_asks_first_while_the_camera_may_still_write(self):
        with patch.object(self.simple_app.messagebox, "askokcancel", return_value=False) as ask:
            self.app.recover_usb()
            self.assertEqual((ask.call_count, self.jobs.start.call_count), (0, 1))
            self.lose_the_result()
            self.app.recover_usb()
            self.assertEqual((ask.call_count, self.jobs.start.call_count), (1, 1))
            self.assertIn("打断写入", ask.call_args.args[1])
            self.assertEqual(ask.call_args.kwargs["default"], "cancel")
            ask.return_value = True
            self.app.recover_usb()
            self.assertEqual(self.jobs.start.call_count, 2)
        self.app.bar.stop()

    def test_progress_texts_fit_into_the_window(self):
        texts = [rpc_client.WorkerClient.WRITING_P1]
        p1_reminder.write(self.reminder)
        clock = SimpleNamespace(time=time.time, sleep=lambda _: os.utime(self.reminder, (0, 0)))
        with patch.object(p1_reminder, "time", clock):
            p1_reminder.wait(self.reminder, Mock(), lambda done, total, label: texts.append(label))
        self.assertRegex(texts[-1], r"\d{3} 秒")

        def labels(widget):
            for child in widget.winfo_children():
                yield from labels(child)
                if child.winfo_class() == "Label" and str(child.cget("textvariable")) == str(self.app.progress_text):
                    yield child

        label, = labels(self.root)
        font = tkinter.font.Font(root=self.root, font=label.cget("font"))
        room = label.cget("width") * font.measure("0")
        self.assertEqual([text for text in texts if font.measure(text) > room], [])

    def test_lost_result_can_be_read_completely_in_the_window_and_in_the_log(self):
        for screen in ((1920, 1080), (1366, 768), (1280, 720)):
            with self.subTest(screen=screen):
                self.open_app(screen)
                text, app = self.lose_the_result(), self.app
                self.assertEqual(app.result.get(), text)
                self.assertIn(text, app.log.get("1.0", "end"))
                self.assertEqual(self.cut_off([app.service_status_lbl, app.enter_btn, app.result_label, app.bar, app.log_button, app.log]), [])
                self.finished(action="enter_service", phase="SUCCESS", summary="已进入服务模式。", result=dict(active=True))
                self.assertEqual(self.cut_off([app.step2_btn, app.p1_inspect_btn, app.result_label]), [])  # the log is closed again
        self.jobs.events.put(("error", "the background process is gone"))
        self.app.poll()
        self.assertIn("the background process is gone", self.app.log.get("1.0", "end"))


if __name__ == "__main__":
    unittest.main()
