"""Wait for the old app to exit, replace the EXE, start the new one, clean up.

Why a separate program instead of the cmd one-liner this replaces: the
PyInstaller onefile bootloader validates its PARENT process on start. The old
swap script did `start "" app.exe` and then deleted itself, so the parent was a
`cmd` that disappeared within milliseconds - the bootloader then failed with
"security validation failure: failed to obtain executable path for parent
process", the app never started, and the unpacked _MEI folder stayed behind
("failed to remove temporary directory"). A pythonw starter holds the parent
process open for as long as the new app runs, so that validation always finds a
live, unchanged executable.

It is deliberately dependency-free (stdlib only) and does not import anything
from the app: it has to survive the app being replaced underneath it.
"""
from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path


def _alive(pid: int) -> bool:
    """True while the process with this pid still exists."""
    if pid <= 0:
        return False
    kernel32 = ctypes.windll.kernel32
    SYNCHRONIZE = 0x00100000
    handle = kernel32.OpenProcess(SYNCHRONIZE, False, pid)
    if not handle:
        return False
    try:
        # WAIT_TIMEOUT (258) means still running, WAIT_OBJECT_0 (0) means exited
        return kernel32.WaitForSingleObject(handle, 0) != 0
    finally:
        kernel32.CloseHandle(handle)


def _wait_gone(pid: int, timeout: float) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not _alive(pid):
            return True
        time.sleep(0.4)
    return not _alive(pid)


def _replace(target: Path, new_exe: Path, timeout: float = 90.0) -> bool:
    """Rename the running image aside and move the new one in.

    Windows cannot overwrite a running image but it can rename it, so this is a
    retry loop on the rename - the same trick the old script used, just with a
    log and a real deadline.
    """
    old = target.with_suffix(target.suffix + '.old')
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if old.exists():
                old.unlink()
            target.rename(old)
            break
        except PermissionError:
            time.sleep(0.5)
        except OSError:
            time.sleep(0.5)
    else:
        return False
    try:
        shutil.move(str(new_exe), str(target))
    except Exception:
        # put the old one back: a machine without its app is worse than an
        # app without the update
        try:
            old.rename(target)
        except Exception:
            pass
        return False
    # The old image is still locked while the app runs, so this usually only
    # succeeds for a test or when the caller already exited. main() retries it
    # after the new build starts - never leave a stale EXE nobody dares delete.
    try:
        old.unlink()
    except OSError:
        pass
    return True


def main(argv: list[str]) -> int:
    if len(argv) < 4:
        return 2
    target = Path(argv[1])
    new_exe = Path(argv[2])
    pid = int(argv[3])
    log_path = Path(argv[4]) if len(argv) > 4 else None

    def log(msg: str) -> None:
        if log_path is None:
            return
        try:
            with open(log_path, 'a', encoding='utf-8') as f:
                f.write(f'{time.strftime("%H:%M:%S")} {msg}\n')
        except OSError:
            pass

    log(f'waiting for pid {pid} to exit')
    if not _wait_gone(pid, timeout=120):
        log('old process did not exit - giving up, nothing replaced')
        return 1
    log('old process gone')
    time.sleep(1.0)             # let the file handles close
    if not _replace(target, new_exe):
        log('replace failed')
        return 1
    log('replaced, starting the new build')

    # Keep this process alive as the app's parent: start it as a child and
    # wait. THIS is what the bootloader validates.
    try:
        child = subprocess.Popen([str(target)], cwd=str(target.parent))
        log(f'started pid {child.pid}')
        # The old image is not in use any more once the new one is launched -
        # delete it now instead of after the app exits. Waiting for the exit
        # meant a hard-killed session (or one that never returns) left a
        # "TGA_Operator.exe.old" behind forever.
        for leftover in (target.with_suffix(target.suffix + '.old'),):
            for _ in range(10):
                try:
                    if leftover.exists():
                        leftover.unlink()
                    break
                except OSError:
                    time.sleep(0.5)
            if leftover.exists():
                log('could not delete the old image yet - trying after exit')
        child.wait()
        log('new build exited')
    except Exception as e:                      # noqa: BLE001
        log(f'start failed: {type(e).__name__}: {e}')
        return 1
    finally:
        # Last chance for a leftover the first attempt could not remove.
        for leftover in (target.with_suffix(target.suffix + '.old'),):
            try:
                if leftover.exists():
                    leftover.unlink()
            except OSError:
                pass
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
