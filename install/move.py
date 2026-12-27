"""Bring memory, own skills and the schedule over from an existing Hermes. The source is only read."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import shutil

import yaml

from ..core import identity
from .home import private

log = logging.getLogger(__name__)
MEMORY = ("MEMORY.md", "USER.md")
MAX_SKILL = 20 * 1024 * 1024
MAX_TEXT = 1024 * 1024
# A skill's folder may hold the keys it works with. Keys stay where they are.
SECRET_NAMES = ("*.key", "*.pem", "*.p12", "*.pfx", "id_rsa*", "id_ed25519*", "credentials*.json", "token*.json",
                "client_secret*.json", "auth.json", ".netrc")
KEEP_OUT = shutil.ignore_patterns(".*", "__pycache__", "node_modules", "venv", *SECRET_NAMES)


@dataclass
class Found:
    name: str
    root: Path
    zone: str | None = None                        # jobs without their own zone run by this one
    memory: list = field(default_factory=list)     # file names
    manners: str = ""                              # what the owner wrote into SOUL.md
    skills: dict = field(default_factory=dict)     # name -> folder
    jobs: list = field(default_factory=list)       # records that can work in the new home
    staying: list = field(default_factory=list)    # (kind, name, reason)

    def __bool__(self):
        return bool(self.memory or self.manners or self.skills or self.jobs)


def sources(root):
    """The main Hermes profile and the named ones, each with what could be brought over."""
    homes = [("", root)]
    if (root / "profiles").is_dir():
        homes += [(path.name, path) for path in sorted((root / "profiles").iterdir()) if path.is_dir()]
    return [found for name, path in homes if path.is_dir() and (found := look(name, path))]


def look(name, root):
    found = Found(name, root, _zone(root))
    for file in MEMORY:
        if _text(root / "memories" / file).strip():
            found.memory.append(file)
    found.manners = _manners(_text(root / "SOUL.md"))
    _skills(found)
    _jobs(found)
    return found


def _text(path):
    try:
        if path.is_symlink() and not path.resolve().is_file() or path.stat().st_size > MAX_TEXT:
            return ""
        return path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return ""


def _zone(root):
    try:
        settings = yaml.safe_load(_text(root / "config.yaml"))
    except yaml.YAMLError:
        return None
    zone = settings.get("timezone") if isinstance(settings, dict) else None
    return zone if isinstance(zone, str) and zone.strip() else None


def _manners(soul):
    template = identity.TEMPLATE.read_text(encoding="utf-8")
    return identity.profile_text(soul).removeprefix(template).strip() if soul.strip() else ""


def _skills(found):
    root = found.root / "skills"
    stock = {line.split(":")[0].strip() for line in _text(root / ".bundled_manifest").splitlines() if line.strip()}
    for folder, inner, files in os.walk(root):
        inner[:] = sorted(name for name in inner if not name.startswith(".") and name != "node_modules")
        if "SKILL.md" not in files:
            continue
        inner[:] = []
        folder = Path(folder)
        if folder.name in stock:
            continue
        if folder.name.startswith("aegia") or folder.name in found.skills:
            found.staying.append(("skill", folder.name, "name"))
        elif _size(folder) > MAX_SKILL:
            found.staying.append(("skill", folder.name, "size"))
        else:
            found.skills[folder.name] = folder


def _size(folder):
    total = 0
    for place, inner, files in os.walk(folder):
        skipped = KEEP_OUT(place, inner + files)
        inner[:] = [name for name in inner if name not in skipped]
        total += sum((Path(place) / name).lstat().st_size for name in files if name not in skipped)
    return total


def _jobs(found):
    try:
        rows = json.loads(_text(found.root / "cron" / "jobs.json") or "{}")
    except ValueError:
        found.staying.append(("job", "jobs.json", "unreadable"))
        return
    rows = rows.get("jobs") if isinstance(rows, dict) else rows
    for job in rows if isinstance(rows, list) else ():
        if not isinstance(job, dict):
            continue
        reason = _obstacle(job)
        if reason == "past":
            continue
        if reason:
            found.staying.append(("job", title(job), reason))
        else:
            found.jobs.append(job)


def title(job):
    return str(job.get("name") or job.get("prompt") or job.get("id") or "?")[:80]


def _obstacle(job):
    if any(job.get(name) for name in ("script", "monitor_script", "monitor_url", "no_agent")):
        # Code that ran unattended for another agent is not carried into a guarded one.
        return "script"
    if job.get("owner_plugin"):
        return "plugin"
    when = schedule_of(job)
    if when is None or not str(job.get("prompt") or "").strip():
        return "unreadable"
    if _left(job) == 0:
        return "past"
    if (job.get("schedule") or {}).get("kind") == "once":
        moment = datetime.fromisoformat(when)
        moment = moment if moment.tzinfo else moment.astimezone()
        return "past" if moment <= datetime.now(timezone.utc) else ""
    return ""


def _left(job):
    """How many runs remain; None means it repeats without end."""
    repeat = job.get("repeat")
    if not isinstance(repeat, dict) or type(repeat.get("times")) is not int:
        return None
    return max(0, repeat["times"] - (repeat.get("completed") or 0))


def schedule_of(job):
    """The stored schedule in the words ``create_job`` understands."""
    schedule = job.get("schedule")
    if not isinstance(schedule, dict):
        return None
    kind = schedule.get("kind")
    if kind == "cron" and isinstance(schedule.get("expr"), str):
        return schedule["expr"]
    if kind == "interval" and type(schedule.get("minutes")) is int and schedule["minutes"] > 0:
        return f"every {schedule['minutes']}m"
    if kind == "once":
        try:
            datetime.fromisoformat(schedule["run_at"])
            return schedule["run_at"]
        except (KeyError, TypeError, ValueError):
            pass
    return None


def bring(found, home, wanted, channel="telegram"):
    """Copy the chosen kinds into a new home. Returns how many of each arrived and what did not.
    Reminders will come to ``channel``."""
    done, failed = {}, []
    if "memory" in wanted:
        for file in found.memory:
            private(home / "memories" / file, _text(found.root / "memories" / file))
        done["memory"] = len(found.memory)
    if "manners" in wanted and found.manners:
        private(home / "SOUL.md", identity.profile_text(found.manners + "\n"))
        done["manners"] = 1
    if "skills" in wanted:
        done["skills"] = sum(_bring_skill(name, folder, found, home, failed) for name, folder in found.skills.items())
    if "jobs" in wanted:
        done["jobs"] = _bring_jobs(found, home, failed, channel)
    return done, failed


def _bring_skill(name, folder, found, home, failed):
    target = home / "skills" / folder.relative_to(found.root / "skills")

    def ignored(place, names):
        # A link could lead anywhere on this computer.
        return KEEP_OUT(place, names) | {item for item in names if (Path(place) / item).is_symlink()}

    try:
        shutil.copytree(folder, target, ignore=ignored, dirs_exist_ok=True)
        return 1
    except (OSError, shutil.Error) as exc:
        log.warning("Skill was not copied: %s", type(exc).__name__)
        failed.append(("skill", name, "unreadable"))
        return 0


def _bring_jobs(found, home, failed, channel):
    """They arrive paused: while the old Hermes still runs, the same reminder would come twice."""
    from cron import jobs

    moved = {}
    with jobs.use_cron_store(home):
        present = {(row.get("name"), row.get("prompt")) for row in jobs.load_jobs()}
        for job in found.jobs:
            name = title(job)
            if (name, job["prompt"]) in present:
                continue
            try:
                row = jobs.create_job(
                    job["prompt"], schedule_of(job), name=name, repeat=_left(job),
                    deliver="local" if job.get("deliver") == "local" else channel,
                    skills=[name for name in job.get("skills") or () if isinstance(name, str)] or None,
                    workdir=job.get("workdir") if Path(str(job.get("workdir") or "")).is_dir() else None,
                    timezone=job.get("timezone") or found.zone, paused=True, paused_reason="moved from Hermes")
                moved[job.get("id")] = row["id"]
            except Exception as exc:  # one odd record must not stop the installation
                log.warning("Job was not copied: %s", type(exc).__name__)
                failed.append(("job", name, "unreadable"))
        # A job may read the answer of another one, listed before or after it.
        for job in found.jobs:
            before = job.get("context_from") or []
            before = [moved[item] for item in ([before] if isinstance(before, str) else before) if item in moved]
            if before and job.get("id") in moved:
                jobs.update_job(moved[job["id"]], {"context_from": before})
    return len(moved)
