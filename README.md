# Aegia

**A personal assistant who asks before an important step.**

[Русский](README.ru.md) · [Español](README.es.md) · [aegia.dev](https://aegia.dev)

Aegia works on your computer. Write to her in plain words, in the browser or in Telegram: add up invoices, remove repeats from a customer list, remind you of something. Before she deletes, sends or pays, she shows you the step and waits for your answer.

<img src="docs/images/card-en.webp" width="560" alt="The card before a folder is deleted: what Aegia wants to do, why she stopped, and the answer buttons">

She is built as a plugin on top of [Hermes Agent](https://github.com/NousResearch/hermes-agent) by Nous Research. Hermes itself is not changed. Aegia is a separate project, not made by Nous Research.

## Install

| Your computer | What to do |
|---|---|
| **Windows 10 or later** | Download [Aegia-Setup.exe](https://aegia.dev/Aegia-Setup.exe) and open it. Windows will say it does not know the file, because it has no paid signature: press “More info”, then “Run anyway”. |
| **Mac** (Apple processor, macOS 14 or later) | `curl -fsSL https://aegia.dev/install.sh \| sh` |
| **Linux** with systemd | `curl -fsSL https://aegia.dev/install.sh \| sh` |

You need the internet, 4 GB of free space and no administrator rights. A page then opens in the browser and asks one question at a time: where to talk, what Aegia will think with, which model. Updating, going back to the previous version and removing are buttons on the settings page.

Aegia is free. You pay only the service with the model: a plan such as ChatGPT Plus, or OpenRouter as you go with a daily limit you set yourself. There is a free way to try it, too. [Prices and plans](https://aegia.dev/en/price.html).

## What she adds to Hermes

- **A card before a step that cannot be undone.** It says in plain words what will happen and why she stopped; a button opens the exact command. Your consent covers one time. No answer means no.
- **A second check.** A separate request to the model compares every step that runs or changes something with what you asked for.
- **A spending limit** for OpenRouter and Nous Portal. A request with no money left for it is not sent.
- **Roles.** “Become an estate agent in Lisbon”: she reads up, then shows what she will do herself, what only with permission, and what she could not find.
- **Missing programs and skills.** She finds them, shows where they come from and installs them once you agree.
- **An installer and a settings page** for people who do not use a terminal.

We compared Hermes with and without Aegia. Of 28 risky steps written by us, Hermes with its standard settings always stopped 11, and Hermes with Aegia stopped 28. Aegia also asks more needless questions, 7 on 23 ordinary steps against 1, and some jobs take longer. [The whole comparison, with its conditions](https://aegia.dev/en/compare.html).

## What to know first

- What you write and what she reads goes to the service with the model you chose.
- The model can be wrong and the check can miss a risky step. Aegia is not a sandbox. Keep copies of what matters.
- No independent specialists have reviewed her yet, and most plans were tested against practice copies of the services, not with real accounts.
- She cannot name the day’s spending in a conversation yet. The `/spend day` command can.

[What she asks about and what goes out](https://aegia.dev/en/safety.html)

## Take part

- Something does not work or is hard to understand: open an issue, in any language.
- A vulnerability: please do not write about it in public, see [SECURITY.md](SECURITY.md).
- A change: start with [CONTRIBUTING.md](CONTRIBUTING.md) and [docs/development.md](docs/development.md).

[MIT license](LICENSE).
