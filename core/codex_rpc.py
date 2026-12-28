"""Bounded JSON-RPC over the installed Codex CLI's local socket proxy."""

import asyncio
from contextlib import asynccontextmanager, suppress
import json
from pathlib import Path
import os
import stat

from .. import __version__
from .executor_contract import Refused as CodexRejected, Unavailable as CodexUnavailable


AUTH_OPTIONS = ('-c', 'forced_login_method="chatgpt"', '-c', 'model_provider="openai"')


def environment():
    return {key: os.environ[key] for key in ("HOME", "PATH", "LANG", "XDG_RUNTIME_DIR") if key in os.environ}


class Client:
    def __init__(self, process):
        self.process = process
        self.sequence = 0
        self.on_event = None

    @classmethod
    @asynccontextmanager
    async def connect(cls, executable: Path, socket: Path):
        try:
            info = socket.stat()
            if not stat.S_ISSOCK(info.st_mode) or info.st_uid != getattr(os, "getuid", lambda: info.st_uid)():
                raise CodexUnavailable
        except OSError:
            raise CodexUnavailable from None
        async with cls._process(executable, ('app-server', 'proxy', '--sock', str(socket))) as client:
            yield client

    @classmethod
    @asynccontextmanager
    async def subscription(cls, executable, cwd, codex_home):
        args = (*AUTH_OPTIONS, '-c', 'mcp_servers={}', '-c', 'features.plugins=false',
                'app-server', '--listen', 'stdio://')
        async with cls._process(executable, args, cwd=cwd,
                                env=dict(environment(), CODEX_HOME=str(codex_home))) as client:
            yield client

    @classmethod
    @asynccontextmanager
    async def _process(cls, executable, args, cwd=None, env=None):
        try:
            process = await asyncio.create_subprocess_exec(
                str(executable), *args, cwd=cwd, env=environment() if env is None else env,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, limit=8 * 1024 * 1024,
            )
        except OSError:
            raise CodexUnavailable from None
        client = cls(process)
        try:
            await client.request('initialize', {"clientInfo": {"name": "aegia", "version": __version__},
                                                "capabilities": {"experimentalApi": True}})
            await client.send({"method": "initialized"})
            yield client
        finally:
            # Only the child this connection created is terminated.
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.terminate()
            await process.wait()

    async def send(self, message):
        try:
            self.process.stdin.write(json.dumps(message, ensure_ascii=False).encode() + b'\n')
            await asyncio.wait_for(self.process.stdin.drain(), 2)
        except (OSError, TimeoutError):
            raise CodexUnavailable from None

    async def receive(self):
        try:
            data = await self.process.stdout.readline()
            value = json.loads(data)
        except (OSError, ValueError):
            raise CodexUnavailable from None
        if not isinstance(value, dict):
            raise CodexUnavailable
        return value

    async def request(self, method, params):
        self.sequence += 1
        ident = self.sequence
        try:
            async with asyncio.timeout(4):
                await self.send({"method": method, "id": ident, "params": params})
                while True:
                    value = await self.receive()
                    if 'method' in value:
                        if self.on_event:
                            self.on_event(value)
                        # Approval requests are owned by Desktop. Never send an approval response.
                        continue
                    if value.get('id') == ident:
                        if 'error' in value:
                            raise CodexRejected
                        result = value.get('result')
                        if not isinstance(result, dict):
                            raise CodexUnavailable
                        return result
        except TimeoutError:
            raise CodexUnavailable from None
