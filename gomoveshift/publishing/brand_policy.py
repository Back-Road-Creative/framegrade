"""Per-brand policy block in ``console/brands/<slug>/brand.yaml``.

A brand's ``brand.yaml`` may carry an optional ``policy:`` block alongside
the existing ``disabled_tabs:`` key (``console/settings.py``). A missing
file, missing block, or missing key falls back to today's behaviour, so
every brand other than the one that opts in is unaffected. An unknown key
under ``policy:`` raises -- a typo must not silently do nothing.

Keys: ``per_location_cap``, ``shorts_per_drive``, ``weekly_ceiling``, ``daily_ladder``,
``stagger_hours``, ``region_weight``, ``blackout`` (read by
``dispatch._select_due``) and ``quiet_after_alert_hours`` (read by
``dispatch._exclude_quiet_window``), and ``experiments`` (caption A/B arms,
``publishing/experiments.py``, read by ``SocialGenerator``) and ``arm_thresholds``
(the Shorts arm decision thresholds, ``experiments.ArmThresholds``), and
``shorts_music`` (the licensed-music test on Facebook and Instagram Shorts,
``publishing/shorts_music.py``, read at dispatch).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date, tzinfo
from pathlib import Path
from types import MappingProxyType
from typing import Mapping, Optional, Tuple

import yaml

from .experiments import ArmThresholds, Experiment, parse_arm_thresholds, parse_experiments
from .shorts_music import ShortsMusicTest, parse_shorts_music

_CONSOLE_ROOT = Path(__file__).resolve().parent.parent / "console"
_SHIPPED_BRANDS_DIR = _CONSOLE_ROOT / "brands"


def host_brands_dir() -> Optional[Path]:
    """``GMS_BRANDS_DIR`` (host brand templates), or ``None`` when unset/blank."""
    raw = os.environ.get("GMS_BRANDS_DIR")
    return Path(raw.strip()) if raw and raw.strip() else None


def brand_dir(slug: str, shipped: Optional[Path] = None) -> Path:
    """The directory holding ``slug``'s ``brand.yaml`` / ``settings.yaml``.

    ``<GMS_BRANDS_DIR>/<slug>`` when that variable is set and the directory
    exists, else ``<shipped>/<slug>`` (default: the package's own brands
    dir). A whole-slug overlay: one directory is used for every file of the
    brand, never a per-file merge.
    """
    host = host_brands_dir()
    if host is not None and (host / slug).is_dir():
        return host / slug
    return (shipped if shipped is not None else _SHIPPED_BRANDS_DIR) / slug


#: The brand every pipeline clock, schedule and report runs on (``brand_dir``'s slug).
BRAND_SLUG = "gomoveshift"


def require_brand_time_zone(brand_yaml) -> str:
    """The ``seo: cadence: timezone:`` ``brand_yaml`` names. Waypost's ``load_cadence`` falls back
    to a fixed zone of its own for a brand that names none; framegrade refuses that guess with
    ``ValueError`` (every caller already treats that as an unreadable cadence), so no slot is ever
    planned, and no time shown, in a zone nobody configured. A name no zone database knows is
    refused the same way."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    raw = yaml.safe_load(Path(brand_yaml).read_text(encoding="utf-8")) or {}
    seo = raw.get("seo") if isinstance(raw, dict) else None
    block = seo.get("cadence") if isinstance(seo, dict) else None
    zone = block.get("timezone") if isinstance(block, dict) else None
    if not isinstance(zone, str) or not zone.strip():
        raise ValueError(
            f"{brand_yaml}: no `seo: cadence: timezone:`; the brand's time zone must be "
            "configured, never guessed"
        )
    try:
        ZoneInfo(zone.strip())
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(
            f"{brand_yaml}: `seo: cadence: timezone:` {zone!r} is not a known zone"
        ) from None
    return zone.strip()


_ZONE_CACHE: dict = {}


def brand_time_zone(slug: str = BRAND_SLUG):
    """The brand's configured zone (:func:`require_brand_time_zone` on ``brand_dir(slug)``'s
    ``brand.yaml``, the host overlay first) as a ``ZoneInfo``. Read again whenever the file
    changes, so a long-running process (the console) follows an edit. Raises ``ValueError`` when
    the zone is missing or unknown, or ``OSError`` when the file cannot be read: nothing falls
    back to a fixed zone."""
    from zoneinfo import ZoneInfo

    path = brand_dir(slug) / "brand.yaml"
    stamp = (str(path), path.stat().st_mtime_ns)
    zone = _ZONE_CACHE.get(stamp)
    if zone is None:
        zone = ZoneInfo(require_brand_time_zone(path))
        _ZONE_CACHE.clear()
        _ZONE_CACHE[stamp] = zone
    return zone


