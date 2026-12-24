"""Remembers that a p1 write was requested and is not confirmed yet: the camera may still be writing.

The file is written just before the request. It is removed after a clear answer, or when p1 was read and recognised.
The window, the agent and the command line of one tool folder share it, and it is still there after a crash of the
program or the computer.
"""
import os
import time

from data_paths import data_root

SECONDS = 300  # an estimate with a margin: the tool itself waits 180 seconds for the answer of the camera
MESSAGE = '写入 p1 没有得到确认，相机可能仍在写入。请保持相机开机，不要取出电池，也不要开始固件更新。'
NEXT_STEP = (
    '先不要恢复 USB。接好数据线，在 M4 相机工具的窗口里（用原来的软件目录打开，不要另外解压一份）重新进入服务模式，再执行同一步骤：'
    '软件会等相机写完（最多 5 分钟）并核对 p1，已经写好就不会重复写入。'
)


def path(program_root):
    return data_root(program_root) / 'p1_write_unconfirmed.txt'


def write(file):
    """Raises OSError if the reminder is not safely on the disk. Then nothing may be written to the camera."""
    file.parent.mkdir(parents=True, exist_ok=True)
    earlier = file.exists()
    try:
        with file.open('w', encoding='utf-8') as stream:
            stream.write(MESSAGE + NEXT_STEP + '核对完成后，软件会自动删除这个文件。\n')
            stream.flush()
            os.fsync(stream.fileno())
    except OSError:
        if not earlier:
            remove(file)
        raise


def answered(file):
    """The camera has finished, but p1 may be damaged: the reminder stays, and nobody has to wait."""
    long_ago = time.time() - 2 * SECONDS
    try:
        os.utime(file, (long_ago, long_ago))
    except OSError:
        pass  # the next connection waits without need


def remove(file):
    try:
        file.unlink(missing_ok=True)
    except OSError as error:
        print(f'提醒文件无法自动删除，请手动删除：{file}（{error}）', flush=True)


def wait(file, on_line, on_progress):
    """Leave the camera alone until it has finished: call this before a new connection."""
    if seconds_left(file):
        on_line('相机可能仍在写入 p1，请保持开机。软件会等它写完，再建立新的连接。')
    while (left := seconds_left(file)) > 0:
        on_progress(SECONDS - left, SECONDS, f'请保持开机，{left} 秒后继续')
        time.sleep(1)


def seconds_left(file):
    """How long the camera may still be writing. 0: it has finished, or there is no unconfirmed write."""
    try:
        passed = time.time() - file.stat().st_mtime
    except OSError:
        return 0
    if not -SECONDS < passed < SECONDS:  # long ago, or the clock of the computer was changed
        return 0
    return SECONDS - max(0, int(passed))  # below 0: the disk rounded the time up or has its own clock
