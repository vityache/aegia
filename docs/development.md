# Developing Aegia

Aegia is a native plugin for [Hermes Agent](https://github.com/NousResearch/hermes-agent). Hermes is installed unmodified at the commit named in `requirements/hermes.toml`, and Aegia reaches it only through the documented plugin surface listed in `surfaces.py`.

## Set up

You need Linux, `git` and [`uv`](https://docs.astral.sh/uv/). This puts the pinned Hermes and a Python environment into `.dev/` and leaves `~/.hermes` and `~/.aegia` alone:

```sh
scripts/prepare_dev.sh
```

## Test

```sh
scripts/test.sh --candidate-venv .dev/venv tests/test_decisions.py   # one file
AEGIA_CANDIDATE_VENV=.dev/venv scripts/test_all.sh                   # everything, in parts side by side
```

No keys, accounts or money are needed. Tests use a throwaway home, and the services are stand-ins on this computer. The stand (`scripts/stand/`) runs the real Hermes gateway against a fake Telegram.

One test is expected to fail: `test_minimal_import_contract`. Unmodified Hermes loads modules that an Aegia home does not need, and the test keeps that visible until Hermes changes it.

`scripts/rehearse_install.py <empty folder> chat` installs Aegia from nothing in a separate home, talks to her, updates, goes back and removes her. It needs systemd and an Aegia already installed on the computer. The workflow `.github/workflows/install.yml` does the same with the real installers on clean Windows and Mac machines.

## Where things are

| Folder | What it holds |
|---|---|
| `core/` | Her rules: the guard, the second reviewer, roles, spending, the ways to each model service |
| `core/reviewer/` | What counts as a risky step, for POSIX shells, PowerShell, cmd and Python |
| `core/decisions.py` | The card and the owner's answer |
| `chat/` | The conversation in the browser |
| `install/` | The setup and settings page, updating, going back, removing |
| `installer/windows/` | The window of `Aegia-Setup.exe`, built on Linux |
| `locales/`, `install/words.yaml` | Words the owner sees |
| `scripts/` | Tests, the stand, building and rehearsing |

## Rules of the house

- **Hermes is not patched.** If the plugin surface lacks something, propose a general hook to Hermes.
- **An owner's yes covers one step.** A path that lets a remembered, automatic or model-made yes through needs a very good reason and a test.
- **Failure means stop.** No answer, a broken file or an unreachable reviewer never turns into permission.
- **No lists of words from one language.** A feature that depends on what the owner says must work in any language; check it in at least three.
- **Words for the owner** are plain and exist in Russian, English and Spanish. Comments and names in the code are in English.
- **Nothing leaves the computer** except to the services the owner chose. No counters, no telemetry.
- **A test for a fix fails without the fix.** Check that before sending it.

## Gaps in Hermes we work around

| Gap | State |
|---|---|
| Some words on Hermes' own cards are always English | [hermes-agent#175800](https://github.com/NousResearch/hermes-agent/pull/175800) |
| A plugin cannot choose the tools for one conversation | [hermes-agent#176693](https://github.com/NousResearch/hermes-agent/pull/176693) |
| A reminder asked for by voice gets a needless card | [hermes-agent#176857](https://github.com/NousResearch/hermes-agent/pull/176857) |
