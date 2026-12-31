"""Mac and Windows: one process keeps both programs running, and the system starts it at sign-in."""

import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import time

import pytest

from aegia_plugin.core import budget_adapter, desktop
from aegia_plugin.install import bring, home as homes, keeper, services


@pytest.fixture
def child(tmp_path):
    made = []

    def make(code, name="door"):
        made.append(keeper.Child(name, [sys.executable, "-c", code], dict(os.environ), tmp_path))
        return made[-1]

    yield make
    for one in made:
        if one.pid:
            one.process.kill()
            one.process.wait()


def looked(one, clock, monkeypatch, seconds):
    clock[0] += seconds
    monkeypatch.setattr(keeper.time, "monotonic", lambda: clock[0])
    one.look()


def test_a_fallen_program_comes_back_later_and_later(child, monkeypatch):
    clock, one, pauses = [100.0], child("raise SystemExit(1)"), []
    looked(one, clock, monkeypatch, 0)
    for _ in range(6):
        one.process.wait(20)
        looked(one, clock, monkeypatch, 1)
        assert one.pid is None
        pauses.append(one.again - clock[0])
        looked(one, clock, monkeypatch, pauses[-1])
        assert one.process.poll() is None or one.again == 0
    assert pauses == [5, 10, 20, 40, 60, 60]


@pytest.mark.parametrize("code", [0, keeper.BAD_SETTINGS])
def test_a_clean_end_and_unusable_settings_are_left_alone(child, monkeypatch, code):
    clock, one = [100.0], child(f"raise SystemExit({code})")
    looked(one, clock, monkeypatch, 0)
    one.process.wait(20)
    looked(one, clock, monkeypatch, 1)
    looked(one, clock, monkeypatch, 1000)
    assert one.over == code and one.pid is None


def test_a_program_that_will_not_stop_is_ended_with_its_children(child):
    import psutil

    one = child("import signal, subprocess, sys, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); time.sleep(60)")
    one.start()
    deadline = time.monotonic() + 20
    while not (family := psutil.Process(one.pid).children()) and time.monotonic() < deadline:
        time.sleep(0.05)
    one.stop(0.3)
    assert one.pid is None and family and not [process for process in family if process.is_running() and process.status() != "zombie"]


def test_the_programs_get_no_keys_and_no_other_hermes(tmp_path, monkeypatch):
    for name in ("OPENROUTER_API_KEY", "GITHUB_TOKEN", "HERMES_HOME", "PYTHONPATH", "AEGIA_X"):
        monkeypatch.setenv(name, "foreign")
    monkeypatch.setenv("HOMEBREW_PREFIX", "kept")
    seen = keeper.environment(tmp_path)
    assert "foreign" not in seen.values() and seen["HOMEBREW_PREFIX"] == "kept"
    assert seen["HERMES_HOME"] == str(tmp_path) and seen["PYTHONUTF8"] == "1"
    assert str(tmp_path / "bin") in seen["PATH"].split(os.pathsep)


def test_an_old_report_with_a_number_taken_by_another_program_is_not_believed(tmp_path):
    import psutil

    own = {"pid": os.getpid(), "since": psutil.Process().create_time()}
    (tmp_path / keeper.STATE).write_text(json.dumps(own))
    assert keeper.state(tmp_path) == own
    (tmp_path / keeper.STATE).write_text(json.dumps({**own, "since": own["since"] - 500}))
    assert keeper.state(tmp_path) == {}


def test_the_words_of_an_older_gateway_do_not_count(tmp_path):
    (tmp_path / "gateway_state.json").write_text(json.dumps({"pid": os.getpid(), "platforms": {}}))
    # On Windows the program that was started is the parent of the one that reports.
    assert keeper.gateway_state(tmp_path, os.getpid()) and keeper.gateway_state(tmp_path, os.getppid())
    assert keeper.gateway_state(tmp_path, 999_999_999) == {} == keeper.gateway_state(tmp_path, None)


def test_a_mac_starts_it_at_sign_in(tmp_path, monkeypatch):
    monkeypatch.setattr(keeper, "MAC", True)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    home, said = tmp_path / ".aegia", []
    monkeypatch.setattr(keeper, "_launchctl", lambda *words: said.append(words) or subprocess.CompletedProcess(words, 0))
    keeper.register(home)
    job = plistlib.loads(keeper.plist().read_bytes())
    assert job["RunAtLoad"] and job["KeepAlive"] == {"SuccessfulExit": False}
    assert job["ProgramArguments"] == [str(home / "venv/bin/python"), "-X", "utf8", "-m", "aegia_plugin.install.keeper", str(home)]
    keeper.launch(home)
    assert [words[0] for words in said] == ["bootout", "bootstrap"]
    keeper.forget()
    assert not keeper.plist().exists()


