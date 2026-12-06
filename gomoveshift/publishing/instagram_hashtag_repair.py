"""Trim the Instagram hashtags of posts queued or planned before Instagram's 5-tag cap.

Instagram cut a caption to five hashtags (18 Dec 2025; ``instagram_hashtags``). A plan
written before that can carry up to 8 on its Instagram caption, and its Instagram first
comment more. The gates now refuse such a post (enqueue refuses the whole record, the
Instagram adapters and delivery paths refuse the caption or comment before any request),
so an approved post would never go out. Posting must not stop, so this repairs them,
once, before anything reads them:

* ``dispatch-queue`` runs :func:`repair_queue` at the start of every pass, before the
  first-comment backfill, the refusal rerun, the drive cadence, the queue repairs and
  the loader read any sidecar;
* ``enqueue_from_plan_sidecar`` runs :func:`repair_plan_file` on a planned sidecar
  before it reads it.

What changes: each Instagram caption over the cap is cut to the 5 most specific tags (the
Short's own place and region tags first: ``plan_builder._instagram_caption``, the shared
helper), each Instagram first comment (the plan's ``first_comment_by_platform`` and an
unposted ``deliveries.first_comment_text``) to the room the caption leaves. Everything
but the dropped hashtags stays byte-identical (spaces a dropped tag leaves collapse, and
a line it empties goes). Text within the cap is never touched, nor any Facebook, YouTube
or TikTok text. A second run finds nothing over the cap and changes nothing.

The sidecar keeps its own format (sorted keys, indent 2, its trailing newline, its ASCII
escaping) and its ``reviewed_plan_hash`` (a stored field, never recomputed, as
``plan_title_sync`` and ``queue_repair`` keep it), so a queued row keeps its
``plan_hash``. It is replaced atomically, and only once the repaired copy loads through
``load_publish_plan`` with every plan gate and the file has not changed meanwhile. A plan
that cannot be read, or does not load once repaired, is left exactly as it is: the gates
still refuse it, and it is named in the alert.

Every change and every item left unrepaired goes into ONE ``instagram_hashtags_trimmed``
queue alert for the pass (pushed through the notify outbox like any queue alert; the same
summary is not raised twice) and one ``response_log`` row. Local file and queue writes only;
never a platform call.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from ..instagram_hashtags import (
    INSTAGRAM_MAX_HASHTAGS,
    count_instagram_hashtags,
    instagram_hashtags_in,
    trim_instagram_caption,
)

#: The project name the pass's one summary alert is filed under (it names no item).
REPAIR_PROJECT = "instagram-hashtag-repair"
#: ``response_log.action`` of a pass that changed something.
LOG_ACTION = "instagram_hashtag_repair"


@dataclass(frozen=True)
class HashtagFix:
    """One Instagram text cut to the cap: ``item`` is ``project#short_index``."""

    item: str
    field: str  # "caption" | "plan first comment" | "first comment"
    dropped: Tuple[str, ...]
    delivery_ids: Tuple[int, ...] = ()

    def line(self) -> str:
        ids = (
            f" (delivery {', '.join(str(i) for i in self.delivery_ids)})"
            if self.delivery_ids
            else ""
        )
        return f"IG_HASHTAG_REPAIR {self.item}{ids} {self.field}: dropped {' '.join(self.dropped)}"


@dataclass(frozen=True)
class Unrepaired:
    """An item over the cap (or that may be) the repair could not fix: the gates decide."""

    where: str
    reason: str

    def line(self) -> str:
        return f"IG_HASHTAG_REPAIR {self.where} not repaired: {self.reason}"


