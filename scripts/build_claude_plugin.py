#!/usr/bin/env python3
"""Put together the folder that Claude installs as a plugin.

    python3 scripts/build_claude_plugin.py OUT

The plugin is the memory server and the engine as they are in this repository, plus the few
files in packaging/claude/. Nothing is changed on the way except the version in the
manifest, which comes from plugin.yaml. The release workflow puts the result on the branch
`claude-plugin`, which is the one Anthropic's plugin directory follows.

Only files that Git tracks are copied, so a local database or cache can't slip in."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHARED = ("engine", "chronicle_server", "plugin.yaml", "LICENSE")      # plugin.yaml: the server reads its version there
OWN = "packaging/claude"


def tracked(*paths) -> list:
    out = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z", "--", *paths], check=True, capture_output=True, text=True)
    return [p for p in out.stdout.split("\0") if p]


def version() -> str:
    for line in (ROOT / "plugin.yaml").read_text(encoding="utf-8").splitlines():
        if line.startswith("version:"):
            return line.split(":", 1)[1].strip()
    raise SystemExit("plugin.yaml has no version")


def build(out: Path) -> list:
    if out.exists() and any(out.iterdir()):
        raise SystemExit("%s is not empty" % out)
    done = []
    for src in tracked(*SHARED, OWN):
        to = src[len(OWN) + 1:] if src.startswith(OWN + "/") else src
        (out / to).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / src, out / to)
        done.append(to)
    manifest = out / ".claude-plugin" / "plugin.json"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    data["version"] = version()
    manifest.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return done


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        raise SystemExit(__doc__)
    print("%d files in %s" % (len(build(Path(sys.argv[1]))), sys.argv[1]))
