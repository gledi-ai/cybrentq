# /// script
# requires-python = ">=3.14"
# dependencies = ["packaging>=26.4", "rich>=15.0"]
# ///
"""List dependency updates with and without the project's constraints.

Run it from the project root with ``uv run --no-config --script``: uv installs packaging and
rich for it alone, from PyPI whatever the project's index settings, outside the project's venv.

By default it lists the dependencies with a newer stable release past its cooldown, which an
upgrade can take today once any pin in the way is bumped, showing the newest such release.
``--all`` also lists releases still in their cooldown, and ``--full`` lists up to 5 newer
releases per package. The dependency table's columns:

- Pin: every distinct version range on the package in the root pyproject.toml and the
  workspace members', joined with ``|``; ``(constraint)`` and ``(override)`` mark a
  ``[tool.uv]`` ``constraint-dependencies`` or ``override-dependencies`` entry. Empty when
  only another package requires it.
- Current: the version in uv.lock.
- Constrained: what ``uv lock --upgrade`` would pick, honouring the pins and the
  ``exclude-newer`` cooldown.
- Newer: the stable releases above Current on PyPI (past the cooldown unless ``--all`` or
  ``--full``); only the newest unless ``--full``.
- Available: when ``uv lock`` can pick each of them up:

  - a date: when its cooldown (``exclude-newer`` in uv.lock) ends;
  - ``now``: it is within reach of ``uv lock --upgrade`` today;
  - ``pinned``: the Pin range excludes it; ``pinned, <date>`` while its cooldown has not ended
    either, so bumping the pin alone does not bring it in before that date;
  - ``held back by <package> <range>``: past its cooldown, but the locked version of that
    package requires a range that excludes it (read from its wheel's metadata on PyPI; bare
    ``held back`` when no PyPI dependent excludes it, such as one from a private feed);
  - ``exclude-newer``: uploaded after a fixed ``exclude-newer`` date;
  - ``lookup failed``: PyPI could not be reached for it, even on a retry (the reason is
    printed below the table).

Build requirements (``[build-system] requires``) are not in uv.lock: a build installs the
newest release its pin allows, then and there. They get a second table, listed when a release
is out that builds don't get yet. Builds get is the release a build installs today (within the
pin, past the cooldown), one per distinct pin since each member builds on its own; Newer and
Available are as above, ``pinned`` meaning every pin excludes the release.

Packages uv.lock resolves from another index (a private feed, git, a path) are not looked up
on PyPI, where the name may belong to someone else: they are listed only when
``uv lock --upgrade`` finds an update, with Newer showing it.
"""

from __future__ import annotations

import argparse
import gzip
import json
import re
import subprocess
import sys
import tomllib
import urllib.request
from collections import defaultdict
from collections.abc import Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.parser import Parser
from pathlib import Path
from typing import Any

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import parse_sdist_filename, parse_wheel_filename
from packaging.version import InvalidVersion, Version
from rich.console import Console
from rich.table import Table

INDEX = "https://pypi.org/simple/"
MAX_VERSIONS = 5
WORKERS = 16
ATTEMPTS = 2
UPDATE_LINE = re.compile(r"^Update (?P<name>\S+) v(?P<old>\S+) -> v(?P<new>\S+)$")
SPAN = re.compile(
    r"^P(?:(\d+)Y)?(?:(\d+)M)?(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$"
)
NONE = "-"
COLUMNS = (
    ("Package", "cyan"),
    ("Pin", "blue"),
    ("Current", ""),
    ("Constrained", "green"),
    ("Newer", "bold"),
    ("Available", ""),
)
BUILD_COLUMNS = (
    ("Package", "cyan"),
    ("Pin", "blue"),
    ("Builds get", "green"),
    ("Newer", "bold"),
    ("Available", ""),
)
STYLES = {
    "now": "green",
    "pinned": "red",
    "held back": "magenta",
    "exclude-newer": "red",
    "lookup failed": "bold red",
}

type Toml = dict[str, Any]
type Versions = dict[str, set[Version]]
type Pins = dict[str, list[SpecifierSet]]
type Releases = dict[Version, datetime]
type Lookup = Releases | str
type Dependents = dict[str, list[tuple[str, str]]]


