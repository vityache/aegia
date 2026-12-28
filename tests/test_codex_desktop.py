"""Codex bridge behavior without opening any real thread or buying a completion."""

from contextlib import asynccontextmanager
from copy import deepcopy
from pathlib import Path
import asyncio

import pytest

from aegia_plugin.core.codex_desktop import Desktop
from aegia_plugin.core.executor_registry import Registry
from aegia_plugin.core.executors import Executors, safe_text
from aegia_plugin.core.codex_rpc import CodexUnavailable

OWNER = {'platform': 'telegram', 'chat_type': 'dm', 'chat_id': '321', 'user_id': '321'}


class Server:
    def __init__(self, path):
        self.calls = []
        self.threads = {name: {'id': name, 'name': name, 'cwd': str(path), 'source': 'appServer',
                              'status': {'type': 'idle'}, 'turns': []} for name in ('one', 'two')}
        self.threads['foreign'] = {**self.threads['one'], 'id': 'foreign', 'cwd': str(path.parent)}
        self.allowed = True
        self.lose = False

    @asynccontextmanager
    async def connect(self, _exe, _sock):
        yield self

    async def request(self, method, params):
        self.calls.append((method, deepcopy(params)))
        thread = self.threads.get(params.get('threadId'))
        if method == 'thread/list':
            # Deliberately return an extra project. The bridge must filter server responses.
            return {'data': list(self.threads.values())}
        if method == 'thread/read':
            return {'thread': deepcopy(thread)}
        if method == 'thread/resume':
            return {'thread': deepcopy(thread), 'modelProvider': 'openai'}
        if method == 'thread/start':
            created = {**self.threads['one'], 'id': 'new-id', 'name': 'created', 'turns': []}
            self.threads[created['id']] = created
            return {'thread': deepcopy(created)}
        if method == 'account/read':
            return {'account': {'type': 'chatgpt'}}
        if method == 'account/rateLimits/read':
            return {'ordinaryUsageAllowed': self.allowed, 'rateLimits': {'credits': {'hasCredits': False}}}
        if method == 'turn/start':
            turn = {'id': f'turn-{len(thread["turns"])}', 'status': 'inProgress', 'items': []}
            thread['turns'].append(turn)
            thread['status']['type'] = 'active'
            if self.lose:
                raise CodexUnavailable
            return {'turn': deepcopy(turn)}
        if method == 'turn/steer':
            assert params['expectedTurnId'] == thread['turns'][-1]['id']
            return {'turnId': params['expectedTurnId']}
        if method == 'turn/interrupt':
            assert params['turnId'] == thread['turns'][-1]['id']
            thread['turns'][-1]['status'] = 'interrupted'
            thread['status']['type'] = 'idle'
            return {}
        raise AssertionError(method)


@pytest.fixture
def bridge(tmp_path):
    project = tmp_path / 'work'
    project.mkdir()
    settings = {'owners': ['321'], 'codex': {'enabled': True, 'write_enabled': True,
                                            'projects': {'Проект': str(project)}, 'executable': '/bin/true'}}
    server = Server(project)
    db_path = tmp_path / 'bridge.sqlite3'
    registry = Registry({"codex-desktop": lambda _: Desktop(Path("/bin/true"), Path("/fixture"), server.connect)})
    desktop = Executors(lambda: settings, lambda *_: None, registry=registry, store_path=db_path)
    return desktop, settings, server, db_path


def test_choice_validates_binding_and_filters_project(bridge):
    desktop, settings, server, _ = bridge
    replies = iter(['choose', 'dialog-1'])
    options = []

    def ask(_question, choices):
        options.extend(c['value'] for c in choices)
        return next(replies)

    desktop.ask = ask
    desktop.command('', source=OWNER)
    assert desktop.store().binding('321').dialog == 'two'
    assert options[-3:] == ['dialog-0', 'dialog-1', 'project']
    before = len(server.calls)
    desktop.command('статус', source={**OWNER, 'chat_type': 'group'})
    desktop.command('статус', source={**OWNER, 'user_id': '322'})
    assert len(server.calls) == before
    assert not desktop.store().choose('321', 'codex-desktop', 'old', 'Проект', 'one', True, None)
    assert Path(settings['codex']['projects']['Проект']).is_dir()


def bind(desktop, dialog, executor="codex-desktop"):
    actor, entries = desktop.access(OWNER)
    entry = entries[executor]
    store = desktop.store()
    assert store.choose(actor, entry.key, entry.target("Проект"), "Проект", dialog, True, store.binding(actor))
    return entry, store.binding(actor)


