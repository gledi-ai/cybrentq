"""List dependency updates with and without the project's constraints.

The constrained column is what ``uv lock --upgrade`` would pick while honouring the
pyproject.toml specifiers and ``[tool.uv]`` settings (e.g. ``exclude-newer``). The
unconstrained column is the newest release on the index, ignoring both.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from collections import defaultdict

UV = os.environ.get("UV") or shutil.which("uv") or "uv"
UPDATE_LINE = re.compile(r"^Update (?P<name>\S+) v(?P<old>\S+) -> v(?P<new>\S+)$")
NONE = "-"
Row = tuple[str, str, str, str]


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def run_uv(*args: str) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run([UV, *args], capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        sys.exit(f"uv {' '.join(args)} failed:\n{proc.stderr}")
    return proc


def constrained_updates() -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    proc = run_uv("lock", "--upgrade", "--dry-run")
    current: defaultdict[str, set[str]] = defaultdict(set)
    updates: defaultdict[str, set[str]] = defaultdict(set)
    for line in (proc.stdout + proc.stderr).splitlines():
        if m := UPDATE_LINE.match(line.strip()):
            name = normalize(m["name"])
            current[name].add(m["old"])
            updates[name].add(m["new"])
    return dict(current), dict(updates)


def unconstrained_updates() -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    # Not `uv tree --no-config`: --frozen keeps uv.lock's exclude-newer, and without it uv re-locks.
    proc = run_uv("pip", "list", "--outdated", "--format", "json", "--no-config")
    rows: list[dict[str, str]] = json.loads(proc.stdout or "[]")
    current = {normalize(r["name"]): {r["version"]} for r in rows}
    latest = {normalize(r["name"]): {r["latest_version"]} for r in rows}
    return current, latest


def join(versions: set[str] | None) -> str:
    return ", ".join(sorted(versions or ())) or NONE


def build_rows() -> list[Row]:
    locked, constrained = constrained_updates()
    current, unconstrained = unconstrained_updates()
    rows: list[Row] = []
    for name in sorted(constrained.keys() | unconstrained.keys()):
        versions = join(current.get(name) or locked.get(name))
        rows.append((name, versions, join(constrained.get(name)), join(unconstrained.get(name))))
    return rows


HEADERS = ("Package", "Current", "Constrained", "Unconstrained")


def print_plain(rows: list[Row]) -> None:
    widths = [max(len(r[i]) for r in [HEADERS, *rows]) for i in range(len(HEADERS))]
    fmt = "  ".join(f"{{:<{w}}}" for w in widths)
    print(fmt.format(*HEADERS))
    print(fmt.format(*("-" * w for w in widths)))
    for row in rows:
        print(fmt.format(*row))


def print_rich(rows: list[Row]) -> bool:
    try:
        from rich.console import Console
        from rich.table import Table
    except ImportError:
        return False
    table = Table(title="Outdated dependencies")
    table.add_column(HEADERS[0], style="cyan")
    table.add_column(HEADERS[1])
    table.add_column(HEADERS[2], style="green")
    table.add_column(HEADERS[3], style="yellow")
    for row in rows:
        table.add_row(*row)
    Console().print(table)
    return True


def main() -> None:
    rows = build_rows()
    if not rows:
        print("All dependencies are up to date.")
        return
    if not print_rich(rows):
        print_plain(rows)


if __name__ == "__main__":
    main()