@dataclass(frozen=True)
class Row:
    """A package's leading cells, then each newer release with when it is available."""

    lead: tuple[str, ...]
    newer: list[tuple[str, str]]


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def parse_version(text: str) -> Version | None:
    try:
        return Version(text)
    except InvalidVersion:
        return None


def parse_versions(texts: Iterable[str]) -> set[Version]:
    return {v for v in map(parse_version, texts) if v is not None}


def join(versions: Iterable[Version]) -> str:
    return ", ".join(str(v) for v in sorted(versions)) or NONE


def read_toml(path: Path) -> Toml:
    return tomllib.loads(path.read_text()) if path.is_file() else {}


def parse_span(span: str) -> timedelta:
    m = SPAN.match(span)
    if not m:
        sys.exit(f"unsupported exclude-newer span in uv.lock: {span}")
    years, months, weeks, days, hours, minutes, seconds = (int(g or 0) for g in m.groups())
    return timedelta(
        days=365 * years + 30 * months + 7 * weeks + days,
        hours=hours,
        minutes=minutes,
        seconds=seconds,
    )


@dataclass(frozen=True)
class Cooldown:
    """An ``exclude-newer`` setting: a rolling span, a fixed cutoff, or neither."""

    span: timedelta | None = None
    cutoff: datetime | None = None

    @classmethod
    def parse(cls, span: str | None, timestamp: str | None) -> Cooldown:
        if span:
            return cls(span=parse_span(span))
        if timestamp:
            return cls(cutoff=datetime.fromisoformat(timestamp))
        return cls()

    def ends(self, uploaded: datetime) -> datetime | None:
        """When ``uv lock`` may pick a release uploaded at ``uploaded``; None means never."""
        if self.span is not None:
            return uploaded + self.span
        if self.cutoff is not None and uploaded > self.cutoff:
            return None
        return uploaded


def package_cooldowns(options: Toml) -> dict[str, Cooldown]:
    cooldowns: dict[str, Cooldown] = {}
    for name, value in options.get("exclude-newer-package", {}).items():
        if isinstance(value, str):
            value = {"timestamp": value}
        fields: dict[str, str] = value if isinstance(value, dict) else {}
        cooldowns[normalize(name)] = Cooldown.parse(fields.get("span"), fields.get("timestamp"))
    return cooldowns


def locked_versions(lock: Toml) -> tuple[Versions, Versions]:
    """uv.lock's versions of the packages it takes from PyPI, and of those it takes elsewhere.

    The project itself and other workspace members (editable or virtual) are in neither.
    """
    on_pypi: defaultdict[str, set[str]] = defaultdict(set)
    elsewhere: defaultdict[str, set[str]] = defaultdict(set)
    for package in lock.get("package", []):
        source = package.get("source", {})
        registry = source.get("registry")
        if registry is not None and registry.rstrip("/") == INDEX.rstrip("/"):
            target = on_pypi
        elif registry is not None or source.keys() & {"git", "url", "path"}:
            target = elsewhere
        else:
            continue
        target[normalize(package["name"])].add(package.get("version", ""))
    return (
        {name: parse_versions(texts) for name, texts in on_pypi.items()},
        {name: parse_versions(texts) for name, texts in elsewhere.items()},
    )


def workspace_pyprojects() -> list[Toml]:
    """The root pyproject.toml and those of the members ``[tool.uv.workspace]`` lists."""
    root = read_toml(Path("pyproject.toml"))
    workspace = root.get("tool", {}).get("uv", {}).get("workspace", {})
    excluded = {p for pattern in workspace.get("exclude", []) for p in Path().glob(pattern)}
    members = sorted(
        {
            directory / "pyproject.toml"
            for pattern in workspace.get("members", [])
            for directory in Path().glob(pattern)
            if directory not in excluded and (directory / "pyproject.toml").is_file()
        }
    )
    return [root, *map(read_toml, members)]


def dependency_specs(pyproject: Toml) -> Iterator[str]:
    project = pyproject.get("project", {})
    yield from project.get("dependencies", [])
    for group in project.get("optional-dependencies", {}).values():
        yield from group
    for group in pyproject.get("dependency-groups", {}).values():
        yield from (spec for spec in group if isinstance(spec, str))


def pins_by_name(specs: Iterable[str]) -> Pins:
    """Each requirement's version range, by package; unparsable requirements are skipped."""
    pins: defaultdict[str, list[SpecifierSet]] = defaultdict(list)
    for spec in specs:
        try:
            requirement = Requirement(spec)
        except InvalidRequirement:
            continue
        pins[normalize(requirement.name)].append(requirement.specifier)
    return dict(pins)


