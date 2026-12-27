"""What the site says about the newest version: latest.json beside the archive, as install/settings.py reads it.

Usage: latest.py <aegia.tar.gz> <folder of the site>. The words about what is new come from NEWS.yaml.
"""

import hashlib
import json
from pathlib import Path
import shutil
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[1]


def main(archive, folder):
    import yaml

    number = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    publish(archive, folder, number, yaml.safe_load((ROOT / "NEWS.yaml").read_text(encoding="utf-8"))[number])


def publish(archive, folder, number, news):
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(archive, folder / f"aegia-{number}.tar.gz")
    said = {"version": number, "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(), "news": news}
    (folder / "latest.json").write_text(json.dumps(said, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
