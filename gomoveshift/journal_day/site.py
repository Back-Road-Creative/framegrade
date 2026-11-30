"""Signed client for the site's journal API (the same calls the phone app makes).

Signing matches ``svc-media-bridge/approval-app/JournalServer.gs``:
``hex(HMAC-SHA256(secret, method + "\\n" + path + "\\n" + ts + "\\n" + body))`` in
``X-Journal-Sig``, the unix time in ``X-Journal-Ts``. The secret comes from the
``GMS_JOURNAL_SECRET`` environment variable and is never logged.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image

MAX_BASE64 = 1_400_000
MAX_PHOTOS = 10
KEY = re.compile(r"^[0-9a-f]{16}$")
SLUG = re.compile(r"^[a-z0-9-]{1,60}$")


class JournalError(RuntimeError):
    pass


def sign(secret: str, method: str, path: str, ts: str, body: str) -> str:
    msg = f"{method}\n{path}\n{ts}\n{body}".encode()
    return hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()


def photo_b64(path: Path) -> str:
    """The photo as base64 JPEG under the server's limit (shrunk if needed)."""
    data = path.read_bytes()
    encoded = base64.b64encode(data).decode()
    im = None
    dim, quality = 2048, 85
    while len(encoded) > MAX_BASE64:
        im = im or Image.open(path).convert("RGB")
        copy = im.copy()
        copy.thumbnail((dim, dim), Image.LANCZOS)
        buf = io.BytesIO()
        copy.save(buf, "JPEG", quality=quality, optimize=True)
        encoded = base64.b64encode(buf.getvalue()).decode()
        dim, quality = int(dim * 0.85), max(70, quality - 5)
    return encoded


class JournalClient:
    def __init__(self, origin: str, secret: str, session=None, clock=time.time):
        try:
            parts = urlsplit(origin.rstrip("/"))
        except ValueError:
            parts = urlsplit("")
        if not (
            parts.scheme == "https"
            and parts.hostname
            and not (parts.path or parts.query or parts.fragment)
            and not any(c.isspace() for c in origin)
        ):
            raise JournalError("the journal origin must be an https:// address with no path")
        if not secret:
            raise JournalError("GMS_JOURNAL_SECRET is not set")
        if session is None:
            import requests

            session = requests.Session()
        self.origin, self.secret, self.session, self.clock = (
            origin.rstrip("/"),
            secret,
            session,
            clock,
        )

    def _call(self, method: str, path: str, payload: dict | None = None) -> dict:
        body = json.dumps(payload, separators=(",", ":")) if payload is not None else ""
        ts = str(int(self.clock()))
        headers = {"X-Journal-Ts": ts, "X-Journal-Sig": sign(self.secret, method, path, ts, body)}
        if method == "POST":
            headers["Content-Type"] = "application/json"
        response = self.session.request(
            method,
            self.origin + path,
            data=body.encode() if body else None,
            headers=headers,
            timeout=60,
        )
        if not 200 <= response.status_code <= 299:
            raise JournalError(
                f"journal server refused {method} {path} ({response.status_code}): "
                f"{response.text[:300]}"
            )
        return response.json() if response.text else {}

    def day(self, slug: str, n: int) -> dict | None:
        data = self._call("GET", f"/api/journal/{slug}")
        return (data.get("days") or {}).get(str(n))

    def upload(self, slug: str, path: Path) -> str:
        key = str(
            self._call("POST", f"/api/journal/{slug}/photo", {"data": photo_b64(path)}).get(
                "key", ""
            )
        )
        if not KEY.match(key):
            raise JournalError(f"the server gave no photo key for {path.name}")
        return key

    def save_day(self, slug: str, n: int, heading: str, text: str, keys: list[str]) -> dict:
        return self._call(
            "POST",
            f"/api/journal/{slug}/day/{n}",
            {"heading": heading, "text": text, "photos": [{"key": k} for k in keys]},
        )


def publish(client: JournalClient, slug: str, n: int, picks: Path, replace: bool = False) -> dict:
    """Upload the picks folder's photos and save the day. Refuses an existing day without ``replace``."""
    if not SLUG.match(slug):
        raise JournalError(f"bad trip slug {slug!r}")
    lines = (picks / "post.txt").read_text(encoding="utf-8").strip().split("\n")
    if not lines or not lines[0].startswith("# "):
        raise JournalError("post.txt must start with '# Heading'")
    heading, text = lines[0][2:].strip(), "\n".join(lines[1:]).strip()
    photos = sorted(p for p in picks.iterdir() if re.fullmatch(r"\d{2}\.jpg", p.name))[:MAX_PHOTOS]
    existing = client.day(slug, n)
    if existing and not replace:
        raise JournalError(
            f"day {n} is already on the site ({existing.get('heading', '')!r}); "
            "use --replace to overwrite it"
        )
    keys = [client.upload(slug, p) for p in photos]
    client.save_day(slug, n, heading, text, keys)
    saved = client.day(slug, n) or {}
    if saved.get("heading") != heading or len(saved.get("photos") or []) != len(keys):
        raise JournalError(f"day {n} did not read back as saved")
    return {"heading": heading, "photos": len(keys), "replaced": bool(existing)}
