"""What the user reads when the p1 write was requested but its result never arrived. Simulated camera, no device."""
from contextlib import contextmanager, nullcontext
import hashlib
import io
import os
from pathlib import Path
import queue
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

SOFTWARE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(SOFTWARE / "tests"), str(SOFTWARE / "app"), str(SOFTWARE / "app/workflow"), str(SOFTWARE / "app/ui")]
import agent_api
import backend_bridge
from data_paths import p1_reminder
from diagnostics import describe
import p1_patch_core
import rpc_client
import service_session
import toolbox_engine
from test_rpc_worker_unit import FakeCameraSession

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
        "closing failed": (None, -5, 0, 8),  # after everything was written and checked
        "readback refused": (0, -22, 0, 0),
    }

    def __init__(self, fault=None, moment="req", watch=lambda moment: None):
        super().__init__(OLD)
        self.fault, self.moment, self.sent, self.watch = fault, moment, False, watch
        self.wire = SimpleNamespace(healthy=True)

    def _select(self, path):
        if self.sent and self.fault == "cable":
            raise OSError(19, "No such device (it may have been disconnected)")
        super()._select(path)

    def _read_selected(self, maximum):
        if self.sent and self.selected.endswith("/resp"):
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
        now = bytes(self.p1) == NEW if self.fault == "readback refused" else f"{self.job_dir}/p1_table" in self.files
        if self.fault not in self.ANSWERS or not now:
            return super()._handle_rpc(raw)
        request = rpc_client.REQ_STRUCT.unpack(raw)
        sequence, error, rollback, flags = self.ANSWERS[self.fault]
        self.files[f"{self.job_dir}/resp"] = rpc_client.RESP_STRUCT.pack(
            rpc_client.RESP_MAGIC, self.nonce, request[2] if sequence is None else sequence, request[3], error,
            0, 0, 0, 0, rollback, flags, bytes(32), bytes(32), bytes(40))


