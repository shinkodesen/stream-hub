"""Start with Windows: a value under the current user's Run key.

``HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run`` is read by Windows
at sign-in and needs no admin rights. The value named ``StreamHub`` holds the
command line. It starts the project's own Python (``pythonw.exe`` when there
is one, so no console window stays open) with ``-m stream_hub`` and the full
path of ``stream-hub.toml``, because Windows runs the command from a different
folder than the one you start Stream Hub from.

The registry is behind ``StartupEntry`` so tests use ``MemoryStartup`` and
never touch the real registry (see ``tests/conftest.py``). On other systems
``UnsupportedStartup`` reports that the option isn't available.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Protocol

from .config import Bootstrap, config_path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "StreamHub"


class StartupError(Exception):
    pass


class StartupEntry(Protocol):
    supported: bool

    def get(self) -> str | None:
        """The command Windows runs at sign-in, or None when there isn't one."""

    def set(self, command: str) -> None: ...

    def remove(self) -> None: ...


class RegistryStartup:
    """The real thing: HKCU Run key (Windows only)."""

    supported = True

    def get(self) -> str | None:
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
                value, _ = winreg.QueryValueEx(key, VALUE_NAME)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise StartupError(f"Couldn't read the Windows startup list: {exc}") from exc
        return str(value)

    def set(self, command: str) -> None:
        import winreg

        try:
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, command)
        except OSError as exc:
            raise StartupError(f"Couldn't add Stream Hub to the Windows startup list: {exc}") from exc

    def remove(self) -> None:
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, VALUE_NAME)
        except FileNotFoundError:
            return
        except OSError as exc:
            raise StartupError(f"Couldn't remove Stream Hub from the Windows startup list: {exc}") from exc


class MemoryStartup:
    """For tests: behaves like the registry value, in memory."""

    supported = True

    def __init__(self, command: str | None = None) -> None:
        self.command = command

    def get(self) -> str | None:
        return self.command

    def set(self, command: str) -> None:
        self.command = command

    def remove(self) -> None:
        self.command = None


class UnsupportedStartup:
    supported = False

    def get(self) -> str | None:
        return None

    def set(self, command: str) -> None:
        raise StartupError("Starting with the computer is only available on Windows")

    def remove(self) -> None:
        return None


def default_startup() -> StartupEntry:
    return RegistryStartup() if sys.platform == "win32" else UnsupportedStartup()


def python_for_startup(executable: str | None = None) -> Path:
    """pythonw.exe next to the running Python, if it exists, so no console window opens."""
    exe = Path(executable or sys.executable)
    windowless = exe.with_name("pythonw.exe")
    return windowless if exe.name.lower() == "python.exe" and windowless.exists() else exe


def launch_command(bootstrap: Bootstrap, executable: str | None = None) -> str:
    config = bootstrap.path or config_path()
    return subprocess.list2cmdline([str(python_for_startup(executable)), "-m", "stream_hub", "--config", str(config)])


class StartupManager:
    """What the settings page shows and changes."""

    def __init__(self, entry: StartupEntry, bootstrap: Bootstrap) -> None:
        self.entry = entry
        self.bootstrap = bootstrap

    def command(self) -> str:
        return launch_command(self.bootstrap)

    def info(self) -> dict[str, object]:
        error = None
        try:
            current = self.entry.get()
        except StartupError as exc:
            current, error = None, str(exc)
        wanted = self.command()
        return {
            "supported": self.entry.supported,
            "enabled": current is not None,
            # False when the entry starts a different copy or folder (e.g. the project moved).
            "up_to_date": current == wanted if current is not None else None,
            "command": current,
            "expected_command": wanted,
            "error": error,
        }

    def set_enabled(self, enabled: bool) -> dict[str, object]:
        if enabled:
            self.entry.set(self.command())
        else:
            self.entry.remove()
        return self.info()
