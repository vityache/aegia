"""Cross-adapter contract checks without installing or contacting a second executor."""

import asyncio
from contextlib import asynccontextmanager

import pytest

from aegia_plugin.core.executor_contract import Dialog
from aegia_plugin.core.executor_registry import Registry
from aegia_plugin.core.executor_tools import ExecutorTools, Ingress
from aegia_plugin.core.executors import Executors

OWNER = {"platform": "telegram", "chat_type": "dm", "chat_id": "321", "user_id": "321"}


class ReaderDouble:
    label = "Тестовый исполнитель для просмотра"
    capabilities = frozenset({"list", "status"})

    def __init__(self):
        self.opened = 0

    @asynccontextmanager
    async def open(self):
        self.opened += 1
        yield self

    async def list(self, project):
        return [Dialog("same-id", project, "Учебная сессия")]

    async def read(self, project, dialog):
        return Dialog(dialog, project, "Учебная сессия", "idle")

    async def allowance(self):
        return False, "quota_unknown"


@pytest.mark.asyncio
async def test_second_executor_different_capabilities_and_no_implicit_substitution(tmp_path):
    first, second = ReaderDouble(), ReaderDouble()
    first.label = "Другой тестовый исполнитель"
    first.capabilities = first.capabilities | {"start", "steer"}
    nodes = {
        key: {"enabled": True, "write_enabled": True, "projects": {"Проект": str(tmp_path)}}
        for key in ("first", "reader-double")
    }
    settings = {"owners": ["321"], "executors": nodes}
    registry = Registry({"first": lambda _: first, "reader-double": lambda _: second})
    bridge = Executors(lambda: settings, lambda *_: None, registry=registry, store_path=tmp_path / "bridge.sqlite")
    tools = ExecutorTools(bridge, None, None)
    sent = []

    async def deliver(text):
        sent.append(text)
        return True

    ingress = Ingress(asyncio.get_running_loop(), deliver)

    async def run(operation, **args):
        return await tools.execute({"operation": operation, **args}, OWNER, ingress, "101")

    assert {(e["id"], tuple(e["operations"])) for e in (await run("capabilities"))["executors"]} == {
        ("first", ("list", "start", "status", "steer")), ("reader-double", ("list", "status")),
    }
    assert (await run("status"))["status"] == "choose_executor"
    assert (await run("list"))["status"] == "choose_executor"
    assert not sent and not first.opened and not second.opened
    assert (await run("list", executor="reader-double"))["status"] == "delivered"
    assert first.opened == 0 and second.opened == 1 and len(sent) == 1
    entry = registry.entries(settings)["reader-double"]
    assert bridge.store().choose("321", entry.key, entry.target("Проект"), "Проект", "same-id", True, None)
    assert (await run("status", executor="first"))["status"] == "choose_executor"
    assert first.opened == 0
    assert (await run("status", executor="reader-double"))["status"] == "delivered"
    assert (await run("steer", executor="reader-double", text="Верни только итог"))["status"] == "unsupported"
    assert (await tools.execute({"operation": "list", "executor": "reader-double"},
                                {**OWNER, "chat_type": "group"}, ingress, "102"))["status"] == "unavailable"
    nodes["reader-double"]["enabled"] = False
    assert (await run("status"))["status"] == "choose_executor"
    assert first.opened == 0


@pytest.mark.asyncio
async def test_project_files_use_only_the_exact_owner_request_and_allowed_destination(tmp_path):
    class FilesDouble(ReaderDouble):
        label = "Исполнитель файлов"
        project_tasks = True
        capabilities = ReaderDouble.capabilities | {"start", "new"}

        async def create(self, project):
            return Dialog("new-dialog", project, "Новый диалог", "idle")

        async def allowance(self):
            return True, "quota_available"

        async def prepare_start(self, project, dialog):
            assert project == tmp_path and dialog == "new-dialog"

        async def start(self, dialog, text, request_id):
            self.instructions.append(text)
            return "turn"

    adapter = FilesDouble()
    adapter.instructions = []
    settings = {"owners": ["321"], "executors": {"files": {
        "enabled": True, "write_enabled": True, "projects": {"Лаборатория": str(tmp_path)},
    }}}
    bridge = Executors(lambda: settings, lambda *_: None, registry=Registry({"files": lambda _: adapter}),
                       store_path=tmp_path / "bridge.sqlite")
    tools = ExecutorTools(bridge, None, None)

    async def deliver(_):
        return True

    request = "Пусть Исполнитель файлов подготовит памятку в проекте Лаборатория."
    operation = {"operation": "start", "executor": "files", "project": "Лаборатория", "workspace": "new",
                 "text": "Propagated text from the model"}
    ingress = Ingress(asyncio.get_running_loop(), deliver, request)
    unaddressed = Ingress(asyncio.get_running_loop(), deliver, "Подготовь памятку.")
    assert (await tools.execute(operation, OWNER, unaddressed, "100"))["status"] == "choose_executor"
    assert not adapter.instructions
    assert (await tools.execute(operation, OWNER, ingress, "101"))["status"] == "delivered"
    binding = bridge.store().binding("321")
    assert binding.dialog == "new-dialog"
    assert (await tools.execute(operation, OWNER, ingress, "101"))["status"] == "delivered"
    assert adapter.instructions == [request]
    assert bridge.store().deferred("321", binding) == ("100", "Подготовь памятку.")
    entry = bridge.registry.entries(settings)["files"]
    nested = tmp_path / "материалы"
    nested.mkdir()
    (tmp_path / "outside").symlink_to(tmp_path.parent, target_is_directory=True)
    assert entry.cwd("Лаборатория/материалы") == nested
    assert entry.target("Лаборатория/материалы") != entry.target("Лаборатория")
    assert entry.cwd("Лаборатория/..") is None
    assert entry.cwd("Лаборатория/outside") is None
    assert entry.cwd("Лаборатория//tmp") is None
    for task in tuple(bridge.watchers.values()):
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