def manifest_pins(lock: Toml, kind: str) -> Pins:
    """uv.lock's ``[manifest]`` ``constraints`` or ``overrides``, by package."""
    pins: defaultdict[str, list[SpecifierSet]] = defaultdict(list)
    for entry in lock.get("manifest", {}).get(kind, []):
        try:
            specifier = SpecifierSet(entry.get("specifier", ""))
        except InvalidSpecifier:
            continue
        if specifier:
            pins[normalize(entry["name"])].append(specifier)
    return dict(pins)


def constrained_updates() -> Versions:
    """The versions ``uv lock --upgrade`` would move each package to, within pins and cooldown."""
    command = ["uv", "lock", "--upgrade", "--dry-run"]
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        sys.exit(f"{' '.join(command)} failed:\n{proc.stderr}")
    updates: defaultdict[str, set[str]] = defaultdict(set)
    for line in (proc.stdout + proc.stderr).splitlines():
        if m := UPDATE_LINE.match(line.strip()):
            updates[normalize(m["name"])].add(m["new"])
    return {name: parse_versions(texts) for name, texts in updates.items()}


def locked_dependents(lock: Toml) -> Dependents:
    """Each package's PyPI dependents in uv.lock, with the metadata URL of their locked wheel."""
    dependents: defaultdict[str, list[tuple[str, str]]] = defaultdict(list)
    for package in lock.get("package", []):
        registry = package.get("source", {}).get("registry", "")
        wheels = package.get("wheels", [])
        if registry.rstrip("/") != INDEX.rstrip("/") or not wheels:
            continue
        deps = [*package.get("dependencies", [])]
        for group in package.get("optional-dependencies", {}).values():
            deps.extend(group)
        url = f"{wheels[0]['url']}.metadata"
        for name in dict.fromkeys(normalize(dep["name"]) for dep in deps):
            dependents[name].append((normalize(package["name"]), url))
    return dict(dependents)


def fetch_requires(url: str) -> list[str]:
    """A wheel's ``Requires-Dist`` lines, from its metadata file; empty when it cannot be read."""
    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            metadata = Parser().parsestr(response.read().decode())
    except OSError, ValueError:
        return []
    return metadata.get_all("Requires-Dist") or []


def blockers(project: Project, name: str, version: Version) -> str:
    """The locked dependents whose requirement on ``name`` excludes ``version``."""
    found: list[str] = []
    for dependent, url in project.dependents.get(name, []):
        pins = pins_by_name(fetch_requires(url)).get(name, [])
        found += [f"{dependent} {pin}" for pin in pins if not allows(pin, version)]
    return " | ".join(found)


@dataclass(frozen=True)
class Project:
    """What uv.lock and the workspace's pyproject.toml files say about the dependencies."""

    on_pypi: Versions
    elsewhere: Versions
    constrained: Versions
    pins: Pins
    constraints: Pins
    overrides: Pins
    build_pins: Pins
    default_cooldown: Cooldown
    package_cooldowns: dict[str, Cooldown]
    dependents: Dependents

    @classmethod
    def load(cls) -> Project:
        lock = read_toml(Path("uv.lock"))
        if not lock:
            sys.exit("uv.lock not found: run this from the project root")
        options = lock.get("options", {})
        on_pypi, elsewhere = locked_versions(lock)
        pyprojects = workspace_pyprojects()
        build_specs = (s for p in pyprojects for s in p.get("build-system", {}).get("requires", []))
        return cls(
            on_pypi=on_pypi,
            elsewhere=elsewhere,
            constrained=constrained_updates(),
            pins=pins_by_name(s for p in pyprojects for s in dependency_specs(p)),
            constraints=manifest_pins(lock, "constraints"),
            overrides=manifest_pins(lock, "overrides"),
            build_pins={
                name: pins
                for name, pins in pins_by_name(build_specs).items()
                if name not in on_pypi and name not in elsewhere
            },
            default_cooldown=Cooldown.parse(
                options.get("exclude-newer-span"), options.get("exclude-newer")
            ),
            package_cooldowns=package_cooldowns(options),
            dependents=locked_dependents(lock),
        )

    def cooldown(self, name: str) -> Cooldown:
        return self.package_cooldowns.get(name, self.default_cooldown)


