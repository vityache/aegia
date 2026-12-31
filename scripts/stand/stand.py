#!/usr/bin/env python3
"""Run an isolated real Hermes gateway against the donor's fake Telegram API."""
from __future__ import annotations

import argparse
import json
import importlib.util
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
PORT = int(os.environ.get("AEGIA_STAND_PORT", "8787"))
OWNER = 4243
TOKEN = "4242:stand-only-not-a-real-token"
BUDGET_DENIAL = "Остатка дневного бюджета недостаточно"
BUDGET_MODEL = "deepseek/deepseek-v4.1-flash-1214"
PRICED_MODEL = "anthropic/claude-sonnet-5.6"


def call(port: int, path: str, body: dict | None = None):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=data,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.load(response)


def prepare(home: Path, port: int, *, pilot: bool = False) -> dict[str, str]:
    """Build an allowlisted environment; never read the owner's dotenv file."""
    home.mkdir(parents=True, exist_ok=True)
    config = {
        "model": {"provider": "custom", "default": "stand-model", "context_length": 131072,
                  "base_url": f"http://127.0.0.1:{port}/llm/v1"},
        "platforms": {"telegram": {"enabled": True, "extra": {
            "base_url": f"http://127.0.0.1:{port}/bot",
            "base_file_url": f"http://127.0.0.1:{port}/file/bot"}}},
        "platform_toolsets": {"telegram": ["terminal", "file"]},
        "plugins": {"enabled": ["aegia"]},
        "approvals": {"mode": "smart"},
        "security": {"approval": {"transport": "aegia", "transport_fallback": "builtin"}},
        "tools": {"lazy_discovery": True},
        "dashboard": {"warmup": False},
    }
    # Bundled backends are opt-out in Hermes even with plugins.enabled.
    # Disable unused categories explicitly, without importing their code.
    review_root = os.environ.get("AEGIA_HERMES_REVIEW_CHECKOUT")
    hermes = Path(review_root) if review_root else Path(importlib.util.find_spec("hermes_cli").origin).parent.parent
    categories = {"browser", "web", "image_gen", "video_gen", "dashboard_auth", "platforms", "delegation"}
    disabled = []
    for manifest in (hermes / "plugins").glob("*/*/plugin.yaml"):
        key = manifest.parent.relative_to(hermes / "plugins").as_posix()
        if key.split("/")[0] in categories and key != "platforms/telegram":
            disabled.append(key)
    config["plugins"]["disabled"] = sorted(disabled)
    config["display"] = {"language": "ru"}
    if pilot:
        config["model"]["provider"] = "openrouter"
        (home / "models_dev_cache.json").write_text(json.dumps({
            "openrouter": {"id": "openrouter", "models": {
                "stand-model": {"id": "stand-model", "cost": {"input": 1, "output": 2}},
            }},
        }))
        (home / "limits.yaml").write_text('limits:\n  enabled: true\n  per_day: "3"\n')
        (home / "hooks").mkdir()
        shutil.copytree(HERE.parents[1] / "hooks/aegia-online", home / "hooks/aegia-online")
    # JSON is valid YAML and avoids a second YAML dependency in the harness.
    (home / "config.yaml").write_text(json.dumps(config, indent=2) + "\n")
    relay = home / "relay-plugins.toml"
    relay.write_text("version = 1\n[plugins.policy.defaults]\nallowed = false\n")
    env = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "SYSTEMROOT") if k in os.environ}
    env.update({"HOME": str(home), "HERMES_HOME": str(home),
                "TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_ALLOWED_USERS": str(OWNER),
                "OPENAI_API_KEY": "stand-only", "OPENAI_BASE_URL": f"http://127.0.0.1:{port}/llm/v1",
                "HERMES_TELEGRAM_DISABLE_FALLBACK_IPS": "1",
                "HERMES_DISABLE_LAZY_INSTALLS": "1", "PYTHONDONTWRITEBYTECODE": "1",
                "HERMES_NEMO_RELAY_PLUGINS_TOML": str(relay)})
    if pilot:
        env["TELEGRAM_HOME_CHANNEL"] = str(OWNER)
        env["HERMES_GATEWAY_EXTERNAL_SUPERVISOR"] = "1"
        env["OPENROUTER_BASE_URL"] = config["model"]["base_url"]
        env["OPENROUTER_API_KEY"] = "stand-only-provider-receipt"
    return env