class LiveBrandZone(tzinfo):
    """A ``tzinfo`` that is always the brand's configured zone, :func:`brand_time_zone` read at
    each use (again whenever ``brand.yaml`` changes). A name bound once at import, such as
    ``schedule_constants.EST`` and every ``from ... import EST``, then follows an edit of the
    brand's zone in a long-running process without a restart. It is equal to the ``ZoneInfo``
    it stands for, and ``key`` and ``str()`` are that zone's name. A brand naming no zone
    raises ``ValueError`` at use, as :func:`brand_time_zone` does: nothing falls back."""

    def __init__(self, slug: str = BRAND_SLUG):
        self._slug = slug

    def zone(self):
        return brand_time_zone(self._slug)

    @property
    def key(self) -> str:
        return self.zone().key

    def utcoffset(self, dt):
        return self.zone().utcoffset(dt)

    def dst(self, dt):
        return self.zone().dst(dt)

    def tzname(self, dt):
        return self.zone().tzname(dt)

    def fromutc(self, dt):
        if dt.tzinfo is not self:
            raise ValueError("fromutc: dt.tzinfo is not self")
        zone = self.zone()
        return zone.fromutc(dt.replace(tzinfo=zone)).replace(tzinfo=self)

    def __eq__(self, other):
        if isinstance(other, LiveBrandZone):
            return self._slug == other._slug
        if isinstance(other, tzinfo):
            return self.zone() == other
        return NotImplemented

    def __hash__(self):
        return hash(self.zone())

    def __str__(self) -> str:
        return self.key

    def __repr__(self) -> str:
        return f"LiveBrandZone({self._slug!r})"

    def __reduce__(self):
        return (LiveBrandZone, (self._slug,))


def display_time_zone(slug: str = BRAND_SLUG):
    """:func:`brand_time_zone` for a time that is only SHOWN (a page, a phone push): when the
    brand's zone is missing or unreadable the time is shown in UTC, which its label says, so an
    alarm still goes out and a page still loads (``health check`` raises
    ``brand_time_zone_missing`` for the cause). Never for planning a slot."""
    from datetime import timezone

    try:
        return brand_time_zone(slug)
    except (OSError, ValueError) as exc:
        import logging

        logging.getLogger(__name__).error("BRAND_TIME_ZONE_UNREADABLE (shown in UTC): %s", exc)
        return timezone.utc


_KNOWN_POLICY_KEYS = frozenset(
    {
        "per_location_cap",
        "shorts_per_drive",
        "weekly_ceiling",
        "daily_ladder",
        "stagger_hours",
        "region_weight",
        "blackout",
        "quiet_after_alert_hours",
        "experiments",
        "shorts_music",
        "arm_thresholds",
    }
)


@dataclass(frozen=True)
class BrandPolicy:
    """A brand's ``policy:`` block, defaults matching today's behaviour."""

    #: Max shorts per location/LF. ``None`` means no cap (today's default).
    per_location_cap: Optional[int] = None
    #: Max shorts planned per drive (long-form). Planner only: unlike
    #: ``per_location_cap`` it never feeds the enqueue batch gate, so several
    #: drives in one region still enqueue together. ``None`` means no cap.
    shorts_per_drive: Optional[int] = None
    #: Max shorts per platform per rolling week. ``None`` means no cap.
    weekly_ceiling: Optional[int] = None
    #: Daily shorts ladder (e.g. ``(1, 2, 3)``), strictly increasing.
    #: ``None`` means no ladder override.
    daily_ladder: Optional[Tuple[int, ...]] = None
    #: Hours a non-YouTube platform post must wait after the YouTube post.
    #: ``None`` means no stagger.
    stagger_hours: Optional[int] = None
    #: Region name (lowercase) -> relative weight (> 0), as an immutable
    #: mapping. ``None`` means no region weighting.
    region_weight: Optional[Mapping[str, float]] = None
    #: Calendar dates (local to the row's schedule) on which no delivery is
    #: selected. Empty tuple means no blackout (today's default).
    blackout: Tuple[date, ...] = field(default_factory=tuple)
    #: Hours to hold delivery after a suppression alert. ``None`` means no
    #: quiet period.
    quiet_after_alert_hours: Optional[int] = None
    #: Caption experiments (``publishing/experiments.py``). Empty = none run.
    experiments: Tuple[Experiment, ...] = ()
    #: The licensed-music test on Facebook and Instagram Shorts
    #: (``publishing/shorts_music.py``). ``None`` = no test, every Short muted.
    shorts_music: Optional[ShortsMusicTest] = None


