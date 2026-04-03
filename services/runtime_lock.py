from __future__ import annotations

import ctypes
import os
from pathlib import Path


class SingleInstanceLock:
    """Prevent running multiple local bot instances from the same workspace."""

    def __init__(self, lock_path: Path) -> None:
        self.lock_path = lock_path
        self.pid = os.getpid()
        self._acquired = False

    def _pid_exists_windows(self, pid: int) -> bool:
        process_query_limited_information = 0x1000
        still_active = 259

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
        if not handle:
            return False

        try:
            exit_code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == still_active
        finally:
            kernel32.CloseHandle(handle)

    def _pid_exists(self, pid: int) -> bool:
        if os.name == "nt":
            return self._pid_exists_windows(pid)

        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False
        else:
            return True

    def acquire(self) -> None:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)

        if self.lock_path.exists():
            try:
                existing_pid = int(self.lock_path.read_text(encoding="utf-8").strip())
            except (OSError, ValueError):
                existing_pid = None

            if existing_pid and self._pid_exists(existing_pid):
                raise RuntimeError(
                    f"Another TRC bot instance is already running (PID {existing_pid}). Stop it before starting a new one."
                )

            self.lock_path.unlink(missing_ok=True)

        file_descriptor = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        with os.fdopen(file_descriptor, "w", encoding="utf-8") as handle:
            handle.write(str(self.pid))
        self._acquired = True

    def release(self) -> None:
        if not self._acquired:
            return
        try:
            if self.lock_path.exists():
                current_value = self.lock_path.read_text(encoding="utf-8").strip()
                if current_value == str(self.pid):
                    self.lock_path.unlink(missing_ok=True)
        except OSError:
            pass
        finally:
            self._acquired = False
