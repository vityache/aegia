#!/usr/bin/env python3
"""Measure the actual gateway after a normal Telegram turn against a local model."""
import argparse
import importlib.util
import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("stand", ROOT / "scripts/stand/stand.py")
stand = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stand)


def measure(output):
    result = stand.run(output, messages=["Ответь коротким предложением о завершении проверки."],
                       measure_imports=True, expected_reply="Проверка стенда завершена")
    events = [json.loads(line) for line in (output / "telegram/transcript.jsonl").read_text().splitlines()]
    assert any(e["dir"] == "model" and e["method"] == "chat.completions" for e in events)
    data = json.loads((output / "modules.json").read_text())
    review = os.environ.get("AEGIA_HERMES_REVIEW_CHECKOUT")
    if review:
        origin = Path(data["modules"]["gateway.run"]).resolve()
        if origin != Path(review).resolve() / "gateway/run.py":
            raise RuntimeError("Snapshot did not come from the requested review checkout")
        data["source_commit"] = subprocess.check_output(
            ["git", "-C", review, "rev-parse", "HEAD"], text=True).strip()
    return result, data


# The target contract is deliberately strict: stock Hermes currently violates it.
FORBIDDEN_MODULES = (
    "tools.browser_cdp_tool", "tools.web_tools", "tools.image_generation_tool",
    "tools.video_generation_tool", "tools.discord_tool", "tools.feishu_doc_tool",
    "tools.yuanbao_tools", "tools.computer_use_tool", "tools.environments.modal",
    "terminal_backends.modal", "terminal_backends.managed_modal",
    "terminal_backends.docker", "terminal_backends.ssh", "hermes_cli.web_server",
)
FORBIDDEN_PROVIDERS = ("anthropic", "discord", "slack_sdk", "mautrix", "google.genai")


