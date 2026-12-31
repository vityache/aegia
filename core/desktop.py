"""The owner's desktop, the same three things on every system: open a page, say that something came, keep an icon among the programs."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

PICTURES = Path(__file__).resolve().parents[1] / "install"
WINDOWS, MAC = sys.platform == "win32", sys.platform == "darwin"
QUIET = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
         "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
# The words come through the environment, so nothing in them can become a command.
TOAST = """
[Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime] > $null
$x = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent(5)
$t = $x.GetElementsByTagName('text')
$t.Item(0).AppendChild($x.CreateTextNode($env:AEGIA_NOTICE_TITLE)) > $null
$t.Item(1).AppendChild($x.CreateTextNode($env:AEGIA_NOTICE_TEXT)) > $null
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('Aegia').Show([Windows.UI.Notifications.ToastNotification]::new($x))
"""


DRIVER = "HERMES_CUA_DRIVER_CMD"
SCREEN = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP", "DBUS_SESSION_BUS_ADDRESS")


def find_driver():
    """The program that reads windows came with this version of Aegia. One the owner has chosen by hand stays."""
    if os.environ.get(DRIVER):
        return
    root = Path(sys.prefix).resolve().parent
    try:
        inside = json.loads((root / "built.json").read_text(encoding="utf-8")).get("driver")
    except (OSError, ValueError, AttributeError):
        return
    if inside and (program := root.parent / inside).is_file():
        os.environ[DRIVER] = str(program)


def find_screen():
    """A service starts before the owner's screen does; by the time of a request the session knows where it is."""
    if sys.platform != "linux" or os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        return
    try:
        said = subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True, text=True, timeout=5, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return
    known = dict(line.split("=", 1) for line in said.splitlines() if "=" in line)
    # A value with anything unusual in it is written in quotes there; no address of a screen needs them.
    os.environ.update({name: known[name] for name in SCREEN if known.get(name) and not known[name].startswith("$'")})


def sees_windows():
    """Whether there is both the program and a screen to look at: a server without one has no windows."""
    if not os.environ.get(DRIVER):
        return False
    find_screen()
    return sys.platform != "linux" or bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def show(url):
    """Open a page in the owner's browser. Returns whether anything could be asked to."""
    try:
        if WINDOWS:
            os.startfile(url)
        else:
            subprocess.Popen(["open" if MAC else "xdg-open", url], start_new_session=True, **QUIET)
        return True
    except OSError:
        return False


def notice(title, text):
    """(command, its environment) that shows a notice, or nothing where there is no way."""
    if WINDOWS:
        return ["powershell", "-NoProfile", "-NonInteractive", "-Command", TOAST], {
            **os.environ, "AEGIA_NOTICE_TITLE": title, "AEGIA_NOTICE_TEXT": text}
    if MAC:
        return ["osascript", "-e", "on run argv", "-e", "display notification (item 2 of argv) with title (item 1 of argv)", "-e", "end run",
                title, text], None
    program = shutil.which("notify-send")
    return ([program, "--app-name=Aegia", "--", title, text], None) if program else None


def tell(title, text):
    if asked := notice(title, text):
        try:
            subprocess.run(asked[0], env=asked[1], check=False, timeout=15, **QUIET)
        except (OSError, subprocess.TimeoutExpired):
            pass


def add_program(home):
    """Aegia becomes an ordinary program of this computer: she is found by name, opened with a click, and removed like the others."""
    (_windows if WINDOWS else _mac if MAC else _linux)(home)


def remove_program(home):
    if WINDOWS:
        import winreg

        for link in _links():
            link.unlink(missing_ok=True)
        for key in (NOTICES, LISTED):
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
            except FileNotFoundError:
                pass
    elif MAC:
        shutil.rmtree(Path.home() / "Applications/Aegia.app", ignore_errors=True)
    else:
        for path in _entry():
            path.unlink(missing_ok=True)


