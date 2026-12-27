"""A subscription-only Codex CLI adapter for generating new project files."""

import asyncio
from contextlib import asynccontextmanager, suppress
import json
import logging
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from uuid import uuid4

from . import executor_artifacts
from .codex_desktop import Session as CodexSession
from .codex_rpc import AUTH_OPTIONS, Client, environment
from .executor_contract import Dialog, Refused, Turn, Unavailable

log = logging.getLogger(__name__)
IDENT = re.compile(r"[a-f0-9]{32}")
RUNNER = uuid4().hex
TASKS = set()


def _directory(path):
    if not path.is_dir() or path.is_symlink() or path.resolve(strict=True) != path:
        raise Refused
    return path


def _save(path, value):
    staging = path.with_suffix(".pending")
    with staging.open("x", encoding="utf-8") as file:
        json.dump(value, file, ensure_ascii=False)
    staging.replace(path)


class CLI:
    label = "Codex CLI"
    capabilities = frozenset({"list", "status", "new", "start"})
    project_tasks = True

    def __init__(self, executable, converter, codex_home):
        self.executable = executable
        self.converter = converter
        self.codex_home = codex_home

    @classmethod
    def from_config(cls, node):
        executable = Path(node.get("executable", str(Path.home() / ".local/bin/codex")))
        codex_home = Path(node.get("codex_home", str(Path.home() / ".codex")))
        converter = Path("/usr/bin/libreoffice")
        if (not executable.is_absolute() or executable.name != "codex" or not os.access(executable, os.X_OK)
                or not codex_home.is_absolute() or not codex_home.is_dir()):
            raise Unavailable
        return cls(executable, str(converter) if os.access(converter, os.X_OK) else None, codex_home)

    @asynccontextmanager
    async def open(self):
        yield Session(self)


class Session:
    def __init__(self, adapter):
        self.adapter = adapter
        self.selected = None

    @staticmethod
    def root(project):
        return _directory(project) / ".aegia-results"

    @classmethod
    def dialog_path(cls, project, dialog):
        if not IDENT.fullmatch(dialog):
            raise Refused
        return _directory(_directory(cls.root(project)) / dialog)

    async def list(self, project):
        root = self.root(project)
        if not root.exists():
            return []
        dialogs = sorted((p.name for p in _directory(root).iterdir() if IDENT.fullmatch(p.name)), reverse=True)
        return [await self.read(project, name) for name in dialogs[:12]]

    async def read(self, project, dialog):
        directory = self.dialog_path(project, dialog)
        turns = []
        for state_file in sorted(directory.glob("*.json"), key=lambda p: p.stat().st_mtime):
            if not IDENT.fullmatch(state_file.stem) or state_file.is_symlink() or state_file.stat().st_size > 64_000:
                continue
            row = json.loads(state_file.read_text(encoding="utf-8"))
            state = row["state"]
            if state == "running" and row["runner"] != RUNNER:
                state = "interrupted"
            files = ()
            if state == "completed":
                output = _directory(directory / state_file.stem)
                files = tuple(output / name for name in row["files"] if executor_artifacts.NAME.fullmatch(name)
                              and Path(name).suffix.lower() in executor_artifacts.FORMATS
                              and (output / name).is_file() and not (output / name).is_symlink())
            turns.append(Turn(state_file.stem, state, row.get("summary", ""), files))
        return Dialog(dialog, project, "Файлы проекта", "running" if any(t.state == "running" for t in turns) else "idle",
                      tuple(turns))

    async def allowance(self):
        with TemporaryDirectory(prefix="aegia-codex-subscription-") as cwd:
            async with Client.subscription(self.adapter.executable, cwd, self.adapter.codex_home) as rpc:
                return await CodexSession(rpc).allowance()

    async def create(self, project):
        root = self.root(project)
        root.mkdir(mode=0o700, exist_ok=True)
        dialog = uuid4().hex
        (_directory(root) / dialog).mkdir(mode=0o700)
        return await self.read(project, dialog)

    async def prepare_start(self, project, dialog):
        if TASKS:
            raise Refused("executor_busy")
        self.selected = (dialog, self.dialog_path(project, dialog))

    async def start(self, dialog, text, request_id):
        if self.selected is None or self.selected[0] != dialog:
            raise Refused
        directory = self.selected[1]
        turn = request_id.replace("-", "")
        if not IDENT.fullmatch(turn) or TASKS:
            raise Refused
        state_file = directory / (turn + ".json")
        with state_file.open("x", encoding="utf-8") as file:
            json.dump({"state": "running", "runner": RUNNER}, file)
        task = asyncio.create_task(self.run(text, directory / turn, state_file))
        TASKS.add(task)
        task.add_done_callback(TASKS.discard)
        return turn

    async def run(self, text, output, state_file):
        state = "failed"
        result = {}
        try:
            with TemporaryDirectory(prefix="aegia-codex-job-") as temporary:
                stage = Path(temporary)
                schema = stage / "schema.json"
                schema.write_text(json.dumps(executor_artifacts.SCHEMA), encoding="utf-8")
                response = stage / "response.json"
                process = await asyncio.create_subprocess_exec(
                    str(self.adapter.executable), *AUTH_OPTIONS, "--ask-for-approval", "never",
                    "exec", "--ephemeral", "--ignore-user-config", "--ignore-rules",
                    "--disable", "shell_tool", "--disable", "plugins",
                    "-c", 'service_tier="default"', "-c", 'web_search="disabled"', "-c", "mcp_servers={}",
                    "--sandbox", "read-only", "--skip-git-repo-check",
                    "--output-schema", str(schema), "-o", str(response), "-",
                    cwd=stage, env=dict(environment(), CODEX_HOME=str(self.adapter.codex_home)),
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                )
                try:
                    instruction = executor_artifacts.GUIDANCE + "\n\nUser request:\n" + text
                    await asyncio.wait_for(process.communicate(instruction.encode()), timeout=150)
                finally:
                    if process.returncode is None:
                        with suppress(ProcessLookupError):
                            process.kill()
                        await process.wait()
                if process.returncode or response.stat().st_size > 600_000:
                    raise ValueError("Codex did not produce bounded structured output")
                summary, names = await asyncio.to_thread(
                    executor_artifacts.materialize, response.read_bytes(), output, stage, self.adapter.converter,
                )
                result = {"summary": summary, "files": names}
                state = "completed"
        except asyncio.CancelledError:
            state = "interrupted"
            raise
        except (OSError, ValueError, TimeoutError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            log.warning("Codex CLI file job failed: %s", type(exc).__name__)
        finally:
            _save(state_file, {"state": state, "runner": RUNNER, **result})
