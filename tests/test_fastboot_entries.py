import sys
import threading
from types import SimpleNamespace

import pytest

from a7m4 import cli, hardware
from a7m4.engine import hardware_lock


@pytest.mark.parametrize('command', ['enter', 'exit', 'reboot'])
def test_standalone_entry_does_not_backup_or_flash(monkeypatch, capsys, command):
    calls = []
    engine = SimpleNamespace(transport=object(), assets=object(), callback=None,
                             reboot=lambda: calls.append('reboot') or {'state': 'disconnected'})
    monkeypatch.setattr(cli, 'Engine', lambda **kw: engine)
    monkeypatch.setattr(hardware, 'enter_fastboot', lambda transport, assets, callback:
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
    assert 'BUSY' in capsys.readouterr().err


def test_open_driver_window_does_not_block_a_backup(monkeypatch):
    backup_can_start = []

    def driver_window(*args):
        with hardware_lock():
            backup_can_start.append(True)

    monkeypatch.setattr(cli, 'Engine', lambda **kw: SimpleNamespace(assets=object(), callback=None))
    monkeypatch.setattr(hardware, 'install_driver', driver_window)
    monkeypatch.setattr(sys, 'argv', ['a7m4', 'install-driver'])
    monkeypatch.setattr(sys, 'stdin', SimpleNamespace(reconfigure=lambda **kw: None))
    cli.main()
    assert backup_can_start == [True]
