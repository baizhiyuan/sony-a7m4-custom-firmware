import pathlib, sys, traceback
root = pathlib.Path(sys.argv[1])
for name in ('app', 'app/ui', 'app/workflow', 'app/provider', 'app/reader', 'app/container', 'vendor/python', 'vendor/usb', 'vendor/squashfs'):
    sys.path.insert(0, str(root / name))
import tkinter as tk
print(sys.version, '| Tk', tk.Tcl().eval('info patchlevel'), '| wantobjects', tk.wantobjects)
r = tk.Tk()
f = tk.Frame(r, pady=5); f.pack(pady=(10, 0)); g = tk.Frame(r); g.pack(pady=4)
print('screen', r.winfo_screenwidth(), r.winfo_screenheight(), 'state', r.state())
for part in (f, g): print('cget pady', repr(part.cget('pady')), type(part.cget('pady')).__name__, '| pack pady', repr(part.pack_info()['pady']), type(part.pack_info()['pady']).__name__)
r.destroy()
import simple_app
r = tk.Tk()
try:
    simple_app.App(r); r.update(); print('WINDOW OK', r.state(), r.geometry())
except BaseException:
    traceback.print_exc()
