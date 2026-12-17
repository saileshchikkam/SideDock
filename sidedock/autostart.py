"""Per-user Windows startup registration, shared by packaged and Python installs."""
import os
import subprocess
import sys
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "SideDock"


def startup_command(executable, frozen=False, pythonw_exists=False):
    executable = Path(executable)
    if frozen:
        return subprocess.list2cmdline([str(executable)])
    if pythonw_exists:
        executable = executable.with_name("pythonw.exe")
    return subprocess.list2cmdline([str(executable), "-m", "sidedock"])


def legacy_launcher():
    return Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "SideDock.vbs"


def current_startup_command():
    executable = Path(sys.executable)
    return startup_command(executable, getattr(sys, "frozen", False),
                           executable.with_name("pythonw.exe").exists())


def is_enabled():
    """Check the current installation, not an obsolete script or stale path.

    Windows Startup Apps approval is deliberately left to Windows.
    """
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, VALUE_NAME)
            if not isinstance(value, str):
                return False
            expected = current_startup_command()
            if getattr(sys, "frozen", False):
                # Inno Setup always quotes its path; list2cmdline only
                # quotes paths containing spaces.
                return value.strip().strip('"').casefold() == expected.strip('"').casefold()
            return value.strip().casefold() == expected.casefold()
    except FileNotFoundError:
        return False


def remove_duplicate_legacy_launcher():
    """Clean the old launcher only if current startup is already registered."""
    if is_enabled():
        legacy_launcher().unlink(missing_ok=True)


def set_enabled(enabled):
    import winreg
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, current_startup_command())
        else:
            try:
                winreg.DeleteValue(key, VALUE_NAME)
            except FileNotFoundError:
                pass
    # Explicit user toggle also removes SideDock's legacy startup entry,
    # preventing two launches after upgrading.
    legacy_launcher().unlink(missing_ok=True)
