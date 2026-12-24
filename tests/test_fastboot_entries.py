import json
import sys
import threading
from types import SimpleNamespace

import pytest

from a7m4 import cli, hardware
from a7m4.engine import hardware_lock

# A backup that opened the driver installer keeps the lock until the installer is closed.
INSTALLER = '如果它在等驱动安装程序，请先关闭驱动安装程序（不是工具窗口）。'


@pytest.mark.parametrize('command', ['enter', 'exit', 'reboot'])
def test_standalone_entry_does_not_backup_or_flash(monkeypatch, capsys, command):
    calls = []
    engine = SimpleNamespace(transport=object(), assets=object(), callback=None,
                             reboot=lambda: calls.append('reboot') or {'state': 'disconnected'})
    monkeypatch.setattr(cli, 'Engine', lambda **kw: engine)
    monkeypatch.setattr(hardware, 'enter_fastboot', lambda transport, assets, callback, refuse_if_busy:
                        calls.append('enter') or {'product': 'ILCE-7M4'})
    monkeypatch.setattr(sys, 'argv', ['a7m4', command])
    monkeypatch.setattr(sys, 'stdin', SimpleNamespace(reconfigure=lambda **kw: None))
    cli.main()
    assert calls == ['enter' if command == 'enter' else 'reboot']
    assert capsys.readouterr().out


@pytest.mark.parametrize('command', ['enter', 'install-driver'])
def test_camera_and_driver_are_left_alone_while_another_window_uses_them(monkeypatch, capsys, command):
    calls, locked, done = [], threading.Event(), threading.Event()

    def other_window():
        with hardware_lock():
            locked.set()
            done.wait(timeout=10)

    monkeypatch.setattr(cli, 'Engine', lambda **kw: SimpleNamespace(transport=object(), assets=object(), callback=None))
    monkeypatch.setattr(hardware, 'enter_fastboot', lambda *args: calls.append('enter') or {})
    monkeypatch.setattr(hardware, 'install_driver', lambda *args: calls.append('install-driver'))
    monkeypatch.setattr(sys, 'argv', ['a7m4', command])
    monkeypatch.setattr(sys, 'stdin', SimpleNamespace(reconfigure=lambda **kw: None))
    other = threading.Thread(target=other_window)
    other.start()
    try:
        assert locked.wait(timeout=10)
        with pytest.raises(SystemExit):
            cli.main()
    finally:
        done.set()
        other.join()
    assert calls == []
    refusal = json.loads(capsys.readouterr().err)
    assert refusal['code'] == 'BUSY'
    assert INSTALLER in refusal['hint']
    advice = refusal['hint'].replace(INSTALLER, '')
    assert '等' in advice and '关闭' not in advice  # the other window may be writing


@pytest.mark.parametrize('command', ['enter', 'install-driver'])
def test_other_tools_can_run_while_the_driver_window_is_open(monkeypatch, command):
    """Both commands open it. The guide says: install the driver, then run the connection check."""
    could_run = []

    def connection_check():
        with hardware_lock():
            could_run.append(True)

    def driver_window(*args):
        other = threading.Thread(target=connection_check)
        other.start()
        other.join()
        return {}

    monkeypatch.setattr(cli, 'Engine', lambda **kw: SimpleNamespace(transport=object(), assets=object(), callback=None))
    monkeypatch.setattr(hardware, 'enter_fastboot', driver_window)
    monkeypatch.setattr(hardware, 'install_driver', driver_window)
    monkeypatch.setattr(sys, 'argv', ['a7m4', command])
    monkeypatch.setattr(sys, 'stdin', SimpleNamespace(reconfigure=lambda **kw: None))
    cli.main()
    assert could_run == [True]


class SecondWindow:
    """Another tool that takes the camera and gives it back when finish() is called."""

    def __init__(self):
        self.started, self.done = threading.Event(), threading.Event()
        self.thread = threading.Thread(target=self.run)

    def run(self):
        with hardware_lock():
            self.started.set()
            self.done.wait(timeout=10)

    def start(self):
        self.thread.start()
        assert self.started.wait(timeout=10)

    def finish(self):
        self.done.set()
        if self.thread.ident:
            self.thread.join()


@pytest.mark.parametrize('still_using_it', [True, False])
@pytest.mark.parametrize('camera_already_in_fastboot', [True, False])
def test_enter_checks_again_when_the_driver_window_closes(monkeypatch, capsys, camera_already_in_fastboot, still_using_it):
    """Another tool may start while the window is open; the camera is only touched if it has finished."""
    other, used, closed = SecondWindow(), [], threading.Event()

    def driver_window(*args):
        other.start()
        if not still_using_it:
            other.finish()
        closed.set()

    def devices():
        if closed.is_set():
            used.append('devices')
        return ['ILCE7M4-fastboot'] if closed.is_set() else []

    transport = SimpleNamespace(devices=devices, select=lambda: used.append('select') or {'product': 'ILCE-7M4'})
    assets = SimpleNamespace(check=lambda: {'ready': True, 'errors': []})
    monkeypatch.setattr(cli, 'Engine', lambda **kw: SimpleNamespace(transport=transport, assets=assets, callback=None))
    monkeypatch.setattr(hardware, 'os', SimpleNamespace(name='nt'))
    monkeypatch.setattr(hardware, 'run', lambda *args, **kw: b'1' if camera_already_in_fastboot else b'0')
    monkeypatch.setattr(hardware, 'prepare_rp', lambda *args: None)
    monkeypatch.setattr(hardware, 'install_driver', driver_window)
    monkeypatch.setattr(sys, 'argv', ['a7m4', 'enter'])
    monkeypatch.setattr(sys, 'stdin', SimpleNamespace(reconfigure=lambda **kw: None))
    try:
        if still_using_it:
            with pytest.raises(SystemExit):
                cli.main()
            assert json.loads(capsys.readouterr().err)['code'] == 'BUSY'
            assert used == []
        else:
            cli.main()
            assert used == ['devices', 'select']
    finally:
        other.finish()