def stop(process: subprocess.Popen) -> None:
    """Reap only the exact child we started, including on startup failure."""
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=20)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def start_budget_adapter(home, port, env, log, timeout, *, listen_port=0):
    ready = home / "budget-adapter.ready"
    if ready.exists():
        ready.rename(home / f"budget-adapter-{time.monotonic_ns()}.ready")
    process = subprocess.Popen([
        sys.executable, str(HERE / "budget_adapter.py"), "--port", str(listen_port),
        "--upstream-port", str(port), "--ready", str(ready),
    ], env=env, cwd=home, stdout=log, stderr=subprocess.STDOUT)
    deadline = time.monotonic() + timeout
    while process.poll() is None and time.monotonic() < deadline:
        if ready.is_file() and (bound_port := ready.read_text().strip()).isdigit():
            return process, int(bound_port)
        time.sleep(0.05)
    stop(process)
    raise RuntimeError("Budget adapter did not start; inspect budget-adapter.log")


def wait_reply(port, since, timeout, gateway, expected=None):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        events = call(port, f"/ctl/events?since={since}")
        found = [e["text"] for e in events if e["dir"] == "out" and e.get("text")
                 and (expected is None or expected in e["text"])]
        if found:
            return found[-1]
        if gateway.poll() is not None:
            raise RuntimeError("Gateway exited while handling message")
        time.sleep(0.2)
    raise TimeoutError("No reply; inspect gateway.log")


def wait_idle(home, timeout, gateway):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            state = json.loads((home / "gateway_state.json").read_text())
        except (OSError, ValueError):
            state = {}
        if state.get("active_agents") == 0 and not state.get("active_work"):
            return
        if gateway.poll() is not None:
            break
        time.sleep(0.05)
    raise TimeoutError("Gateway did not finish its turn")