def _entry():
    share = Path.home() / ".local/share"
    return share / "icons/hicolor/256x256/apps/aegia.png", share / "applications/aegia.desktop"


def _linux(home):
    icon, entry = _entry()
    icon.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(PICTURES / "aegia.png", icon)
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.write_text("[Desktop Entry]\nType=Application\nName=Aegia\nName[ru]=Эгида\nIcon=aegia\nTerminal=false\n"
                     "Categories=Utility;Network;InstantMessaging;\n"
                     f'Exec=env "HERMES_HOME={home}" "{home}/venv/bin/python" -m aegia_plugin.chat\nActions=settings;\n\n'
                     "[Desktop Action settings]\nName=Settings\nName[ru]=Настройки\nName[es]=Ajustes\n"
                     f'Exec=env "HERMES_HOME={home}" "{home}/venv/bin/python" -m aegia_plugin.install\n', encoding="utf-8")


def _mac(home):
    import plistlib
    import shlex

    inside = Path.home() / "Applications/Aegia.app/Contents"
    (inside / "MacOS").mkdir(parents=True, exist_ok=True)
    (inside / "Resources").mkdir(exist_ok=True)
    shutil.copyfile(PICTURES / "aegia.icns", inside / "Resources/aegia.icns")
    (inside / "Info.plist").write_bytes(plistlib.dumps({
        "CFBundleIdentifier": "dev.aegia.chat", "CFBundleName": "Aegia", "CFBundleExecutable": "aegia", "CFBundleIconFile": "aegia",
        "CFBundlePackageType": "APPL", "CFBundleShortVersionString": "1.0", "LSUIElement": True}))
    start = inside / "MacOS/aegia"
    start.write_text(f"#!/bin/sh\nexport HERMES_HOME={shlex.quote(str(home))}\n"
                     f"exec {shlex.quote(str(home / 'venv/bin/python'))} -X utf8 -m aegia_plugin.chat\n", encoding="utf-8")
    start.chmod(0o755)


NOTICES = r"Software\Classes\AppUserModelId\Aegia"
LISTED = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Aegia"


def _links():
    import pythoncom
    from win32com.shell import shell

    pythoncom.CoInitialize()  # the settings page works in a thread of its own
    # 0x8000: made if a new account has no such folder yet.
    return [Path(shell.SHGetKnownFolderPath(place, 0x8000, None), "Aegia.lnk") for place in (shell.FOLDERID_Programs, shell.FOLDERID_Desktop)]


def _windows(home):
    import pythoncom
    from win32com.shell import shell
    import winreg

    places, icon = _links(), home / "aegia.ico"
    shutil.copyfile(PICTURES / "aegia.ico", icon)
    # Not WScript.Shell: it cannot save into a folder whose name the old code page of the system does not know.
    link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink)
    link.SetPath(str(home / "venv/Scripts/pythonw.exe"))
    link.SetArguments("-X utf8 -m aegia_plugin.chat")
    link.SetWorkingDirectory(str(home))
    link.SetIconLocation(str(icon), 0)
    for place in places:
        link.QueryInterface(pythoncom.IID_IPersistFile).Save(str(place), True)
    # The name under which Windows shows her notices.
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, NOTICES) as key:
        winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, "Aegia")
        winreg.SetValueEx(key, "IconUri", 0, winreg.REG_SZ, str(icon))
    # The list where people on Windows look for a program they want to remove.
    from importlib.metadata import version

    remove = subprocess.list2cmdline([str(home / "venv/Scripts/pythonw.exe"), "-X", "utf8", "-m", "aegia_plugin.install", "--remove"])
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, LISTED) as key:
        for name, value in {"DisplayName": "Aegia", "DisplayVersion": version("aegia"), "Publisher": "Aegia", "DisplayIcon": str(icon),
                            "InstallLocation": str(home), "UninstallString": remove}.items():
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)
        for name in ("NoModify", "NoRepair"):
            winreg.SetValueEx(key, name, 0, winreg.REG_DWORD, 1)
