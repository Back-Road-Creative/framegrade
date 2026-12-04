"""The proof receipt's read-back: each platform's post checked against the queue.

``build_receipt`` reads every platform's post back through a reader (see
``post_receipt_readers``): the live link, the post time against the slot, the
caption against what was approved, the first comment where one was asked and the
Facebook and Instagram story where the brand's surfaces ask for one. A read that
fails is tried once more after ``RETRY_DELAY_S``, then that platform is red with the
error; a refused token is red at once and said as such. ``render_summary`` is the
one-line-per-platform text, GREEN or RED.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Tuple

from .post_receipt import (
    META,
    PLATFORMS,
    RETRY_DELAY_S,
    SCHEMA_ID,
    SOURCE_QUEUE,
    STORY_READABLE_FOR,
    VISUAL_LABEL,
    LivePost,
    _effective_live,
    _iso,
    _latest_per_platform,
    _norm,
    _rows,
    _table_exists,
    _utc,
    approved_text,
    day_link_of,
    item_key,
    kind_of,
    late_after,
    object_id,
    post_kind,
)
from .post_receipt_spend import spend_for
from .queue import is_auth_blocked

logger = logging.getLogger(__name__)


# --- the read-back ------------------------------------------------------------------


def _with_retry(call: Callable[[], Any], *, sleep: Callable[[float], None], delay: float):
    """``(value, None)``, or ``(None, error text)`` after one retry ``delay`` s later."""
    try:
        return call(), None
    except Exception as first:  # noqa: BLE001 -- retried once, then reported red
        # A refused token is said and not retried. The receipt is an observer: it
        # never pauses a platform, since it must never block a post.
        if is_auth_blocked(first) or _youtube_refused(first):
            return None, f"access token refused ({first})"
        logger.warning("post receipt: read-back failed (%s); retrying once", first)
    sleep(delay)
    try:
        return call(), None
    except Exception as second:  # noqa: BLE001 -- red, with its error
        refused = is_auth_blocked(second) or _youtube_refused(second)
        cause = "access token refused" if refused else type(second).__name__
        return None, f"read-back failed twice: {cause}: {second}"


def _youtube_refused(exc: BaseException) -> bool:
    """YouTube's refused OAuth grant (``youtube_auth_refused``), which carries no
    ``queue_state``."""
    from ..pipeline.drive_phases.youtube_uploader import youtube_auth_refused

    return youtube_auth_refused(exc)


def _story_present(
    conn,
    project: str,
    platform: str,
    stories: Iterable[Mapping[str, Any]],
    post_id: str,
    live_at: Optional[datetime],
) -> Tuple[bool, str]:
    """Whether a live story read back is this item's (the ``meta_surfaces`` rules):
    the story id this pipeline recorded for it, a story whose media is the feed
    post, or one Meta made by itself right when the feed post went live and that
    no other item claims. On Facebook, Meta's own card counts as the story even
    where the pipeline recorded one of its own (owner, 2026-12-04)."""
    from .meta_surfaces import AUTO_SHARE_WINDOW, CLOCK_SKEW

    surface = f"{platform}_story"
    marks = _table_exists(conn, "meta_surface_posts")
    mark = None
    if marks:
        mark = conn.execute(
            "SELECT post_id FROM meta_surface_posts WHERE content_key=? AND surface=?",
            (project, surface),
        ).fetchone()
    recorded = str(mark[0]) if mark and mark[0] else ""
    feed_ids = {post_id, post_id.split("_")[-1]} if post_id else set()
    for story in stories:
        sid = str(story.get("id") or "")
        if not sid:
            continue
        if recorded and sid == recorded:
            return True, f"story {sid} (the one recorded for this item) is live"
        if (
            marks
            and conn.execute(
                "SELECT 1 FROM meta_surface_posts WHERE surface=? AND post_id=? AND content_key<>?",
                (surface, sid, project),
            ).fetchone()
        ):
            continue  # another item's story
        if feed_ids and str(story.get("media_id") or "") in feed_ids:
            return True, f"story {sid} carries the feed post"
        created = _utc(story.get("created"))
        if (
            live_at
            and created
            and live_at - CLOCK_SKEW <= created <= live_at + AUTO_SHARE_WINDOW
            and (not recorded or platform == "facebook")
        ):
            who = "Meta's own card" if platform == "facebook" else "a story"
            return True, f"{who} ({sid}) appeared with the feed post"
    if recorded:
        return False, f"the recorded story {recorded} is not among the live stories"
    return False, "no live story is this item's"


def _platform_check(
    conn,
    project: str,
    row: Dict[str, Any],
    reader: Any,
    *,
    now: datetime,
    story_needed: bool,
    sleep: Callable[[float], None],
    retry_delay: float,
) -> Dict[str, Any]:
    platform = row["platform"]
    slot = _utc(row.get("scheduled_at"))
    out: Dict[str, Any] = {
        "delivery_id": row["id"],
        "status": row["status"],
        "post_id": object_id(conn, row),
        "slot_at": _iso(slot),
        "posted_at": None,
        "posted_at_field": None,
        "late_minutes": None,
        "late": None,
        "link": None,
        "link_source": None,
        "live": None,
        "story": {"asked": story_needed if platform in META else False, "present": None},
        "first_comment": {
            "asked": bool(str(row.get("first_comment_text") or "").strip()),
            "text": str(row.get("first_comment_text") or "") or None,
            "present": None,
        },
        "caption": {"approved": None, "live": None, "match": None, "approved_source": None},
        "readback_error": None,
        "red": [],
    }
    red: List[Tuple[str, str]] = []
    if row["status"] != "published":
        why = f"not posted: the delivery is {row['status']}"
        if row.get("error_detail"):
            why += f" ({str(row['error_detail'])[:200]})"
        red.append(("not_posted", why))
        out["red"] = [{"cause": c, "reason": r} for c, r in red]
        return out
    pid = out["post_id"]
    if not pid:
        why = "no platform post id recorded, so nothing could be read back"
        if row.get("permalink"):  # closed by hand: the link is someone's word, not a read
            why += f" (the row records {row['permalink']}, not read back)"
        red.append(("link", why))
        out["red"] = [{"cause": c, "reason": r} for c, r in red]
        return out
    if reader is None:
        out["readback_error"] = f"no {platform} reader is configured here"
        red.append(("readback", out["readback_error"]))
        out["red"] = [{"cause": c, "reason": r} for c, r in red]
        return out
    kind = post_kind(row)
    post, error = _with_retry(
        lambda: reader.read_post(pid, kind=kind), sleep=sleep, delay=retry_delay
    )
    if error or not isinstance(post, LivePost):
        out["readback_error"] = error or "the read-back gave no answer"
        red.append(("readback", f"{platform} post {pid}: {out['readback_error']}"))
        out["red"] = [{"cause": c, "reason": r} for c, r in red]
        return out
    out["live"] = post.live
    out["link"] = post.link
    out["link_source"] = "read back from the platform API"
    out["posted_at"] = _iso(post.posted_at)
    out["posted_at_field"] = post.posted_at_field
    out["media_url_read"] = bool(post.media_url)
    if not post.live:
        red.append(
            ("live", f"{platform} says the post is not live ({post.detail or 'not public'})")
        )
    if not post.link:
        red.append(("link", f"{platform} gave no live link for {pid}"))
    if post.posted_at and slot:
        late = (post.posted_at - slot).total_seconds() / 60.0
        out["late_minutes"] = round(late, 1)
        limit = late_after().total_seconds() / 60.0
        out["late"] = abs(late) > limit
        if late > limit:
            red.append(("late", f"posted {late:.0f} min after its slot {_iso(slot)}"))
        elif late < -limit:
            red.append(("late", f"posted {-late:.0f} min before its slot {_iso(slot)}"))
    elif not post.posted_at:
        red.append(("posted_at", f"{platform} gave no post time"))
    # The caption, as approved and as live.
    approved, approved_source = approved_text(conn, row)
    out["caption"]["approved_source"] = approved_source
    out["caption"]["live"] = post.caption
    if approved is None:
        out["caption"]["match"] = False
        red.append(("caption", approved_source))
    else:
        out["caption"]["approved"] = approved.get("caption")
        match = _norm(approved.get("caption")) == _norm(post.caption)
        if "title" in approved:
            out["caption"]["approved_title"] = approved["title"]
            out["caption"]["live_title"] = post.title
            match = match and _norm(approved["title"]) == _norm(post.title)
        out["caption"]["match"] = match
        if not match:
            red.append(("caption", f"live {platform} caption differs from the approved one"))
    # The first comment, where one was asked for.
    if out["first_comment"]["asked"]:
        present, error = _with_retry(
            lambda: reader.first_comment_present(pid, out["first_comment"]["text"], kind=kind),
            sleep=sleep,
            delay=retry_delay,
        )
        if error:
            out["first_comment"]["error"] = error
            red.append(("first_comment", f"first comment not read back: {error}"))
        else:
            out["first_comment"]["present"] = bool(present)
            if not present:
                red.append(("first_comment", "the first comment is not on the post"))
    # The story, per Meta platform.
    if platform in META:
        live_at = post.posted_at or _effective_live(row)
        if live_at and now - live_at > STORY_READABLE_FOR:
            out["story"]["detail"] = "posted over 24 h ago: Meta no longer shows its stories"
            if story_needed:
                red.append(("story", out["story"]["detail"]))
        else:
            stories, error = _with_retry(reader.read_stories, sleep=sleep, delay=retry_delay)
            if error:
                out["story"]["error"] = error
                if story_needed:
                    red.append(("story", f"stories not read back: {error}"))
            else:
                present, detail = _story_present(
                    conn, project, platform, stories or [], str(pid), live_at
                )
                out["story"].update(present=present, detail=detail)
                if story_needed and not present:
                    red.append(("story", f"no {platform} story: {detail}"))
    out["red"] = [{"cause": c, "reason": r} for c, r in red]
    return out


# --- the receipt --------------------------------------------------------------------


def build_receipt(
    conn,
    project: str,
    short_index: int,
    *,
    readers: Mapping[str, Any],
    now: datetime,
    source: str = SOURCE_QUEUE,
    story_needed_for: Optional[Callable[[str, str], Mapping[str, bool]]] = None,
    visual: Optional[Callable[..., Dict[str, Any]]] = None,
    visual_path: Optional[Path] = None,
    sleep: Callable[[float], None] = time.sleep,
    retry_delay: float = RETRY_DELAY_S,
    spend_ledger: Optional[Path] = None,
) -> Dict[str, Any]:
    """One item's receipt, read back now. Writes nothing to the queue; ``visual``
    (when given) draws the overlay check to ``visual_path``; ``spend_ledger`` is the
    spend ledger the day's run total is read from (never estimated)."""
    rows = _latest_per_platform(_rows(conn, project, short_index))
    kind = kind_of(project, source, list(rows.values()))
    needed = dict(story_needed_for(project, kind) if story_needed_for else {})
    platforms: Dict[str, Any] = {}
    posts: Dict[str, Any] = {}
    for platform in PLATFORMS:
        row = rows.get(platform)
        if row is None:
            continue
        try:
            check = _platform_check(
                conn, project, row, readers.get(platform), now=now,
                story_needed=bool(needed.get(platform)), sleep=sleep, retry_delay=retry_delay,
            )  # fmt: skip
        except Exception as exc:  # noqa: BLE001 -- the receipt is still written, red
            cause = "access token refused" if is_auth_blocked(exc) else type(exc).__name__
            check = {
                "delivery_id": row["id"],
                "status": row["status"],
                "slot_at": row.get("scheduled_at"),
                "readback_error": f"{cause}: {exc}",
                "red": [{"cause": "readback", "reason": f"receipt check failed: {cause}: {exc}"}],
            }
        platforms[platform] = check
        posts[platform] = row
    receipt: Dict[str, Any] = {
        "schema": SCHEMA_ID,
        "item": item_key(project, short_index),
        "source": source,
        "project": project,
        "short_index": short_index,
        "kind": kind,
        "day_link": day_link_of(conn, rows),
        "slot_at": min(
            (p.get("slot_at") for p in platforms.values() if p.get("slot_at")), default=None
        ),
        "checked_at": _iso(now),
        "written_by": "gomoveshift post_receipt (automatic, read back from each platform API)",
        "platforms": platforms,
        "visual": None,
    }
    receipt["spend"] = spend_for(spend_ledger, receipt["day_link"])
    item_red = []
    if visual is not None:
        try:
            receipt["visual"] = visual(
                conn, receipt, posts, readers=readers, out_path=visual_path, kind=kind
            )
        except Exception as exc:  # noqa: BLE001 -- the proof is red, the receipt still goes
            # A refused token is said as such; the receipt is an observer and never
            # pauses a platform (it must not block a post), so nothing else is done.
            cause = "access token refused" if is_auth_blocked(exc) else type(exc).__name__
            receipt["visual"] = {"ok": False, "label": VISUAL_LABEL, "error": f"{cause}: {exc}"}
        if not (receipt["visual"] or {}).get("ok"):
            why = (receipt["visual"] or {}).get("error") or "no frame could be drawn"
            item_red.append({"cause": "visual", "reason": f"visual proof missing: {why}"})
    receipt["red"] = item_red
    any_red = item_red or any(p.get("red") for p in platforms.values())
    receipt["verdict"] = "red" if any_red or not platforms else "green"
    if not platforms:
        receipt["red"].append({"cause": "rows", "reason": "no delivery rows for this item"})
    return receipt


