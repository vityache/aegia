"""Adapter for the existing Codex Desktop app-server control socket."""

from contextlib import asynccontextmanager
from pathlib import Path
import os

from .codex_rpc import Client
from .executor_contract import Dialog, Refused, Turn, Unavailable, checked_id


class Desktop:
    label = "Codex Desktop"
    capabilities = frozenset({"list", "status", "new", "start", "steer", "stop"})

    def __init__(self, executable: Path, socket: Path, connect=Client.connect):
        self.executable = executable
        self.socket = socket
        self.connect = connect

    @classmethod
    def from_config(cls, node):
        executable = Path(node.get("executable", str(Path.home() / ".local/bin/codex")))
        socket = Path(node.get("socket", str(Path.home() / ".codex/app-server-control/app-server-control.sock")))
        if not (executable.is_absolute() and socket.is_absolute() and os.access(executable, os.X_OK)):
            raise Unavailable
        return cls(executable, socket)

    @asynccontextmanager
    async def open(self):
        async with self.connect(self.executable, self.socket) as rpc:
            yield Session(rpc)


def parse_dialog(row, project):
    try:
        if row.get("source") not in ("appServer", "vscode"):
            raise Refused
        cwd = Path(row["cwd"])
        if not cwd.is_absolute() or cwd.resolve(strict=True) != project:
            raise Refused
        status = row.get("status") or {}
        state = ("approval" if "waitingOnApproval" in (status.get("activeFlags") or [])
                 else {"active": "running", "idle": "idle", "notLoaded": "unloaded",
                       "systemError": "failed"}.get(status.get("type"), "unknown"))
        turns = []
        for turn in row.get("turns") or []:
            turn_state = {"inProgress": "running", "completed": "completed", "interrupted": "interrupted",
                          "failed": "failed"}.get(turn.get("status"), "unknown")
            result = ""
            if turn_state == "completed":
                result = next((item.get("text") for item in reversed(turn.get("items") or [])
                               if item.get("type") == "agentMessage" and item.get("phase") != "commentary"), "")
            turns.append(Turn(checked_id(turn.get("id")), turn_state, result))
        return Dialog(checked_id(row.get("id")), project, row.get("name") or "", state, tuple(turns))
    except (AttributeError, OSError, TypeError, KeyError, ValueError):
        raise Refused from None


def message(text, request_id):
    return {"input": [{"type": "text", "text": text, "text_elements": []}], "clientUserMessageId": request_id}


class Session:
    def __init__(self, rpc):
        self.rpc = rpc

    async def _list(self, project, dialog=None):
        params = {"cwd": str(project), "limit": 12, "archived": False, "currentAccountOnly": True,
                  "sourceKinds": ["appServer", "vscode"]}
        if dialog is not None:
            params["includedThreadIds"] = [checked_id(dialog)]
        response = await self.rpc.request("thread/list", params)
        rows = []
        for row in response.get("data", []):
            try:
                entry = parse_dialog(row, project)
            except (Refused, Unavailable):
                continue
            if dialog is None or entry.id == dialog:
                rows.append(entry)
        return rows

    async def list(self, project):
        return await self._list(project)

    async def read(self, project, dialog):
        if not await self._list(project, dialog):
            raise Refused
        response = await self.rpc.request("thread/read", {"threadId": dialog, "includeTurns": True})
        current = parse_dialog(response.get("thread") or {}, project)
        if current.id != dialog:
            raise Refused
        return current

    async def allowance(self):
        account = (await self.rpc.request("account/read", {"refreshToken": False})).get("account") or {}
        if account.get("type") != "chatgpt":
            return False, "account_unknown"
        limits = await self.rpc.request("account/rateLimits/read", {})
        allowed = limits.get("ordinaryUsageAllowed")
        credits = (limits.get("rateLimits") or {}).get("credits") or {}
        if allowed is True and credits.get("hasCredits") is False and credits.get("unlimited") is not True:
            return True, "quota_available"
        return False, "quota_exhausted" if allowed is False else "quota_unknown"

    async def prepare_start(self, project, dialog):
        response = await self.rpc.request("thread/resume", {"threadId": dialog, "excludeTurns": True})
        resumed = parse_dialog(response.get("thread") or {}, project)
        if (resumed.id != dialog or resumed.state != "idle" or response.get("modelProvider") != "openai"
                or response.get("serviceTier") not in (None, "default")):
            raise Refused("resume_refused")

    async def create(self, project):
        result = await self.rpc.request("thread/start", {"cwd": str(project)})
        return parse_dialog(result.get("thread") or {}, project)

    async def start(self, dialog, text, request_id):
        result = await self.rpc.request("turn/start", {"threadId": dialog, **message(text, request_id)})
        return checked_id((result.get("turn") or {}).get("id"))

    async def steer(self, dialog, turn, text, request_id):
        result = await self.rpc.request("turn/steer", {
            "threadId": dialog, "expectedTurnId": turn, **message(text, request_id)})
        if result.get("turnId") != turn:
            raise Unavailable

    async def stop(self, dialog, turn):
        await self.rpc.request("turn/interrupt", {"threadId": dialog, "turnId": turn})
