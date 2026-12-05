"""The walls around a rehearsal: a copy of the data, a simulated clock, and no way out.

:func:`refuse_live` refuses a data root that is, holds, or points at the live queue.
:class:`Sandbox` then runs the real code with:

- every ``GMS_*`` home and the incidents, console and spool paths pointed into the
  copy (a ``GMS_*`` variable naming another path is dropped and listed), and
  ``get_config()`` answering the rehearsal's copy of the config;
- a simulated clock (freezegun, ticking from the moment the rehearsal names);
  ``time.sleep`` moves that clock instead of waiting;
- Graph and YouTube answered by the recording fakes (:mod:`.fakes`), the journal site
  by :class:`~.fakes.FakeSite`, a phone push recorded as an alert, and EVERY other
  connection refused at the socket (so a code path the fakes do not know about fails
  loudly instead of reaching a platform);
- every file write outside the copy (and the temp dir) refused, so a live sidecar,
  ledger or queue can be read but never changed.
"""

from __future__ import annotations

import builtins
import io
import json
import os
import shutil
import socket
import sqlite3
import sys
import tempfile
import time
import urllib.error
import urllib.request
from contextlib import ExitStack
from datetime import datetime, timezone
from email.message import Message
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from unittest import mock
from urllib.parse import urlsplit

from .fakes import (
    FAKE_IG_USER_ID,
    FAKE_PAGE_ID,
    GRAPH_HOST,
    RUPLOAD_HOST,
    FakeGraph,
    FakeSite,
    FakeYouTube,
    Recorder,
    sha256_of,
)

QUEUE_DB = "social_queue.sqlite3"
#: Where a phone push goes during a rehearsal: recorded as an alert, never sent.
PUSH_URL = "https://push.rehearsal.invalid/alerts"
#: Path-valued variables the sandbox sets itself; every other one naming a path is dropped.
#: Standard-library plumbing that keeps real time inside the simulated clock.
_REAL_TIME_MODULES = ("subprocess", "selectors", "threading", "concurrent", "asyncio")
_REAL_SLEEP = time.sleep

_HOMES = {
    "GMS_DATA_HOME": "home",
    "GMS_CACHE_HOME": "cache",
    "GMS_CONFIG_HOME": "config",
    "GMS_STAGING_DIR": "home/input",
    "GMS_CONSOLE_DATA_DIR": "console",
    "GMS_HEALTH_INCIDENTS_DIR": "incidents",
}
#: The media bridge's spool (the photo posts) in the copy: ``<root>/spool/social_queue.sqlite3``.
SPOOL_NAME = "spool/" + QUEUE_DB


def spool_db(root: Path) -> Path:
    return Path(root) / SPOOL_NAME


class LiveRefusedError(RuntimeError):
    """The data root is (or reaches) the live data: the rehearsal will not run."""


class OutboundRefusedError(ConnectionError):
    """A rehearsal tried to reach something no fake answers; nothing was sent."""


class WriteRefusedError(PermissionError):
    """A rehearsal tried to write outside its copy; nothing was written."""


def live_paths(config) -> Dict[str, Path]:
    """The live locations a rehearsal must never be: read with the caller's own env."""
    from ...paths import gms_config_home, gms_data_home

    storage = Path(config.seo.storage_path).expanduser()
    found = {
        "queue_dir": storage,
        "queue_db": storage / QUEUE_DB,
        "data_home": gms_data_home(),
        "config_home": gms_config_home(),
    }
    spool = os.environ.get("GMS_PHOTO_POST_QUEUE_DB", "").strip()
    if spool:
        found["photo_post_spool"] = Path(spool).expanduser()
    return found


def _same(a: Path, b: Path) -> bool:
    try:
        return a.exists() and b.exists() and os.path.samefile(a, b)
    except OSError:
        return False