def _when_text(value: Optional[str]) -> str:
    moment = _utc(value)
    return moment.strftime("%Y-%m-%d %H:%MZ") if moment else "-"


def _yes_no(value: Any, asked: bool = True) -> str:
    if not asked:
        return "not asked"
    return "unknown" if value is None else ("yes" if value else "NO")


def render_summary(receipt: Mapping[str, Any]) -> str:
    """The receipt in a few lines: one per platform, GREEN or RED."""
    head = (
        f"PROOF RECEIPT {receipt['item']} ({receipt['kind'].replace('_', ' ')}) "
        f"{receipt['verdict'].upper()}"
    )
    lines = [head, f"day: {receipt.get('day_link') or '-'}  checked: {receipt['checked_at']}"]
    if receipt.get("spend"):
        lines.append(receipt["spend"]["line"])
    for platform in PLATFORMS:
        check = (receipt.get("platforms") or {}).get(platform)
        if check is None:
            continue
        colour = "RED  " if check.get("red") else "GREEN"
        late = check.get("late_minutes")
        late_text = (
            "" if late is None else f" ({late:+.0f} min{' LATE' if check.get('late') else ''})"
        )
        story = check.get("story") or {}
        comment = check.get("first_comment") or {}
        caption = check.get("caption") or {}
        parts = [
            f"{colour} {platform:<9}",
            f"slot {_when_text(check.get('slot_at'))}",
            f"posted {_when_text(check.get('posted_at'))}{late_text}",
            f"link {check.get('link') or 'NONE'}",
        ]
        if platform in META:
            parts.append(f"story {_yes_no(story.get('present'), True)}")
        parts.append(f"comment {_yes_no(comment.get('present'), comment.get('asked', False))}")
        match = caption.get("match")
        parts.append("caption " + ("match" if match else "DRIFT" if match is False else "unknown"))
        lines.append(" | ".join(parts))
        for red in check.get("red") or []:
            lines.append(f"      why: {red['reason']}")
    visual = receipt.get("visual") or {}
    if visual:
        where = visual.get("path") or "none"
        lines.append(f"visual ({VISUAL_LABEL}): {where}")
    for red in receipt.get("red") or []:
        lines.append(f"RED   item: {red['reason']}")
    return "\n".join(lines) + "\n"
