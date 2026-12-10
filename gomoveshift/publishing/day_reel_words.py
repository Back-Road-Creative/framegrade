"""The owner edits every word of a day reel before he approves it.

``day-reels pending`` shows :func:`read_words` (the whole word set the reel posts, and
:func:`words_digest` of it); ``day-reels edit-words`` writes the owner's version into the
publish-plan sidecar the poster reads at post time and into the unposted first comments
copied from it at enqueue, or refuses and writes nothing. What he edits is what posts.

Rules, each a refusal with a code (:class:`WordsRefusedError`):

* ``media_changed`` / ``words_changed``: the render or the words are not the ones the
  owner was shown (a re-render, or another edit, came first).
* ``approved``: the approval is bound to the render, not the words, so the words are
  changed only BEFORE Approve; after it the reel must be discarded and re-made.
* ``in_flight``: a delivery is leased, started, posted, or has posted its comment.
* ``invalid``: a platform limit (YouTube title 100, no angle brackets; tags 450;
  Instagram caption 2200 and 5 hashtags across caption + first comment) or a field
  missing from the words file.

The plan is rewritten like ``plan_title_sync``: the new file parses through
``load_publish_plan`` before it replaces the old, and ``reviewed_plan_hash`` is kept, so
every queued delivery still matches. A re-render would rebuild the words from the
request and overwrite the edit, and the request lives in Drive (never written back), so
``day_reels`` refuses to re-render an edited reel (:func:`edited_problem`): discard it
first to start over from the request's own words.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from ..instagram_hashtags import InstagramHashtagCapError, assert_instagram_hashtags_within_cap
from . import day_reel_gate as gate
from .plan_io import load_publish_plan

SCHEMA = "gms.day_reel_edit_words/v1"
WORD_FIELDS = (
    "facebook_description",
    "instagram_caption",
    "youtube_title",
    "youtube_description",
    "youtube_tags",
)
ALL_FIELDS = WORD_FIELDS + ("first_comments",)
YOUTUBE_TITLE_MAX = 100
YOUTUBE_DESCRIPTION_MAX = 5000
YOUTUBE_TAGS_MAX = 450
INSTAGRAM_CAPTION_MAX = 2200
COMMENT_MAX = 2200
AUDIT_ACTION = "day_reel_edit_words"

_TABLE = """
CREATE TABLE IF NOT EXISTS day_reel_word_edits (
    project_name TEXT PRIMARY KEY,
    media_sha256 TEXT NOT NULL,
    words_digest TEXT NOT NULL,
    edited_at TEXT NOT NULL
)
"""


class WordsRefusedError(ValueError):
    """The edit is refused, nothing written. ``code`` is machine-readable."""

    def __init__(self, code: str, reason: str):
        super().__init__(reason)
        self.code, self.reason = code, reason


def _short_of(raw: Mapping[str, Any], short_index: int) -> Dict[str, Any]:
    for short in raw["shorts"]:
        if short["short_index"] == short_index:
            return short
    raise ValueError(f"no short {short_index}")


def words_of_short(short: Mapping[str, Any]) -> Dict[str, Any]:
    """The reel's whole word set from a raw plan record. A platform the reel is not
    routed to reads as empty."""
    payloads = short.get("payloads") or {}
    youtube = payloads.get("youtube") or {}
    own = short.get("first_comment_by_platform") or {}
    return {
        "facebook_description": (payloads.get("facebook") or {}).get("description", ""),
        "instagram_caption": (payloads.get("instagram") or {}).get("caption", ""),
        "youtube_title": youtube.get("title", ""),
        "youtube_description": youtube.get("description", ""),
        "youtube_tags": list(youtube.get("tags") or []),
        "first_comments": {p: own.get(p) or "" for p in gate.PLATFORMS},
    }


def read_words(row: Mapping[str, Any]) -> Dict[str, Any]:
    """:func:`words_of_short` of the sidecar a queue row reads."""
    raw = json.loads(Path(row["sidecar_path"]).read_text(encoding="utf-8"))
    return words_of_short(_short_of(raw, row["short_index"]))


def words_digest(words: Mapping[str, Any]) -> str:
    """sha256 of the canonical JSON of the word set: the version the owner was shown."""
    canon = {f: words.get(f, [] if f == "youtube_tags" else "") for f in WORD_FIELDS}
    comments = words.get("first_comments") or {}
    canon["first_comments"] = {p: comments.get(p) or "" for p in gate.PLATFORMS}
    text = json.dumps(canon, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def ensure_schema(conn) -> None:
    with conn:
        conn.execute(_TABLE)


def edited_problem(conn, project: str) -> Optional[str]:
    """Why a re-render of ``project`` must not overwrite the plan, or None. A discarded
    reel starts over from the request's own words."""
    ensure_schema(conn)
    found = conn.execute(
        "SELECT edited_at FROM day_reel_word_edits WHERE project_name=?", (project,)
    ).fetchone()
    if found is None:
        return None
    decision = gate._decision(conn, project)  # noqa: SLF001 -- the gate's own table
    if decision and decision["state"] == gate.DISCARDED:
        return None
    return (
        f"day reel {project} has words you edited ({found[0]}); a re-render would replace "
        "them with the request's. Discard the reel first to start over from the request"
    )


