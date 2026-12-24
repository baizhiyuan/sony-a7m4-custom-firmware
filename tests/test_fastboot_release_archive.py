import json
import os
from pathlib import Path
import re
import subprocess
import sys
import zipfile

import pytest

from tools.build_fastboot_release import ENTRIES, build


def test_recovery_archive_has_importable_source_and_exact_profile(tmp_path):
    output = tmp_path / 'release.zip'
    build(output)
    root = tmp_path / 'extract'
    with zipfile.ZipFile(output) as archive:
        names = set(archive.namelist())
        for name in ('一键救砖_从SD卡恢复.bat', '只检查fastboot连接.bat',
                     'advanced/_launch_recovery.cmd', 'a7m4/recover_sd.py',
                     'a7m4/sd_recovery.py', 'a7m4/profiles/sd-recovery.json',
                     'methods/00-sd-recovery/README.md'):
            assert 'A7M4-Fastboot/' + name in names
        archive.extractall(root)
    package = root / 'A7M4-Fastboot'
    for name in ('LICENSE', 'LICENSE-MIT-LEGACY'):
        source_license = Path(__file__).resolve().parents[1] / name
        assert (package / name).read_bytes() == source_license.read_bytes()
    source = Path(__file__).resolve().parents[1] / 'a7m4/profiles/sd-recovery.json'
    assert (package / 'a7m4/profiles/sd-recovery.json').read_bytes() == source.read_bytes()
    result = subprocess.run([sys.executable, '-B', '-c',
                             'from a7m4.recover_sd import main; '
                             'from a7m4.sd_recovery import read_config; '
                             'assert read_config()["product"] == "ILCE-7M4"'],
                            cwd=package, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def batch_files(folder):
    output = folder / 'release.zip'
    build(output)
    with zipfile.ZipFile(output) as archive:
        return {name.removeprefix('A7M4-Fastboot/'): archive.read(name)
                for name in archive.namelist() if name.endswith(('.bat', '.cmd'))}


def test_batch_files_do_not_depend_on_the_code_page(tmp_path):
    """cmd.exe reads them in the code page of the console, for example 936 or 437, and not as UTF-8."""
    scripts = batch_files(tmp_path)
    assert '一键救砖_从SD卡恢复.bat' in scripts
    assert [name for name, data in scripts.items() if not data.isascii()] == []


def test_root_batch_files_run_the_same_command_as_the_advanced_ones(tmp_path):
    scripts = batch_files(tmp_path)
    for name in (entry + '.bat' for entry in ENTRIES):
        assert scripts[name] == scripts['advanced/' + name].replace(b'%~dp0', b'%~dp0advanced\\')
        called = re.search(rb'"%~dp0([^"]+)"', scripts[name]).group(1).decode('ascii')
        assert called.replace('\\', '/') in scripts


def test_archive_that_can_write_partitions_also_ships_the_restore_entry(tmp_path):
    scripts = {name: data.decode('ascii') for name, data in batch_files(tmp_path).items()}
    with zipfile.ZipFile(tmp_path / 'release.zip') as archive:
        guide = archive.read('A7M4-Fastboot/fastboot/README.md').decode('utf-8')
    writers = [name for name, text in scripts.items() if '--action set_version' in text or '--action unlock' in text]
    restore = [name for name, text in scripts.items() if '--action restore\r\n' in text]
    assert writers and sorted(restore) == ['advanced/恢复已备份的分区.bat', '恢复已备份的分区.bat']
    assert '恢复已备份的分区.bat' in guide and 'maintain --action restore --already-fastboot' in guide


@pytest.mark.skipif(os.name != 'nt', reason='Windows BAT entry points')
@pytest.mark.parametrize('code_page', [936, 437, 65001])
@pytest.mark.parametrize('name,started,expected', [
    ('一键救砖_从SD卡恢复.bat', '一键救砖_从SD卡恢复.bat', []),
    ('只检查fastboot连接.bat', '只检查fastboot连接.bat', ['--check-connection']),
    ('只检查fastboot连接.bat', '只检查fastboot连接 (1).bat', ['--check-connection'])])  # a renamed copy
def test_root_recovery_wrappers_preserve_dispatch_without_hardware(tmp_path, name, started, expected, code_page):
    output = tmp_path / 'release.zip'
    build(output)
    root = tmp_path / 'copy & 中文'
    with zipfile.ZipFile(output) as archive:
        archive.extractall(root)
    package = root / 'A7M4-Fastboot'
    (package / name).rename(package / started)
    (package / 'a7m4/recover_sd.py').write_text(
        'import json,sys\nfrom pathlib import Path\n'
        'Path("args.json").write_text(json.dumps(sys.argv[1:]), "utf8")\nraise SystemExit(7)\n', 'utf8')
    env = os.environ | {'A7M4_PYTHON': sys.executable, 'A7M4_NO_PAUSE': '1', 'A7M4_DEMO': '0'}
    result = subprocess.run(f'cmd.exe /d /s /c "chcp {code_page} >nul & "{started}""', cwd=package, env=env,
                            creationflags=subprocess.CREATE_NO_WINDOW,  # its own console, with its own code page
                            capture_output=True, text=True, errors='replace', timeout=30)
    assert result.returncode == 7, result.stdout + result.stderr
    assert json.loads((package / 'args.json').read_text('utf8')) == expected