@dataclass
class HashtagRepairReport:
    fixed: List[HashtagFix] = field(default_factory=list)
    unrepaired: List[Unrepaired] = field(default_factory=list)

    def lines(self) -> List[str]:
        return [f.line() for f in self.fixed] + [u.line() for u in self.unrepaired]

    def summary(self) -> str:
        """The alert's text: what was cut, then what still waits on the gates."""
        parts = []
        if self.fixed:
            parts.append(
                f"Cut to Instagram's {INSTAGRAM_MAX_HASHTAGS} hashtags before posting: "
                + "; ".join(
                    f"{f.item}{_ids(f.delivery_ids)} {f.field} dropped {' '.join(f.dropped)}"
                    for f in self.fixed
                )
            )
        if self.unrepaired:
            parts.append(
                "Not repaired (the publish gate refuses them): "
                + "; ".join(f"{u.where}: {u.reason}" for u in self.unrepaired)
            )
        return ". ".join(parts)


def _ids(ids: Iterable[int]) -> str:
    ids = list(ids)
    return f" (delivery {', '.join(str(i) for i in ids)})" if ids else ""


def _one_line(text: Any) -> str:
    return " ".join(str(text).split())


def dropped_tags(before: str, after: str) -> Tuple[str, ...]:
    """The hashtags in ``before`` that ``after`` no longer has, in order (a repeat
    dropped counts once per occurrence)."""
    left = Counter(instagram_hashtags_in(after))
    out = []
    for tag in instagram_hashtags_in(before):
        if left[tag]:
            left[tag] -= 1
        else:
            out.append(tag)
    return tuple(out)


def _regions(short: Dict[str, Any]) -> List[str]:
    regions = short.get("sampled_regions")
    return [r for r in regions if isinstance(r, str)] if isinstance(regions, list) else []


def trim_plan(raw: Any) -> List[Tuple[Dict[str, Any], str, str, str]]:
    """Cut every over-cap Instagram text of the parsed sidecar ``raw``, in place.
    Returns ``[(short, field, before, after)]``. Raises ``ValueError`` for a document
    that is not a publish plan (no ``shorts`` list)."""
    from .plan_builder import _instagram_caption

    shorts = raw.get("shorts") if isinstance(raw, dict) else None
    if not isinstance(shorts, list):
        raise ValueError("not a publish plan: no 'shorts' list")
    if raw.get("kind") == "publish_preview" or raw.get("not_for_publish"):
        return []  # a review-only preview is never posted; the loader refuses it anyway
    changes = []
    for short in shorts:
        if not isinstance(short, dict):
            continue
        payloads = short.get("payloads")
        ig = payloads.get("instagram") if isinstance(payloads, dict) else None
        caption = ig.get("caption") if isinstance(ig, dict) else None
        if isinstance(caption, str) and count_instagram_hashtags(caption) > INSTAGRAM_MAX_HASHTAGS:
            new = _instagram_caption(caption, _regions(short))
            ig["caption"] = new
            changes.append((short, "caption", caption, new))
            caption = new
        own = short.get("first_comment_by_platform")
        comment = own.get("instagram") if isinstance(own, dict) else None
        if isinstance(comment, str):
            used = count_instagram_hashtags(caption) if isinstance(caption, str) else 0
            room = max(INSTAGRAM_MAX_HASHTAGS - used, 0)
            if count_instagram_hashtags(comment) > room:
                new = trim_instagram_caption(comment, limit=room)
                own["instagram"] = new
                changes.append((short, "plan first comment", comment, new))
    return changes


def _item(short: Dict[str, Any]) -> str:
    return f"{short.get('project_name')}#{short.get('short_index')}"


def _serialize(raw: Any, original: str) -> str:
    """``raw`` in the sidecar's own format, so nothing but the changed values moves."""
    text = json.dumps(raw, sort_keys=True, indent=2, ensure_ascii=original.isascii())
    return text + "\n" if original.endswith("\n") else text


