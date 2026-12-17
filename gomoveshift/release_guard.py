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

Rule (two, ``render`` only): the installed commit must be framegrade ``main``'s head.
2026-12-06: #887 and #888 merged after v0.3.238 was released and renders went on running
v0.3.238, the newest release, so rule one saw nothing. Merged code takes effect before
anything renders: a release install whose commit (pip's ``direct_url.json``, else the
peeled commit of its own ``vX.Y.Z`` tag) is not ``main``'s head refuses every render, with
no grace, until the merges are released, repinned and installed. ``main``'s head comes
from the same ``git ls-remote`` read and cache as the tags (``remote_state``), so it costs
no extra network call; an unknown head or an unknown install commit refuses the render
(fail closed). Posts keep rule one only. A refusal sends one phone alert per stuck
install (``alert_once``, keyed by kind and installed version); ``RENDER_COMMANDS`` and its tests list every render
path (long forms, photo reels, day reels, journal days, Route Story films), and
``tests/test_release_guard.py`` fails on a CLI command or ``__main__`` module that is in no
list.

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

#: Every top-level CLI command is in exactly one of these three sets, and every ``photos``
#: sub-command in one of the two ``PHOTOS_*`` sets (``tests/test_release_guard.py`` fails on
#: a command in none, so a new render entry point cannot skip the gate unnoticed).
RENDER_COMMANDS = frozenset(
    {"drive", "pipeline", "process", "batch", "day-reels", "journal-day", "route-story-film"}
)
POST_COMMANDS = frozenset({"dispatch-queue", "publish-journal", "upload"})
#: Neither renders nor posts (reads, reports, set-up, ledgers, verification proofs never
#: posted, rehearsals on copies), or only launches gated children (``console``).
OTHER_COMMANDS = frozenset(
    {
        "analyze", "server", "console", "scan", "cleanup", "ingest", "find-stops",
        "enqueue-plan", "enqueue-asset", "journal-captions", "journal-secret", "spend", "llm-check",
        "used-media", "reel-audio", "queue", "rehearse", "drill", "review-set",
        "publishing-status", "catalog-inventory", "catalog-classify", "catalog-fetch",
        "catalog-retire-title", "metrics", "platform-decline", "post-anomaly",
        "library-hygiene", "doctor", "comments", "youtube-auth", "schedule", "health",
        "status", "sync-site", "reconcile-playlists", "clip-claims", "route-story-prepare",
        "route-story-proof", "route-story-verify", "photos", "privacy-road", "narrate",
    }
)  # fmt: skip
#: ``photos <sub>``: the ones that develop, stack or encode stills into postable media.
PHOTOS_RENDER_COMMANDS = frozenset(
    {"generate", "ingest", "sort", "develop", "reel", "daylight-timelapse", "astro", "night",
     "astro-combine", "batch"}
)  # fmt: skip
PHOTOS_OTHER_COMMANDS = frozenset(
    {"publish", "fetch-models", "astro-inspect", "release", "status", "cleanup"}
)
#: ``day-reels`` renders only on ``run`` (the default); its queue actions only read or
#: record a decision.
DAY_REELS_RENDER_ACTIONS = frozenset({None, "run"})
#: Beside the cache: the refusals already alerted on (``alert_once``).
ALERT_FILE = "release-guard-alerted.json"

_VERSION = re.compile(r"\d+(?:\.\d+)*")
_VERSION_TAG = re.compile(r"refs/tags/v(\d+(?:\.\d+)*)$")
_SHA = re.compile(r"[0-9a-f]{40}")

Clock = Callable[[], datetime]


def version_key(text: str) -> Tuple[int, ...]:
    return tuple(int(p) for p in text.split("."))


def command_kind(args: Any) -> Optional[str]:
    """``render``, ``post`` or None for parsed CLI ``args``. A command with an ``--apply``
    switch is judged only with it (without it, it only reports)."""
    command = getattr(args, "command", None)
    kind = "render" if command in RENDER_COMMANDS else "post" if command in POST_COMMANDS else None
    if command == "photos" and getattr(args, "photos_command", None) in PHOTOS_RENDER_COMMANDS:
        kind = "render"
    if command == "day-reels" and getattr(args, "action", None) not in DAY_REELS_RENDER_ACTIONS:
        kind = None
    if kind and getattr(args, "apply", True) is False:
        return None
    return kind


def default_cache_path() -> Path:
    env = os.environ.get(CACHE_ENV, "").strip()
    if env:
        return Path(env)
    base = os.environ.get("XDG_CACHE_HOME", "").strip() or str(Path.home() / ".cache")
    return Path(base) / "gomoveshift" / "release-guard.json"


