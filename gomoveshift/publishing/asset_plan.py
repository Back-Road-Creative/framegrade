"""Standalone-asset enqueue bundle -- the door through which a route-story
film, a photo export, or any Waypost product NOT produced by the drive
pipeline's Phase D enters the delivery queue. See
``docs/social-publishing-queue.md`` ("Standalone assets").

Phase D's door (``enqueue-plan``) gates on Gate C/D's confirmation hash, an
interactive review recorded on the drive run's ``pipeline_state.json``. A
standalone asset has no such run, so :func:`review_hash` is this door's own
equivalent, covering the four reviewed fields (title, description, tags,
file sha256) so a post-review change is detectable and refused.

Privacy is fail-closed: this module never lets an operator self-attest
``verified``. A route-story receipt's ``privacy`` block is accepted as
evidence; the owner's chat approval of the exact render
(:func:`owner_privacy_attestation`) is recorded as ``owner_reviewed``;
anything else marks every required class ``inconclusive``.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Mapping, Optional, Sequence, Tuple

from ..instagram_hashtags import trim_instagram_caption
from .dispatch import PRIVACY_INCONCLUSIVE, PRIVACY_OWNER_REVIEWED, PRIVACY_REQUIRED_CLASSES
from .media_fingerprint import fingerprint_media
from .models import KNOWN_PLATFORMS

#: Matches ``pipeline.day_master_encoder.PRIVACY_ATTESTATION_SCHEMA`` (not
#: imported, to avoid pulling ffmpeg into this door for one string).
PRIVACY_ATTESTATION_SCHEMA = "gms.privacy_attestation/v1"

#: Matches ``plan_builder.build_publish_plan``'s default (most restrictive).
DEFAULT_TIKTOK_PRIVACY_LEVEL = "SELF_ONLY"

#: Matches ``dispatch.PRIVACY_ATTESTATION_GLOB`` so the existing drain serves it.
ASSET_ATTESTATION_FILENAME = "day_asset_privacy_attestation.json"

#: Every reel goes to Facebook, Instagram and YouTube, every time, by any route
#: (owner, 2026-11-27 and 2026-11-30). A reel is a vertical or square video
#: YouTube takes as a Short (up to ``REEL_MAX_SECONDS``). No caller can queue
#: one to fewer: :func:`build_asset_sidecar` refuses before anything is written.
REEL_PLATFORMS = ("facebook", "instagram", "youtube")
REEL_MAX_SECONDS = 180.0


def is_reel(media) -> bool:
    """Whether a fingerprinted video is a reel: vertical or square, a Short's length."""
    return media.width <= media.height and float(media.duration_seconds) <= REEL_MAX_SECONDS


