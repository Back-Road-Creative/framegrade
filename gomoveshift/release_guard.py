"""Refuse to render or post on a Framegrade install older than the newest release.

The PC installs Framegrade from the commit the workspaces staging service pins
(``_active/svc-gomoveshift-video/pyproject.toml``; ``_ops/sync-staging.sh``), and the
workspaces release tick moves that pin to each new ``vX.Y.Z`` tag. 2026-12-05: the
repin to v0.3.222 failed CI and the pin sat at v0.3.221 while v0.3.222..v0.3.226
shipped; installed and pinned agreed, so ``health.heal.install_pending`` (installed
vs pinned) saw nothing, and ``health.launch.stale_pin_reason`` read a release list
cached for a day. Renders and posts ran on old code and nothing alerted.

Rule (one): the installed ``gomoveshift`` is older than the newest release tag, and
a release newer than the install has been known on this machine for more than
``GRACE`` (2 h). Installed-vs-pinned is not the rule: today's failure had them equal.
The grace covers a healthy release reaching the PC: tag to staging merge took 6 to
34 min (workspaces #6112..#6127), the install follows the next staging sync, and
health check rule 14 (``install_deferred``) alarms a held install after 30 min.
The workspaces tick's own ``STALE PIN`` alarm fires at 90 min, before this refuses.

Kinds: ``render`` and ``post`` (``command_kind``). The newest release is read with
``git ls-remote --tags`` at most every ``TTL`` (10 min) into a JSON cache that also
records when each release was first seen. A failed read uses a cached answer no
older than ``MAX_STALE`` (7 days), as ``health.launch.cached_latest_version`` does;
past that the newest release is unknown, and then
- ``render`` refuses (fail closed), as ``health.launch.stale_pin_reason`` does for a
  backlog launch ("Unknown is a refusal, never a guess");
- ``post`` goes ahead, as ``health publish``'s preflight does
  (``health.heal.install_pending``: "an unknown one is not a reason to hold").

Only a release install is judged: a ``gomoveshift`` imported from outside
``site-packages``/``dist-packages`` is a source checkout (development, CI), whose
version says nothing about a pin. ``health check`` reports the same gap from the
cache as the ``release_behind`` incident (``release_behind_rows``), so a refusal is
pushed by the existing incident path without a network read of its own.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

#: Where released versions are read from (``health.launch`` reads the same remote).
RELEASE_REMOTE_ENV = "GMS_RELEASE_REMOTE"
DEFAULT_RELEASE_REMOTE = "https://github.com/Back-Road-Creative/framegrade"
CACHE_ENV = "GMS_RELEASE_GUARD_CACHE"
GRACE = timedelta(hours=2)
TTL = timedelta(minutes=10)
MAX_STALE = timedelta(days=7)
#: Exit status of a refused command (EX_TEMPFAIL: retry once the install catches up).
EXIT_REFUSED = 75
KIND = "release_behind"

RENDER_COMMANDS = frozenset(
    {"drive", "pipeline", "process", "batch", "day-reels", "journal-day", "route-story-film"}
)
POST_COMMANDS = frozenset({"dispatch-queue", "publish-journal", "upload"})

_VERSION = re.compile(r"\d+(?:\.\d+)*")
_VERSION_TAG = re.compile(r"refs/tags/v(\d+(?:\.\d+)*)$")

Clock = Callable[[], datetime]


def version_key(text: str) -> Tuple[int, ...]:
    return tuple(int(p) for p in text.split("."))


def command_kind(args: Any) -> Optional[str]:
    """``render``, ``post`` or None for parsed CLI ``args``. A command with an ``--apply``
    switch is judged only with it (without it, it only reports)."""
    command = getattr(args, "command", None)
    kind = "render" if command in RENDER_COMMANDS else "post" if command in POST_COMMANDS else None
    if kind and getattr(args, "apply", True) is False:
        return None
    return kind


def default_cache_path() -> Path:
    env = os.environ.get(CACHE_ENV, "").strip()
    if env:
        return Path(env)
    base = os.environ.get("XDG_CACHE_HOME", "").strip() or str(Path.home() / ".cache")
    return Path(base) / "gomoveshift" / "release-guard.json"


def fetch_releases() -> List[str]:
    """Every ``vX.Y.Z`` on the release remote. Raises ``OSError`` when unreachable."""
    remote = os.environ.get(RELEASE_REMOTE_ENV, "").strip() or DEFAULT_RELEASE_REMOTE
    try:
        done = subprocess.run(  # noqa: S603 -- fixed git argv, remote from config
            ["git", "ls-remote", "--tags", "--refs", remote],  # noqa: S607
            capture_output=True, text=True, timeout=30, check=False,
        )  # fmt: skip
    except subprocess.SubprocessError as exc:
        raise OSError(f"git ls-remote {remote}: {exc}") from exc
    if done.returncode != 0:
        raise OSError(f"git ls-remote {remote} exited {done.returncode}: {done.stderr.strip()[-200:]}")  # fmt: skip
    found = [
        m.group(1) for ln in done.stdout.splitlines() if (m := _VERSION_TAG.search(ln.strip()))
    ]
    if not found:
        raise OSError(f"no vX.Y.Z release tags on {remote}")
    return found


def _read(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _when(text: Any) -> Optional[datetime]:
    try:
        moment = datetime.fromisoformat(str(text))
    except ValueError:
        return None
    return moment if moment.tzinfo else None


def cached_state(path: Path) -> Optional[Tuple[str, Dict[str, datetime], datetime]]:
    """``(latest, {version: first seen}, fetched_at)`` from the cache, else None."""
    data = _read(path)
    latest, fetched = data.get("latest"), _when(data.get("fetched_at"))
    seen_raw = data.get("first_seen")
    if not isinstance(latest, str) or not _VERSION.fullmatch(latest) or fetched is None:
        return None
    seen: Dict[str, datetime] = {}
    if isinstance(seen_raw, dict):
        for version, at in seen_raw.items():
            when = _when(at)
            if isinstance(version, str) and _VERSION.fullmatch(version) and when:
                seen[version] = when
    seen.setdefault(latest, fetched)
    return latest, seen, fetched


def release_state(
    path: Optional[Path] = None,
    fetch: Callable[[], List[str]] = fetch_releases,
    clock: Clock = lambda: datetime.now(timezone.utc),
) -> Optional[Tuple[str, Dict[str, datetime]]]:
    """``(latest, first seen per version)``, fetched at most every ``TTL``; a failed fetch
    falls back to a cache no older than ``MAX_STALE``; None when the newest is unknown."""
    path = Path(path) if path is not None else default_cache_path()
    now = clock()
    cached = cached_state(path)
    if cached and timedelta(0) <= now - cached[2] < TTL:
        return cached[0], cached[1]
    try:
        versions = fetch()
    except (OSError, ValueError, subprocess.SubprocessError):
        if cached and timedelta(0) <= now - cached[2] <= MAX_STALE:
            return cached[0], cached[1]
        return None
    seen = dict(cached[1]) if cached else {}
    for version in versions:
        seen.setdefault(version, now)
    latest = max(versions, key=version_key)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps({
            "latest": latest, "fetched_at": now.isoformat(),
            "first_seen": {v: t.isoformat() for v, t in sorted(seen.items())},
        }))  # fmt: skip
        tmp.replace(path)
    except OSError:
        pass  # an unwritable cache only costs the next run a fetch
    return latest, seen


def behind(
    installed: str, state: Tuple[str, Dict[str, datetime]], now: datetime
) -> Optional[Tuple[str, datetime]]:
    """``(latest, known since)`` when ``installed`` is older than the newest release and a
    newer release has been known for more than ``GRACE``, else None."""
    latest, seen = state
    if version_key(installed) >= version_key(latest):
        return None
    newer = [at for v, at in seen.items() if version_key(v) > version_key(installed)]
    since = min(newer) if newer else now
    return (latest, since) if now - since > GRACE else None


def is_release_install(package_dir: Path) -> bool:
    parts = Path(package_dir).resolve().parts
    return "site-packages" in parts or "dist-packages" in parts


def refusal(
    kind: str,
    *,
    installed: Optional[str] = None,
    package_dir: Optional[Path] = None,
    state_fn: Optional[Callable[[], Optional[Tuple[str, Dict[str, datetime]]]]] = None,
    clock: Clock = lambda: datetime.now(timezone.utc),
) -> Optional[str]:
    """Why a ``render``/``post`` may not run on this install, else None."""
    if kind not in ("render", "post"):
        raise ValueError(f"kind must be render or post, not {kind!r}")
    if installed is None or package_dir is None:
        import gomoveshift  # noqa: PLC0415 -- the package this process runs

        installed = installed or gomoveshift.__version__
        package_dir = package_dir or Path(gomoveshift.__file__).parent
    if not is_release_install(package_dir):
        return None
    state = (state_fn or release_state)()
    if state is None:
        if kind == "post":
            return None
        return (
            f"cannot determine the newest framegrade release (no tag list for {MAX_STALE.days} days); "
            f"not rendering on an unverified install of {installed}"
        )
    found = behind(installed, state, clock())
    if found is None:
        return None
    latest, since = found
    verb = "rendering" if kind == "render" else "posting"
    return (
        f"installed framegrade {installed} is older than release {latest}, known since "
        f"{since.isoformat(timespec='minutes')} (over {int(GRACE.total_seconds() // 3600)} h): "
        f"the workspaces pin or the PC install is stuck; not {verb} on old code"
    )


def gate(args: Any, **kw: Any) -> Optional[str]:
    """The refusal for parsed CLI ``args``, else None (not a render/post, or allowed)."""
    kind = command_kind(args)
    return refusal(kind, **kw) if kind else None


def release_behind_rows(
    installed: Optional[str],
    now: datetime,
    now_iso: str,
    notes: List[str],
    cache_path: Optional[Path] = None,
) -> Optional[List[Dict[str, Any]]]:
    """``health check``'s ``release_behind`` rule, from the cache only (no network): one
    row while the installed version is behind past ``GRACE``; [] when it is not; None
    (noted) when the installed version or the cache is unknown."""
    from .health.store import new_incident  # noqa: PLC0415

    cached = cached_state(Path(cache_path) if cache_path is not None else default_cache_path())
    if not installed or cached is None:
        notes.append(f"rule {KIND} not evaluated: installed version or release cache unknown")
        return None
    found = behind(installed, (cached[0], cached[1]), now)
    if found is None:
        return []
    latest, since = found
    return [
        new_incident(
            KIND, KIND, f"{KIND}.json", now_iso, installed_version=installed,
            latest_version=latest, known_since=since.isoformat(),
        )
    ]  # fmt: skip


def message(row: Dict[str, Any]) -> str:
    return (
        f"Framegrade {row['installed_version']} is installed but release {row['latest_version']} "
        f"has been out since {row['known_since']}: renders and posts are refused until the "
        "workspaces pin and the PC install catch up. Check the framegrade-release-tick log "
        "(STALE PIN) and the open chore/repin-framegrade PR."
    )


def main_gate(args: Any) -> Optional[int]:
    """For ``cli.main``: print the refusal and return ``EXIT_REFUSED``, else None."""
    why = gate(args)
    if why is None:
        return None
    print(f"REFUSED (stale framegrade install): {why}", file=sys.stderr)
    return EXIT_REFUSED