def refuse_live(root: Path, config) -> Path:
    """``root`` resolved, or :class:`LiveRefusedError` when it is a live location, holds
    one, or its queue file is (a link to) the live queue."""
    root = Path(root).expanduser()
    resolved = root.resolve()
    live = live_paths(config)
    for name, path in live.items():
        target = Path(path).resolve()
        if resolved == target or _same(resolved, target):
            raise LiveRefusedError(f"--data-root {root} is the live {name} ({path}); use a copy")
        if name.endswith("_db") or name == "photo_post_spool":
            continue
        if target != resolved and resolved in target.parents:
            raise LiveRefusedError(f"--data-root {root} holds the live {name} ({path}); use a copy")
    copy_db = queue_dir(resolved) / QUEUE_DB
    if copy_db.is_symlink():
        raise LiveRefusedError(f"{copy_db} is a link; the rehearsal needs a real copy")
    for name in ("queue_db", "photo_post_spool"):
        if name in live and (
            _same(copy_db, live[name]) or _same(resolved / SPOOL_NAME, live[name])
        ):
            raise LiveRefusedError(f"{copy_db} is the live {name}; use a copy")
    return resolved


def queue_dir(root: Path) -> Path:
    """The copy's queue directory (``seo.storage_path`` during the rehearsal)."""
    return Path(root) / "queue"


def mirror_credentials(config, root: Path) -> List[str]:
    """Placeholders in the copy for the credential files the live machine HAS, so the
    drain's credential check reads the live machine's truth; no token is copied (the
    fakes answer at the network call, so none is needed). Returns the files mirrored."""
    from ...cli.handlers.pub_status import _CREDENTIAL_FILENAMES

    live = Path(str(config.seo.credentials_dir)).expanduser().parent
    copy = Path(root) / "credentials"
    copy.mkdir(parents=True, exist_ok=True)
    mirrored = []
    for name in sorted(set(_CREDENTIAL_FILENAMES.values())):
        target = copy / name
        if not target.exists() and (live / name).exists():
            target.write_text(
                "rehearsal placeholder: the live file exists; no token here\n", encoding="utf-8"
            )
            mirrored.append(name)
    return mirrored


def rehearsal_config(config, root: Path):
    """A copy of ``config`` that keeps its routes and cadence but stores in ``root``.
    TikTok is never routed: a day reel never goes there, and its pack sweep writes
    files for the owner."""
    copy = config.model_copy(deep=True)
    copy.seo.storage_path = str(queue_dir(root))
    # The credential files are read from this folder's parent (pub_status, meta_auth).
    copy.seo.credentials_dir = str(Path(root) / "credentials" / "keys")
    copy.drive.publishing_route_tiktok = "off"
    return copy


class _SiteResponse(io.BytesIO):
    """What ``urllib`` hands back for a 2xx answer."""

    def __init__(self, url: str, status: int, body: bytes) -> None:
        super().__init__(body)
        self.status = self.code = status
        self.url = url
        self.headers = self.msg = Message()
        self.reason = "OK"

    def getcode(self) -> int:
        return self.status

    def geturl(self) -> str:
        return self.url

    def info(self) -> Message:
        return self.headers


