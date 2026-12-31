"""The real installer on a real Windows or Mac that will be thrown away afterwards: a machine of GitHub's.

It writes into the home of whoever runs it, so it refuses to work anywhere else. Telegram and
the models are the stand's stand-ins; Hermes, Python and the packages are really downloaded.

Usage: rehearse_here.py <folder for logs and pictures> Aegia-Setup.exe|aegia.tar.gz
"""

import asyncio
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time

import psutil

import rehearse_install as rehearsal

ROOT, WINDOWS = Path(__file__).resolve().parents[1], sys.platform == "win32"
PORT = 8799
LINK = r"http://127\.0\.0\.1:\d+/\?k=[\w-]+"


def picture(path):
    if WINDOWS:
        from PIL import ImageGrab

        ImageGrab.grab(all_screens=True).save(path)
    else:
        subprocess.run(["screencapture", "-x", str(path)], check=False, timeout=20)


def watch(folder, stop):
    """What a person would see, every ten seconds."""
    started = time.monotonic()
    while not stop.wait(10):
        try:
            picture(folder / f"screen-{time.monotonic() - started:04.0f}.png")
        except Exception as exc:
            print("no picture:", type(exc).__name__, exc)


def opened():
    """The address the browser was started with: the installer's window tells it to nobody else."""
    # setup.log alone is no sign: a download that worked at the second try is noted there too.
    said, why = (Path.home() / ".aegia" / name for name in ("setup-window.log", "setup.log"))
    if WINDOWS and said.exists() and "@stop" in said.read_text(encoding="utf-8", errors="replace"):
        raise SystemExit("The installer stopped:\n" + (why.read_text(encoding="utf-8")[-6000:] if why.exists() else ""))
    found = []
    for process in psutil.process_iter(["cmdline"]):
        found += [word for word in process.info["cmdline"] or [] if "/?k=" in word]
    return "\n".join(found)


def where_it_stands(folder, home):
    """What was running and where, for a failure that left nothing in the logs."""
    out = [f"rehearsal folder: {(Path.home() / 'rehearsal').exists()}"]
    for process in psutil.process_iter(["pid", "ppid", "name", "cmdline"]):
        words = " ".join(process.info["cmdline"] or [])
        if ".aegia" in words or "bash" in words or "mkdir" in words:
            out.append(f"{process.info['pid']} < {process.info['ppid']} {words[:600]}")
            if "gateway run" in words:
                stack = subprocess.run(["py-spy", "dump", "--pid", str(process.info["pid"])], capture_output=True, text=True, timeout=40)
                out.append(stack.stdout + stack.stderr)
    if WINDOWS and (home / "git/bin/bash.exe").exists():
        for words in (["-c", "exit 0"], ["-lc", "pwd; echo $HOME; which mkdir"], ["-lc", "exit 0"]):
            began = time.monotonic()
            try:
                done = subprocess.run([str(home / "git/bin/bash.exe"), *words], capture_output=True, text=True, timeout=40, stdin=subprocess.DEVNULL)
                out.append(f"bash {words}: {time.monotonic() - began:.1f} s, {done.returncode} {done.stdout} {done.stderr}")
            except subprocess.TimeoutExpired:
                out.append(f"bash {words}: more than 40 s")
    elif not WINDOWS:
        job = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/dev.aegia.keeper"], capture_output=True, text=True)
        out += [job.stdout + job.stderr, *(f"{path}\n{path.read_text(encoding='utf-8', errors='replace')[-3000:]}" for path in home.glob("versions/*/logs/*"))]
    if (home / "plugin-data/aegia/chat").exists():
        import sqlite3

        for path in (home / "plugin-data/aegia/chat").glob("*.sqlite3"):
            for (table,) in sqlite3.connect(path).execute("select name from sqlite_master where type='table'").fetchall():
                out += [str(row)[:500] for row in sqlite3.connect(path).execute(f'select * from "{table}"').fetchall()[-12:]]
    (folder / "standing.txt").write_text("\n".join(out), encoding="utf-8")


