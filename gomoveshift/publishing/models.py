"""Immutable publish-plan models. See ``docs/social-publishing-plan-contract.md``."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

KNOWN_PLATFORMS = frozenset({"youtube", "instagram", "facebook", "tiktok"})

# The publishable formats this package can express. ``None`` on a record's
# ``format`` field means "not stated" and is a DISTINCT state from any of
# these -- see PublishRecord.format and plan_io's own, separate rule for
# sidecar files written before this field existed.
FORMAT_SHORT = "short"
FORMAT_PHOTO = "photo"
FORMAT_CAROUSEL = "carousel"
FORMAT_LONG_FORM = "long_form"
KNOWN_FORMATS = frozenset({FORMAT_SHORT, FORMAT_PHOTO, FORMAT_CAROUSEL, FORMAT_LONG_FORM})

# TikTok's documented audience values for ``privacy_level`` (Content Posting
# API, /v2/post/publish/creator_info/query/). An account only ever OFFERS a
# subset of these at a time — creator_info["privacy_level_options"] is the
# live authority, checked in tiktok_adapter.assert_public_routing_allowed.
# This set exists to refuse a typo ("PUBLIC") before a plan is ever built.
TIKTOK_PRIVACY_LEVELS = frozenset(
    {"PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR", "SELF_ONLY"}
)


@dataclass(frozen=True, slots=True)
class MediaFingerprint:  # identity of one rendered/exported media item on local canonical storage
    path: str
    size_bytes: int
    duration_seconds: float
    width: int
    height: int
    codec: str
    sha256: str


@dataclass(frozen=True, slots=True)
class ScheduleWindow:  # scheduled instant (UTC) + display timezone
    scheduled_at_utc: datetime
    display_timezone: str
    #: The platforms whose own best-time window moved them OFF
    #: ``scheduled_at_utc``, keyed by platform name. Empty is the normal
    #: case and means "every platform publishes at the slot the scheduler
    #: gave this short" -- a platform is listed only when a
    #: per-platform best-time window actually resolved a different hour for it, so the map never restates the slot.
    #: ``enqueue_from_plan`` reads it per delivery row; nothing else does.
    scheduled_at_utc_by_platform: dict[str, datetime] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class YouTubePayload:
    title: str
    description: str
    tags: tuple[str, ...] = ()
    category: str = ""


@dataclass(frozen=True, slots=True)
class InstagramPayload:
    caption: str


@dataclass(frozen=True, slots=True)
class FacebookPayload:
    description: str


@dataclass(frozen=True, slots=True)
class TikTokPayload:
    #: Short label -- the console list and `ost_validator` read this.
    title: str
    privacy_level: str
    #: The full caption: hashtags and filmed-date, same text FB/IG carry.
    #: TikTok has ONE text field (`post_info.title` on Direct Post; whatever
    #: the human pastes on the inbox path), and this is what belongs in it.
    #: Defaults to "" so older sidecars without it still load --
    #: those files are never regenerated, and their `reviewed_plan_hash`
    #: must not shift underneath a queued delivery.
    caption: str = ""
    disclose_branded_content: bool = False
    disclose_your_brand: bool = False


@dataclass(frozen=True, slots=True)
class PlatformPayloads:  # per-platform payloads; absent = None, no shared caption
    youtube: YouTubePayload | None = None
    instagram: InstagramPayload | None = None
    facebook: FacebookPayload | None = None
    tiktok: TikTokPayload | None = None


class PayloadLimitError(ValueError):
    """A populated platform payload's text field exceeds its documented
    limit -- names the platform, the field, the actual length, and the
    limit so an operator can fix it without re-deriving what tripped."""


def validate_payloads(payloads: PlatformPayloads) -> None:
    """Hard refusal when any populated platform payload's text field
    exceeds its documented limit. Limits live in
    ``pipeline.encoding_constants.PAYLOAD_LIMITS``, next to the media
    rendition limits -- one home for per-platform ceilings. Checks
    every populated platform, not just the first violation, so a plan with
    several over-limit fields is diagnosed in one pass.

    Import is function-local: ``pipeline`` imports from ``publishing``
    elsewhere in the package (e.g. ``phase_d.py``), so a module-level
    import here risks a circular import at package load time.
    """
    from ..instagram_hashtags import (
        InstagramHashtagCapError,
        assert_instagram_hashtags_within_cap,
    )
    from ..pipeline.encoding_constants import PAYLOAD_LIMITS

    if payloads.youtube is not None:
        limits = PAYLOAD_LIMITS["youtube"]
        yt = payloads.youtube
        if len(yt.title) > limits.title_max_len:
            raise PayloadLimitError(
                f"youtube title: {len(yt.title)} chars > {limits.title_max_len} limit"
            )
        if len(yt.description) > limits.description_max_len:
            raise PayloadLimitError(
                f"youtube description: {len(yt.description)} chars > "
                f"{limits.description_max_len} limit"
            )
        tags_len = sum(len(t) for t in yt.tags)
        if tags_len > limits.tags_total_max_len:
            raise PayloadLimitError(
                f"youtube tags: combined {tags_len} chars > {limits.tags_total_max_len} limit"
            )

    if payloads.instagram is not None:
        limits = PAYLOAD_LIMITS["instagram"]
        caption = payloads.instagram.caption
        if len(caption) > limits.caption_max_len:
            raise PayloadLimitError(
                f"instagram caption: {len(caption)} chars > {limits.caption_max_len} limit"
            )
        # Instagram's hashtag cap: refused here, never trimmed (the builders trim).
        try:
            assert_instagram_hashtags_within_cap(caption, where="instagram caption")
        except InstagramHashtagCapError as exc:
            raise PayloadLimitError(str(exc)) from exc

    if payloads.facebook is not None:
        limits = PAYLOAD_LIMITS["facebook"]
        description = payloads.facebook.description
        if len(description) > limits.description_max_len:
            raise PayloadLimitError(
                f"facebook description: {len(description)} chars > "
                f"{limits.description_max_len} limit"
            )

    if payloads.tiktok is not None:
        limits = PAYLOAD_LIMITS["tiktok"]
        caption = payloads.tiktok.caption
        if len(caption) > limits.caption_max_len:
            raise PayloadLimitError(
                f"tiktok caption: {len(caption)} chars > {limits.caption_max_len} limit"
            )


@dataclass(frozen=True, slots=True)
class RouteSelection:
    """Selected routes (non-empty subset of KNOWN_PLATFORMS)."""

    selected: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.selected:
            raise ValueError("RouteSelection.selected must name at least one route")
        unknown = set(self.selected) - KNOWN_PLATFORMS
        if unknown:
            raise ValueError(
                f"RouteSelection.selected names unknown platform(s): {sorted(unknown)}"
            )


@dataclass(frozen=True, slots=True)
class PublishRecord:  # one immutable publish record for a single publishable unit
    project_name: str
    lf_index: int
    short_index: int
    #: The record's one media item for every format except "carousel" (whose
    #: extra items live in ``additional_media``). Kept singular, not a tuple,
    #: because ``dispatch_queue.py`` and the adapters read ``record.media``
    #: directly for the short path.
    media: MediaFingerprint
    schedule: ScheduleWindow
    recording_date: str
    sampled_regions: tuple[str, ...]
    parent_lf_video_id: str
    parent_lf_publish_at: datetime
    payloads: PlatformPayloads
    consent_hash: str
    reviewed_plan_hash: str
    routes: RouteSelection
    generated_at: datetime = field(default_factory=datetime.utcnow)
    #: The clip's OWN GPS road names, the evidence behind any road tag.
    #: Empty for a clip with no GPS road and for plans written before this field.
    sampled_roads: tuple[str, ...] = ()
    #: The clip's measured route (``RouteEvidence.record()``: bins, gaps, proofs,
    #: ``windows_key``) -- what the zero-tolerance place gate checks the Short's title,
    #: description and tags against. ``None`` for a plan written before that gate; such a
    #: GPS-bearing Short is refused as unverifiable. Excluded from equality and hashing.
    route_record: Optional[dict] = field(default=None, compare=False, hash=False)
    #: ``state.bracket_route`` (the ``--bracket-gpx`` record) when a GPS-less Short's only
    #: place is that record's label: the place gate judges the label against it, since
    #: such a Short has no ``route_record``. ``None`` for every other Short. Excluded from
    #: equality and hashing, like ``route_record``.
    bracket_route: Optional[dict] = field(default=None, compare=False, hash=False)
    #: ``SocialPost.place_variety``: the place the title / description names and why
    #: (``no_alternative`` = a repeat with no other measured place). The neighbour-place
    #: rule (``anti_spam_gate``) reads it. ``{}`` = a hand or legacy title, or an older plan.
    place_variety: dict = field(default_factory=dict, compare=False, hash=False)
    #: Explicit publishable format -- one of KNOWN_FORMATS, or ``None`` for
    #: "not stated". ``None`` must never be READ as FORMAT_SHORT by any
    #: consumer -- that silent default is the defect this field exists to
    #: kill. A builder that means "short" says so explicitly (see
    #: plan_builder.build_publish_plan). plan_io documents a separate,
    #: deliberate rule for sidecar files written before this field existed.
    format: Optional[str] = None
    #: Media items beyond ``media`` -- non-empty ONLY when format is
    #: FORMAT_CAROUSEL. This is what makes a many-item carousel expressible
    #: without a second record type: a short/photo/long-form record's single
    #: item is ``media`` itself, and __post_init__ refuses any other shape.
    additional_media: "tuple[MediaFingerprint, ...]" = ()
    #: ``{experiment name: arm id}`` the caption generator assigned this
    #: record (``publishing/experiments.py``); ``{}`` = in no experiment. Rides
    #: the sidecar only -- ``deliveries`` has no column for it.
    experiment_arms: dict = field(default_factory=dict, compare=False, hash=False)
    #: ``{platform: caption opener id}`` (``social_generator.caption_template_id``)
    #: the caption generator built this record's captions from: the key Meta caption
    #: learning joins reach and plays to. ``{}`` = hand caption or an older plan.
    #: Rides the sidecar only, like ``experiment_arms``.
    caption_templates: dict = field(default_factory=dict, compare=False, hash=False)
    #: The exact YouTube title the generator wrote for this record (the plan builder, or a
    #: queue-sync rewrite). A stored title that differs was set by hand, so the nightly
    #: queue sync leaves it alone. ``""`` = a plan written before this field.
    generator_title: str = field(default="", compare=False, hash=False)

    def __post_init__(self) -> None:
        if self.format is not None and self.format not in KNOWN_FORMATS:
            raise ValueError(
                f"PublishRecord.format must be one of {sorted(KNOWN_FORMATS)} or "
                f"None (not stated), got {self.format!r}"
            )
        if self.format == FORMAT_CAROUSEL:
            if not self.additional_media:
                raise ValueError(
                    "PublishRecord.additional_media must be non-empty for "
                    f"format={FORMAT_CAROUSEL!r} -- a carousel needs at least two "
                    "media items"
                )
        elif self.additional_media:
            raise ValueError(
                "PublishRecord.additional_media is only valid for "
                f"format={FORMAT_CAROUSEL!r}; got format={self.format!r} with "
                f"{len(self.additional_media)} extra media item(s)"
            )


#: Back-compat alias -- dispatch.py, handlers.py and every adapter import
#: this name and read ``.media`` as a single MediaFingerprint; keep it valid.
ShortPublishRecord = PublishRecord


@dataclass(frozen=True, slots=True)
class PublishPlan:  # the full set of per-record publish records for a run, any format
    shorts: tuple[PublishRecord, ...] = ()