def repair_sidecar(
    path: Path, *, apply: bool, ig_rows: Optional[Dict[Tuple[str, int], List[int]]] = None
) -> Tuple[List[HashtagFix], List[Unrepaired], Optional[Any]]:
    """Repair one sidecar. Returns ``(fixed, unrepaired, raw)``, ``raw`` the parsed plan as
    it stands after the repair (in memory on a dry run), or None when it cannot be read.
    ``ig_rows`` maps ``(project, short_index)`` to its Instagram delivery ids, for the report."""
    from .plan_io import load_publish_plan

    path = Path(path)
    try:
        before = path.read_bytes()
        original = before.decode("utf-8")
        raw = json.loads(original)
    except (OSError, ValueError) as exc:
        return [], [Unrepaired(str(path), _one_line(f"unreadable: {exc}"))], None
    try:
        changes = trim_plan(raw)
    except ValueError as exc:
        return [], [Unrepaired(str(path), _one_line(exc))], None
    if not changes:
        return [], [], raw
    tmp = path.with_name(path.name + ".ig-hashtag-tmp")
    try:
        tmp.write_text(_serialize(raw, original), encoding="utf-8")
        load_publish_plan(tmp)  # every plan gate, on exactly the bytes that would land
        if apply:
            if path.read_bytes() != before:
                raise ValueError("the plan changed during the repair")
            os.replace(tmp, path)
    except Exception as exc:  # noqa: BLE001 -- left as it was; the gates still refuse it
        tmp.unlink(missing_ok=True)
        what = ", ".join(sorted({_item(s) for s, *_ in changes}))
        return [], [Unrepaired(f"{path} ({what})", _one_line(f"not repairable: {exc}"))], None
    finally:
        if not apply:
            tmp.unlink(missing_ok=True)
    rows = ig_rows or {}
    fixed = [
        HashtagFix(
            _item(short),
            name,
            dropped_tags(old, new),
            tuple(rows.get((short.get("project_name"), short.get("short_index")), ())),
        )
        for short, name, old, new in changes
    ]
    return fixed, [], raw


def _caption_in(raw: Any, project: str, short_index: int) -> Optional[str]:
    for short in (raw or {}).get("shorts") or ():
        if (
            isinstance(short, dict)
            and short.get("project_name") == project
            and short.get("short_index") == short_index
        ):
            payloads = short.get("payloads")
            ig = payloads.get("instagram") if isinstance(payloads, dict) else None
            caption = ig.get("caption") if isinstance(ig, dict) else None
            return caption if isinstance(caption, str) else ""
    return None


def _read_trimmed(path: str) -> Optional[Any]:
    """A sidecar's plan with its Instagram texts cut in memory (never written), or None."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        trim_plan(raw)
        return raw
    except (OSError, ValueError):
        return None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _record(conn, report: HashtagRepairReport, now: str) -> None:
    """ONE summary alert for the pass (``queue_time``'s queue alert, pushed through the
    notify outbox) and one ``response_log`` row. The same summary is raised once: its
    digest is the alert's slot, and ``queue_alerts`` keeps one per kind, item and slot."""
    from . import queue_time
    from .queue import log_response

    text = report.summary()
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    alert = queue_time.record_alert(
        conn,
        queue_time.INSTAGRAM_TAGS_TRIMMED,
        REPAIR_PROJECT,
        text,
        cause="instagram_hashtag_cap",
        now=now,
        slot_at=f"sha256:{digest}",
    )
    if alert is None:
        return  # this very summary is already on record: raised once
    log_response(
        conn,
        "instagram",
        "plan_sync",
        0,
        LOG_ACTION,
        "live",
        reason=json.dumps(
            {
                "fixed": [
                    {
                        "item": f.item,
                        "field": f.field,
                        "dropped": list(f.dropped),
                        "delivery_ids": list(f.delivery_ids),
                    }
                    for f in report.fixed
                ],
                "unrepaired": [{"where": u.where, "reason": u.reason} for u in report.unrepaired],
            }
        ),  # fmt: skip
        now=now,
    )


def repair_plan_file(conn, path: Path, *, apply: bool = True, now: Optional[str] = None):
    """Repair one planned sidecar (``enqueue_from_plan_sidecar``, before it loads it) and
    record what changed. An unreadable file is left to the loader's own error."""
    fixed, unrepaired, _ = repair_sidecar(Path(path), apply=apply)
    report = HashtagRepairReport(fixed, [u for u in unrepaired if "unreadable" not in u.reason])
    if apply and conn is not None and report.fixed:
        _record(conn, report, now or _now())
    return report