def fetch_remote() -> Dict[str, Any]:
    """``{"versions": [...], "tags": {version: commit}, "main": sha}`` from one
    ``git ls-remote`` of the release remote: every ``vX.Y.Z`` tag (peeled to its commit) and
    ``main``'s head. Raises ``OSError`` when unreachable or when either is missing."""
    remote = os.environ.get(RELEASE_REMOTE_ENV, "").strip() or DEFAULT_RELEASE_REMOTE
    try:
        done = subprocess.run(  # noqa: S603 -- fixed git argv, remote from config
            ["git", "ls-remote", remote, "refs/heads/main", "refs/tags/v*"],  # noqa: S607
            capture_output=True, text=True, timeout=30, check=False,
        )  # fmt: skip
    except subprocess.SubprocessError as exc:
        raise OSError(f"git ls-remote {remote}: {exc}") from exc
    if done.returncode != 0:
        raise OSError(f"git ls-remote {remote} exited {done.returncode}: {done.stderr.strip()[-200:]}")  # fmt: skip
    return parse_ls_remote(done.stdout, remote)


def parse_ls_remote(text: str, remote: str = "the release remote") -> Dict[str, Any]:
    tags: Dict[str, str] = {}
    peeled: Dict[str, str] = {}
    main: Optional[str] = None
    for line in text.splitlines():
        sha, _, ref = line.strip().partition("\t")
        if not _SHA.fullmatch(sha):
            continue
        if ref == "refs/heads/main":
            main = sha
        elif ref.endswith("^{}") and (m := _VERSION_TAG.search(ref[:-3])):
            peeled[m.group(1)] = sha
        elif m := _VERSION_TAG.search(ref):
            tags[m.group(1)] = sha
    if not tags:
        raise OSError(f"no vX.Y.Z release tags on {remote}")
    if main is None:
        raise OSError(f"no refs/heads/main on {remote}")
    tags.update(peeled)  # an annotated tag names its commit only peeled
    return {"versions": sorted(tags, key=version_key), "tags": tags, "main": main}


def fetch_releases() -> List[str]:
    """Every ``vX.Y.Z`` on the release remote. Raises ``OSError`` when unreachable."""
    return list(fetch_remote()["versions"])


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


def _cached_head(path: Path) -> Tuple[Optional[str], Dict[str, str]]:
    """``(main head, {version: commit})`` from the cache; ``(None, {})`` for a cache written
    before rule two."""
    data = _read(path)
    main = data.get("main")
    tags = data.get("tags") if isinstance(data.get("tags"), dict) else {}
    return (
        main if isinstance(main, str) and _SHA.fullmatch(main) else None,
        {
            v: c
            for v, c in tags.items()
            if isinstance(v, str)
            and _VERSION.fullmatch(v)
            and isinstance(c, str)
            and _SHA.fullmatch(c)
        },
    )


def remote_state(
    path: Optional[Path] = None,
    fetch: Callable[[], Any] = fetch_remote,
    clock: Clock = lambda: datetime.now(timezone.utc),
) -> Optional[Dict[str, Any]]:
    """``{"latest", "seen", "main", "tags"}``, fetched at most every ``TTL``; a failed fetch
    falls back to a cache no older than ``MAX_STALE``; None when the newest release is
    unknown. ``fetch`` answers ``fetch_remote``'s dict (or, from older callers, a bare
    version list, which leaves ``main`` unknown)."""
    path = Path(path) if path is not None else default_cache_path()
    now = clock()
    cached = cached_state(path)

    def answer(latest: str, seen: Dict[str, datetime]) -> Dict[str, Any]:
        main, tags = _cached_head(path)
        return {"latest": latest, "seen": seen, "main": main, "tags": tags}

    if cached and timedelta(0) <= now - cached[2] < TTL:
        return answer(cached[0], cached[1])
    try:
        got = fetch()
    except (OSError, ValueError, subprocess.SubprocessError):
        if cached and timedelta(0) <= now - cached[2] <= MAX_STALE:
            return answer(cached[0], cached[1])
        return None
    if isinstance(got, dict):
        versions, tags, main = list(got["versions"]), dict(got.get("tags") or {}), got.get("main")
    else:
        versions, tags, main = list(got), {}, None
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
            "main": main, "tags": tags,
        }))  # fmt: skip
        tmp.replace(path)
    except OSError:
        pass  # an unwritable cache only costs the next run a fetch
    return {"latest": latest, "seen": seen, "main": main, "tags": tags}


def release_state(
    path: Optional[Path] = None,
    fetch: Callable[[], Any] = fetch_remote,
    clock: Clock = lambda: datetime.now(timezone.utc),
) -> Optional[Tuple[str, Dict[str, datetime]]]:
    """``(latest, first seen per version)`` from ``remote_state``; None when unknown."""
    state = remote_state(path, fetch, clock)
    return (state["latest"], state["seen"]) if state else None


