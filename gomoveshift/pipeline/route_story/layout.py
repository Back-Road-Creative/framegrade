"""Aspect-aware HUD anchor geometry.

``hud_layout(width, height)`` is the ONLY place that knows whether a frame is
landscape or portrait. Every draw function in ``hud.py`` reads its anchor
positions from the ``HudLayout`` it returns instead of branching on aspect
ratio itself -- a new aspect ratio only ever needs a new case here, never a
scattered ``if portrait`` in draw code.
"""

from __future__ import annotations

from dataclasses import dataclass

from gomoveshift import reel_safe_zone

# Portrait (9:16 social) safe zone reserved for the platforms' own UI chrome
# (caption text, account line, progress bar) at the bottom of the frame: the one
# shared zone, ``gomoveshift.reel_safe_zone``, the day reels use too (22.9 % of the
# height since 2026-12-05: what Facebook, Instagram and YouTube cover on an organic
# reel, was 35 %, the ad margins). At 220 px the caption band covered the HUD's
# lowest text (owner, 2026-12-04). Nothing HUD-drawn may render below
# ``height - short_bottom_safe_px``; this is the 1920-tall value (440).
SHORT_BOTTOM_SAFE_PX = reel_safe_zone.bottom_margin_px(1920)

# Vertical gap between the stacked portrait badges/watermark.
_PORTRAIT_STACK_GAP_PX = 10

# Fraction of frame width kept clear on both sides of centred text -- mirrors
# ``hud._TITLE_SAFE_WIDTH_FRACTION`` so both surfaces read consistently.
_TITLE_SAFE_WIDTH_FRACTION = 0.88
_WATERMARK_MARGIN_X_FRACTION = (1 - _TITLE_SAFE_WIDTH_FRACTION) / 2
_WATERMARK_MARGIN_Y_FRACTION = 0.02

# Text sizes shared with ``hud`` so the layout can stack rows that cannot
# overlap: the maker's mark and the photo place label.
WATERMARK_HEIGHT_FRACTION = 0.016
PHOTO_LABEL_PAD_Y = 18


def watermark_font_px(height: int) -> int:
    return max(9, round(height * WATERMARK_HEIGHT_FRACTION))


def photo_label_font_px(width: int) -> int:
    return max(12, width // 70)


@dataclass(frozen=True)
class HudLayout:
    """Pixel anchors for one frame's HUD overlays, resolved once from ``image.size``."""

    width: int
    height: int
    title_y: float
    title_safe_width: float
    dashboard_panel_height: int
    dashboard_panel_top: int
    dashboard_left: int
    dashboard_right: int
    badge_summit_top: float
    badge_arrival_top: float
    watermark_x: float
    watermark_y: float
    watermark_anchor: str
    photo_label_x: int
    photo_label_y: int
    short_bottom_safe_px: int
    profile_left: int
    profile_right: int
    profile_top: float
    profile_height: int


def _profile_height(height: int) -> int:
    """The elevation profile's on-screen height, ~7% of the frame height.

    Floored so a very short/low-res frame still gets a chart tall enough to
    read the cursor and fill against, rather than a sliver a few pixels tall.
    """
    return max(48, int(height * 0.07))


def _badge_slot_height(width: int) -> float:
    """A badge's on-screen height, mirroring ``hud._badge``'s own font-size
    formula -- used only to size the portrait stack so every slot clears the
    bottom safe zone by construction, never to draw text itself."""
    return max(15, width // 70) + 18


def hud_layout(width: int, height: int) -> HudLayout:
    """Resolve every HUD anchor for a frame of this size.

    Landscape (``width >= height``) reproduces the historical literal
    positions exactly. Portrait moves the badges and watermark to
    bottom-centre, stacked clear of ``SHORT_BOTTOM_SAFE_PX``, and scales the
    dashboard/title from ``width`` (the short side in portrait) rather than
    ``height`` (the short side in landscape).
    """
    if width >= height:
        dashboard_panel_height = max(72, int(height * 0.135))
        profile_height = _profile_height(height)
        return HudLayout(
            width=width,
            height=height,
            title_y=height * 0.13,
            title_safe_width=width * _TITLE_SAFE_WIDTH_FRACTION,
            dashboard_panel_height=dashboard_panel_height,
            dashboard_panel_top=height - dashboard_panel_height,
            dashboard_left=int(width * 0.045),
            dashboard_right=int(width * 0.955),
            badge_summit_top=height * 0.80,
            badge_arrival_top=height * 0.12,
            watermark_x=width - width * _WATERMARK_MARGIN_X_FRACTION,
            watermark_y=height - height * _WATERMARK_MARGIN_Y_FRACTION,
            watermark_anchor="rs",
            photo_label_x=int(width * 0.055),
            photo_label_y=int(height * 0.84),
            short_bottom_safe_px=0,
            profile_left=int(width * 0.045),
            profile_right=int(width * 0.955),
            profile_top=height - dashboard_panel_height - profile_height,
            profile_height=profile_height,
        )

    panel_height = max(72, int(width * 0.135))
    slot = _badge_slot_height(width)
    bottom_safe = reel_safe_zone.bottom_margin_px(height)
    floor = height - bottom_safe - panel_height
    summit_top = floor - slot
    arrival_top = summit_top - _PORTRAIT_STACK_GAP_PX - slot
    watermark_y = arrival_top - _PORTRAIT_STACK_GAP_PX
    profile_height = _profile_height(height)
    return HudLayout(
        width=width,
        height=height,
        title_y=height * 0.08,
        title_safe_width=width * _TITLE_SAFE_WIDTH_FRACTION,
        dashboard_panel_height=panel_height,
        dashboard_panel_top=floor,
        dashboard_left=int(width * 0.045),
        dashboard_right=int(width * 0.955),
        badge_summit_top=summit_top,
        badge_arrival_top=arrival_top,
        watermark_x=width / 2,
        watermark_y=watermark_y,
        watermark_anchor="ms",
        photo_label_x=int(width * 0.055),
        # Above the watermark row, never on it: the mark is centred and wide,
        # so a label sharing its row is drawn over (Day 20 trail film).
        photo_label_y=int(
            watermark_y
            - watermark_font_px(height) * 1.3
            - _PORTRAIT_STACK_GAP_PX
            - photo_label_font_px(width)
            - PHOTO_LABEL_PAD_Y
        ),
        short_bottom_safe_px=bottom_safe,
        profile_left=int(width * 0.045),
        profile_right=int(width * 0.955),
        profile_top=floor - profile_height,
        profile_height=profile_height,
    )