def test_setup_leaves_nothing_behind_when_aegia_does_not_start(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(services, "SYSTEMD", False)
    monkeypatch.setattr(services, "_access", lambda place: ("nous", ""))
    monkeypatch.setattr(keeper, "answers", lambda url: False)
    monkeypatch.setattr(keeper, "state", lambda home: {"failed": ["door"]})
    for name in ("stop", "register", "launch", "forget"):
        monkeypatch.setattr(keeper, name, lambda *_, name=name: calls.append(name))
    with pytest.raises(services.NotStarted) as stopped:
        services.start(homes.Place(tmp_path, 8795))
    assert calls == ["stop", "register", "launch", "forget", "stop"]
    assert stopped.value.args == ("", str(tmp_path / keeper.LOG))


def test_the_door_finds_its_key_with_and_without_systemd(tmp_path, monkeypatch):
    (tmp_path / ".secrets").mkdir()
    (tmp_path / ".secrets/adapter.key").write_text("own\n")
    (tmp_path / "adapter-key").write_text("systemd\n")
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    assert budget_adapter._secret("adapter-key") == "own"
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    assert budget_adapter._secret("adapter-key") == "systemd"


@pytest.mark.parametrize("system", ["WINDOWS", "MAC"])
def test_a_notice_cannot_become_a_command(monkeypatch, system):
    monkeypatch.setattr(desktop, system, True)
    text = "'; Remove-Item x; \" & del x"
    command, env = desktop.notice("Эгида", text)
    if system == "WINDOWS":
        assert text not in " ".join(command) and env["AEGIA_NOTICE_TEXT"] == text
    else:
        assert command[-2:] == ["Эгида", text] and text not in " ".join(command[:-1])


def test_a_mac_gets_a_program_with_a_picture(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop, "MAC", True)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    desktop.add_program(tmp_path / "моя папка/.aegia")
    inside = tmp_path / "Applications/Aegia.app/Contents"
    start = inside / "MacOS/aegia"
    assert os.access(start, os.X_OK) and (inside / "Resources/aegia.icns").stat().st_size
    assert plistlib.loads((inside / "Info.plist").read_bytes())["CFBundleExecutable"] == "aegia"
    assert subprocess.run(["sh", "-n", start]).returncode == 0 and "'" + str(tmp_path / "моя папка/.aegia") + "'" in start.read_text()


# --- Bringing Hermes


def test_an_archive_is_unpacked_whole_or_not_at_all(tmp_path):
    import tarfile

    (tmp_path / "in/hermes-1/pm").mkdir(parents=True)
    (tmp_path / "in/hermes-1/pm/lock.json").write_text("{}")
    with tarfile.open(tmp_path / "a.tar.gz", "w:gz") as packed:
        packed.add(tmp_path / "in/hermes-1", "hermes-1")
    whole = (tmp_path / "a.tar.gz").read_bytes()
    (tmp_path / "cut.tar.gz").write_bytes(whole[:len(whole) // 2])
    with pytest.raises((OSError, EOFError, tarfile.TarError)):
        bring.unpack(tmp_path / "cut.tar.gz", tmp_path / "out")
    assert not (tmp_path / "out").exists()
    bring.unpack(tmp_path / "a.tar.gz", tmp_path / "out")
    assert (tmp_path / "out/pm/lock.json").exists() and not (tmp_path / "out.new").exists()


@pytest.mark.parametrize("asked, waited", [("7", [7, 7]), (None, [10, 20]), ("86400", [60, 60]), ("Mon, 28 Dec 2026 12:00:00 GMT", [10, 20])])
def test_a_site_asked_too_often_is_given_time(tmp_path, monkeypatch, asked, waited):
    import io

    class Answer(io.BytesIO):
        headers = {"Content-Length": "4"}

    answers, slept = iter([429, 503, None]), []

    def site(*_, **__):
        if code := next(answers):
            raise bring.urllib.error.HTTPError("https://x.example", code, "busy", {"Retry-After": asked} if asked else {}, None)
        return Answer(b"good")

    monkeypatch.setattr(bring, "LOG", tmp_path / "setup.log")
    monkeypatch.setattr(bring.time, "sleep", slept.append)
    monkeypatch.setattr(bring.urllib.request, "urlopen", site)
    bring.fetch("https://x.example/a.tar.gz", tmp_path / "a.tar.gz")
    assert slept == waited and (tmp_path / "a.tar.gz").read_bytes() == b"good"


def test_a_changed_file_is_not_accepted(tmp_path, monkeypatch):
    import io

    class Answer(io.BytesIO):
        headers = {"Content-Length": "4"}

    monkeypatch.setattr(bring, "LOG", tmp_path / "setup.log")
    monkeypatch.setattr(bring.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(bring.urllib.request, "urlopen", lambda *_, **__: Answer(b"evil"))
    with pytest.raises(bring.Stop, match="net"):
        bring.fetch("https://x.example/git.exe", tmp_path / "git.exe", "0" * 64)
    assert not (tmp_path / "git.exe").exists()


@pytest.mark.parametrize("window, lang, said", [("1", "ru", "@stop space"), ("", "ru_RU.UTF-8", "свободного места"),
                                                ("", "es_ES.UTF-8", "GB libres"), ("", "ja_JP.UTF-8", "free space")])
def test_the_reason_is_told_in_words_or_in_marks(capsys, monkeypatch, window, lang, said):
    monkeypatch.setattr(bring, "WINDOW", window == "1")
    for name in ("LC_ALL", "LC_MESSAGES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LANG", lang)
    bring.say("stop", "space")
    assert said in "".join(capsys.readouterr())


def test_a_name_with_a_space_does_not_stop_the_build(monkeypatch, tmp_path):
    """uv reads the value of --overrides as a list of files parted by spaces."""
    home, said = tmp_path / "Елена Львовна", []
    (home / "aegia-source/requirements").mkdir(parents=True)
    (home / "aegia-source/pyproject.toml").write_text('[project]\nversion = "0.3.1"\n')
    (home / "aegia-source/requirements/hermes.toml").write_text('commit = "x"\npython = "3.14"\nextras = []\n')
    (home / "versions/hermes-x/pm").mkdir(parents=True)
    (home / "versions/hermes-x/pm/lock.json").write_text(json.dumps({"packages": {"cua-driver": {"version": "9.1", "artifacts": {}}}}))
    for name, value in {"HOME": home, "VERSIONS": home / "versions", "LINK": home / "venv", "ROOM": 0}.items():
        monkeypatch.setattr(bring, name, value)
    monkeypatch.setenv("AEGIA_SETUP_UV", "uv")
    monkeypatch.setattr(bring, "run", lambda *words, folder=home, **more: said.append((list(map(str, words)), folder)))
    assert bring.main(home / "aegia-source") == home / "versions/0.3.1"
    words, folder = said[-1]
    value = words[words.index("--overrides") + 1]
    assert " " not in value and folder == home / "versions/0.3.1/aegia-source"
    assert os.readlink(home / "venv") == "versions/0.3.1/venv"
    # What has been built is not built again, and a working Aegia is not switched from here.
    (home / "config.yaml").touch()
    (home / "venv").unlink()
    count = len(said)
    bring.main(home / "aegia-source")
    assert len(said) == count and not (home / "venv").is_symlink()


@pytest.mark.parametrize("system, machine, build, inside", [
    ("linux", "x86_64", "linux-x64", "cua-driver"), ("linux", "aarch64", "linux-arm64", "cua-driver"),
    ("darwin", "arm64", "darwin-arm64", "CuaDriver.app/Contents/MacOS/cua-driver"), ("win32", "AMD64", "win32-x64", "cua-driver.exe")])
def test_the_program_for_windows_comes_with_her(monkeypatch, tmp_path, system, machine, build, inside):
    """The build Hermes has pinned for this computer, checked by its number, found by the new version and by nobody else."""
    import hashlib
    import tarfile
    import zipfile

    versions, packed = tmp_path / "versions", tmp_path / "packed"
    (versions / "hermes-x/pm").mkdir(parents=True)
    if system == "win32":
        with zipfile.ZipFile(packed, "w") as out:
            out.writestr(inside, "x")
    else:
        source = tmp_path / "one-folder" / inside
        source.parent.mkdir(parents=True)
        source.write_text("x")
        with tarfile.open(packed, "w:gz") as out:
            out.add(tmp_path / "one-folder", "one-folder")
    pin = {"url": str(packed), "sha256": hashlib.sha256(packed.read_bytes()).hexdigest()}
    (versions / "hermes-x/pm/lock.json").write_text(json.dumps({"packages": {"cua-driver": {"version": "9.1", "artifacts": {build: pin}}}}))
    monkeypatch.setattr(bring, "VERSIONS", versions)
    monkeypatch.setattr(bring.sys, "platform", system)
    monkeypatch.setattr(bring.platform, "machine", lambda: machine)
    monkeypatch.setattr(bring.platform, "libc_ver", lambda: ("glibc", "2.39"))
    said = bring.bring_driver(versions / "hermes-x")
    assert said == f"cua-driver-9.1/{inside}" and (versions / said).read_text() == "x" and not (versions / "cua-driver.packed").exists()
    monkeypatch.setattr(bring, "fetch", None)  # what is here is not brought again
    assert bring.bring_driver(versions / "hermes-x") == said
    monkeypatch.setattr(bring.platform, "machine", lambda: "riscv64")
    assert bring.bring_driver(versions / "hermes-x") is None

    (versions / "0.3.1").mkdir()
    (versions / "0.3.1/built.json").write_text(json.dumps({"hermes": "hermes-x", "driver": said}))
    monkeypatch.setattr(desktop.sys, "prefix", str(versions / "0.3.1/venv"))
    monkeypatch.setenv(desktop.DRIVER, "/chosen/by/hand")
    desktop.find_driver()
    assert os.environ[desktop.DRIVER] == "/chosen/by/hand"
    monkeypatch.delenv(desktop.DRIVER)
    desktop.find_driver()
    assert os.environ[desktop.DRIVER] == str(versions / said)
    (versions / "0.3.1/built.json").write_text(json.dumps({"hermes": "hermes-x"}))
    monkeypatch.delenv(desktop.DRIVER)
    desktop.find_driver()
    assert desktop.DRIVER not in os.environ


def test_a_lost_program_for_windows_does_not_stop_the_installation(monkeypatch, tmp_path):
    home = tmp_path / "home"
    (home / "aegia-source/requirements").mkdir(parents=True)
    (home / "aegia-source/pyproject.toml").write_text('[project]\nversion = "0.3.1"\n')
    (home / "aegia-source/requirements/hermes.toml").write_text('commit = "x"\npython = "3.14"\nextras = []\n')
    (home / "versions/hermes-x").mkdir(parents=True)
    for name, value in {"HOME": home, "VERSIONS": home / "versions", "LINK": home / "venv", "LOG": home / "setup.log", "ROOM": 0}.items():
        monkeypatch.setattr(bring, name, value)
    monkeypatch.setenv("AEGIA_SETUP_UV", "uv")
    monkeypatch.setattr(bring, "run", lambda *_, **__: None)

    def lost(_hermes):
        raise bring.Stop("net")
    monkeypatch.setattr(bring, "bring_driver", lost)
    root = bring.main(home / "aegia-source")
    assert json.loads((root / bring.BUILT).read_text()) == {"hermes": "hermes-x", "driver": None}
    assert "windows" in bring.LOG.read_text()


def test_windows_are_promised_only_where_there_is_a_screen(monkeypatch):
    """A service on Linux starts before the owner's screen and learns of it from the session; a server never has one."""
    said = []
    monkeypatch.setattr(desktop.sys, "platform", "linux")
    monkeypatch.setattr(desktop.subprocess, "run", lambda *_, **__: subprocess.CompletedProcess([], 0, "\n".join(said)))
    for name in (desktop.DRIVER, *desktop.SCREEN):
        monkeypatch.setenv(name, "")
    assert not desktop.sees_windows()
    monkeypatch.setenv(desktop.DRIVER, "/x/cua-driver")
    assert not desktop.sees_windows()
    said += ["DISPLAY=:7", "XAUTHORITY=/run/x", "LANG=es_ES.UTF-8", "XDG_CURRENT_DESKTOP=$'a\\nb'"]
    assert desktop.sees_windows() and os.environ["DISPLAY"] == ":7" and os.environ["XAUTHORITY"] == "/run/x"
    assert os.environ["XDG_CURRENT_DESKTOP"] == "" and os.environ.get("LANG") != "es_ES.UTF-8"


def test_the_page_speaks_to_the_window(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(bring, "WINDOWS", True)
    monkeypatch.setattr(bring.os, "chdir", lambda folder: None)
    monkeypatch.setattr(bring.subprocess, "run", lambda command, **options: seen.update(options) or subprocess.CompletedProcess(command, 0))
    bring.follow(tmp_path)
    assert seen["stdout"] is sys.stdout and seen["stderr"] is sys.stderr


def test_every_reason_has_words_everywhere():
    source = Path(bring.__file__).read_text(encoding="utf-8")
    window = (Path(__file__).parents[1] / "installer/windows/setup.c").read_text(encoding="utf-8")
    import re

    reasons = {word for found in re.findall(r"Stop\(([^)]*)", source) for word in re.findall(r'"(\w+)"', found) if word in bring.SAY["en"]}
    assert reasons == {"net", "space", "build"} and all(set(words) == reasons | {"2", "3"} for words in bring.SAY.values())
    assert all(f"say->{reason}" in window for reason in reasons)
    # The two halves of the Windows installer speak the same marks.
    assert all(f'"@{mark}' in window for mark in ("step", "part", "stop", "done"))
    assert '"http://127.0.0.1:"' in window and 'print("@done 1"' in (Path(bring.__file__).parent / "__main__.py").read_text(encoding="utf-8")