@pytest.mark.asyncio
async def test_bound_dialog_steer_interrupt_budget_and_uncertain_restart(bridge):
    desktop, settings, server, db_path = bridge
    assert await desktop.direct(OWNER, "1", "Почему Codex медленный?", None) is None
    assert not server.calls
    entry, binding = bind(desktop, "one")

    async def act(update, verb, text="Проверь пример", controller=desktop):
        return await controller.act(OWNER, "321", entry, binding, update, verb, text)

    await act("2", "start")
    await act("2", "start")
    await act("3", "steer")
    assert server.threads["two"]["turns"] == []
    await act("4", "stop")
    await act("5", "start")
    assert [turn["status"] for turn in server.threads["one"]["turns"]] == ["interrupted", "inProgress"]
    await act("6", "stop")
    server.allowed = False
    await act("7", "start")
    assert len(server.threads["one"]["turns"]) == 2
    server.allowed, server.lose = True, True
    await act("8", "start")
    restarted = Executors(lambda: settings, lambda *_: None, registry=desktop.registry, store_path=db_path)
    server.threads["one"]["status"]["type"] = "idle"
    server.threads["one"]["turns"][-1]["status"] = "completed"
    await act("8", "start", controller=restarted)
    await act("9", "start", controller=restarted)
    assert len(server.threads["one"]["turns"]) == 3
    wire = [params for method, params in server.calls if method == "turn/start"]
    assert [value["threadId"] for value in wire] == ["one", "one", "one"]
    assert all("sandboxPolicy" not in value and "model" not in value for value in wire)


@pytest.mark.asyncio
async def test_new_dialog_and_same_result_claimed_once(bridge, monkeypatch):
    desktop, settings, server, _ = bridge
    entry, binding = bind(desktop, None)
    await desktop.act(OWNER, "321", entry, binding, "1", "new", "")
    binding = desktop.store().binding("321")
    assert binding.dialog == "new-id"
    await desktop.act(OWNER, "321", entry, binding, "2", "start", "Проверь пример")
    selected = server.threads["new-id"]
    selected["turns"][-1].update(status="completed", items=[{"type": "agentMessage", "text": "Готово"}])
    output = []

    async def deliver(text):
        output.append(text)

    async def no_wait(_):
        return None

    monkeypatch.setattr("asyncio.sleep", no_wait)
    for _ in range(2):
        await desktop.watch_turns(OWNER, "321", entry, binding, deliver)
    assert len(output) == 1
    assert not desktop.store().pending("321", binding)
    assert safe_text("MEDIA: /home/alice/private\nAPI_KEY=example\nГотово", 120).endswith("Готово")
    assert "example" not in safe_text("API_KEY=example", 120)


@pytest.mark.asyncio
async def test_user_confirmation_is_single_use_and_bound_to_the_selected_dialog(bridge):
    desktop, _, server, _ = bridge
    entry, binding = bind(desktop, "one")
    await desktop.prepare(OWNER, "321", entry, binding, "start", "Проверь пример", "101")
    stale = next(iter(desktop.drafts))
    entry, binding = bind(desktop, "two")
    await asyncio.to_thread(desktop.command, f"confirm {stale}", source=OWNER)
    assert not server.threads["one"]["turns"] and not server.threads["two"]["turns"]

    await desktop.prepare(OWNER, "321", entry, binding, "start", "Проверь пример", "102")
    ready = next(reversed(desktop.drafts))
    await asyncio.to_thread(desktop.command, f"confirm {ready}", source={**OWNER, "chat_type": "group"})
    assert not server.threads["two"]["turns"]
    for _ in range(2):
        await asyncio.to_thread(desktop.command, f"confirm {ready}", source=OWNER)
    assert not server.threads["one"]["turns"] and len(server.threads["two"]["turns"]) == 1