def file_version(filename: str) -> Version | None:
    try:
        if filename.endswith(".whl"):
            return parse_wheel_filename(filename)[1]
        return parse_sdist_filename(filename)[1]
    except ValueError:
        return None


def fetch_index(name: str) -> Toml:
    request = urllib.request.Request(
        f"{INDEX}{name}/",
        headers={"Accept": "application/vnd.pypi.simple.v1+json", "Accept-Encoding": "gzip"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        body = response.read()
        if response.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
    return json.loads(body)


def upload_times(index: Toml) -> Releases:
    """Each release's earliest upload time, yanked files left out."""
    uploaded: Releases = {}
    for file in index.get("files", []):
        if file.get("yanked") or not file.get("upload-time"):
            continue
        if (version := file_version(file["filename"])) is None:
            continue
        at = datetime.fromisoformat(file["upload-time"])
        uploaded[version] = min(at, uploaded.get(version, at))
    return uploaded


def lookup(name: str) -> Lookup:
    """The package's releases on PyPI, or why PyPI could not be read once every attempt failed."""
    error = ""
    for _ in range(ATTEMPTS):
        try:
            return upload_times(fetch_index(name))
        except (OSError, ValueError) as exc:
            error = str(exc) or type(exc).__name__
    return error


def stable(releases: Releases) -> list[Version]:
    return sorted(v for v in releases if not v.is_prerelease)


def allows(pin: SpecifierSet, version: Version) -> bool:
    return pin.contains(version, prereleases=True)


def lower_bound(pins: Iterable[SpecifierSet]) -> Version | None:
    """The highest version the pins' ``~=``, ``>=`` and ``==`` clauses name."""
    bounds = (
        parse_version(clause.version)
        for pin in pins
        for clause in pin
        if clause.operator in ("~=", ">=", "==")
    )
    return max((v for v in bounds if v is not None), default=None)


def pin_text(
    pins: Iterable[SpecifierSet],
    constraints: Iterable[SpecifierSet] = (),
    overrides: Iterable[SpecifierSet] = (),
) -> str:
    ranges = [
        *(str(pin) for pin in pins if pin),
        *(f"{pin} (constraint)" for pin in constraints),
        *(f"{pin} (override)" for pin in overrides),
    ]
    return " | ".join(dict.fromkeys(ranges))


def availability(
    ready: datetime | None, now: datetime, reachable: bool, pinned: bool, blockers: str = ""
) -> str:
    """The Available cell of a release whose cooldown ends at ``ready`` (None: never)."""
    if ready is None:
        wait = "exclude-newer"
    elif ready > now:
        local = ready.astimezone()
        wait = f"{local:%b} {local.day} {local:%H:%M}"
    else:
        wait = ""
    if pinned:
        return f"pinned, {wait}" if wait else "pinned"
    held = f"held back by {blockers}" if blockers else "held back"
    return wait or ("now" if reachable else held)


def is_ready(cooldown: Cooldown, uploaded: datetime, now: datetime) -> bool:
    return (ends := cooldown.ends(uploaded)) is not None and ends <= now


def dependency_rows(
    project: Project, lookups: dict[str, Lookup], now: datetime, ready_only: bool
) -> list[Row]:
    """The locked packages with a newer release, and those from elsewhere uv would update.

    uv resolves the whole workspace at once, so a release is pinned when any pin excludes it.
    """
    rows: list[Row] = []
    from_elsewhere = project.constrained.keys() & project.elsewhere.keys()
    for name in sorted(project.on_pypi.keys() | from_elsewhere):
        current = project.on_pypi.get(name) or project.elsewhere.get(name, set())
        constrained = project.constrained.get(name, set())
        pins = project.pins.get(name, [])
        constraints = project.constraints.get(name, [])
        overrides = project.overrides.get(name, [])
        lead = (name, pin_text(pins, constraints, overrides), join(current), join(constrained))
        found = lookups.get(name, {})
        if isinstance(found, str):
            rows.append(Row(lead, [(NONE, "lookup failed")]))
            continue
        floor = max(current, default=None)
        cooldown = project.cooldown(name)
        newer = [
            v
            for v in stable(found)
            if (floor is None or v > floor)
            and (not ready_only or is_ready(cooldown, found[v], now))
        ]
        if not newer:
            if constrained:
                rows.append(Row(lead, [(join(constrained), "now")]))
            continue
        reach = max(constrained, default=None)
        cells: list[tuple[str, str]] = []
        for v in newer:
            reachable = reach is not None and v <= reach
            pinned = not all(allows(pin, v) for pin in [*pins, *constraints, *overrides])
            ready = cooldown.ends(found[v])
            held = not (reachable or pinned) and ready is not None and ready <= now
            why = blockers(project, name, v) if held else ""
            cells.append((str(v), availability(ready, now, reachable, pinned, why)))
        rows.append(Row(lead, cells))
    return rows


def build_rows(
    project: Project, lookups: dict[str, Lookup], now: datetime, ready_only: bool
) -> list[Row]:
    """The build requirements with a release newer than what builds install today.

    Each member builds on its own: builds get the newest release past its cooldown that each
    pin allows, and a release is pinned only when every pin excludes it.
    """
    rows: list[Row] = []
    for name, pins in sorted(project.build_pins.items()):
        found = lookups[name]
        if isinstance(found, str):
            rows.append(Row((name, pin_text(pins), NONE), [(NONE, "lookup failed")]))
            continue
        cooldown = project.cooldown(name)
        ready = [v for v in stable(found) if is_ready(cooldown, found[v], now)]
        gets = {max(allowed) for pin in pins if (allowed := [v for v in ready if allows(pin, v)])}
        floor = max(gets, default=None) or lower_bound(pins)
        newer = [v for v in ready if floor is None or v > floor]
        if not ready_only:
            newer = [v for v in stable(found) if floor is None or v > floor]
        if not newer:
            continue
        cells: list[tuple[str, str]] = []
        for v in newer:
            pinned = not any(allows(pin, v) for pin in pins)
            cells.append((str(v), availability(cooldown.ends(found[v]), now, True, pinned)))
        rows.append(Row((name, pin_text(pins), join(gets)), cells))
    return rows


def shown(newer: list[tuple[str, str]], full: bool) -> list[tuple[str, str]]:
    """The newest release, or with ``full`` the newest few after a count of the older ones."""
    if not full:
        return newer[-1:]
    hidden = len(newer) - MAX_VERSIONS
    return [(f"+{hidden} older", "")] * (hidden > 0) + newer[-MAX_VERSIONS:]


def markup(available: str) -> str:
    """Each part of an Available cell (``pinned, Dec 8 22:45``) in its colour, dates in yellow."""
    parts = (part for part in available.split(", ") if part)
    return ", ".join(f"[{style(part)}]{part}[/]" for part in parts)


def style(part: str) -> str:
    if part.startswith("held back"):
        return STYLES["held back"]
    return STYLES.get(part, "yellow")


def print_table(
    title: str, columns: tuple[tuple[str, str], ...], rows: list[Row], full: bool
) -> None:
    table = Table(title=title)
    for header, style in columns:
        table.add_column(header, style=style or None, no_wrap=True)
    for row in rows:
        if full and table.row_count:
            table.add_section()
        for i, (version, available) in enumerate(shown(row.newer, full)):
            lead = row.lead if i == 0 else ("",) * len(row.lead)
            table.add_row(*lead, version, markup(available))
    Console().print(table)


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument(
        "--all",
        action="store_true",
        help="also list releases still in their cooldown",
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help=f"as --all, listing up to {MAX_VERSIONS} newer releases per package",
    )
    args = parser.parse_args()
    full = args.full
    project = Project.load()
    names = [*project.on_pypi, *project.build_pins]
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        lookups = dict(zip(names, pool.map(lookup, names), strict=True))
    now = datetime.now(UTC)
    ready_only = not (args.all or full)
    rows = dependency_rows(project, lookups, now, ready_only)
    builds = build_rows(project, lookups, now, ready_only)
    if not rows and not builds:
        print("All dependencies are up to date.")
        return
    if rows:
        print_table("Outdated dependencies", COLUMNS, rows, full)
    if builds:
        print_table("Build requirements", BUILD_COLUMNS, builds, full)
    errors = Console(stderr=True)
    for name, reason in sorted(lookups.items()):
        if isinstance(reason, str):
            errors.print(
                f"[red]PyPI lookup failed for {name} after {ATTEMPTS} attempts:[/] {reason}"
            )


if __name__ == "__main__":
    main()
