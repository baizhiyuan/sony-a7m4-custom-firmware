"""Temporary: the real window of a built package, opened with the package's own Python. No camera.
photo.py <package> <scene> <file>: prints which parts are hidden, creates the file, and closes when the file is gone."""
import ctypes, os, queue, sys, tempfile, threading, time
from ctypes import wintypes
from types import SimpleNamespace
root, scene, ready = sys.argv[1:4]
sys.path[:0] = [os.path.join(root, *part.split("/")) for part in (
    "app/ui", "app", "app/workflow", "app/container", "app/provider", "app/reader", "vendor/python", "vendor/usb", "vendor/squashfs")]
os.environ["M4_TOOL_DATA_ROOT"] = tempfile.mkdtemp()
import tkinter as tk, simple_app
top, jobs = tk.Tk(), SimpleNamespace(busy=False, events=queue.Queue(), shutdown=lambda **_: None)
app = simple_app.App(top, jobs=jobs, flow_reader=dict, patch_reader=dict)
put = jobs.events.put
def lower():  # the user makes the window lower, then hides the log
    top.geometry("880x800")
    top.update()
    app.log_button.invoke()


if scene == "moved":  # the user has moved the window down as far as it goes, or 120 px on a small screen
    top.update()
    top.geometry(f"+100+{max(120, top.winfo_screenheight() - 48 - 32 - top.winfo_height())}")
elif scene == "lower":
    top.after(1500, lower)
if scene in ("log", "moved", "lower"):
    for text in ("正在进入服务模式…", "等待相机重新连接…", "相机没有在 60 秒内重新连接"):
        put(("line", text))
    put(("error", "相机没有在 60 秒内重新连接，请检查数据线后重试。"))
elif scene == "p1":  # USB lost after the request to write p1
    import rpc_client
    unknown = getattr(rpc_client, "P1WriteResultUnknown", None)
    for text in ("正在备份 p1…", "备份完成，已核对", "正在写入…请勿断电或拔线"):
        put(("line", text))
    if unknown is None:
        put(("finished", dict(action="patch_p1", phase="FAILED", summary="[Errno 19] No such device (it may have been disconnected)")))
    else:
        import p1_reminder
        p1_reminder.write(p1_reminder.path(simple_app.bridge.ROOT))  # the background process does it before the request
        error = unknown()
        put(("finished", dict(action="patch_p1", phase="FAILED", summary=str(error), diagnostic=error.diagnostic)))
elif scene == "wait":  # the user enters service mode again 13 seconds after the request
    import p1_reminder
    file = p1_reminder.path(simple_app.bridge.ROOT)
    p1_reminder.write(file)
    os.utime(file, (time.time() - 13,) * 2)
    jobs.start = lambda *_, **__: None
    app.enter_service()
    jobs.busy = True
    threading.Thread(target=p1_reminder.wait, daemon=True, args=(
        file, lambda text: put(("line", text)), lambda done, total, label: put(("progress", (done / total, label))))).start()
if scene != "wait":
    put(("idle", None))
simple_app.messagebox.askokcancel = lambda *_, **__: True  # closing asks first while the result is unknown


def parts(parent):
    page = top.nametowidget(app.notebook.select())
    for part in parent.winfo_children():
        if part.winfo_parent() == str(app.notebook) and part is not page or part is app.log_frame and not app.log_open:
            continue
        if part.winfo_children():
            yield from parts(part)
        elif part.winfo_class() not in ("Frame", "Toplevel"):
            yield part


def hidden(limit):
    """Not completely drawn, or below the frame around it or the free part of the screen."""
    for part in parts(top):
        around, low = part, limit
        while around is not top:
            around = around.nametowidget(around.winfo_parent())
            low = min(low, around.winfo_rooty() + around.winfo_height())
        width, height = part.winfo_reqwidth(), part.winfo_reqheight()
        if hasattr(part, "yview"):
            width = height = 50
        if not part.winfo_ismapped() or part.winfo_width() < width or part.winfo_height() < height or part.winfo_rooty() + part.winfo_height() > low:
            yield (part.cget("text") if "text" in part.keys() else part.winfo_class()).split("\n")[0][:16]


def report():
    user32, shcore = ctypes.WinDLL("user32"), ctypes.WinDLL("shcore")
    user32.MonitorFromWindow.restype = user32.GetAncestor.restype = ctypes.c_void_p
    frame = ctypes.c_void_p(user32.GetAncestor(ctypes.c_void_p(top.winfo_id()), 2))
    monitor = ctypes.c_void_p(user32.MonitorFromWindow(frame, 2))
    info, rect, aware, scale = (ctypes.c_long * 10)(40), wintypes.RECT(), ctypes.c_int(-1), ctypes.c_int(-1)
    user32.GetMonitorInfoW(monitor, info)
    user32.GetWindowRect(frame, ctypes.byref(rect))
    shcore.GetProcessDpiAwareness(None, ctypes.byref(aware))
    shcore.GetScaleFactorForMonitor(monitor, ctypes.byref(scale))
    free = tuple(info[5:9])
    result = list(hidden(free[3]))
    print(f"{scene}: Tk {top.tk.call('info', 'patchlevel')}, scale {scale.value} %, awareness {aware.value}, screen {tuple(info[1:5])}, free {free}, "
          f"window {(rect.left, rect.top, rect.right, rect.bottom)}, title bar {top.winfo_rooty() - rect.top} px "
          f"{'visible' if rect.top >= free[1] else 'HIDDEN'}, log open {app.log_open}, hidden parts: {result or 'none'}", flush=True)
    open(ready, "w").close()
    wait(time.time() + 40)


def wait(until):
    if os.path.exists(ready) and time.time() < until:
        top.after(200, wait, until)
    else:
        jobs.busy = False
        app.close()


top.update()  # otherwise Windows forgets the new position
top.attributes("-topmost", True)
top.lift()
top.after(2500, report)
top.mainloop()