def _final_text_refusal(plan, short_index) -> Optional[str]:
    """Why the poster's final-text review (``short_review_refusal``) refuses the edited
    YouTube words, or None: a GPS-less reel (no ``sampled_regions``) has none to fail."""
    from . import youtube_adapter

    for record in plan.shorts:
        if record.short_index == short_index:
            return youtube_adapter.short_review_refusal(record)
    return None


def _validate(project: str, current: Mapping[str, Any], new: Any, routed) -> Dict[str, Any]:
    def bad(why: str):
        raise WordsRefusedError("invalid", why)

    if not isinstance(new, dict):
        bad("the words file must be a JSON object")
    missing = sorted(set(ALL_FIELDS) - set(new))
    extra = sorted(set(new) - set(ALL_FIELDS))
    if missing or extra:
        bad(
            f"the words file needs exactly {', '.join(ALL_FIELDS)} (missing {missing}, unknown {extra})"
        )
    for f in WORD_FIELDS:
        if f == "youtube_tags":
            if not isinstance(new[f], list) or not all(isinstance(t, str) for t in new[f]):
                bad("youtube_tags must be a list of strings")
        elif not isinstance(new[f], str):
            bad(f"{f} must be a string")
    comments = new["first_comments"]
    if not isinstance(comments, dict) or set(comments) != set(gate.PLATFORMS):
        bad("first_comments must name facebook, instagram and youtube")
    if not all(isinstance(t, str) for t in comments.values()):
        bad("a first comment must be a string")
    # A platform the reel is not routed to has no words to edit.
    unrouted = {
        "facebook": ("facebook_description",),
        "instagram": ("instagram_caption",),
        "youtube": ("youtube_title", "youtube_description", "youtube_tags"),
    }
    for platform in gate.PLATFORMS:
        if platform in routed:
            continue
        if any(new[f] != current[f] for f in unrouted[platform]) or (
            comments[platform] != current["first_comments"][platform]
        ):
            bad(f"the reel is not routed to {platform}; its words cannot be set")
    if "youtube" in routed:
        title = new["youtube_title"]
        if not title.strip() or len(title) > YOUTUBE_TITLE_MAX:
            bad(f"the YouTube title must be 1-{YOUTUBE_TITLE_MAX} characters ({len(title)})")
        for f in ("youtube_title", "youtube_description"):
            if "<" in new[f] or ">" in new[f]:
                bad(f"{f} must have no angle brackets (YouTube refuses them)")
        if len(new["youtube_description"]) > YOUTUBE_DESCRIPTION_MAX:
            bad(f"the YouTube description is over {YOUTUBE_DESCRIPTION_MAX} characters")
        tags = new["youtube_tags"]
        if any(not t.strip() or "<" in t or ">" in t or "," in t for t in tags):
            bad("a YouTube tag must be non-blank with no angle brackets or commas")
        if sum(len(t) + 1 for t in tags) > YOUTUBE_TAGS_MAX:
            bad(f"the YouTube tags are over {YOUTUBE_TAGS_MAX} characters")
    if "facebook" in routed and not new["facebook_description"].strip():
        bad("the Facebook description must not be blank")
    if "instagram" in routed:
        caption = new["instagram_caption"]
        if not caption.strip() or len(caption) > INSTAGRAM_CAPTION_MAX:
            bad(f"the Instagram caption must be 1-{INSTAGRAM_CAPTION_MAX} characters")
        try:
            assert_instagram_hashtags_within_cap(caption, comments["instagram"], where=project)
        except InstagramHashtagCapError as exc:
            bad(str(exc))
    for platform, text in comments.items():
        if len(text) > COMMENT_MAX:
            bad(f"the {platform} first comment is over {COMMENT_MAX} characters")
    return {
        **{f: new[f] for f in WORD_FIELDS},
        "youtube_tags": list(new["youtube_tags"]),
        "first_comments": {p: comments[p].strip() for p in gate.PLATFORMS},
    }


def _in_flight(rows: List[Dict[str, Any]], now: str) -> List[str]:
    moment = datetime.fromisoformat(now.replace("Z", "+00:00"))
    found = []
    for r in rows:
        leased = bool(r.get("lease_owner")) and (
            not r.get("lease_expires_at")
            or datetime.fromisoformat(str(r["lease_expires_at"]).replace("Z", "+00:00")) > moment
        )
        if (
            r["status"] in gate._STARTED  # noqa: SLF001
            or r.get("platform_upload_id")
            or r.get("platform_post_id")
            or r.get("first_comment_posted_at")
            or leased
        ):
            found.append(f"{r['platform']}#{r['id']} ({r['status']})")
    return found


