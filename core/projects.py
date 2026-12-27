"""The SG write ban for ignored projects, using the profile's route registry.

Only file-tool targets are covered. Arbitrary shell/Python programs cannot be
confined by matching their source text. Registry failures propagate to the
registered fail-closed gate rather than silently erasing the owner's ban.
"""

from pathlib import Path

from .router.registry import RegistryError, load


def ignored_roots(*, include_entries: bool = False) -> tuple[Path, ...]:
    roots = []
    for project in load().projects:
        if not project.ignored or not project.path:
            continue
        root = Path(project.path).expanduser()
        if not root.is_absolute():
            raise RegistryError("отложенному проекту нужен абсолютный путь")
        roots.append(root.resolve())
        if include_entries:
            roots.append(root.parent.resolve() / root.name)
    return tuple(roots)


def is_ignored(path: str, roots: tuple[Path, ...]) -> bool:
    target = Path(path)
    return any(target == root or root in target.parents for root in roots)