def provider(camera):
    class Provider:
        def check(self): return dict(passed=True)
        def preflight(self, folder): pass
        def bind(self, folder): pass
        @contextmanager
        def session(self, folder):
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
             patch.object(toolbox_engine, "plan_bypass", side_effect=plan), \
             patch.object(service_session, "plan_bypass", side_effect=plan), \
             patch.object(toolbox_engine, "plan_restore", side_effect=plan), \
             patch.object(service_session, "plan_restore", side_effect=plan), \
             patch.object(toolbox_engine, "emit_progress", side_effect=progress), \
             patch("builtins.print"):
            yield

    def commit(self, camera):
        ticks = iter(range(100000))
        with self.assertRaises(Exception) as caught:
            with rpc_client.WorkerClient.bootstrap(camera, template_bytes=self.template, on_log=lambda _: None,
                                                   sleep=lambda _: None, clock=lambda: next(ticks)) as client:
                client.commit_p1_windows(OLD, NEW, plan(OLD)["windows"])
        return caught.exception

    def assert_keeps_the_camera_on(self, error):
        for words in ("可能仍在写入", "保持", "开机", "不要取出电池", "不要开始固件更新", "重新进入服务模式"):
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
                # usb_session sends its stop command only over a healthy wire: do not interrupt a running write
                self.assertFalse(camera.wire.healthy)

    def test_clear_answers_keep_their_own_message(self):
        camera = Camera("refused")
        self.assertRegex(str(self.commit(camera)), "拒绝了不完整的 RPC 请求")
        self.assertEqual(bytes(camera.p1), OLD)

    def test_a_second_request_during_the_first_write_says_so(self):
        camera = Camera("busy")
        error = str(self.commit(camera))
        for words in ("上一次写入", "本次没有写入", "保持开机", "不要取出电池", "5 分钟"):
            self.assertIn(words, error)
        self.assertEqual(bytes(camera.p1), OLD)

    def test_connection_lost_before_the_request_does_not_claim_a_write(self):
        camera = Camera("cable", moment="w0000")
        self.assertRegex(str(self.commit(camera)), "No such device")
        self.assertEqual(bytes(camera.p1), OLD)

    def test_next_run_after_a_power_loss_says_what_to_do(self):
        """A half-written p1 fits no known firmware. It must not look like somebody else's firmware only."""
        damaged = SimpleNamespace(inspect_bytes=Mock(side_effect=ValueError("p1chksum")))
        with patch.object(p1_patch_core, "_load_adapter", return_value=damaged), self.assertRaises(ValueError) as caught:
            p1_patch_core.inspect_p1(bytes(p1_patch_core.P1_BYTES))
        for words in ("可能仍在写入", "保持开机", "断过电", "不要开始固件更新", "p1_orig", "p1chksum"):
            self.assertIn(words, str(caught.exception))

    def test_damaged_backup_does_not_accuse_the_camera(self):
        healthy, damaged = bytes(p1_patch_core.P1_BYTES), b"\1" * p1_patch_core.P1_BYTES

        def inspect_bytes(raw):
            if raw != healthy:
                raise ValueError("p1chksum")
            return (dict(trust_state="stock_key_gate", key_sha256="", initrd_sha256="", p1chksum_valid=True),) + (None,) * 5

        adapter = SimpleNamespace(GOOD_STATE="stock_key_version_true", helper=None, low=None, inspect_bytes=inspect_bytes)
        with patch.object(p1_patch_core, "_load_adapter", return_value=adapter), self.assertRaises(ValueError) as caught:
            p1_patch_core.plan_restore(healthy, damaged, self.root / "plan")
        self.assertIn("p1chksum", str(caught.exception))
        for words in ("相机", "断过电", "写了一半"):
            self.assertNotIn(words, str(caught.exception))

    def test_window_and_agent_show_the_warning(self):
        backup, labels = self.root / "backup.bin", []

        def window(action):
            def run(camera):
                manager = service_session.ServiceManager(provider_factory=provider(camera), template_bytes=self.template,
                                                         on_progress=lambda done, total, label: labels.append(label))
                manager.enter_service()
                action(manager)
            return run

        ways = dict(
            window_patch=window(lambda manager: manager.patch_p1()),
            window_restore=window(lambda manager: manager.restore_p1(str(backup))),
            agent_patch=lambda camera: toolbox_engine.run_patch_p1(provider_factory=provider(camera), **self.options),
            agent_restore=lambda camera: toolbox_engine.run_restore_p1(backup, provider_factory=provider(camera), **self.options),
            agent_oneclick=lambda camera: toolbox_engine.run_oneclick(provider_factory=provider(camera), **self.options),
        )
        with self.small_p1(progress=lambda done, total, label: labels.append(label)):
            for name, run in ways.items():
                with self.subTest(way=name):
                    labels.clear()
                    with self.assertRaises(Exception) as caught:
                        run(Camera("cable"))
                    self.assert_keeps_the_camera_on(caught.exception)
                    self.assertIn("请勿断电或拔线", labels[-1])
            flow = toolbox_engine.flow_state.load()
        self.assertIsNone(flow["firmware_written"])  # nobody knows yet
        self.assertIs(flow["firmware_write_attempted"], True)
        self.assertEqual(flow["diagnostic"]["code"], "P1_WRITE_RESULT_UNKNOWN")

        # The agent cannot send the write again. Its user has to be told where to go on.
        store = agent_api.Store.__new__(agent_api.Store)
        store.save = lambda value: None
        store.source = self.root
        value = dict(job="0" * 32, firmware_written=None)
        agent_api.finish(store, dict(value), flow)  # the reminder for the window cannot be saved: go on without it
        self.assertFalse(p1_reminder(self.root).exists())
        p1_reminder(self.root).parent.mkdir()
        agent_api.finish(store, value, flow)
        self.assertTrue(p1_reminder(self.root).exists())
        shown = agent_api.public(value)
        self.assertEqual((shown["status"], shown["firmware_written"], shown["pending"]), ("STOPPED", None, None))
        for words in ("可能仍在写入", "不要取出电池", "M4 相机工具的窗口", "不会重发"):
            self.assertIn(words, shown["message"])

        # Only a later run that has read and recognised p1 takes the reminder away.
        agent_api.finish(store, dict(value), dict(phase="USB_RESTORE_COMPLETE"))
        self.assertTrue(p1_reminder(self.root).exists())
        with self.small_p1():
            flow = toolbox_engine.run_oneclick(provider_factory=provider(Camera()), **self.options)
        agent_api.finish(store, dict(value), flow)
        self.assertFalse(p1_reminder(self.root).exists())

    def test_record_of_the_task_says_unknown_only_if_nobody_knows(self):
        """`firmware_written`: true, false, or null for unknown."""
        cases = [(Camera(fault), False) for fault in ("refused", "busy", "not started", "rolled back")]
        cases += [(Camera(fault), None) for fault in ("cable", "rollback failed", "closing failed")]
        cases += [(Camera("cable", moment="w0000"), False), (Camera(), True), (Camera("readback refused"), True)]
        with self.small_p1():
            for camera, expected in cases:
                with self.subTest(fault=camera.fault, moment=camera.moment):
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

    def test_closing_leaves_the_camera_in_service_mode_while_the_result_is_unknown(self):
        """The stop command could interrupt a first write, also if it is sent by a later session."""
        reminder = p1_reminder(service_session.ROOT)
        self.assertTrue(reminder.is_relative_to(self.root))
        for words, by_file, stopped in ((dict(), False, True), (dict(stop_camera=False), False, False), (dict(), True, False)):
            with self.subTest(words=words, by_file=by_file), self.small_p1():
                if by_file:
                    reminder.parent.mkdir(parents=True)
                    reminder.touch()
                camera = Camera()
                manager = service_session.ServiceManager(provider_factory=provider(camera), template_bytes=self.template)
                manager.enter_service()
                manager.shutdown(**words)
                self.assertFalse(manager.active)
                self.assertTrue(camera.exit_called)  # its own worker program ends in any case
                self.assertIs(camera.wire.healthy, stopped)  # usb_session sends the stop command only over a healthy wire

    def test_window_tells_the_background_process_not_to_stop_the_camera(self):
        for words, expected in ((dict(), True), (dict(stop_camera=False), False)):
            with self.subTest(words=words):
                sent = io.StringIO()
                sent.close = lambda: None
                bridge = backend_bridge.ServiceBridge(events=queue.Queue(), private=self.root, validate=False)
                bridge._proc = SimpleNamespace(stdin=sent, poll=lambda: None, wait=lambda timeout: 0)
                bridge.shutdown(**words)
                with patch.object(service_session, "ServiceManager") as manager, patch.object(service_session, "verify_release"), \
                     patch.dict(sys.modules, engine=SimpleNamespace(single_instance=lambda path: nullcontext())), \
                     patch.object(sys, "stdin", io.StringIO(sent.getvalue())), patch("builtins.print"):
                    self.assertEqual(service_session.run_service_host(), 0)
                self.assertEqual(manager.return_value.shutdown.call_args_list[0].kwargs, dict(stop_camera=expected))

    def test_background_process_that_dies_while_writing_gives_the_same_warning(self):
        for command, warned in (("patch_p1", True), ("restore_p1", True), ("backup_pc", False)):
            with self.subTest(command=command):
                bridge = backend_bridge.ServiceBridge(events=queue.Queue(), private=self.root, validate=False)
                bridge.busy, bridge._pending_cmd = True, command
                bridge._read_loop(SimpleNamespace(stdout=Mock(__iter__=lambda _: iter(())), wait=lambda: 1))
                event, result = bridge.events.get_nowait()
                self.assertEqual((event, result["phase"]), ("finished", "FAILED"))
                self.assertIn("意外退出", result["summary"])
                self.assertEqual("不要取出电池" in result["summary"], warned)
                self.assertEqual((result.get("diagnostic") or {}).get("code"), "P1_WRITE_RESULT_UNKNOWN" if warned else None)