def _load_raw_policy_block(slug: str) -> dict:
    path = brand_dir(slug) / "brand.yaml"
    if not path.exists():
        return {}
    raw = yaml.safe_load(path.read_text()) or {}
    return raw.get("policy") or {}


def _validate_int_at_least(block: dict, key: str, minimum: int) -> Optional[int]:
    value = block.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"policy.{key} must be an int >= {minimum} (or omitted), got {value!r}")
    return value


def _validate_daily_ladder(block: dict) -> Optional[Tuple[int, ...]]:
    value = block.get("daily_ladder")
    if value is None:
        return None
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)) or not value:
        raise ValueError(
            "policy.daily_ladder must be a non-empty sequence of ints >= 1, "
            f"strictly increasing (or omitted), got {value!r}"
        )
    ladder = []
    previous = None
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int) or item < 1:
            raise ValueError(
                "policy.daily_ladder must be a non-empty sequence of ints >= 1, "
                f"strictly increasing (or omitted), got {value!r}"
            )
        if previous is not None and item <= previous:
            raise ValueError(
                f"policy.daily_ladder must be strictly increasing (or omitted), got {value!r}"
            )
        ladder.append(item)
        previous = item
    return tuple(ladder)


def _validate_region_weight(block: dict) -> Optional[Mapping[str, float]]:
    value = block.get("region_weight")
    if value is None:
        return None
    if not isinstance(value, dict) or not value:
        raise ValueError(
            "policy.region_weight must be a non-empty mapping of region -> "
            f"weight > 0 (or omitted), got {value!r}"
        )
    weights = {}
    for region, weight in value.items():
        if not isinstance(region, str) or region == "" or region != region.lower():
            raise ValueError(
                f"policy.region_weight keys must be non-empty lowercase strings, got {region!r}"
            )
        if isinstance(weight, bool) or not isinstance(weight, (int, float)) or weight <= 0:
            raise ValueError(
                f"policy.region_weight values must be a number > 0, got {weight!r} for {region!r}"
            )
        weights[region] = weight
    return MappingProxyType(weights)


def _validate_blackout(block: dict) -> Tuple[date, ...]:
    value = block.get("blackout")
    if value is None:
        return ()
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        raise ValueError(
            f"policy.blackout must be a sequence of ISO dates (or omitted), got {value!r}"
        )
    dates = []
    for item in value:
        if isinstance(item, date):
            dates.append(item)
            continue
        if isinstance(item, str):
            try:
                dates.append(date.fromisoformat(item))
                continue
            except ValueError:
                pass
        raise ValueError(
            f"policy.blackout must be a sequence of ISO dates (or omitted), got {value!r}"
        )
    return tuple(dates)


def load_brand_policy(slug: str) -> BrandPolicy:
    """Read the optional ``policy:`` block from ``brand.yaml`` for ``slug``.

    A missing file/block/key falls back to :class:`BrandPolicy`'s defaults.
    A present-but-invalid value raises ``ValueError`` naming the offending
    ``policy.<key>``. An unknown key raises ``ValueError`` naming it.
    """
    block = _load_raw_policy_block(slug)
    unknown = set(block) - _KNOWN_POLICY_KEYS
    if unknown:
        bad_key = sorted(unknown)[0]
        raise ValueError(f"policy.{bad_key} is not a recognized policy key")

    cap = _validate_int_at_least(block, "per_location_cap", minimum=1)
    shorts_per_drive = _validate_int_at_least(block, "shorts_per_drive", minimum=1)
    weekly_ceiling = _validate_int_at_least(block, "weekly_ceiling", minimum=1)
    stagger_hours = _validate_int_at_least(block, "stagger_hours", minimum=0)
    daily_ladder = _validate_daily_ladder(block)
    region_weight = _validate_region_weight(block)
    blackout = _validate_blackout(block)
    quiet_after_alert_hours = _validate_int_at_least(block, "quiet_after_alert_hours", minimum=0)

    return BrandPolicy(
        per_location_cap=cap,
        shorts_per_drive=shorts_per_drive,
        weekly_ceiling=weekly_ceiling,
        daily_ladder=daily_ladder,
        stagger_hours=stagger_hours,
        region_weight=region_weight,
        blackout=blackout,
        quiet_after_alert_hours=quiet_after_alert_hours,
        experiments=parse_experiments(block.get("experiments")),
        shorts_music=parse_shorts_music(block.get("shorts_music")),
    )


