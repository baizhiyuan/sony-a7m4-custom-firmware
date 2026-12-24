"""Every part of the window can be seen on a screen of 1280x720 pixels or more. No camera, no driver action."""
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import queue
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

SOFTWARE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(SOFTWARE / folder) for folder in ("app", "app/workflow", "app/ui")]
TITLE_BAR, TASKBAR = 31, 48  # Windows 11
LARGE_SCREENS = (3840, 2160), (2560, 1440), (1920, 1080), (1440, 900), (1536, 864)  # the last one: 1920x1080 at 125 %
SMALL_SCREENS = (1366, 768), (1280, 720)  # the last one: 1920x1080 at 150 %
OTHER_PLACES = {  # left, top, right and bottom of the part of a screen that the taskbar leaves free
    "taskbar at the top": (0, 48, 1366, 768),
    "taskbar on the left": (62, 0, 1366, 768),
    "taskbar with two rows": (0, 0, 1366, 688),
    "screen to the left of the main one": (-1536, 0, 0, 816),
}


@unittest.skipUnless(os.name == "nt", "the window of the Windows tool")
class WindowCase(unittest.TestCase):
    """Opens the real window without a camera, as on a screen of any size."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="m4-window-")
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
        self.tk, self.simple_app, self.app = tkinter, simple_app, None
        self.addCleanup(self.close_app)

    def open_app(self, screen=(1920, 1080), free=None):
        """The taskbar is at the bottom, or free is what it leaves free. The window is transparent, so nobody sees it."""
        self.close_app()
        self.free = free or (0, 0, screen[0], screen[1] - TASKBAR)
        windows = patch.object(self.simple_app, "free_area", lambda window: self.free)
        windows.start()
        self.addCleanup(windows.stop)
        self.root = root = self.tk.Tk()
        root.withdraw()
        root.overrideredirect(True)  # no title bar, no taskbar button, and the keyboard stays where it was
        root.attributes("-alpha", 0)
        root.winfo_rooty = lambda: self.top(root) + TITLE_BAR
        self.jobs = SimpleNamespace(busy=False, events=queue.Queue())
        self.app = self.simple_app.App(root, jobs=self.jobs, flow_reader=dict, patch_reader=dict)
        root.maxsize(4000, 4000)  # the screen of the test computer may be smaller
        root.deiconify()
        root.update()

    def top(self, part):
        return self.tk.Misc.winfo_rooty(part)

    def close_app(self):
        if self.app is not None and not self.app.closed:
            self.app.close()

    def stop_with(self, message):
        for event in (("error", message), ("idle", None)):
            self.jobs.events.put(event)
        self.app.poll()
        self.root.update()

    def parts(self, parent=None):
        """All labels, buttons, fields and bars, except those on the other page and in a closed log."""
        page = self.root.nametowidget(self.app.notebook.select())
        for part in (parent or self.root).winfo_children():
            if part.winfo_parent() == str(self.app.notebook) and part is not page:
                continue
            if part is self.app.log_frame and not self.app.log_open:
                continue
            if part.winfo_children():
                yield from self.parts(part)
            elif part.winfo_class() != "Frame":
                yield part

    def cut_off(self, parts):
        """Those that Tk had no room to draw completely, or that end below a frame around them or the free part of the screen."""
        found = []
        for part in parts:
            around, limit = part, self.free[3] - TITLE_BAR
            while around is not self.root:
                around = around.nametowidget(around.winfo_parent())
                limit = min(limit, self.top(around) + around.winfo_height())
            width, height = part.winfo_reqwidth(), part.winfo_reqheight()
            if hasattr(part, "yview"):  # a list or the log can be scrolled
                width = height = 50
            if (not part.winfo_ismapped() or part.winfo_width() < width or part.winfo_height() < height or
                    self.top(part) + part.winfo_height() > limit):
                found.append(part.cget("text") if "text" in part.keys() else part.winfo_class())
        return found


class WindowLayout(WindowCase):
    def test_everything_can_be_seen_after_the_start(self):
        for place in (*LARGE_SCREENS, *SMALL_SCREENS, *OTHER_PLACES):
            self.open_app(place, OTHER_PLACES.get(place))
            left, top, right, _ = self.free
            with self.subTest(place=place):  # not where Windows happens to put it
                self.assertEqual(self.root.winfo_rootx(), left + (right - left - 880) // 2)
                self.assertGreaterEqual(self.top(self.root), top)
            for page in self.app.notebook.tabs():
                with self.subTest(place=place, page=self.app.notebook.tab(page, "text").strip()):
                    self.app.notebook.select(page)
                    self.root.update()
                    parts = list(self.parts())
                    self.assertGreater(len(parts), 15)
                    self.assertEqual(self.cut_off(parts), [])
                    self.assertGreater(self.top(self.app.bar), self.top(self.app.notebook) + self.app.notebook.winfo_height())

    def test_everything_can_be_seen_together_with_the_log(self):
        for bottom in (816, 896, 976, 1032, 2112):  # from 1920x1080 at 125 % to 4K
            with self.subTest(bottom=bottom):
                self.open_app(free=(0, 0, 1920, bottom))
                self.root.geometry(f"1000x{self.root.winfo_height()}")  # changed by the user
                self.root.update()
                before = self.root.geometry()
                self.stop_with("连接已断开")
                self.assertIn(self.app.log, list(self.parts()))
                self.assertEqual(self.cut_off(self.parts()), [])
                self.app.log_button.invoke()
                self.root.update()
                self.assertEqual(self.root.geometry(), before)

    def test_log_covers_only_the_page_if_the_screen_has_no_room_for_both(self):
        for screen in SMALL_SCREENS:
            with self.subTest(screen=screen):
                self.open_app(screen)
                self.stop_with("连接已断开")
                page = self.app.notebook
                self.assertEqual(self.cut_off(part for part in self.parts() if not str(part).startswith(str(page))), [])
                self.assertEqual(self.cut_off([self.app.step1_btn]), [])
                self.app.log_button.invoke()
                self.root.update()
                self.assertEqual(self.cut_off(self.parts()), [])

    def test_hiding_the_log_leaves_the_page_complete_if_the_user_made_the_window_lower(self):
        self.open_app()
        self.stop_with("连接已断开")
        self.root.geometry("880x800")
        self.root.update()
        self.app.log_button.invoke()
        self.root.update()
        self.assertEqual(self.cut_off(self.parts()), [])

    def test_log_stays_on_the_screen_if_the_window_was_moved_down(self):
        for y in (1080 - TASKBAR - TITLE_BAR - 800, 330, 400):
            with self.subTest(y=y):
                self.open_app()
                self.root.geometry(f"+100+{y}")
                self.root.update()
                self.stop_with("连接已断开")
                self.assertEqual(self.cut_off([self.app.log, self.app.log_button]), [])
                self.app.log_button.invoke()
                self.root.update()
                self.assertEqual(self.root.winfo_height(), 800)

    def test_log_stays_on_a_smaller_second_screen(self):
        for width, height in ((1536, 864), *SMALL_SCREENS):
            with self.subTest(screen=(width, height)):
                self.open_app()
                self.free = 1920, 0, 1920 + width, height - TASKBAR
                self.root.geometry("+2100+0")
                self.root.update()
                self.stop_with("连接已断开")
                self.assertEqual(self.cut_off([self.app.log, self.app.log_button, self.app.bar]), [])

    def test_window_starts_at_the_left_edge_of_a_narrow_screen(self):
        self.open_app(free=(0, 0, 720, 1232))  # 1080x1920 at 150 %
        self.assertEqual(self.root.winfo_rootx(), 0)

    def test_window_starts_at_the_top_if_the_screen_is_lower_than_the_window(self):
        for free in ((0, 0, 1097, 569), (0, 0, 0, 0)):  # 1920x1080 at 175 %; Windows reports no free area
            with self.subTest(free=free):
                self.open_app(free=free)
                self.assertEqual((self.root.winfo_height(), self.top(self.root)), (620, 0))

    def test_two_quick_clicks_on_the_log_button_change_nothing(self):
        self.open_app()
        before = self.root.geometry()
        for _ in range(2):
            self.app.log_button.invoke()  # the second one comes before the window has its new size
        self.root.update()
        self.assertEqual(self.root.geometry(), before)

    def test_maximised_window_keeps_its_size(self):
        self.open_app()
        self.root.state("zoomed")
        self.root.update()
        size = self.root.winfo_width(), self.root.winfo_height()
        for _ in range(2):
            self.app.log_button.invoke()
            self.root.update()
            self.assertEqual((self.root.state(), self.root.winfo_width(), self.root.winfo_height()), ("zoomed", *size))
        self.root.state("normal")
        self.root.update()
        self.assertEqual((self.root.winfo_width(), self.root.winfo_height()), (880, 800))

    def test_small_screen_with_the_tk_of_the_finished_tool(self):
        """It reports a gap that nobody has set as <pixel object: '0'>, other versions as the number 0."""
        def cget(part, option, original=self.tk.Misc.cget):
            part.tk.eval(f"set value {{{original(part, option)}}}; regexp $value -")
            return part.tk.call("set", "value")  # Tk has used it as an expression, so it is no longer a number or text

        with patch.object(self.tk.Frame, "cget", cget):
            self.open_app((1366, 768))
            self.assertNotIsInstance(self.app.log_frame.cget("pady"), (int, str))
        self.assertEqual(self.cut_off(self.parts()), [])

    def test_free_area_comes_from_windows(self):
        root = self.tk.Tk()  # a new window is on the main screen
        self.addCleanup(root.destroy)
        root.withdraw()
        area = wintypes.RECT()
        ctypes.WinDLL("user32").SystemParametersInfoW(0x30, 0, ctypes.byref(area), 0)  # SPI_GETWORKAREA: of the main screen
        self.assertEqual(self.simple_app.free_area(root), (area.left, area.top, area.right, area.bottom))
        with patch.object(self.simple_app.ctypes, "WinDLL") as user32:
            def monitor_info(_, info):  # the taskbar of the test computer may hide itself, then both areas are the same
                self.assertEqual(info[0], ctypes.sizeof(info))
                info[1:9] = 0, 0, 1920, 1080, 62, 48, 1900, 1000
                return 1

            user32.return_value.MonitorFromWindow.return_value = 0
            user32.return_value.GetMonitorInfoW.side_effect = monitor_info
            self.assertEqual(self.simple_app.free_area(root), (62, 48, 1900, 1000))
            user32.return_value.GetMonitorInfoW.side_effect = lambda *_: 0
            self.assertEqual(self.simple_app.free_area(root), (0, 0, root.winfo_screenwidth(), root.winfo_screenheight()))


if __name__ == "__main__":
    unittest.main()
