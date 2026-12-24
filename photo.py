"""Temporary: the window of a built package after an action stopped, with its own Python. No camera."""
import os, queue, sys, tempfile
from types import SimpleNamespace
root = sys.argv[1]
sys.path[:0] = [os.path.join(root, *part.split("/")) for part in (
    "app/ui", "app", "app/workflow", "app/container", "app/provider", "app/reader", "vendor/python", "vendor/usb", "vendor/squashfs")]
os.environ["M4_TOOL_DATA_ROOT"] = tempfile.mkdtemp()
import tkinter as tk, simple_app
top, jobs = tk.Tk(), SimpleNamespace(busy=False, events=queue.Queue())
app = simple_app.App(top, jobs=jobs, flow_reader=dict, patch_reader=dict)
for text in ("正在进入服务模式…", "等待相机重新连接…", "相机没有在 60 秒内重新连接"):
    jobs.events.put(("line", text))
for event in (("error", "相机没有在 60 秒内重新连接，请检查数据线后重试。"), ("idle", None)):
    jobs.events.put(event)
top.after(9000, lambda: print(sys.version.split()[0], "Tk", top.tk.call("info", "patchlevel"), top.geometry(), "log visible:", bool(app.log.winfo_ismapped()), flush=True))
top.after(20000, app.close)
top.mainloop()
