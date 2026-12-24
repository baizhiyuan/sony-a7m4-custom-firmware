"""Temporary: the window of a built package after an action stopped, with its own Python. No camera."""
import os, queue, sys, tempfile
from types import SimpleNamespace
root, scene = sys.argv[1], sys.argv[2]
sys.path[:0] = [os.path.join(root, *part.split("/")) for part in (
    "app/ui", "app", "app/workflow", "app/container", "app/provider", "app/reader", "vendor/python", "vendor/usb", "vendor/squashfs")]
os.environ["M4_TOOL_DATA_ROOT"] = tempfile.mkdtemp()
import tkinter as tk, simple_app
top, jobs = tk.Tk(), SimpleNamespace(busy=False, events=queue.Queue(), shutdown=lambda **_: None)
app = simple_app.App(top, jobs=jobs, flow_reader=dict, patch_reader=dict)
put = jobs.events.put
if scene == "log":
    for text in ("正在进入服务模式…", "等待相机重新连接…", "相机没有在 60 秒内重新连接"):
        put(("line", text))
    put(("error", "相机没有在 60 秒内重新连接，请检查数据线后重试。"))
else:  # USB lost after the request to write p1
    import rpc_client
    unknown = getattr(rpc_client, "P1WriteResultUnknown", None)
    for text in ("正在备份 p1…", "备份完成，已核对", "正在写入…请勿断电或拔线"):
        put(("line", text))
    if unknown is None:
        put(("finished", dict(action="patch_p1", phase="FAILED", summary="[Errno 19] No such device (it may have been disconnected)")))
    else:
        error = unknown()
        put(("finished", dict(action="patch_p1", phase="FAILED", summary=str(error), diagnostic=error.diagnostic)))
put(("idle", None))
simple_app.messagebox.askokcancel = lambda *_, **__: True  # closing asks first while the result is unknown
top.after(7000, lambda: print(scene, sys.version.split()[0], "Tk", top.tk.call("info", "patchlevel"), top.geometry(), "log visible:", bool(app.log.winfo_ismapped()), "| button visible:", bool(app.log_button.winfo_ismapped()), flush=True))
top.after(14000, app.close)
top.mainloop()