def in_place(home):
    """Aegia starts at sign-in and is found among the programs."""
    if WINDOWS:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run") as key:
            assert "aegia_plugin.install.keeper" in winreg.QueryValueEx(key, "Aegia")[0]
        links = [Path(os.environ["APPDATA"], "Microsoft/Windows/Start Menu/Programs/Aegia.lnk"), Path.home() / "Desktop/Aegia.lnk"]
        assert all(link.exists() for link in links), links
        assert (home / "git/bin/bash.exe").exists()
    else:
        job = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/dev.aegia.keeper"], capture_output=True, text=True)
        assert "state = running" in job.stdout, job.stdout + job.stderr
        subprocess.run(["plutil", "-lint", Path.home() / "Library/LaunchAgents/dev.aegia.keeper.plist",
                        Path.home() / "Applications/Aegia.app/Contents/Info.plist"], check=True)


def out_of_place():
    """Nothing starts her and nothing shows her any more."""
    if WINDOWS:
        import winreg

        for branch, name in ((r"Software\Microsoft\Windows\CurrentVersion\Run", "Aegia"), (r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Aegia", "DisplayName")):
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, branch) as key:
                    raise AssertionError(winreg.QueryValueEx(key, name))
            except FileNotFoundError:
                pass
        left = [Path(os.environ["APPDATA"], "Microsoft/Windows/Start Menu/Programs/Aegia.lnk"), Path.home() / "Desktop/Aegia.lnk"]
    else:
        assert subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/dev.aegia.keeper"], capture_output=True).returncode
        left = [Path.home() / "Library/LaunchAgents/dev.aegia.keeper.plist", Path.home() / "Applications/Aegia.app"]
    assert not [path for path in left if path.exists()], left


PAGE = ("<title>Aegia probe</title><h1>Bills</h1><p>Pay <b>twelve</b> euros</p><input aria-label='Your answer'>"
        "<input type=password aria-label='Secret'><button onclick=\"document.querySelector('p').textContent="
        "'Got '+document.querySelector('input').value\">Send it</button>")
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
WORK = """
from aegia_plugin.core import desktop, window_work as work
desktop.find_driver()
with work.desk() as driver:
    print([(row.get("app_name"), row.get("title")) for row in driver.list_windows()][:12])
if %r:
    seen = work.read("Aegia probe", None)
    print(seen["status"], repr(seen.get("text")), seen.get("fields"), seen.get("buttons"))
    with work.desk() as driver:
        window, look, _, _ = work.target(driver, "Aegia probe", None, "Your answer", "Tuesday, twelve", None)
        try:
            work.target(driver, "Aegia probe", None, "Secret", "hunter2", None)
            raise SystemExit("a password was let through")
        except work.Refused as exc:
            assert exc.result["message"] == work.SAY["password"], exc.result
    done = work.carry_out("Aegia probe", None, "Your answer", "Tuesday, twelve", False, "Send it", (window["pid"], window["window_id"], look.document))
    print(done)
    assert "Pay twelve euros" in seen["text"] and "Got Tuesday, twelve" in done["text"]
"""


def windows(home):
    """The program for windows at work. A Mac wants its owner's permission first, so there it is only told what happened."""
    browser = None
    if WINDOWS:
        page, profile = home.parent / "aegia-probe.html", home.parent / "aegia-probe-profile"
        page.write_text(PAGE, encoding="utf-8")
        browser = subprocess.Popen([EDGE, "--no-first-run", f"--user-data-dir={profile}", "--new-window", page.as_uri()])
        time.sleep(12)
    try:
        return rehearsal.in_home(home, "\n" + WORK % WINDOWS)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        told = f"{type(exc).__name__} {str(exc.stdout or '')[-2500:]} {str(exc.stderr or '')[-2500:]}"
        if WINDOWS:
            raise SystemExit(told) from None
        return told
    finally:
        if browser:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(browser.pid)], check=False, capture_output=True)


