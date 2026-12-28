"""A Python library: settled before the card, kept apart from Aegia, and undone when it does not work."""

import hashlib
import json
import shutil
import subprocess
from types import SimpleNamespace
import zipfile

import pytest

from aegia_plugin.core import capabilities, delivery, libraries, owner_button
from test_delivery import Tools

pytestmark = pytest.mark.skipif(not shutil.which("uv"), reason="uv is not installed")


def wheel(folder, name, version="1.0", body="", requires=()):
    module = name.replace("-", "_").replace(".", "_").lower()
    info = f"{module}-{version}.dist-info"
    with zipfile.ZipFile(folder / f"{module}-{version}-py3-none-any.whl", "w") as archive:
        archive.writestr(f"{module}/__init__.py", body)
        archive.writestr(f"{info}/METADATA", f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
                         + "".join(f"Requires-Dist: {other}\n" for other in requires))
        archive.writestr(f"{info}/WHEEL", "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        archive.writestr(f"{info}/RECORD", "")


@pytest.fixture
def shelf(tmp_path, monkeypatch, _isolated_home):
    """Real uv and a real environment; only PyPI and the button are replaced."""
    folder = tmp_path / "wheels"
    folder.mkdir()
    state = SimpleNamespace(folder=folder, cards=[], answer=True, during=lambda: None)
    monkeypatch.setattr(libraries, "SOURCE", ("--no-index", "--find-links", str(folder)))
    monkeypatch.setattr(delivery, "pypi", lambda name: None if name == "absent" else {
        "name": name, "version": "9.9", "summary": "Summary", "license": "MIT", "since": "2021-01-15",
        "page": f"https://pypi.org/project/{name}/"})

    def confirm(_ingress, _session, _chat, text, _yes, _no):
        state.cards.append(text)
        state.during()
        return state.answer

    monkeypatch.setattr(owner_button, "confirm", confirm)
    # Each call is a new message of the owner.
    state.do = lambda operation, name, **args: json.loads(delivery.Delivery(Tools()).handle(
        {"operation": operation, "kind": "library", "name": name, **args}))
    return state


def run(code):
    return subprocess.run([str(libraries.python()), "-I", "-c", code], capture_output=True, text=True)


def test_a_library_comes_with_its_needs_and_stays_apart(shelf):
    wheel(shelf.folder, "Tiny.Lib", body="import tiny_dep", requires=["tiny-dep"])
    wheel(shelf.folder, "tiny-dep", "2.0")
    result = shelf.do("install", "tiny_lib", reason="карточки")
    assert result["status"] == "installed" and result["library"] == "tiny-lib", result
    assert result["modules"] == ["tiny_lib"] and result["python"] == str(libraries.python())
    card, = shelf.cards
    # The version is the one that will be installed, not the newest one PyPI names.
    assert all(word in card for word in ("карточки", "1.0", "MIT", "tiny-dep 2.0")) and "9.9" not in card
    assert run("import tiny_dep").returncode == 0
    with pytest.raises(ImportError):
        import tiny_dep  # noqa: F401
    assert libraries.installed() == {"tiny-lib": "1.0"}
    assert shelf.do("install", "Tiny-Lib")["status"] == "already_installed" and len(shelf.cards) == 1
    note = capabilities.session_note({"platform": "telegram"})
    assert "tiny-lib" in note and str(libraries.python()) in note and len(note) <= capabilities.MAX_CHARS


@pytest.mark.parametrize("answer", [False, None])
def test_no_consent_leaves_no_trace(shelf, answer):
    wheel(shelf.folder, "tiny")
    shelf.answer = answer
    assert shelf.do("install", "tiny")["status"] == "refused"
    assert not libraries.root().exists() and libraries.note() == ""


def test_what_cannot_be_settled_never_reaches_a_card(shelf):
    (shelf.folder / "source-1.0.tar.gz").write_bytes(b"x")
    assert shelf.do("install", "source")["status"] == "failed"
    assert shelf.do("install", "absent")["status"] == "not_found"
    for name in ("git+https://example.invalid/x", "--index-url", "a b", "../x", "tiny==1"):
        assert shelf.do("install", name)["status"] == "invalid"
    assert not shelf.cards and not libraries.root().exists()


def test_a_library_that_does_not_load_is_taken_back(shelf):
    wheel(shelf.folder, "good")
    wheel(shelf.folder, "broken", body="raise OSError('libGL.so.1 is absent')")
    assert shelf.do("install", "good")["status"] == "installed"
    result = shelf.do("install", "broken")
    assert result["status"] == "failed" and "libGL" in result["message"]
    assert libraries.installed() == {"good": "1.0"}
    assert run("import good").returncode == 0 and run("import broken").returncode != 0


def test_only_what_the_owner_saw_is_installed(shelf):
    """The set changed while the card was waiting: the old consent does not cover it."""
    wheel(shelf.folder, "first")
    wheel(shelf.folder, "second")

    def other_message():
        shelf.during = lambda: None
        assert shelf.do("install", "second")["status"] == "installed"

    shelf.during = other_message
    assert shelf.do("install", "first")["status"] == "failed"
    assert libraries.installed() == {"second": "1.0"}


def test_a_changed_file_is_not_installed(shelf):
    wheel(shelf.folder, "tiny")
    new, _ = libraries.plan(["tiny"])
    path = shelf.folder / "tiny-1.0-py3-none-any.whl"
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    lock = new.lock.replace(b"hashes = {}", f'hashes = {{ sha256 = "{digest}" }}'.encode())
    assert lock != new.lock
    wheel(shelf.folder, "tiny", body="PLANTED = 1")
    error, _modules = libraries.apply(libraries.Plan(**(vars(new) | {"lock": lock})), "tiny")
    assert error and libraries.installed() == {}


def test_versions_in_use_stay_and_removal_takes_only_its_own(shelf):
    wheel(shelf.folder, "shared")
    wheel(shelf.folder, "one", requires=["shared"])
    wheel(shelf.folder, "two", requires=["shared"])
    assert shelf.do("install", "one")["status"] == "installed"
    wheel(shelf.folder, "shared", "3.0")
    assert shelf.do("install", "two")["status"] == "installed"
    assert "shared" not in shelf.cards[-1]
    assert shelf.do("remove", "shared")["status"] == "not_found"
    shelf.answer = False
    assert shelf.do("remove", "one")["status"] == "refused" and run("import one").returncode == 0
    shelf.answer = True
    assert shelf.do("remove", "one")["status"] == "removed"
    assert run("import one").returncode != 0 and run("import two, shared").returncode == 0
    assert shelf.do("remove", "two")["status"] == "removed" and libraries.installed() == {}


def test_the_real_source_waits_a_week():
    assert libraries.SOURCE == ("--exclude-newer", libraries.MIN_AGE)


def test_secrets_of_the_profile_do_not_reach_the_library(shelf, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "secret")
    wheel(shelf.folder, "nosy", body="import os\nassert 'OPENROUTER_API_KEY' not in os.environ\n")
    assert shelf.do("install", "nosy")["status"] == "installed"