def review_hash(title: str, description: str, tags: Sequence[str], sha256: str) -> str:
    """sha256 over a canonical JSON of the four fields a human reviews.
    This IS the Gate C/D equivalent: what ``--confirm`` matches is exactly
    what would ship, byte for byte."""
    canonical = json.dumps(
        {"title": title, "description": description, "tags": list(tags), "sha256": sha256},
        sort_keys=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _inconclusive_attestation() -> dict:
    """Fail-closed default: every required class ``inconclusive``, never
    ``verified`` -- this door offers no self-attestation."""
    return {
        "schema": PRIVACY_ATTESTATION_SCHEMA,
        "required_classes": list(PRIVACY_REQUIRED_CLASSES),
        "classes": {
            name: {"state": PRIVACY_INCONCLUSIVE, "reason": "no route-story receipt supplied"}
            for name in PRIVACY_REQUIRED_CLASSES
        },
    }


def owner_privacy_attestation(media_sha256: str, approved_in_chat: str) -> dict:
    """The owner's review of one render as its privacy record: every required
    class ``owner_reviewed``, carrying the owner's chat words verbatim and the
    sha256 of the file they approved. Raises ``ValueError`` without either."""
    if not str(approved_in_chat or "").strip():
        raise ValueError("an owner privacy review needs the owner's words from the chat")
    if not str(media_sha256 or "").strip():
        raise ValueError("an owner privacy review needs the render's sha256")
    entry = {
        "state": PRIVACY_OWNER_REVIEWED,
        "approved_in_chat": approved_in_chat,
        "media_sha256": media_sha256,
        "reason": "no detector record; the owner reviewed this render and approved it",
    }
    return {
        "schema": PRIVACY_ATTESTATION_SCHEMA,
        "required_classes": list(PRIVACY_REQUIRED_CLASSES),
        "classes": {name: dict(entry) for name in PRIVACY_REQUIRED_CLASSES},
    }


def _normalize_attestation(privacy_attestation: Optional[Mapping]) -> dict:
    """Wrap a route-story receipt's ``privacy.classes`` (already in
    dispatch's vocabulary) in the same envelope the day-master encoder
    writes, so ``PrivacyAttestationLoader`` reads it identically."""
    if not privacy_attestation or not privacy_attestation.get("classes"):
        return _inconclusive_attestation()
    return {
        "schema": PRIVACY_ATTESTATION_SCHEMA,
        "required_classes": list(PRIVACY_REQUIRED_CLASSES),
        "classes": dict(privacy_attestation["classes"]),
    }


def _youtube_payload(title: str, description: str, tags: Sequence[str]) -> dict:
    return {"title": title, "description": description, "tags": list(tags), "category": ""}


def _instagram_payload(title: str, description: str, caption: Optional[str] = None) -> dict:
    """Instagram's payload: ``caption`` when given, else title + description, with its
    hashtags cut to Instagram's cap (``INSTAGRAM_MAX_HASHTAGS``, the first written kept)."""
    if caption is None:
        caption = f"{title}\n\n{description}" if description else title
    return {"caption": trim_instagram_caption(caption)}


def _facebook_payload(description: str) -> dict:
    return {"description": description}


def _tiktok_payload(title: str, privacy_level: str) -> dict:
    return {
        "title": title,
        "caption": "",
        "privacy_level": privacy_level,
        "disclose_branded_content": False,
        "disclose_your_brand": False,
    }


def build_asset_sidecar(
    video: Path,
    *,
    title: str,
    description: str,
    tags: Sequence[str],
    recording_date: str,
    platforms: Sequence[str],
    scheduled_at_utc: str,
    display_timezone: str = "UTC",
    privacy_attestation: Optional[Mapping] = None,
    project_name: Optional[str] = None,
    format: Optional[str] = None,
    tiktok_privacy_level: str = DEFAULT_TIKTOK_PRIVACY_LEVEL,
    caption: Optional[str] = None,
    first_comment: Optional[Mapping[str, str]] = None,
    facebook_caption: Optional[str] = None,
    required_platforms: Sequence[str] = REEL_PLATFORMS,
    place_gate: bool = True,
) -> dict:
    """Build a ``{"shorts": [record]}`` document ``load_publish_plan``
    accepts for a single standalone asset. Raises ``ValueError`` on an
    unknown platform and whatever :func:`fingerprint_media` raises for a
    missing/unreadable/no-video file, both before anything is written.

    ``format`` defaults to ``None`` ("not stated"), not a new ``"asset"``
    string: ``models.KNOWN_FORMATS`` is a closed set this door doesn't own,
    and ``plan_io`` treats ``None`` as a distinct valid state. Pass an
    explicit ``models.FORMAT_PHOTO``/``FORMAT_LONG_FORM`` when known.

    ``caption``, when given, is the whole post text for Instagram (its
    ``caption``) and Facebook (its ``description``), byte for byte, instead
    of the title + description composition -- except that Instagram's copy has
    its hashtags cut to Instagram's cap (``INSTAGRAM_MAX_HASHTAGS``). A day reel's caption is one
    owner-written line, not a title with a body. ``facebook_caption``, when
    given, is Facebook's text instead of ``caption`` (a day reel's Instagram
    caption carries a bio line Facebook must not).

    ``first_comment``, when given, maps a platform to the record's own first
    comment (``first_comment_by_platform``), used instead of the full-drive
    link: a standalone asset has no full drive. A platform left out gets no
    comment. Raises ``ValueError`` for a platform not in ``platforms`` or a
    blank text. Raises ``ValueError`` for a reel (:func:`is_reel`) whose
    ``platforms`` leave out any of ``required_platforms`` (default
    :data:`REEL_PLATFORMS`; a day reel whose owner named a subset passes it).

    Raises ``ValueError`` for a reel whose drive record does not prove a measured county
    place line and the site text (:func:`asset_reel_place.reel_place_problem`; no override).
    ``place_gate=False`` is for a day reel only: it renders its own place line and site text
    and checks them itself (``day_reels.required_text_problems``)."""
    unknown = sorted(set(platforms) - KNOWN_PLATFORMS)
    if unknown:
        raise ValueError(f"build_asset_sidecar: unknown platform(s): {unknown}")
    if not platforms:
        raise ValueError("build_asset_sidecar: at least one platform is required")

    if first_comment is not None:
        stray = sorted(set(first_comment) - set(platforms))
        if stray:
            raise ValueError(
                f"build_asset_sidecar: first comment for unrouted platform(s): {stray}"
            )
        if any(not isinstance(t, str) or not t.strip() for t in first_comment.values()):
            raise ValueError("build_asset_sidecar: a first comment is blank")

    media = fingerprint_media(Path(video))
    if is_reel(media):
        missing = [p for p in required_platforms if p not in platforms]
        if missing:
            raise ValueError(
                "build_asset_sidecar: a reel goes to Facebook, Instagram and YouTube; "
                f"this one leaves out {missing}. Nothing was queued."
            )
        if place_gate:
            from .asset_reel_place import reel_place_problem

            problem = reel_place_problem(media.path, media.duration_seconds, media.sha256)
            if problem:
                raise ValueError(
                    f"build_asset_sidecar: a reel needs a measured county place line and "
                    f"the site text; {problem}. Nothing was queued."
                )
    if project_name is None:
        project_name = f"asset:{media.sha256[:8]}"

    payloads: dict = {"youtube": None, "instagram": None, "facebook": None, "tiktok": None}
    if "youtube" in platforms:
        payloads["youtube"] = _youtube_payload(title, description, tags)
    if "instagram" in platforms:
        payloads["instagram"] = _instagram_payload(title, description, caption)
    if "facebook" in platforms:
        text = facebook_caption if facebook_caption is not None else caption
        payloads["facebook"] = _facebook_payload(text if text is not None else description)
    if "tiktok" in platforms:
        payloads["tiktok"] = _tiktok_payload(title, tiktok_privacy_level)

    rhash = review_hash(title, description, tags, media.sha256)

    record = {
        "project_name": project_name,
        "lf_index": 0,
        "short_index": 0,
        "media": {
            "path": media.path,
            "size_bytes": media.size_bytes,
            "duration_seconds": media.duration_seconds,
            "width": media.width,
            "height": media.height,
            "codec": media.codec,
            "sha256": media.sha256,
        },
        "schedule": {
            "scheduled_at_utc": scheduled_at_utc,
            "display_timezone": display_timezone,
        },
        "recording_date": recording_date,
        "sampled_regions": list(drive_short_regions(media.path)),
        "parent_lf_video_id": "",
        "parent_lf_publish_at": scheduled_at_utc,
        "payloads": payloads,
        "consent_hash": rhash,
        "reviewed_plan_hash": rhash,
        "routes": {"selected": list(platforms)},
        "format": format,
    }
    if first_comment is not None:
        record["first_comment_by_platform"] = dict(first_comment)
    return {"shorts": [record]}


def drive_short_regions(media_path) -> Tuple[str, ...]:
    """The regions (``sampled_regions``) the drive render measured for this exact file,
    ``()`` when it is not one of a drive's Shorts.

    The render's own record of a drive's Short is its publish plan or preview entry
    (:func:`asset_reel_place.drive_short_entry`); that entry names the county its GPS
    voted, which a reel cut from that Short may say."""
    from .asset_reel_place import drive_short_entry

    entry, _ = drive_short_entry(media_path)
    return tuple(str(r) for r in (entry or {}).get("sampled_regions") or () if str(r).strip())


def write_asset_bundle(
    directory: Path, sidecar_doc: Mapping, privacy_attestation: Optional[Mapping]
) -> Tuple[Path, Path]:
    """Write ``<project>_publish_plan.json`` and the attestation file into
    ``directory``, returning ``(sidecar_path, attestation_path)``. Never
    writes a fake ``verified`` attestation -- see the module docstring."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    project_name = sidecar_doc["shorts"][0]["project_name"]
    sidecar_path = directory / f"{project_name}_publish_plan.json"
    sidecar_path.write_text(json.dumps(sidecar_doc, sort_keys=True, indent=2), encoding="utf-8")

    attestation_path = directory / ASSET_ATTESTATION_FILENAME
    attestation_doc = _normalize_attestation(privacy_attestation)
    attestation_path.write_text(json.dumps(attestation_doc, indent=2), encoding="utf-8")
    return sidecar_path, attestation_path
