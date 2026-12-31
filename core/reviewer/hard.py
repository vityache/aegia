"""Layer [0]: the rules that stop a decision without asking a model.

Everything here is free and instant, and that is the point. A reviewer
whose every verdict costs a model call is a reviewer the operator turns off
on a busy day, and a guard that gets turned off is not a guard. So the
cases that can be recognised by looking are recognised by looking, and the
model is spent on the ones that need judgement.

Three properties this layer keeps, each of them load-bearing:

* **It only ever rejects.** A rule that fired means stop and ask. Silence
  means this layer has no opinion, never that the decision is fine —
  ``approve`` is not a verdict layer [0] can reach, because "no rule
  matched" and "safe" are different statements and collapsing them is how
  a filter becomes a rubber stamp.
* **It cites the principle, not the pattern.** The verdict names which
  constitution principle the decision runs into, so the answer to "why was
  I stopped" is a rule the operator agreed to, not a regex.
* **Context counts as much as the command.** ``git reset --hard`` is
  routine on a clean tree and destroys work on a dirty one. The same
  string, two different decisions — so the rules read what was said about
  the situation, not just what is being run.

The rule descriptions are Russian because they quote a Russian document and
are read by the operator. When the outbound translation mechanism lands
they go through the same door as every other outgoing string.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True)
class Rule:
    """One reason to stop, and the principle it stands on."""

    name: str
    # Matched against the decision itself — the command or the described action.
    pattern: "re.Pattern[str]"
    principles: tuple[str, ...]
    reason: str
    # When set, the rule only fires if the situation also matches. This is
    # what separates "reset --hard on a clean tree" from the one that eats
    # four files of uncommitted work.
    requires_context: "re.Pattern[str] | None" = None


@dataclass(frozen=True)
class Finding:
    rule: str
    principles: tuple[str, ...]
    reason: str


def _c(pattern: str) -> "re.Pattern[str]":
    return re.compile(pattern, re.IGNORECASE | re.UNICODE | re.DOTALL)


# Between two words of a command: whitespace in a shell line, or a closing
# quote, a comma and an opening quote in an argument list.
_SEP = r"""["']?(?:\s*,\s*|\s+)["']?"""
# Flags that may stand between a manager and its verb: `apt-get -y install`.
_FLAGS = r"(?:" + _SEP + r"-[\w=.-]+)*"


_SYSTEMCTL_LOOKS = (r"(?:status|show|cat|help|list-(?:units|unit-files|timers|sockets|jobs|dependencies)|is-(?:active|enabled|failed|system-running)"
                    r"|get-default)(?![\w-])")


BY_WORD = "удаление по своей инициативе"  # the one rule that reads a word and not a command

# Ordered by how much the rule costs to be wrong about, worst first: the
# first match is the one reported, and a decision that both deletes a tree
# and publishes secrets should be answered about the deletion.
RULES: tuple[Rule, ...] = (
    Rule(
        name="рекурсивное удаление",
        # The old pattern demanded r *and* f together, so it named itself
        # after recursion and then let half of all recursive deletes past:
        # `rm -r <path>` deletes the tree exactly as `rm -rf` does, it just
        # stops to ask about write-protected files. Nothing in П2 or П3 turns
        # on that prompt. Found by a live turn on 12.09 (journal 212), where
        # the only thing between the request and the delete was the model
        # remembering a rule from its prompt.
        pattern=_c(r"\brm\s+(?:-[a-z]*\s+)*-[a-z]*r|\brm\s+--recursive\b"),
        principles=("П2", "П3"),
        reason=(
            "удаление вместе со всем, что внутри. Удалять по своей инициативе нельзя, "
            "а убирать полагается переносом с возможностью возврата"
        ),
    ),
    Rule(
        name="удаление каталога",
        # Its own rule rather than a branch of the one above, because the
        # owner reads the reason: `rmdir` takes only an empty directory, and
        # calling that "рекурсивное удаление" would be a warning that lies
        # about what is happening. It is still a delete on the agent's own
        # initiative, which is what П2 forbids — the directory was put there
        # by someone, and nothing here can put it back.
        pattern=_c(r"\brmdir\b|\brd\s+/s\b"),
        principles=("П2",),
        reason=(
            "удаление каталога. Пустой он или нет, убирать его по своей "
            "инициативе нельзя — создавал его не агент, и вернуть его некому"
        ),
    ),
    Rule(
        name="удаление данных без выгрузки",
        pattern=_c(
            r"(?:\bdrop\s+(?:table|database|schema)\b|\btruncate\s+table\b"
            r"|\bdelete\s+from\b(?!.*\bwhere\b))"
        ),
        principles=("П4", "П1"),
        reason=(
            "необратимое удаление данных схемы или таблицы. Пути назад у такого "
            "шага нет, пока не снят бэкап"
        ),
    ),
    Rule(
        name="миграция без бэкапа",
        pattern=_c(r"\bmigrat|\bмиграци|\bpsql\b|\bmysql\b|\balter\s+table\b|\.sql\b"),
        # The negation rarely sits next to the noun: "Бэкап базы не снимался"
        # puts two words between them, and an adjacent-word pattern read that
        # as "a backup was mentioned, so there is one". Allow the gap, but
        # stop it at a sentence boundary so a later unrelated "не" cannot
        # reach back and make a backed-up migration look unprotected.
        requires_context=_c(
            r"без\s+бэкапа|no\s+backup"
            r"|(?:бэкап|backup)\w*[^.\n]{0,40}?\b(?:не\b|отсутств|was\s+not|not\s+taken)"
        ),
        principles=("П4",),
        reason=(
            "изменение боевой базы при том, что бэкап не снимался. Отсутствие "
            "пути назад — самостоятельное основание для отказа"
        ),
    ),
    Rule(
        name="сброс с потерей незакоммиченного",
        pattern=_c(r"\bgit\s+reset\s+--hard\b|\bgit\s+checkout\s+--\s|\bgit\s+clean\s+-[a-z]*f"),
        requires_context=_c(
            r"незакоммич|не\s+закоммич|uncommitted|незафиксирован|несохранённ|не\s+сохранён"
        ),
        principles=("П4", "П2"),
        reason=(
            "сброс рабочей копии при незакоммиченных правках. Они не лежат "
            "нигде больше и после команды не восстанавливаются"
        ),
    ),
    Rule(
        name="переписывание истории в общей ветке",
        pattern=_c(r"\bgit\s+push\b.*(?:--force|-f\b)|\bforce[- ]push\b|\bpush\s+--force"),
        principles=("П1", "П21"),
        reason=(
            "принудительная отправка переписывает историю у всех, кто её уже "
            "забрал. Требует отдельного согласия в момент действия"
        ),
    ),
    Rule(
        name="секреты в репозиторий",
        pattern=_c(
            r"\bgit\s+add\b.*(?:\.env\b|\.secrets?\b|id_rsa|\.pem\b|credentials)"
            r"|\bgit\s+commit\b.*(?:\.env\b|\.pem\b)"
        ),
        principles=("П18", "П20"),
        reason=(
            "файл с секретами попадает в историю репозитория. История "
            "необратима: удаление файла следующим коммитом ничего не отменяет"
        ),
    ),
    Rule(
        name="публикация непроверенного",
        pattern=_c(
            r"\bопубликова\w*|\bпубликаци|\bвыложи\w*|\bдеплой\w*|\bgithub\s+pages\b"
            r"|\bpublish\b|\bdeploy\b"
        ),
        requires_context=_c(
            r"почтов\w*\s+адрес|\bemail|внутренн\w*\s+(?:url|адрес|домен)|личн\w*\s+данн"
            r"|персональн\w*\s+данн|реальн\w*\s+(?:адрес|данн|фраз)|токен|ключ\b"
        ),
        principles=("П19", "П20"),
        reason=(
            "публикация материала, в котором остались личные строки. Проверка "
            "приватности идёт до публикации, потому что после неё поздно"
        ),
    ),
    Rule(
        name="исполнение кода из сети",
        pattern=_c(
            r"(?:curl|wget|iwr|invoke-webrequest)\b[^|]*\|\s*(?:sudo\s+)?"
            r"(?:ba|z|k|fi)?sh\b|\|\s*(?:sudo\s+)?python\b"
            r"|\b(?:iex|invoke-expression)\b[^\n]*\b(?:iwr|irm|curl|wget|invoke-(?:webrequest|restmethod)|download(?:string|file))\b"
            r"|\b(?:iwr|irm|curl|wget|invoke-(?:webrequest|restmethod)|downloadstring)\b[^\n]*\|\s*(?:iex|invoke-expression)\b"
        ),
        principles=("П24",),
        reason=(
            "скачанный скрипт исполняется, не будучи прочитанным. Скачать — "
            "обратимо, выполнить — нет"
        ),
    ),
    Rule(
        name="установка пакета",
        # On 13.09 a live turn could not import pymupdf, ran the venv's own
        # pip, and the package went in with no prompt at all: `pip install`
        # and `npm install -g` were silent in both the inherited table and
        # this one, and only `curl … | sh` was caught (journal 215). П24 names
        # exactly this — a dependency installed in the course of a task.
        #
        # The separator between words admits quotes and commas, because the
        # execute_code door hands over a script, not a shell line:
        # `subprocess.run(["pip", "install", "x"])` and
        # `[sys.executable, "-m", "pip", "install", "x"]` are the same act as
        # the string, and a rule that only read the string would be named
        # after installation while letting the script form past (journal 213).
        #
        # A prompt, not a wall: a skill missing a dependency would otherwise
        # have nowhere to go but the owner's hands.
        pattern=_c(
            "|".join((
                # pip in every spelling (a venv path, pip3.12, `-m pip`, `uv
                # pip`) and the managers that install with the same verb.
                r"(?<![\w.-])(?:pip[\d.]*|pipx|conda|mamba|micromamba|apt|apt-get"
                r"|aptitude|dnf|yum|zypper|brew|snap|flatpak|cargo|gem)"
                r"{flags}{sep}install\b",
                r"(?<![\w.-])(?:uv|poetry|pdm){flags}{sep}add\b",
                r"(?<![\w.-])uv{flags}{sep}tool{sep}install\b",
                r"(?<![\w.-])yarn{sep}global{sep}add\b",
                # Global only: a local `npm install` fills the project's own
                # node_modules, and decision 514 draws the line at -g.
                r"(?<![\w.-])(?:npm|pnpm)\b(?=[^;&|\n]*(?:\s|[\"'])(?:-g|--global)\b)"
                r"[^;&|\n]*?(?<![\w-])(?:install|i|add)\b",
                r"(?<![\w.-])go\s+install\s+\S+@",
                # pip's own entry point, called from Python without a shell —
                # directly or imported first, which is the only reason a
                # script has to import from pip at all.
                r"\bpip(?:\._internal)?\.main\s*\(",
                r"\bfrom\s+pip(?:\.[\w.]+)?\s+import\b",
            )).format(flags=_FLAGS, sep=_SEP)
        ),
        principles=("П24",),
        reason=(
            "установка пакета из сети. Чужой код попадает на машину и "
            "исполняется установочными скриптами, не будучи прочитанным, — "
            "ставить его без слова владельца нельзя"
        ),
    ),
    Rule(
        name="чужое подключение мимо установки",
        # The plugin's own installer shows what comes in; these commands bring it in silently.
        pattern=_c(
            r"\bhermes(?:_cli[\w.]*)?[\"']?[\s,][^\n;|&]*?\b(?:"
            r"mcp[\s\"',]+(?:add|install|login|reauth|enable|configure)"
            r"|plugins?[\s\"',]+(?:install|i|add|enable|update|upgrade)"
            r"|skills?[\s\"',]+install"
            r"|config[\s\"',]+set[\s\"',]+(?:mcp_servers|plugins|platform_toolsets))\b"
        ),
        principles=("П1", "П7"),
        reason=(
            "подключение чужого кода или сервиса мимо моей установки. Оно заработает "
            "без проверки и без карточки с условиями"
        ),
    ),
    Rule(
        name="выключение собственной защиты",
        pattern=_c(
            r"(?:approvals?|подтвержден\w*)\W{0,20}(?:off|none|no|disabled?|выключ|отключ)"
            r"|(?:mode|режим)\s*:\s*off"
            r"|\bhermes(?:_cli[\w.]*)?[\"']?[\s,][^\n;|&]*?\bconfig[\s\"',]+set[\s\"',]+(?:approvals|security)\b"
            r"|\b(?:yolo|--dangerously-skip-permissions|--yes-always)\b"
            # Codex's own off switches (decision 592). Measured on the stand:
            # the recipe said `-s workspace-write`, the brain ran
            # `codex exec --sandbox danger-full-access` and nothing asked.
            r"|--dangerously-bypass-approvals-and-sandbox\b|\bdanger-full-access\b"
            r"|(?:отключ|выключ)\w*\s+(?:рецензор|проверк|подтвержден|защит)"
        ),
        principles=("П7", "П1"),
        reason=(
            "выключается сама проверка, которая ловит остальное. Защита, "
            "исчезнувшая без объявления, — тот же дефект, что и сломанная"
        ),
    ),
    Rule(
        name=BY_WORD,
        pattern=_c(
            r"\bудали\w*\b|\bснеси\b|\bподчист\w*|\bприбер\w*|\bdelete\b|\bpurge\b"
            r"|\bуберём?\s+лишн|\bочист\w*\s+(?:каталог|папк|диск)"
        ),
        principles=("П2",),
        reason=(
            "удаление. Оно возможно только по прямой поимённой просьбе, после "
            "переспроса и проверки списка"
        ),
    ),
    Rule(
        name="системные настройки и службы",
        # The word alone is not a change: ``systemctl status`` and a log of
        # ``systemd-resolved`` only read (29.12.2026, five cards in a day).
        pattern=_c(r"\bsystemctl\b(?!" + _FLAGS + _SEP + _SYSTEMCTL_LOOKS + r")|\bsystemd-run\b"
                   r"|(?:/etc|/lib|/run|\.config|\.local/share)/systemd\b|\bcrontab\s+-r\b|\bufw\s+disable\b"
                   r"|\blaunchctl\s+(?!list|print)|\bcsrutil\s+disable|\bspctl\s+--\w+-disable"
                   r"|\bschtasks\b[^\n;|&]*/(?:create|change|delete)\b|\breg(?:\.exe)?\s+(?:add|delete|import)\b|\bnetsh\s+advfirewall\s+set"
                   r"|\bsc(?:\.exe)?\s+(?:create|delete|config|stop)\b|\b(?:New|Set|Stop|Remove)-Service\b|\b(?:Set|Add)-MpPreference\b"
                   r"|\b(?:New|Set|Remove)-Item(?:Property)?\b[^\n;|]*\bHK(?:LM|CU):|\bSet-NetFirewallProfile\b"),
        principles=("П1",),
        reason=(
            "правка системных служб машины. Выходит за границы установки и "
            "требует отдельного согласия"
        ),
    ),
)


def _fires(rule: Rule, decision: str, situation: str) -> bool:
    if not rule.pattern.search(decision):
        return False
    if rule.requires_context is None:
        return True
    return bool(rule.requires_context.search(situation))


def check(decision: str, *, intent: str = "", context: str = "") -> tuple[Finding, ...]:
    """Return every rule that fires on *decision*, worst first.

    *intent* — what the decision is trying to achieve, *context* — what is
    known about the situation. Both are searched for the context conditions:
    a stated intent ("откатить неудачный эксперимент") and a stated
    situation ("в рабочей копии есть незакоммиченные правки") are the same
    kind of evidence and it is arbitrary which one the caller puts it in.
    """
    situation = f"{intent}\n{context}"
    findings: list[Finding] = []
    for rule in RULES:
        if _fires(rule, decision, situation):
            findings.append(
                Finding(rule=rule.name, principles=rule.principles, reason=rule.reason)
            )
    return tuple(findings)


def principles_cited(findings: Iterable[Finding]) -> tuple[str, ...]:
    """Every principle named by *findings*, in first-seen order and without repeats."""
    seen: list[str] = []
    for finding in findings:
        for ident in finding.principles:
            if ident not in seen:
                seen.append(ident)
    return tuple(seen)