class P1WriteOutcomeInTheWindow(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="m4-p1-window-")
        self.addCleanup(folder.cleanup)
        data = patch.dict(os.environ, M4_TOOL_DATA_ROOT=str(Path(folder.name) / "state"))
        data.start()
        self.addCleanup(data.stop)
        try:
            import simple_app
            import tkinter
            tkinter.Tk().destroy()
        except Exception as error:  # no Tk or no desktop
            self.skipTest(f"no window: {error}")
        self.simple_app = simple_app
        self.app = None
        self.open_app()
        self.addCleanup(self.close_app)

    def open_app(self, screen=1080):
        """The tool in a real window that nobody sees, as on a screen with this height. Closes an earlier one."""
        self.close_app()
        self.root = root = self.simple_app.tk.Tk()
        root.withdraw()
        root.winfo_screenheight = lambda: screen
        root.maxsize(4000, 4000)  # the screen of the test computer may be smaller
        real_state, simulated = root.state, []

        def window_state(new=None):
            if new != "zoomed":
                return simulated[-1] if simulated else "normal"
            simulated.append(new)
            root.geometry(f"{screen * 16 // 9}x{screen - 71}")  # without the title bar (23) and the taskbar (48)

        root.state = window_state
        self.real_state = real_state
        self.jobs = SimpleNamespace(busy=False, events=queue.Queue(), start=Mock(), shutdown=Mock())
        with patch.object(self.simple_app.App, "_load_local_backups_sync"):
            self.app = self.simple_app.App(root, jobs=self.jobs)
        self.app._load_local_backups_sync = lambda: None

    def close_app(self, answer=True):
        """Returns the text of the question, or None if the window closed without one."""
        if self.app is None or self.app.closed:
            return None
        with patch.object(self.simple_app.messagebox, "askokcancel", return_value=answer) as ask:
            self.app.close()
        return ask.call_args.args[1] if ask.called else None

    def show(self, size=""):
        self.root.overrideredirect(True)  # shown, but transparent and without a taskbar button
        self.root.attributes("-alpha", 0)
        self.root.geometry(size + "+0+0")
        self.root.deiconify()
        self.root.update()

    def assertReadable(self, *widgets):
        """Complete, and not cut off by a frame around it."""
        for widget in widgets:
            self.assertTrue(widget.winfo_ismapped(), widget)
            self.assertGreaterEqual(widget.winfo_height(), widget.winfo_reqheight(), widget)
            self.assertGreaterEqual(widget.winfo_width(), widget.winfo_reqwidth(), widget)
            frame = widget
            while frame is not self.root:
                frame = frame.nametowidget(frame.winfo_parent())
                self.assertLessEqual(widget.winfo_rooty() + widget.winfo_height(), frame.winfo_rooty() + frame.winfo_height(), widget)

    def always_visible(self):
        """The warning, the buttons of both steps, the result with its progress, and the buttons below."""
        app = self.app
        return (app.service_status_lbl, app.step1_btn, app.step2_btn, app.p1_inspect_btn, app.result_label, app.bar,
                *app.footer.winfo_children())

    def lower_part_of_step_2(self):
        """How to restore p1 and, below, what to do next."""
        app = self.app
        next_step = app.notebook.nametowidget(app.notebook.tabs()[0]).winfo_children()[-1].winfo_children()[0]
        self.assertIn("软件更新", next_step.cget("text"))
        return app.p1_combo, app.p1_restore_saved_btn, app.p1_restore_file_btn, next_step

    def finished(self, **result):
        for event in (("finished", dict(dict(action="patch_p1", phase="FAILED"), **result)), ("idle", None)):
            self.jobs.events.put(event)
        self.app.poll()
        self.root.update()

    def lose_the_result(self):
        error = rpc_client.P1WriteResultUnknown()
        self.finished(summary=str(error), diagnostic=error.diagnostic)
        return str(error)

    def recognise_p1(self):
        self.finished(phase="SUCCESS", summary="", result=dict(active=True, p1=dict(trust_label="已就绪", p1_sha256="0" * 64)))

    def assertWarned(self, warned=True):
        status = self.app.service_status_var.get()
        for words in ("保持", "开机", "不要取出电池", "不要更新固件"):
            (self.assertIn if warned else self.assertNotIn)(words, status)

    def test_warning_stays_until_p1_was_read_and_recognised(self):
        self.assertWarned(False)
        self.lose_the_result()
        for later in (dict(summary="连接已断开"), dict(action="enter_service", phase="SUCCESS", summary="", result=dict(active=True))):
            self.finished(**later)
            self.assertWarned()
        self.recognise_p1()
        self.assertWarned(False)

    def test_warning_survives_a_restart_of_the_program(self):
        ready = self.app.result.get()
        self.lose_the_result()
        self.open_app()
        self.assertWarned()
        for words in ("上次", "5 分钟", "进入服务模式", "检测 p1 状态"):
            self.assertIn(words, self.app.result.get())
        with patch.object(self.simple_app.messagebox, "askokcancel", return_value=False) as ask:
            self.app.recover_usb()
        self.assertEqual((ask.call_count, self.jobs.start.call_count), (1, 0))
        self.recognise_p1()
        self.open_app()
        self.assertWarned(False)
        self.assertEqual(self.app.result.get(), ready)

    def test_reminder_file_that_cannot_be_used_does_not_stop_the_program(self):
        reminder = p1_reminder(self.simple_app.bridge.ROOT)
        for obstacle in (reminder.parent, reminder):  # a file instead of the folder, a folder instead of the file
            with self.subTest(obstacle=obstacle.name):
                if obstacle == reminder:
                    reminder.parent.unlink()
                    (reminder / "something").mkdir(parents=True)
                else:
                    reminder.parent.write_text("")
                self.open_app()
                self.assertWarned(obstacle == reminder)
                self.lose_the_result()
                self.assertWarned()
                self.recognise_p1()
                self.assertWarned(False)
                self.assertIn("提醒文件", self.app.log.get("1.0", "end"))

    def test_closing_asks_first_while_the_camera_may_still_write(self):
        self.assertIsNone(self.close_app())
        self.jobs.shutdown.assert_called_once_with(stop_camera=True)
        self.open_app()
        self.lose_the_result()
        question = self.close_app(answer=False)
        for words in ("可能仍在写入", "保持相机开机", "不要取出电池", "不要更新固件"):
            self.assertIn(words, question)
        self.assertFalse(self.app.closed)
        self.jobs.shutdown.assert_not_called()
        self.assertIsNotNone(self.close_app())
        self.assertTrue(self.app.closed)
        self.jobs.shutdown.assert_called_once_with(stop_camera=False)

    def test_restoring_usb_asks_first_while_the_camera_may_still_write(self):
        with patch.object(self.simple_app.messagebox, "askokcancel", return_value=False) as ask:
            self.app.recover_usb()
            self.assertEqual((ask.call_count, self.jobs.start.call_count), (0, 1))
            self.lose_the_result()
            self.app.recover_usb()
            self.assertEqual((ask.call_count, self.jobs.start.call_count), (1, 1))
            self.assertIn("打断写入", ask.call_args.args[1])
            ask.return_value = True
            self.app.recover_usb()
            self.assertEqual(self.jobs.start.call_count, 2)

    def test_failure_can_be_read_completely_in_the_window_and_in_the_log(self):
        for size in ("", "760x740"):  # as it starts, and the smallest size it allows
            with self.subTest(size=size):
                self.open_app()
                self.assertEqual(self.root.minsize(), (760, 740))
                self.show(size)
                text = self.lose_the_result()
                self.assertEqual(self.app.result.get(), text)
                self.assertIn(text, self.app.log.get("1.0", "end"))
                self.assertReadable(*self.always_visible(), self.app.log)
                self.app.toggle_log()
                self.root.update()
                self.assertReadable(*self.always_visible())

    def test_small_screen_shows_everything_at_once(self):
        for screen in (720, 768, 864, 900):  # 1920x1080 at 150 %, 1366x768, 1920x1080 at 125 %, 1600x900
            with self.subTest(screen=screen):
                self.open_app(screen)
                self.show()
                self.assertEqual(self.root.state(), "zoomed")  # Windows keeps a maximised window above the taskbar
                self.assertReadable(*self.always_visible(), *self.lower_part_of_step_2())
                self.lose_the_result()
                self.assertReadable(*self.always_visible(), self.app.log)
                self.app.toggle_log()
                self.root.update()
                self.assertReadable(*self.always_visible(), *self.lower_part_of_step_2()[:-1])

    def test_long_result_hides_neither_the_buttons_nor_the_progress(self):
        for screen in (1080, 768, 720):
            with self.subTest(screen=screen):
                self.open_app(screen)
                self.show()
                self.finished(summary="写入前检查没有通过，相机没有被修改，请保留记录并核对。" * 12)
                self.app.toggle_log()
                self.root.update()
                self.assertFalse(self.app.log_open)
                self.assertGreater(self.app.result_label.winfo_height(), 50)
                self.assertReadable(*self.always_visible())

    def test_log_does_not_cover_step_2_if_the_screen_has_room(self):
        self.show()
        self.assertReadable(*self.always_visible(), *self.lower_part_of_step_2())
        self.lose_the_result()
        self.assertReadable(*self.always_visible(), *self.lower_part_of_step_2(), self.app.log)
        self.assertLessEqual(self.root.winfo_rooty() + self.root.winfo_height(), 1080 - 48)

    def test_hiding_the_log_never_makes_the_window_smaller_than_before(self):
        for dragged, expected in ((None, 800), (800, 800), (850, 800), (1000, None), (760, 760)):
            with self.subTest(dragged=dragged):
                self.open_app()
                self.show()
                self.assertEqual(self.root.winfo_height(), 800)
                self.app.toggle_log()
                self.root.update()
                grown = self.root.winfo_height() - 800
                self.assertGreater(grown, 100)
                if dragged:
                    self.root.geometry(f"900x{dragged}")
                    self.root.update()
                self.app.toggle_log()
                self.root.update()
                self.assertEqual(self.root.winfo_height(), expected or dragged - grown)
                self.assertEqual(self.root.winfo_width(), 900 if dragged else 880)

    def test_hiding_the_log_does_not_touch_a_maximised_window(self):
        self.root.state = self.real_state
        self.show("880x800")
        self.app.toggle_log()
        self.root.update()
        try:
            self.root.state("zoomed")
        except self.simple_app.tk.TclError as error:  # this desktop knows no maximised windows
            self.skipTest(str(error))
        self.root.update()
        size = self.root.winfo_width(), self.root.winfo_height()
        self.app.toggle_log()
        self.root.update()
        self.assertEqual((self.root.state(), self.root.winfo_width(), self.root.winfo_height()), ("zoomed", *size))
        self.root.state("normal")
        self.root.update()
        self.assertEqual((self.root.winfo_width(), self.root.winfo_height()), (880, 800))  # as before the log was opened


if __name__ == "__main__":
    unittest.main()