def load_arm_thresholds(slug: str) -> ArmThresholds:
    """``policy.arm_thresholds`` for the report path only (``metrics collect``).

    Parsed here, never in :func:`load_brand_policy`: a bad value in a
    report-only knob must not stop dispatch, planning or the console. Raises
    ``ValueError`` naming the key.
    """
    return parse_arm_thresholds(_load_raw_policy_block(slug).get("arm_thresholds"))


# --- Per-tenant media profile (``media:`` block) ---------------------------
# Defaults reproduce the pre-profile engine literals. The canonical strings
# also live in ``pipeline/ffmpeg_filters.py`` (BRAND_TEXT / WEBSITE_TEXT /
# FONT_PATH); a test pins the two together. Path existence (lut, logo, font)
# is checked at the use site, not at load.

_KNOWN_MEDIA_KEYS = frozenset(
    {
        "lut",
        "logo",
        "font",
        "still_card_style",
        "preset_defaults",
        "upscale",
        "claim_native_resolution_only",
        "brand_text",
        "website_text",
    }
)
_UPSCALE_MODES = frozenset({"resample", "ml", "off"})


@dataclass(frozen=True)
class MediaProfile:
    """A brand's ``media:`` block, defaults matching today's engine behaviour."""

    lut: Optional[str] = None
    logo: Optional[str] = None
    font: str = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    still_card_style: str = "letterbox"
    preset_defaults: Mapping[str, object] = field(default_factory=lambda: MappingProxyType({}))
    upscale: str = "off"
    claim_native_resolution_only: bool = True
    brand_text: str = "gomoveshift.com"
    website_text: str = "gomoveshift.com"


def _load_raw_media_block(slug: str) -> dict:
    path = brand_dir(slug) / "brand.yaml"
    if not path.exists():
        return {}
    raw = yaml.safe_load(path.read_text()) or {}
    return raw.get("media") or {}


def load_media_profile(slug: str) -> MediaProfile:
    """Read the optional ``media:`` block from ``brand.yaml`` for ``slug``.

    Missing file/block/key falls back to :class:`MediaProfile` defaults. An
    unknown key or an invalid value raises ``ValueError`` naming ``media.<key>``.
    """
    block = _load_raw_media_block(slug)
    unknown = set(block) - _KNOWN_MEDIA_KEYS
    if unknown:
        raise ValueError(f"media.{sorted(unknown)[0]} is not a recognized media key")

    kwargs: dict = {}
    for key in ("lut", "logo"):
        if block.get(key) is not None:
            if not isinstance(block[key], str) or not block[key]:
                raise ValueError(f"media.{key} must be a non-empty string path, got {block[key]!r}")
            kwargs[key] = block[key]
    for key in ("font", "still_card_style", "brand_text", "website_text"):
        if key in block:
            if not isinstance(block[key], str) or not block[key]:
                raise ValueError(f"media.{key} must be a non-empty string, got {block[key]!r}")
            kwargs[key] = block[key]
    if "upscale" in block:
        if block["upscale"] not in _UPSCALE_MODES:
            raise ValueError(
                f"media.upscale must be one of {sorted(_UPSCALE_MODES)}, got {block['upscale']!r}"
            )
        kwargs["upscale"] = block["upscale"]
    if "claim_native_resolution_only" in block:
        if not isinstance(block["claim_native_resolution_only"], bool):
            raise ValueError(
                "media.claim_native_resolution_only must be a bool, "
                f"got {block['claim_native_resolution_only']!r}"
            )
        kwargs["claim_native_resolution_only"] = block["claim_native_resolution_only"]
    if block.get("preset_defaults") is not None:
        if not isinstance(block["preset_defaults"], dict):
            raise ValueError(
                f"media.preset_defaults must be a mapping, got {block['preset_defaults']!r}"
            )
        kwargs["preset_defaults"] = MappingProxyType(dict(block["preset_defaults"]))
    return MediaProfile(**kwargs)