def test_native_telegram_menu_and_result_on_unix_proxy(tmp_path):
    import json
    import socketserver
    import sys
    import tempfile
    import threading
    import time

    from test_stand import stand

    project = tmp_path / 'project'
    project.mkdir()
    model = Server(project)

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            import asyncio
            for line in self.rfile:
                request = json.loads(line)
                if 'id' not in request:
                    continue
                if request['method'] == 'initialize':
                    result = {'userAgent': 'isolated fixture'}
                else:
                    result = asyncio.run(model.request(request['method'], request['params']))
                self.wfile.write(json.dumps({'id': request['id'], 'result': result}).encode() + b'\n')

    proxy = tmp_path / 'fixture-proxy'
    proxy.write_text(f'#!{sys.executable}\n' + '''import sys, socket, threading
with socket.socket(socket.AF_UNIX) as s:
    s.connect(sys.argv[-1])
    def forward():
        for line in sys.stdin.buffer:
            s.sendall(line)
    threading.Thread(target=forward, daemon=True).start()
    for line in s.makefile('rb'):
        sys.stdout.buffer.write(line)
        sys.stdout.buffer.flush()
''')
    proxy.chmod(0o700)

    def configure(home, env):
        env['AEGIA_STAND_EXECUTOR_TOOLS'] = '1'
        (home / 'limits.yaml').write_text('limits: {enabled: true, timezone: UTC, per_day: "3", on_limit: stop}\n')
        cfg = home / 'config.yaml'
        data = json.loads(cfg.read_text())
        data['plugins']['entries'] = {'aegia': {'settings': {'pilot': {
            'owners': [stand.OWNER], 'calendar_transport': True, 'codex': {
                'enabled': True, 'write_enabled': True, 'projects': {'Проект': str(project)},
                'executable': str(proxy), 'socket': str(sock),
            },
        }}}}
        data['display'] = {'language': 'ru'}
        data['platform_toolsets']['telegram'].append('aegia_executors')
        data['tools']['tool_search'] = {'enabled': 'off'}
        cfg.write_text(json.dumps(data))

    def exercise(home, gateway):
        from decimal import Decimal
        from aegia_plugin.core import limits, provider_gate, task_budget
        from hermes_constants import reset_hermes_home_override, set_hermes_home_override

        def events(since):
            return stand.call(stand.PORT, f'/ctl/events?since={since}')

        def seq():
            return stand.call(stand.PORT, '/ctl/state')['seq']

        def await_event(since, condition):
            end = time.monotonic() + 30
            while time.monotonic() < end and gateway.poll() is None:
                for event in events(since):
                    if condition(event):
                        return event
                time.sleep(.05)
            pytest.fail('Expected Telegram event not observed')

        def send(message, expected):
            since = seq()
            receipt = stand.call(stand.PORT, '/ctl/message', {'text': message})
            answer = await_event(since, lambda e: e['dir'] == 'out' and expected in e.get('text', ''))
            return since, receipt, answer

        for wording in (
            'Дай посмотреть, какие беседы открыты у моего помощника по коду.',
            'Какие обсуждения сохранились в настольном исполнителе?',
        ):
            stand.call(stand.PORT, '/ctl/model-choices', [
                {'name': 'aegia_executor', 'args': {'operation': 'list', 'executor': 'codex-desktop'}},
                {'text': 'Список отправлен в этот чат.'},
            ])
            before, _, _ = send(wording, 'Диалоги')
            stand.wait_idle(home, 25, gateway)
            evidence = [e for e in events(before) if e['dir'] == 'model_evidence']
            assert 'aegia_executor' in evidence[0]['tools']
            assert any('Plugin Context: aegia.executors' in str(m['content']) for m in evidence[0]['messages']
                       if m['role'] == 'system')
            assert [name for e in evidence for name in e['chosen']] == ['aegia_executor']
            receipts = [str(m['content']) for e in evidence for m in e['messages'] if m['role'] == 'tool']
            assert receipts and all('foreign' not in value and 'two' not in value for value in receipts)
        methods_before = len(model.calls)
        stand.call(stand.PORT, '/ctl/model-choices', [{'text': 'Уточните действие и диалог.'}])
        send('И что с этим теперь?', 'Уточните действие')
        stand.wait_idle(home, 25, gateway)
        assert len(model.calls) == methods_before

        token = set_hermes_home_override(home)
        try:
            ledger = task_budget.Ledger()
            member = provider_gate.reserve_profile_attempt(ledger, limits.settings(), 'old', Decimal('.2'), role='main')
            ledger.settle(member, 'old', None)
        finally:
            reset_hermes_home_override(token)

        start, _, _ = send('Скажи, что умеешь', 'неопределённые списания')
        send('/spend день', 'Расходы Эгиды')
        since = seq()
        stand.call(stand.PORT, '/ctl/message', {'text': '/codex'})
        menu = await_event(since, lambda e: e.get('buttons') and 'Выбрать проект' in e.get('text', ''))
        stand.call(stand.PORT, '/ctl/press', {'message_id': menu['message_id'], 'label': '1'})
        selection = await_event(menu['seq'], lambda e: e.get('buttons') and 'two' in e.get('text', ''))
        assert 'foreign' not in selection['text']
        stand.call(stand.PORT, '/ctl/press', {'message_id': selection['message_id'], 'label': '2'})
        summary = await_event(selection['seq'], lambda e: 'Диалог two' in e.get('text', ''))
        import re
        code = re.search(r'> ([a-f0-9]{12}) текст', summary['text'].replace(chr(92), '')).group(1)
        since, update, _ = send(f'> {code} Проверь этот учебный пример', 'Codex Desktop принял поручение')
        stand.call(stand.PORT, '/ctl/replay', {'message_id': update['message_id']})
        model.threads['two']['turns'][0].update(status='completed', items=[{'type': 'agentMessage', 'text': 'Итог готов'}])
        await_event(since, lambda e: 'Итог готов' in e.get('text', ''))
        send('/codex выход', 'Режим исполнителя выключен')
        after = events(start)
        assert sum('Итог готов' in e.get('text', '') for e in after if e['dir'] == 'out') == 1
        assert not [e for e in after if e['dir'] == 'model']
        assert [p['threadId'] for method, p in model.calls if method == 'turn/start'] == ['two']

    with tempfile.TemporaryDirectory(prefix='aegia-codex-stand-') as short:
        sock = Path(short) / 'fixture.sock'
        with socketserver.ThreadingUnixStreamServer(str(sock), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                stand.run(tmp_path / 'run', messages=[], configure=configure, exercise=exercise,
                          timeout=60, pilot=True, budget_adapter=True, priced=True,
                          budget_restart_reply='неопределённые списания')
            finally:
                server.shutdown()
                thread.join(timeout=3)