def repair_queue(conn, *, apply: bool, now: Optional[str] = None) -> HashtagRepairReport:
    """Repair every sidecar a non-terminal, non-shadow delivery reads, then every unposted
    Instagram first comment in the queue. Without ``apply`` nothing is written and no
    alert is raised: the report says what an apply would do."""
    from .queue import (
        FIRST_COMMENT_FROZEN_STATUSES,
        TERMINAL_STATUSES,
        rewrite_unposted_first_comment,
    )

    now = now or _now()
    report = HashtagRepairReport()
    terminal = ", ".join("?" for _ in TERMINAL_STATUSES)
    rows = conn.execute(
        "SELECT id, project_name, short_index, platform, sidecar_path FROM deliveries "  # noqa: S608
        f"WHERE shadow = 0 AND sidecar_path IS NOT NULL AND status NOT IN ({terminal}) "
        "ORDER BY id",
        TERMINAL_STATUSES,
    ).fetchall()
    ig_rows: Dict[str, Dict[Tuple[str, int], List[int]]] = {}
    paths: List[str] = []
    for row in rows:
        path = row["sidecar_path"]
        if path not in ig_rows:
            ig_rows[path] = {}
            paths.append(path)
        if row["platform"] == "instagram":
            ig_rows[path].setdefault((row["project_name"], row["short_index"]), []).append(
                row["id"]
            )
    plans: Dict[str, Optional[Any]] = {}
    for path in paths:
        if not Path(path).is_file():
            continue  # a drive offline: the loader's TransientMediaError, not ours
        fixed, unrepaired, raw = repair_sidecar(Path(path), apply=apply, ig_rows=ig_rows[path])
        report.fixed += fixed
        # An unreadable sidecar is named only when one of its rows is Instagram's.
        report.unrepaired += [
            u for u in unrepaired if ig_rows[path] or "unreadable" not in u.reason
        ]
        plans[path] = raw

    frozen = ", ".join("?" for _ in FIRST_COMMENT_FROZEN_STATUSES)
    comments = conn.execute(
        "SELECT id, project_name, short_index, sidecar_path, first_comment_text FROM deliveries "  # noqa: S608
        "WHERE platform = 'instagram' AND shadow = 0 AND first_comment_posted_at IS NULL "
        "AND first_comment_text IS NOT NULL AND first_comment_text <> '' "
        f"AND status NOT IN ({frozen}) ORDER BY id",
        FIRST_COMMENT_FROZEN_STATUSES,
    ).fetchall()
    for row in comments:
        text = row["first_comment_text"]
        if not count_instagram_hashtags(text):
            continue
        item = f"{row['project_name']}#{row['short_index']}"
        path = row["sidecar_path"]
        if path and path not in plans:
            plans[path] = _read_trimmed(path) if Path(path).is_file() else None
        caption = _caption_in(plans.get(path), row["project_name"], row["short_index"])
        if caption is None:
            if count_instagram_hashtags(text) > INSTAGRAM_MAX_HASHTAGS:
                report.unrepaired.append(
                    Unrepaired(f"{item} (delivery {row['id']})", "its plan can't be read")
                )
            continue
        room = max(INSTAGRAM_MAX_HASHTAGS - count_instagram_hashtags(caption), 0)
        if count_instagram_hashtags(text) <= room:
            continue
        new = trim_instagram_caption(text, limit=room)
        if apply and not rewrite_unposted_first_comment(
            conn, row["id"], text, new if new.strip() else None, now
        ):
            report.unrepaired.append(
                Unrepaired(
                    f"{item} (delivery {row['id']})", "first comment moved during the repair"
                )
            )
            continue
        report.fixed.append(
            HashtagFix(item, "first comment", dropped_tags(text, new), (row["id"],))
        )

    if apply and (report.fixed or report.unrepaired):
        _record(conn, report, now)
    return report
