"""The owner's desktop, the same three things on every system: open a page, say that something came, keep an icon among the programs."""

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
    """The chat becomes an ordinary program of this computer: it is found by name and opened with a click."""
    (_windows if WINDOWS else _mac if MAC else _linux)(home)


def _linux(home):
    share = Path.home() / ".local/share"
    icon = share / "icons/hicolor/scalable/apps/aegia.svg"
    entry = share / "applications/aegia.desktop"
    icon.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(PICTURES / "aegia.svg", icon)
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.write_text("[Desktop Entry]\nType=Application\nName=Aegia\nName[ru]=Эгида\nIcon=aegia\nTerminal=false\n"
                     "Categories=Utility;Network;InstantMessaging;\n"
                     f'Exec=env "HERMES_HOME={home}" "{home}/venv/bin/python" -m aegia_plugin.chat\n', encoding="utf-8")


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


def _windows(home):
    import pythoncom
    from win32com.shell import shell
    import winreg

    icon = home / "aegia.ico"
    shutil.copyfile(PICTURES / "aegia.ico", icon)
    # Not WScript.Shell: it cannot save into a folder whose name the old code page of the system does not know.
    link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink)
    link.SetPath(str(home / "venv/Scripts/pythonw.exe"))
    link.SetArguments("-X utf8 -m aegia_plugin.chat")
    link.SetWorkingDirectory(str(home))
    link.SetIconLocation(str(icon), 0)
    # 0x8000: made if a new account has no such folder yet.
    for place in (shell.FOLDERID_Programs, shell.FOLDERID_Desktop):
        link.QueryInterface(pythoncom.IID_IPersistFile).Save(str(Path(shell.SHGetKnownFolderPath(place, 0x8000, None), "Aegia.lnk")), True)
    # The name under which Windows shows her notices.
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Classes\AppUserModelId\Aegia") as key:
        winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, "Aegia")
        winreg.SetValueEx(key, "IconUri", 0, winreg.REG_SZ, str(icon))