def main():
    if os.environ.get("GITHUB_ACTIONS") != "true":
        raise SystemExit("This one is only for a computer that is thrown away afterwards.")
    folder, home = Path(sys.argv[1]).resolve(), Path.home() / ".aegia"
    (folder / "telegram").mkdir(parents=True)
    if home.exists():
        raise SystemExit(f"{home} is already there")
    rehearsal.make_hermes(Path.home() / ".hermes")
    fake, log, stop = f"http://127.0.0.1:{PORT}", folder / "install.log", threading.Event()
    clean = {**os.environ, "PYTHONUTF8": "1"}
    stand = subprocess.Popen(
        [sys.executable, "fake_bot_api.py", "--port", str(PORT), "--run-dir", str(folder / "telegram"), "--user-id", "777001"],
        cwd=ROOT / "scripts/stand", stdout=(folder / "fake.log").open("w"), stderr=subprocess.STDOUT,
        env={**clean, "AEGIA_STAND_INSTALL": "1", "AEGIA_STAND_PRICED": "1", "HERMES_HOME": str(folder / "telegram")})
    given = Path(sys.argv[2]).resolve()
    command = [str(given)] if WINDOWS else ["sh", str(ROOT / "scripts/install.sh")]
    threading.Thread(target=watch, args=(folder, stop), daemon=True).start()
    started = time.monotonic()
    env = {**clean, "AEGIA_ARCHIVE": str(given), "AEGIA_SETUP_TELEGRAM": fake, "AEGIA_SETUP_OPENROUTER": fake + "/llm/v1",
           "AEGIA_SETUP_SIGN_IN": fake + "/stand-auth", "AEGIA_SETUP_OPENAI": fake, "AEGIA_SETUP_NOUS": fake, "AEGIA_SETUP_DIRECT": fake + "/direct/v1"}
    install = subprocess.Popen(command, env=env, stdout=log.open("w"), stderr=subprocess.STDOUT)
    try:
        asyncio.run(rehearsal.drive(Path.home(), fake, opened if WINDOWS else lambda: log.read_text(encoding="utf-8"), "chat"))
        print(f"Installed and answered in {time.monotonic() - started:.0f} s", flush=True)
        if not WINDOWS:  # the installer waits for as long as its last page is being read
            subprocess.run(["osascript", "-e", 'quit app "Safari"'], check=False, timeout=30)
        assert install.wait(timeout=60) == 0, log.read_text(encoding="utf-8")
        in_place(home)
        print("Starts at sign-in, has its icon", flush=True)
        rehearsal.survives_a_fall(home)
        print("Came back after both programs were killed, stopped cleanly", flush=True)
        rehearsal.no_errors(home)
        print("No errors in her log", flush=True)
        print("Windows she sees:", windows(home), flush=True)
        rehearsal.site(folder, given.with_name("aegia.tar.gz"))
        before = set(re.findall(LINK, opened()))

        async def anew():
            again = subprocess.Popen(command, env=env, stdout=(folder / "again.log").open("w"), stderr=subprocess.STDOUT)

            async def link():
                # A browser that is already open takes the address and its messenger is gone at once, so Aegia's own note is read.
                note = home / "settings-page.json" if WINDOWS else folder / "again.log"
                shown = note.read_text(encoding="utf-8") if note.exists() else ""
                fresh = [one for one in re.findall(LINK, shown) if one not in before]
                assert fresh or again.poll() in (None, 0), (folder / "again.log").read_text(encoding="utf-8")
                return fresh and fresh[-1]
            return await rehearsal.until(link, 600, "the installer did not open her page again")

        asyncio.run(rehearsal.afterwards(home, folder / "site", PORT + 1, env, anew, print))
        out_of_place()
        print("Nothing of her is left", flush=True)
    except BaseException:
        where_it_stands(folder, home)
        raise
    finally:
        stop.set()
        try:
            picture(folder / "screen-last.png")
        except Exception as exc:
            print("no picture:", exc)
        stand.kill()
        for path in [*home.glob("*.log"), *(home / "logs").glob("*")]:
            if path.is_file():
                (folder / f"home-{path.name}").write_bytes(path.read_bytes())
        for name in ("keeper.json", "keeper.state", "gateway_state.json"):
            if (home / name).exists():
                print(name, json.loads((home / name).read_text(encoding="utf-8")))


if __name__ == "__main__":
    main()