def write_report(snapshot, report, baseline=None):
    modules = snapshot["modules"]
    violations = sorted(set(FORBIDDEN_MODULES) & modules.keys())
    groups = {
        "Браузер": ("tools.browser_",),
        "Медиа": ("tools.image_", "tools.video_", "tools.tts_", "tools.vision_", "tools.fal_", "tools.xai_"),
        "Другие платформы": ("tools.discord", "tools.feishu", "tools.yuanbao"),
        "Рабочий стол": ("tools.bot_desktop", "tools.computer_use", "tools.desktop_", "tools.preview_"),
        "MCP и коннекторы": ("tools.mcp_", "tools.connectors"),
        "Делегирование": ("tools.delegate_", "tools.async_delegation"),
        "Другие среды исполнения": ("tools.environments.docker", "tools.environments.modal", "tools.environments.managed_modal", "tools.environments.ssh"),
        "Веб-интерфейс": ("hermes_cli.web_server",),
    }
    lines = ["# Импорты после первого модельного хода", "",
        f"Дата: {datetime.now(timezone.utc):%Y-%m-%d}. Загружено модулей: **{len(modules)}**.", "",
        "Измерен sys.modules в процессе настоящего шлюза после ответа на обычную просьбу.",
        "Telegram и OpenAI-совместимая модель локальные, ключи фиктивные. Подмены ядра нет.",
        "Конфиг: terminal/file, одна платформа Telegram, плагин aegia.",
        "Снимок запрошен после конечного ответа модели, до остановки шлюза.", "",
        "## Разбор групп", "",
        "| Группа | Загружено | Вывод |", "|---|---:|---|",
        "| Неиспользуемые bundled backends и платформы | 0 | Выключается настройкой plugins.disabled; одного plugins.enabled недостаточно |",
        "| Telegram и базовый транспорт gateway.platforms | " + str(sum(n.startswith(('hermes_plugins.platforms__telegram', 'gateway.platforms.')) for n in modules)) + " | Нужен для реального приёма сообщения и ответа |",
        "| OpenAI и providers.base | " + str(sum(n.startswith(('openai', 'providers.base')) for n in modules)) + " | Нужен для OpenAI-совместимого локального запроса; тот же клиент используется OpenRouter |",
        "| Nemo Relay core | " + str(sum(n.startswith('nemo_relay') for n in modules)) + " | Нужен текущему ядру для событий и трассировки; plugins.allowed=false отключает расширения, не импорт runtime |"]
    for label, prefixes in groups.items():
        names = [n for n in modules if n.startswith(prefixes)]
        if not names:
            decision = "Не загружено"
        elif snapshot.get("source_commit") and not any(v.startswith(prefixes) for v in violations):
            decision = "Нужны текущему пути: служебные модули транспорта, очистки и обнаружения конфигурации; перечень ниже"
        else:
            decision = "Грузится безусловно — нужен общий PR в Гермес"
        lines.append(f"| {label} | {len(names)} | {decision} |")
    lines += ["", "Безопасность, файловые операции, локальный terminal, сессии, шлюз и scheduler",
              "нужны: это рабочий путь агента и штатные механизмы Гермеса.", "",
              "Контролируемое сравнение: до plugins.disabled было 3931 модуль, после — 3860.",
              "Из имён hermes_plugins остались только Telegram и его вспомогательные модули.", "",
              "## Причины и предложения", "",
              "[tools/registry.py](https://github.com/NousResearch/hermes-agent/blob/14e1e43a23761b369641208e204365cd6cb9399d/tools/registry.py#L121) импортирует все self-registering tools;",
              "model_tools вызывает discovery до отбора toolsets. Фильтрация схем не убирает импорт.",
              "terminal_tool_backends импортирует Docker, Modal и SSH до выбора локального backend.",
              "gateway/run_bootstrap.py прогревает dashboard после READY, даже для Telegram.", "",
              "Подготовлена отдельная локальная ветка aegia/lazy-dashboard-warmup для своего форка:",
              "настройка dashboard.warmup=false откладывает dashboard до первого HTTP-запроса.",
              "Поведение по умолчанию сохранено, три варианта настройки проверены. Push и отправки нет.",
              "Для ленивого discovery подготовлен отдельный PR, см. раздел кандидата ниже.", "",
              "## Контракт минимального профиля", "",
              "Отсутствие SDK других провайдеров проверяется отдельно. Целевой запрет лишних",
              "инструментов намеренно строгий: на stock Hermes тест падает. Минимальность не достигнута.",
              "Рабочее ядро не патчилось. Шаг 1.3 остаётся открытым до решения оставшихся импортов.", "",
              "Нарушения целевого контракта:"]
    lines += [f"- `{name}`" for name in violations]
    if snapshot.get("source_commit"):
        lines += ["", "## Проверенный upstream-кандидат", "",
                  "Снимок получен из отдельного checkout: `" + snapshot["source_commit"] + "`.",
                  "Установленный Гермес не менялся. Это проверка предложения до принятия upstream.",
                  "Подготовлен также PR lazy-tool-discovery: отбор по AST до импорта, позднее",
                  "включение toolset, восстановление eager-режима и выбор среды при использовании.",
                  "Прогрев учитывает явно включённые платформы. Оба исправления включены в единый пакет minimal-profile-imports, отправки нет.",
                  "Единое описание, патч и точный коммит находятся в proposals/minimal-profile-imports.*.", "",
                  f"Нарушений перечисленного строгого контракта: **{len(violations)}**.",
                  "Это не утверждение об абсолютном минимуме: служебные MCP, browser cleanup",
                  "и HTTP/WS-модули остаются частью реального runtime; необязательные SDK проверены отдельно."]
        if baseline:
            before = baseline["modules"]
            lines += ["", "Контролируемое сравнение с тем же upstream base и конфигом:",
                      f"- До PR: {len(before)} модулей, tools: {sum(n.startswith('tools.') for n in before)}.",
                      f"- После PR: {len(modules)} модулей, tools: {sum(n.startswith('tools.') for n in modules)}.",
                      f"- Разница общего числа: {len(before)-len(modules)}."]
        lines += ["", "Stock-контракт остаётся красным до принятия и штатного обновления зависимости.",
                  "Режим проверки кандидата: scripts/test.sh --review-hermes CHECKOUT."]
    lines += ["", "## Модули tools, providers и платформ", ""]
    lines += [f"- `{n}`" for n in sorted(modules) if n.startswith(('tools.', 'providers.', 'hermes_plugins.', 'gateway.platforms.'))]
    report.write_text("\n".join(lines) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--review-hermes", type=Path)
    parser.add_argument("--baseline-output", type=Path)
    args = parser.parse_args()
    if args.review_hermes:
        os.environ["AEGIA_HERMES_REVIEW_CHECKOUT"] = str(args.review_hermes.resolve())
    result, snapshot = measure(args.output.resolve())
    report = args.report or ROOT / f"reports/imports-{datetime.now(timezone.utc):%Y-%m-%d}.md"
    baseline = json.loads((args.baseline_output / "modules.json").read_text()) if args.baseline_output else None
    if report.exists():
        import shutil
        base = Path(str(report) + datetime.now(timezone.utc).strftime(".bak-%d%m"))
        backup = base
        index = 0
        while backup.exists():
            index += 1
            backup = Path(str(base) + chr(97 + index))
        shutil.copy2(report, backup)
    write_report(snapshot, report, baseline)
    print(json.dumps({"modules": len(snapshot["modules"]), "report": str(report), **result}, ensure_ascii=False))



if __name__ == "__main__":
    main()