def edit_words(
    conn,
    project: str,
    *,
    media_sha256: str,
    shown_digest: str,
    words: Any,
    now: str,
) -> Dict[str, Any]:
    """Write the owner's ``words`` for ``project``; the result dict is the CLI's JSON.
    Raises :class:`WordsRefusedError` with nothing written."""
    gate.ensure_schema(conn)
    ensure_schema(conn)
    if not project.startswith(gate.PROJECT_PREFIX):
        raise WordsRefusedError("not_found", f"{project!r} is not a day reel")
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")  # the poster cannot lease a row between check and write
    try:
        result = _edit_locked(conn, project, media_sha256, shown_digest, words, now)
    except BaseException:
        conn.rollback()
        raise
    conn.commit()
    return result


def _edit_locked(conn, project, media_sha256, shown_digest, words, now) -> Dict[str, Any]:
    rows = [r for r in gate._rows(conn, project) if r["status"] != "cancelled"]  # noqa: SLF001
    if not rows:
        raise WordsRefusedError("not_found", f"{project} is not in the queue")
    decision = gate._decision(conn, project)  # noqa: SLF001
    if decision is not None:
        raise WordsRefusedError(
            "approved",
            f"day reel {project} is already {decision['state']}: edit its words before you "
            "tap Approve (the approval covers the words it was given with); discard the reel "
            "to start over",
        )
    flying = _in_flight(rows, now)
    if flying:
        raise WordsRefusedError(
            "in_flight", f"day reel {project} is leased, started or posted: {', '.join(flying)}"
        )
    sidecars = {r["sidecar_path"] for r in rows}
    if len(sidecars) != 1 or not next(iter(sidecars)):
        raise WordsRefusedError("invalid", f"day reel {project} does not read one plan sidecar")
    sidecar = Path(next(iter(sidecars)))
    raw_text = sidecar.read_text(encoding="utf-8")
    raw = json.loads(raw_text)
    short = _short_of(raw, rows[0]["short_index"])
    if short["media"]["sha256"] != media_sha256:
        raise WordsRefusedError(
            "media_changed", f"day reel {project} was re-rendered: it is not the render you saw"
        )
    current = words_of_short(short)
    if words_digest(current) != shown_digest:
        raise WordsRefusedError(
            "words_changed", f"day reel {project}'s words changed since you saw them"
        )
    routed = set(short["routes"]["selected"])
    new = _validate(project, current, words, routed)
    changed = [f for f in ALL_FIELDS if new[f] != current[f]]
    new_digest = words_digest(new)
    if not changed:
        return _result(project, media_sha256, new_digest, [])
    payloads = short["payloads"]
    if "facebook" in routed:
        payloads["facebook"]["description"] = new["facebook_description"]
    if "instagram" in routed:
        payloads["instagram"]["caption"] = new["instagram_caption"]
    if "youtube" in routed:
        payloads["youtube"]["title"] = new["youtube_title"]
        payloads["youtube"]["description"] = new["youtube_description"]
        payloads["youtube"]["tags"] = new["youtube_tags"]
    short["first_comment_by_platform"] = {
        p: t for p, t in new["first_comments"].items() if p in routed and t
    }
    tmp = sidecar.with_name(sidecar.name + ".words-tmp")
    tmp.write_text(json.dumps(raw, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    try:
        plan = load_publish_plan(tmp)  # every plan gate, before anything is replaced
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        raise WordsRefusedError(
            "invalid", f"the plan would not load with those words: {exc}"
        ) from exc
    refusal = _final_text_refusal(plan, rows[0]["short_index"]) if "youtube" in routed else None
    if refusal:  # what the poster would refuse at the slot, said now
        tmp.unlink(missing_ok=True)
        raise WordsRefusedError(
            "invalid", f"YouTube's final-text review would refuse these words: {refusal}"
        )
    os.replace(tmp, sidecar)
    try:
        for r in rows:
            text = new["first_comments"].get(r["platform"]) or None
            conn.execute(
                "UPDATE deliveries SET first_comment_text=? WHERE id=? "
                "AND first_comment_posted_at IS NULL",
                (text, r["id"]),
            )
        conn.execute(
            "INSERT OR REPLACE INTO day_reel_word_edits VALUES (?,?,?,?)",
            (project, media_sha256, new_digest, now),
        )
        conn.execute(
            "INSERT INTO response_log (at, platform, state, cap, action, mode, reason) "
            "VALUES (?, 'day_reel', 'words', 0, ?, 'live', ?)",
            (
                now,
                AUDIT_ACTION,
                json.dumps(
                    {
                        "project": project,
                        "media_sha256": media_sha256,
                        "sidecar": str(sidecar),
                        "changed": changed,
                        "old_digest": shown_digest,
                        "new_digest": new_digest,
                        "old": {f: current[f] for f in changed},
                        "new": {f: new[f] for f in changed},
                    },
                    sort_keys=True,
                ),
            ),
        )
    except BaseException:
        sidecar.write_text(raw_text, encoding="utf-8")  # the queue and the plan agree, or neither
        raise
    return _result(project, media_sha256, new_digest, changed)


def _result(project: str, sha: str, digest: str, changed: List[str]) -> Dict[str, Any]:
    return {
        "schema": SCHEMA,
        "ok": True,
        "project": project,
        "media_sha256": sha,
        "words_digest": digest,
        "changed": changed,
    }