def run(output: Path, port: int = PORT, messages: list[str] | None = None, timeout: float = 60, *,
        measure_imports: bool = False, expected_reply: str | None = None, pilot: bool = False,
        budget: bool = False, budget_adapter: bool = False, priced: bool = False,
        configure=None, exercise=None, after_restart=None, budget_restart_reply: str = BUDGET_DENIAL,
        startup_reply: str = "снова на связи", restart_reply: str = "Шлюз успешно перезапущен") -> dict:
    if port in (8765, 8766):
        raise ValueError("Ports 8765 and 8766 belong to other processes")
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise ValueError("Use an empty output directory for each run")
    # A busy endpoint is an error; never replace or stop its owner.
    with socket.socket() as check:
        check.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        check.bind(("127.0.0.1", port))
    if messages is None:
        messages = (["Напиши одно короткое предложение о погоде.",
                     "Объясни, чего не хватает для второго ответа."] if budget_adapter
                    else ["/aegia route прочитай текст файла"])
    children = []
    logs = []
    replies = []
    with tempfile.TemporaryDirectory(prefix="aegia-stand-") as temporary:
        home = Path(temporary)
        env = prepare(home, port, pilot=pilot)
        if configure is not None:
            configure(home, env)
        review = os.environ.get("AEGIA_HERMES_REVIEW_CHECKOUT")
        if budget_adapter and (review or budget or not pilot):
            raise ValueError("The local budget adapter requires the stock pilot")
        if priced and not budget_adapter:
            raise ValueError("The priced route requires the local budget adapter")
        if budget:
            if not pilot or not review:
                raise ValueError("The budget scenario requires the isolated provider-policy checkout")
            config_path = home / "config.yaml"
            config = json.loads(config_path.read_text())
            config["plugins"]["require_provider_attempt_policy"] = True
            config["model"]["default"] = BUDGET_MODEL
            config["auxiliary"] = {"openrouter_model": BUDGET_MODEL, "title_generation": {
                "provider": "openrouter", "model": BUDGET_MODEL, "base_url": config["model"]["base_url"],
                "fallback_chain": [],
            }}
            config["fallback_providers"] = []
            config_path.write_text(json.dumps(config))
            (home / "limits.yaml").write_text('limits: {enabled: true, timezone: UTC, per_day: "3", on_limit: stop}\n')
            env["AEGIA_STAND_BUDGET"] = "1"
        if review:
            review = Path(review).resolve()
            if not (review / "gateway/run.py").is_file():
                raise ValueError("Not a Hermes review checkout")
            env["PYTHONPATH"] = str(review)
        snapshot = output / "modules.json"
        if measure_imports:
            env["AEGIA_IMPORT_SNAPSHOT"] = str(snapshot)
        try:
            if budget_adapter:
                (home / "limits.yaml").write_text('limits: {enabled: true, timezone: UTC, per_day: "3", on_limit: stop}\n')
                env["AEGIA_BUDGET_ADAPTER_KEY"] = env.pop("OPENROUTER_API_KEY")
                env.pop("OPENAI_API_KEY")
                env.pop("OPENAI_BASE_URL")
                if priced:
                    env["AEGIA_STAND_PRICED"] = "1"
                    env["AEGIA_BUDGET_SOURCE"] = "adapter"
                adapter_log = (output / "budget-adapter.log").open("w")
                logs.append(adapter_log)
                adapter, adapter_port = start_budget_adapter(home, port, env, adapter_log, timeout)
                children.append(adapter)
                config_path = home / "config.yaml"
                config = json.loads(config_path.read_text())
                url = f"http://127.0.0.1:{adapter_port}/llm/v1"
                name = PRICED_MODEL if priced else BUDGET_MODEL
                config["model"].update(default=name, base_url=url)
                config["providers"] = {"openrouter": {"base_url": url, "key_env": "AEGIA_BUDGET_ADAPTER_KEY"}}
                config["auxiliary"] = {"openrouter_model": name}
                for slot in ("vision", "title_generation"):
                    slot_url = url.replace("/llm/v1", f"/llm/task/{slot}/v1") if priced else url
                    config["auxiliary"][slot] = {"provider": "openrouter", "model": name,
                                                 "base_url": slot_url, "fallback_chain": []}
                config["auxiliary"]["title_generation"]["prefer_fast_model"] = False
                config["fallback_providers"] = []
                config_path.write_text(json.dumps(config))
                env["OPENROUTER_BASE_URL"] = url
                env["AEGIA_STAND_BUDGET_ADAPTER"] = "1"
                # Auto vision can resolve through the native pool instead of the model's base_url.
                subprocess.run([sys.executable, "-m", "hermes_cli.main", "auth", "add", "openrouter",
                                "--api-key", env["AEGIA_BUDGET_ADAPTER_KEY"]], env=env, cwd=home,
                               stdout=adapter_log, stderr=subprocess.STDOUT, check=True, timeout=timeout)
            for role, command in (
                ("api", [str(HERE / "fake_bot_api.py"), "--port", str(port),
                         "--run-dir", str(output / "telegram"), "--user-id", str(OWNER)]),
                ("gateway", [str(HERE / "run_gateway.py")]),
            ):
                log = (output / f"{role}.log").open("w")
                logs.append(log)
                process = subprocess.Popen([sys.executable, *command], env=env, cwd=home,
                                           stdout=log, stderr=subprocess.STDOUT)
                children.append(process)
                if role == "api":
                    deadline = time.monotonic() + timeout
                    while time.monotonic() < deadline:
                        if process.poll() is not None:
                            raise RuntimeError("Fake Bot API exited; inspect api.log")
                        try:
                            call(port, "/ctl/state")
                            break
                        except OSError:
                            time.sleep(0.2)
                    else:
                        raise TimeoutError("Fake Bot API did not start")
            pilot_result = {}
            if pilot:
                wait_reply(port, 0, timeout, children[-1], startup_reply)
            if exercise is not None:
                exercise(home, children[-1])
            for index, message in enumerate(messages):
                since = call(port, "/ctl/state")["seq"]
                call(port, "/ctl/message", {"text": message})
                expected = expected_reply
                if pilot:
                    if message.startswith("/spend"):
                        expected = "Расходы Эгиды"
                    elif message == "Проверь, что ответит модель при пустом балансе.":
                        expected = "Поставщик отклонил запрос"
                    elif (budget or budget_adapter) and index:
                        expected = BUDGET_DENIAL
                    else:
                        expected = "Проверка стенда завершена"
                replies.append(wait_reply(port, since, timeout, children[-1], expected))
                if pilot and message == "Проверь, что ответит модель при пустом балансе.":
                    wait_reply(port, since, timeout, children[-1], "Billing or credits exhausted")
                if pilot:
                    wait_idle(home, timeout, children[-1])
                if priced and index == 0:
                    # Leave less than the next reservation with a settled fixture debit.
                    subprocess.run([sys.executable, "-c", """
from decimal import Decimal
from aegia_plugin.core import limits, provider_gate, task_budget
ledger = task_budget.Ledger()
member = provider_gate.reserve_profile_attempt(ledger, limits.settings(), 'fixture', Decimal('2.985'), role='fixture')
ledger.settle(member, 'fixture', Decimal('2.985'))
"""], cwd=home, env=env, check=True, timeout=timeout)
            if pilot:
                for period in ("day", "month"):
                    cli = subprocess.run(
                        [sys.executable, "-m", "hermes_cli.main", "aegia", "spend", period],
                        cwd=home, env=env, capture_output=True, text=True, timeout=timeout, check=True,
                    )
                    pilot_result[period] = cli.stdout
                since = call(port, "/ctl/state")["seq"]
                call(port, "/ctl/message", {"text": "/restart"})
                if children[-1].wait(timeout=timeout) != 75:
                    raise RuntimeError("Gateway did not request restart from the stand supervisor")
                if budget_adapter:
                    stop(adapter)
                    adapter, _ = start_budget_adapter(home, port, env, adapter_log, timeout, listen_port=adapter_port)
                    children.append(adapter)
                restarted = subprocess.Popen(
                    [sys.executable, str(HERE / "run_gateway.py")], env=env, cwd=home,
                    stdout=logs[-1], stderr=subprocess.STDOUT,
                )
                children.append(restarted)
                wait_reply(port, since, timeout, restarted, restart_reply)
                check_since = call(port, "/ctl/state")["seq"]
                call(port, "/ctl/message", {"text": "/spend день"})
                wait_reply(port, check_since, timeout, restarted, "Расходы Эгиды")
                if after_restart is not None:
                    after_restart(home, port, restarted)
                if budget or budget_adapter:
                    check_since = call(port, "/ctl/state")["seq"]
                    call(port, "/ctl/message", {"text": "Повтори ответ для проверки бюджета."})
                    pilot_result["after_restart"] = wait_reply(
                        port, check_since, timeout, restarted, budget_restart_reply,
                    )
                pilot_result["notices"] = [e["text"] for e in call(port, "/ctl/events?since=0")
                                           if e["dir"] == "out" and e.get("text")]
            if measure_imports:
                wait_idle(home, timeout, children[-1])
                snapshot.with_suffix(".trigger").touch()
                deadline = time.monotonic() + timeout
                while not snapshot.exists():
                    if children[-1].poll() is not None or time.monotonic() >= deadline:
                        raise TimeoutError("No import snapshot from gateway")
                    time.sleep(0.05)
            (output / "config.json").write_text((home / "config.yaml").read_text())
        finally:
            for process in reversed(children):
                stop(process)
            for log in logs:
                log.close()
            ledger = home / "plugin-data" / "aegia" / "task-budgets.sqlite3"
            if (budget or budget_adapter) and ledger.is_file():
                with sqlite3.connect(ledger) as db:
                    attempts = db.execute("SELECT role, reserved, actual, status FROM attempts ORDER BY rowid").fetchall()
                (output / "budget-attempts.json").write_text(json.dumps(attempts, ensure_ascii=False))
    result = {"port": port, "replies": replies, "pids": [p.pid for p in children],
              "reaped": all(p.poll() is not None for p in children), "temporary_home_removed": not home.exists()}
    if pilot:
        result["pilot"] = pilot_result
    (output / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--message", action="append")
    parser.add_argument("--timeout", type=float, default=60)
    parser.add_argument("--budget-adapter", action="store_true")
    args = parser.parse_args()
    print(json.dumps(run(args.output.resolve(), args.port, args.message, args.timeout,
                         pilot=args.budget_adapter, budget_adapter=args.budget_adapter), ensure_ascii=False))


if __name__ == "__main__":
    main()