class Sandbox:
    """Enter to run code against the copy at ``root``; ``clock`` moves the simulated time."""

    def __init__(
        self,
        root: Path,
        config,
        *,
        start: datetime,
        site: Optional[FakeSite] = None,
        recorder: Optional[Recorder] = None,
        facebook_auto_story: bool = True,
    ) -> None:
        self.root = Path(root)
        self.config = config
        self.start = start
        self.rec = recorder or Recorder()
        self.graph = FakeGraph(self.rec, facebook_auto_story=facebook_auto_story)
        self.youtube = FakeYouTube(self.rec)
        self.site = site or FakeSite(self.rec, "{}", {})
        self.pushes: List[Dict[str, Any]] = []
        self.blocked: List[str] = []
        self.refused_writes: List[str] = []
        self.dropped_env: List[str] = []
        #: Instagram gets the Reels in-spec transcode of the file: {input sha: output sha}.
        self.transcodes: Dict[str, str] = {}
        self._stack: Optional[ExitStack] = None
        self._frozen = None
        self._allowed = [self.root.resolve(), Path(tempfile.gettempdir()).resolve()]

    # --- the clock ----------------------------------------------------------------
    def now(self) -> datetime:
        return datetime.now(timezone.utc)

    def at(self, when: datetime) -> None:
        """Move the simulated clock to ``when`` (it keeps ticking from there)."""
        self._frozen.move_to(when)

    def _sleep(self, seconds: float) -> None:
        """A wait in the code under rehearsal moves the simulated clock instead of
        stalling; a wait inside the standard library's process and thread plumbing
        (``subprocess`` polling ffprobe, say) really waits, on the real clock, or a
        30-second ffprobe timeout would expire in a few spins of a busy loop."""
        caller = sys._getframe(1).f_globals.get("__name__", "")
        if caller.split(".")[0] in _REAL_TIME_MODULES:
            _REAL_SLEEP(seconds)
            return
        if seconds and seconds > 0:
            self._frozen.tick(float(seconds))

    # --- the walls ----------------------------------------------------------------
    def _inside(self, path: Any) -> bool:
        try:
            resolved = Path(os.fspath(path)).resolve()
        except (TypeError, ValueError, OSError):
            return True  # an fd or an odd object: not a path this guard can judge
        return any(resolved == a or a in resolved.parents for a in self._allowed)

    def _refuse_write(self, path: Any, what: str) -> None:
        if isinstance(path, int):
            return
        if not self._inside(path):
            self.refused_writes.append(f"{what} {os.fspath(path)}")
            raise WriteRefusedError(
                f"rehearsal: {what} outside the copy refused: {os.fspath(path)}"
            )

    def _guarded_open(self, real: Callable) -> Callable:
        def opener(file, mode="r", *args, **kwargs):
            if any(c in str(mode) for c in "wax+"):
                self._refuse_write(file, "write")
            return real(file, mode, *args, **kwargs)

        return opener

    def _guarded_os_open(self, real: Callable) -> Callable:
        writes = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND

        def opener(path, flags, *args, **kwargs):
            if flags & writes and kwargs.get("dir_fd") is None:
                self._refuse_write(path, "write")
            return real(path, flags, *args, **kwargs)

        return opener

    def _guarded_path_op(self, real: Callable, what: str, *, both: bool = False) -> Callable:
        def op(src, *args, **kwargs):
            if kwargs.get("dir_fd") is None and kwargs.get("src_dir_fd") is None:
                self._refuse_write(src, what)
                if both and args:
                    self._refuse_write(args[0], what)
            return real(src, *args, **kwargs)

        return op

    def _guarded_sqlite(self, real: Callable) -> Callable:
        def connect(database, *args, **kwargs):
            text = os.fspath(database) if not isinstance(database, int) else ""
            read_only = text.startswith("file:") and "mode=ro" in text
            if text and text != ":memory:" and not read_only:
                target = text[5:].split("?", 1)[0] if text.startswith("file:") else text
                self._refuse_write(target, "database open")
            return real(database, *args, **kwargs)

        return connect

    def _requests(self, session, method, url, *args, **kwargs):
        host = urlsplit(str(url)).hostname or ""
        if host in (GRAPH_HOST, RUPLOAD_HOST):
            return self.graph.request(method, str(url), **kwargs)
        self.blocked.append(f"{str(method).upper()} {host}")
        raise OutboundRefusedError(f"rehearsal: outbound {host} refused (no fake answers it)")

    def _urllib(self, opener, fullurl, data=None, timeout=None, *args, **kwargs):
        # Read the URL and body off what the caller passed; nothing here opens a URL.
        is_request = isinstance(fullurl, urllib.request.Request)
        url = fullurl.full_url if is_request else str(fullurl)
        body = data if data is not None or not is_request else fullurl.data
        method = fullurl.get_method() if is_request else ("POST" if body is not None else "GET")
        host = urlsplit(url).hostname or ""
        if url.startswith(PUSH_URL):
            try:
                payload = json.loads(body or b"{}")
            except ValueError:
                payload = {"raw": str(body)}
            self.pushes.append({**payload, "at": self.now().isoformat()})
            return _SiteResponse(url, 200, b"{}")
        from ..day_reels import JOURNAL_SITE

        if host and host == urlsplit(JOURNAL_SITE).hostname:
            headers = dict(fullurl.header_items()) if is_request else {}
            if not any(k.lower() == "user-agent" for k in headers):
                # urllib adds its own default inside the open() this replaces; the site
                # answers that default 403 (#789), so it has to be there.
                headers.update(opener.addheaders or [("User-agent", "Python-urllib/3")])
            status, payload = self.site.answer(method, url, headers)
            if status >= 400:
                raise urllib.error.HTTPError(url, status, "rehearsal site", Message(), io.BytesIO(payload))  # fmt: skip
            return _SiteResponse(url, status, payload)
        self.blocked.append(f"{method} {host}")
        raise urllib.error.URLError(f"rehearsal: outbound {host} refused (no fake answers it)")

    def _socket(self, real: Callable, what: str) -> Callable:
        def connect(sock, address, *args, **kwargs):
            if getattr(sock, "family", None) == getattr(socket, "AF_UNIX", object()):
                return real(sock, address, *args, **kwargs)
            self.blocked.append(f"socket {what} {address!r}")
            raise OutboundRefusedError(f"rehearsal: socket {what} to {address!r} refused")

        return connect

    def _create_connection(self, address, *args, **kwargs):
        self.blocked.append(f"socket create_connection {address!r}")
        raise OutboundRefusedError(f"rehearsal: connection to {address!r} refused")

    def _environment(self) -> Dict[str, str]:
        env = {}
        for name, value in os.environ.items():
            if (
                name.startswith("GMS_")
                and name not in _HOMES
                and (os.sep in value or value.startswith("~"))
            ):
                self.dropped_env.append(name)
                continue
            if name.startswith("GMS_") and name in (
                "GMS_CONSOLE_NOTIFY_URL",
                "GMS_PHOTO_POST_QUEUE_DB",
            ):
                continue
            env[name] = value
        for name, sub in _HOMES.items():
            env[name] = str(self.root / sub)
        env["GMS_CONSOLE_NOTIFY_URL"] = PUSH_URL
        env["GMS_PHOTO_POST_QUEUE_DB"] = str(self.root / SPOOL_NAME)
        return env

    def __enter__(self) -> "Sandbox":
        import freezegun
        import requests

        from ... import config as config_module
        from ...pipeline.drive_phases import youtube_uploader
        from .. import meta_auth

        stack = ExitStack()
        self._stack = stack
        for sub in _HOMES.values():
            (self.root / sub).mkdir(parents=True, exist_ok=True)
        queue_dir(self.root).mkdir(parents=True, exist_ok=True)
        stack.enter_context(mock.patch.dict(os.environ, self._environment(), clear=True))
        freezer = freezegun.freeze_time(self.start, tick=True, ignore=list(_REAL_TIME_MODULES))
        self._frozen = freezer.start()
        stack.callback(freezer.stop)
        stack.enter_context(mock.patch.object(time, "sleep", self._sleep))

        sandbox = self
        stack.enter_context(
            mock.patch.object(
                requests.sessions.Session, "request",
                lambda s, method, url, *a, **k: sandbox._requests(s, method, url, *a, **k),
            )
        )  # fmt: skip
        stack.enter_context(
            mock.patch.object(
                urllib.request.OpenerDirector, "open",
                lambda o, fullurl, data=None, timeout=None, *a, **k: sandbox._urllib(o, fullurl, data, timeout),
            )
        )  # fmt: skip
        stack.enter_context(mock.patch.object(socket.socket, "connect", self._socket(socket.socket.connect, "connect")))  # fmt: skip
        stack.enter_context(mock.patch.object(socket.socket, "connect_ex", self._socket(socket.socket.connect_ex, "connect_ex")))  # fmt: skip
        stack.enter_context(mock.patch.object(socket, "create_connection", self._create_connection))

        real_open = builtins.open
        guarded = self._guarded_open(real_open)
        stack.enter_context(mock.patch.object(builtins, "open", guarded))
        stack.enter_context(mock.patch.object(io, "open", guarded))
        stack.enter_context(mock.patch.object(os, "open", self._guarded_os_open(os.open)))
        for name in ("remove", "unlink", "rmdir", "mkdir"):
            stack.enter_context(mock.patch.object(os, name, self._guarded_path_op(getattr(os, name), name)))  # fmt: skip
        for name in ("replace", "rename"):
            stack.enter_context(mock.patch.object(os, name, self._guarded_path_op(getattr(os, name), name, both=True)))  # fmt: skip
        stack.enter_context(mock.patch.object(shutil, "rmtree", self._guarded_path_op(shutil.rmtree, "rmtree")))  # fmt: skip
        stack.enter_context(mock.patch.object(sqlite3, "connect", self._guarded_sqlite(sqlite3.connect)))  # fmt: skip

        from .. import instagram_adapter

        real_in_spec = instagram_adapter.make_in_spec_bytes

        def in_spec(video_bytes, *a, **k):
            out = real_in_spec(video_bytes, *a, **k)
            self.transcodes[sha256_of(video_bytes)] = sha256_of(out)
            return out

        stack.enter_context(mock.patch.object(instagram_adapter, "make_in_spec_bytes", in_spec))
        service = self.youtube.service()
        stack.enter_context(mock.patch.object(youtube_uploader.YouTubeUploader, "_build_service", lambda s: service))  # fmt: skip
        credentials = {
            "page_id": FAKE_PAGE_ID,
            "ig_user_id": FAKE_IG_USER_ID,
            "page_access_token": "rehearsal-token-not-a-real-one",
        }
        _patch_everywhere(stack, meta_auth.load_meta_credentials, lambda *a, **k: dict(credentials))
        _patch_everywhere(stack, config_module.get_config, lambda *a, **k: self.config)
        try:
            from googleapiclient import discovery

            stack.enter_context(mock.patch.object(discovery, "build", lambda *a, **k: service))
        except ImportError:  # pragma: no cover -- the package is a hard dependency
            pass
        from ...cli.handlers import dispatch_queue

        stack.enter_context(
            mock.patch.object(dispatch_queue, "_build_youtube_comments_service", lambda config: service)
        )  # fmt: skip
        # The proof receipt's YouTube reader loads the token itself, then builds the client
        # (``post_receipt_readers.build_readers``): no token is read, the fake answers.
        from ...pipeline import _yt_creds

        _patch_everywhere(stack, _yt_creds.load_youtube_credentials, lambda *a, **k: {})
        _patch_everywhere(stack, youtube_uploader._build_credentials_obj, lambda *a, **k: None)
        return self

    def __exit__(self, *exc: Any) -> None:
        if self._stack is not None:
            self._stack.close()
            self._stack = None


def _patch_everywhere(stack: ExitStack, original: Callable, replacement: Callable) -> None:
    """Point every loaded ``gomoveshift`` module's name for ``original`` at ``replacement``
    (``from x import f`` binds a name per module; patching one module misses the rest)."""
    owner = sys.modules[original.__module__]
    stack.enter_context(mock.patch.object(owner, original.__name__, replacement))
    for name, module in list(sys.modules.items()):
        if module is owner or not name.startswith("gomoveshift"):
            continue
        for attr, value in list(vars(module).items()):
            if value is original:
                stack.enter_context(mock.patch.object(module, attr, replacement))