def head_state(
    path: Optional[Path] = None, **kw: Any
) -> Optional[Tuple[Optional[str], Dict[str, str]]]:
    """``(main head, {version: commit})`` from ``remote_state`` (the cache inside ``TTL``,
    so a call right after ``release_state`` reads no network); None when unknown."""
    state = remote_state(path, **kw)
    return (state["main"], state["tags"]) if state else None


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


def installed_commit() -> Optional[str]:
    """The commit pip installed this ``gomoveshift`` from (PEP 610 ``direct_url.json``)."""
    from .health.store import _installed_commit  # noqa: PLC0415

    return _installed_commit()


def behind_main(
    installed: str, commit: Optional[str], head: Optional[Tuple[Optional[str], Dict[str, str]]]
) -> Optional[str]:
    """Rule two: why the install is not ``main``'s head, else None. ``commit`` is the
    installed commit (else the peeled commit of the installed version's own tag)."""
    main, tags = head if head else (None, {})
    if main is None:
        return (
            "cannot determine framegrade main's head; "
            f"not rendering on an unverified install of {installed}"
        )
    commit = commit or tags.get(installed)
    if commit is None:
        return (
            f"cannot tell which commit framegrade {installed} was installed from; "
            "not rendering on an unverified install"
        )
    if commit == main:
        return None
    return (
        f"framegrade main ({main[:12]}) has merges the installed {installed} ({commit[:12]}) "
        "lacks: merged code must be released, repinned and installed before anything "
        "renders; not rendering on old code"
    )


def refusal(
    kind: str,
    *,
    installed: Optional[str] = None,
    package_dir: Optional[Path] = None,
    state_fn: Optional[Callable[[], Optional[Tuple[str, Dict[str, datetime]]]]] = None,
    head_fn: Optional[Callable[[], Optional[Tuple[Optional[str], Dict[str, str]]]]] = None,
    commit_fn: Optional[Callable[[], Optional[str]]] = None,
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
    if found is not None:
        latest, since = found
        verb = "rendering" if kind == "render" else "posting"
        return (
            f"installed framegrade {installed} is older than release {latest}, known since "
            f"{since.isoformat(timespec='minutes')} (over {int(GRACE.total_seconds() // 3600)} h): "
            f"the workspaces pin or the PC install is stuck; not {verb} on old code"
        )
    if kind == "render":
        return behind_main(installed, (commit_fn or installed_commit)(), (head_fn or head_state)())
    return None


def alert_once(
    why: str, key: str, path: Optional[Path] = None, send: Optional[Callable[[str], Any]] = None
) -> bool:
    """One phone alert per refused ``key``: True when it went out now. A key already
    delivered is not sent again; an undelivered one is retried on the next refusal through
    the console's notify outbox (its backoff). Never raises."""
    path = Path(path) if path is not None else default_cache_path().with_name(ALERT_FILE)
    done = _read(path)
    if key in done:
        return False
    try:
        if send is None:
            from .console import notify  # noqa: PLC0415

            def send(text: str) -> Any:
                return notify._deliver(  # noqa: SLF001 -- the outbox's own retry/backoff
                    None, "render_refused", key,
                    lambda: notify.notify("render_refused", {"key": key}, text),
                )  # fmt: skip

        if send(why) is not True:
            return False
        done[key] = datetime.now(timezone.utc).isoformat()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(dict(sorted(done.items())[-50:])))
        tmp.replace(path)
        return True
    except Exception:  # noqa: BLE001 -- an alert must never change the refusal
        return False


def _alert(kind: str, why: str, installed: Optional[str] = None) -> None:
    """One alert per (kind, installed version): a stuck install is one alert however many
    renders it refuses and however often ``main`` moves meanwhile; the next install is a
    new episode."""
    if installed is None:
        import gomoveshift  # noqa: PLC0415

        installed = gomoveshift.__version__
    alert_once(f"Not rendering: {why}" if kind == "render" else why, f"{kind}:{installed}")


def require(kind: str, **kw: Any) -> Optional[str]:
    """``refusal`` plus one alert per stuck install, for a render entry point outside
    ``cli.main`` (the media bridge's preview adapter, ``python -m`` render modules)."""
    why = refusal(kind, **kw)
    if why is not None:
        _alert(kind, why, kw.get("installed"))
    return why


def exit_if_refused(kind: str = "render") -> None:
    """For a ``python -m`` render entry point: print the refusal and exit ``EXIT_REFUSED``."""
    why = require(kind)
    if why is not None:
        print(f"REFUSED (stale framegrade install): {why}", file=sys.stderr)
        raise SystemExit(EXIT_REFUSED)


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
    """For ``cli.main``: print the refusal, alert once and return ``EXIT_REFUSED``, else None."""
    why = gate(args)
    if why is None:
        return None
    print(f"REFUSED (stale framegrade install): {why}", file=sys.stderr)
    kind = command_kind(args)
    if kind is not None:
        _alert(kind, why)
    return EXIT_REFUSED
