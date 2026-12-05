"""The one rule every piece of text burned into a 9:16 reel or Short must follow.

Three parts, all checked before anything is encoded (:func:`check_filter_graph`):
the text sits inside the safe zone below, it has a dark backing box behind it (as
the quotes do), and it is no smaller than :data:`TEXT_MIN` of the frame's short
side and no shorter than :data:`LINE_MIN` measured (owner, 2026-12-04: "County
Donegal and my website URL ... hard to read").

Instagram Reels, Facebook Reels and YouTube Shorts draw their own interface over
a vertical video: the top bar, the caption, account name and audio line at the
bottom, and the like/comment/share column down the right. Text under any of it is
covered (owner, 2026-12-04, on his phone: the place line is covered on Facebook
and Instagram). The zone is the stricter of the platforms' published margins on
each edge:

============  =========================================  ==================
edge          published margin                           kept clear here
============  =========================================  ==================
top           YouTube 288 px of 1920 (15 %); Meta 14 %    15 % (288 px)
bottom        YouTube 672 px of 1920 (35 %); Meta 35 %    35 % (672 px)
left          Meta 6 %; YouTube 48 px of 1080 (4.4 %)     6 % (65 px)
right         YouTube 192 px of 1080 (17.8 %); Meta 6 %   17.8 % (192 px)
bottom-right  Meta: its icon column, 21 % of the width,   21 % of the width
corner        up to 40 % from the bottom                  below 60 % height
============  =========================================  ==================

At 1080x1920: x 65..888, y 288..1248, and nothing right of x 853 below y 1152.

Sources: Google Ads Help, "safe zones for vertical video ads" (answer 9128498),
whose 1080x1920 "YouTube | Vertical Video Ads Safe Zone" figure labels 288 / 672 /
48 / 192 px (read from the figure itself). Meta's Ads Guide Reels pages ("Consider
leaving roughly 14% of the top, 35% of the bottom, and 6% on each side of your
asset free from text") and Business Help article 980593475366490 (its diagram's
bottom-right column, 21 % wide, where the clear bottom rises to 40 %): Meta's own
pages refuse automated reading, so these come from guides that quote them; see the
pull request. :data:`ZONE` is the one set every placement and every guard reads.
"""

from __future__ import annotations

import ast
import math
import operator
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence, Tuple

#: Fractions of the frame kept clear of text: the stricter published margin on
#: each edge (see the module docstring). One set; every placement and guard reads it.
ZONE = {
    "top": max(288 / 1920, 0.14),
    "bottom": max(672 / 1920, 0.35),
    "left": max(48 / 1080, 0.06),
    "right": max(192 / 1080, 0.06),
    "corner_right": 0.21,  # Meta's icon column ...
    "corner_bottom": 0.40,  # ... up this far from the bottom
}
TOP, BOTTOM, LEFT, RIGHT = ZONE["top"], ZONE["bottom"], ZONE["left"], ZONE["right"]

#: Smallest burned text, as a share of ``min(w, h)`` (38 px on a 1080-wide reel).
TEXT_MIN = 0.035
#: Shortest a burned line may measure, ascent to descent as the guard measures it
#: (:func:`_pillow_measure`), as a share of ``min(w, h)``: 43 px on a 1080-wide reel.
#: A reel fills the phone's width, so this is 1/25 of the screen across. It sits
#: just under the line :data:`TEXT_MIN` gives in the burn's font (DejaVu Sans Bold
#: at 38 px measures 45 px in Pillow), so every size the font floor lets through
#: passes, while a line the font floor would miss (a smaller-bodied font, a size
#: rounded down on a small frame) is refused. The fault drill's 191-character place,
#: shrunk to one line before this floor, burned at a 7 px font in an 11 px box.
#: Text that cannot reach it is wrapped, swapped for the county, or not burned.
LINE_MIN = 0.04
#: Every burned line sits on a black box at least this opaque (the quote's floor).
BACKING_MIN = 0.45


class SafeZoneError(ValueError):
    """Burned text would sit under a platform's interface, or be hard to read."""


@dataclass(frozen=True)
class Zone:
    """The safe zone of one frame, in pixels: text may cover ``left <= x < right``
    and ``top <= y < bottom``, and nothing right of ``corner_left`` below ``corner_top``."""

    width: int
    height: int
    left: int
    top: int
    right: int
    bottom: int
    corner_left: int
    corner_top: int

    @property
    def inner_width(self) -> int:
        return self.right - self.left

    def contains(self, box: Sequence[float]) -> bool:
        x0, y0, x1, y1 = box
        inside = x0 >= self.left and y0 >= self.top and x1 <= self.right and y1 <= self.bottom
        return inside and not (x1 > self.corner_left and y1 > self.corner_top)


def _in(value: float, up: bool) -> int:
    value = round(value, 6)  # 1920 * 0.15 is 288, not 288.00000000000006
    return math.ceil(value) if up else math.floor(value)


def zone(width: int, height: int) -> Zone:
    """The safe zone of a ``width`` x ``height`` reel frame, in whole pixels
    (rounded inward, so a box inside it is inside the fractions too)."""
    return Zone(
        width=width,
        height=height,
        left=_in(width * ZONE["left"], True),
        top=_in(height * ZONE["top"], True),
        right=_in(width * (1 - ZONE["right"]), False),
        bottom=_in(height * (1 - ZONE["bottom"]), False),
        corner_left=_in(width * (1 - ZONE["corner_right"]), False),
        corner_top=_in(height * (1 - ZONE["corner_bottom"]), False),
    )


def min_text_px(width: int, height: int) -> float:
    """The smallest font size, in pixels, burned text may have on this frame."""
    return TEXT_MIN * min(width, height)


def min_line_px(width: int, height: int) -> float:
    """The shortest a burned line may measure, in pixels, on this frame (:data:`LINE_MIN`)."""
    return LINE_MIN * min(width, height)


def bottom_margin_px(height: int) -> int:
    """Pixels kept clear at the bottom of a frame ``height`` tall."""
    return height - zone(1, height).bottom


def check_box(name: str, box: Sequence[float], width: int, height: int) -> None:
    """Raise :class:`SafeZoneError` naming ``name`` when ``box`` (x0, y0, x1, y1,
    pixels) is not wholly inside the frame's safe zone."""
    area = zone(width, height)
    if area.contains(box):
        return
    x0, y0, x1, y1 = (round(v) for v in box)
    edges = []
    if x0 < area.left:
        edges.append(f"left edge {x0} < {area.left}")
    if y0 < area.top:
        edges.append(f"top edge {y0} < {area.top} (platform top bar)")
    if x1 > area.right:
        edges.append(f"right edge {x1} > {area.right} (button column)")
    if y1 > area.bottom:
        edges.append(f"bottom edge {y1} > {area.bottom} (caption band)")
    if x1 > area.corner_left and y1 > area.corner_top and not edges:
        edges.append(
            f"right edge {x1} > {area.corner_left} below {area.corner_top} (Meta's icon column)"
        )
    raise SafeZoneError(
        f"{name} would sit under the platforms' interface on a {width}x{height} reel: "
        + "; ".join(edges)
    )


# --- ffmpeg filter graphs ----------------------------------------------------------------


def _split(text: str, seps: str) -> List[str]:
    """Split ``text`` on any of ``seps`` outside single quotes and not escaped."""
    parts, buf, quoted, i = [], [], False, 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and not quoted and i + 1 < len(text):
            buf.append(text[i : i + 2])
            i += 2
            continue
        if ch == "'":
            quoted = not quoted
        elif ch in seps and not quoted:
            parts.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return parts


def _unquote(value: str) -> str:
    """The graph level: drop single quotes, take ``\\x`` outside quotes as ``x``."""
    out, quoted, i = [], False, 0
    while i < len(value):
        ch = value[i]
        if ch == "'":
            quoted = not quoted
        elif ch == "\\" and not quoted and i + 1 < len(value):
            out.append(value[i + 1])
            i += 1
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _unescape(value: str) -> str:
    out, i = [], 0
    while i < len(value):
        if value[i] == "\\" and i + 1 < len(value):
            out.append(value[i + 1])
            i += 2
            continue
        out.append(value[i])
        i += 1
    return "".join(out)


def drawtext_text(raw: str) -> str:
    """The words a ``text=`` value written by ``escape_ffmpeg_text`` burns: the
    graph level, the option parser's and drawtext's own escapes undone in turn."""
    return _unescape(_unescape(_unquote(raw)))


_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}


def evaluate(expr: str, names: Dict[str, float]) -> float:
    """An ffmpeg expression of numbers, ``+ - * /``, ``min``/``max`` and ``names``.
    Anything else (``t``, ``rand``, ``if``) raises :class:`SafeZoneError`: a box
    that moves or cannot be worked out is never let through unchecked."""
    try:
        tree = ast.parse(expr.strip(), mode="eval").body
    except SyntaxError:
        raise SafeZoneError(f"cannot read the position expression {expr!r}") from None

    def walk(node) -> float:
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.Name):
            if node.id not in names:
                raise SafeZoneError(f"position expression {expr!r} uses {node.id!r}")
            return float(names[node.id])
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            value = walk(node.operand)
            return -value if isinstance(node.op, ast.USub) else value
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](walk(node.left), walk(node.right))
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in ("min", "max")
            and node.args
            and not node.keywords
        ):
            values = [walk(a) for a in node.args]
            return min(values) if node.func.id == "min" else max(values)
        raise SafeZoneError(f"position expression {expr!r} is not a fixed position")

    return walk(tree)


@dataclass(frozen=True)
class TextBox:
    """One burned element and the pixels it can cover (its outline, shadow and
    backing box included)."""

    filter: str
    label: str
    box: Tuple[float, float, float, float]


#: ``font -> (width_of(text), line_height)``; the default measures with Pillow.
Measure = Callable[[str, float, str], Tuple[float, float]]


def _pillow_measure(font_path: str, size: float, text: str) -> Tuple[float, float]:
    from PIL import ImageFont

    try:
        font = ImageFont.truetype(font_path, max(1, round(size)))
    except OSError:
        raise SafeZoneError(f"cannot measure burned text: font {font_path!r} unreadable") from None
    ascent, descent = font.getmetrics()
    # Up to 3 % wider than Pillow's advance, plus 2 px: drawtext's text_w never
    # comes out wider than this, so the box is never smaller than what burns.
    return font.getlength(text) * 1.03 + 2, float(ascent + descent)


def _options(args: str) -> Dict[str, str]:
    opts: Dict[str, str] = {}
    for i, part in enumerate(_split(args, ":")):
        if not part:
            continue
        key, sep, value = part.partition("=")
        if sep:
            opts[key.strip()] = value
        else:
            opts[f"#{i}"] = key
    return opts


def _filters(graph: str) -> List[Tuple[List[str], str, str, List[str]]]:
    """``(inputs, name, args, outputs)`` for each filter of ``graph``."""
    out = []
    for chain in _split(graph, ";"):
        for item in _split(chain, ","):
            text = item.strip()
            inputs, outputs = [], []
            while text.startswith("["):
                end = text.index("]")
                inputs.append(text[1:end])
                text = text[end + 1 :].strip()
            while text.endswith("]") and "[" in text:
                start = text.rindex("[")
                outputs.insert(0, text[start + 1 : -1])
                text = text[:start].strip()
            name, _, args = text.partition("=")
            if name:
                out.append((inputs, name.strip(), args, outputs))
    return out


def _int_opt(opts: Dict[str, str], key: str) -> float:
    raw = _unquote(opts.get(key, "0")).split("|")[0] or "0"
    try:
        return float(raw)
    except ValueError:
        raise SafeZoneError(f"{key}={raw!r} is not a fixed number of pixels") from None


def text_boxes(
    graph: str, width: int, height: int, measure: Optional[Measure] = None
) -> List[TextBox]:
    """Every ``drawtext`` and ``overlay`` of ``graph`` with the box it covers on a
    ``width`` x ``height`` frame. Raises :class:`SafeZoneError` for one whose box
    cannot be worked out (a moving position, an unmeasurable font, an overlay of
    unknown size)."""
    measure = measure or _pillow_measure
    sizes: Dict[str, Tuple[float, float]] = {}
    boxes: List[TextBox] = []
    frame = {"w": width, "h": height, "W": width, "H": height, "main_w": width, "main_h": height}
    for inputs, name, args, outputs in _filters(graph):
        opts = _options(args)
        if name == "scale":
            try:
                size = (float(opts.get("w", opts.get("#0"))), float(opts.get("h", opts.get("#1"))))
            except (TypeError, ValueError):
                size = None
            for label in outputs:
                if size:
                    sizes[label] = size
        elif name == "drawtext":
            if "textfile" in opts or "text" not in opts:
                raise SafeZoneError("a drawtext with no fixed text= cannot be checked")
            text = drawtext_text(opts["text"])
            if "%{" in text.replace("\\%", ""):
                raise SafeZoneError(f"drawtext {text[:40]!r} expands at render time")
            size = evaluate(_unquote(opts.get("fontsize", "16")), frame)
            font = _unquote(opts.get("fontfile", ""))
            text_w, text_h = measure(font, size, text)
            names = dict(frame, text_w=text_w, text_h=text_h, tw=text_w, th=text_h)
            x = evaluate(_unquote(opts.get("x", "0")), names)
            y = evaluate(_unquote(opts.get("y", "0")), names)
            border = _int_opt(opts, "borderw")
            backed = _unquote(opts.get("box", "0")) == "1"
            pad = _int_opt(opts, "boxborderw") if backed else 0
            label = f"text {text[:40]!r}"
            least = min_text_px(width, height)
            if size < least - 0.5:
                raise SafeZoneError(
                    f"{label} is too small to read on a {width}x{height} reel: "
                    f"{size:.0f} px, at least {least:.0f} px"
                )
            shortest = min_line_px(width, height)
            if text_h < shortest - 0.5:
                raise SafeZoneError(
                    f"{label} is too small to read on a {width}x{height} reel: "
                    f"a {text_h:.0f} px line, at least {shortest:.0f} px"
                )
            opacity = _backing_opacity(_unquote(opts.get("boxcolor", ""))) if backed else 0.0
            if opacity < BACKING_MIN or pad < 1:
                raise SafeZoneError(
                    f"{label} has no dark backing box (box=1, boxcolor=black@{BACKING_MIN:g} "
                    "or more, boxborderw) and is hard to read over the scene"
                )
            sx, sy = _int_opt(opts, "shadowx"), _int_opt(opts, "shadowy")
            grow = border + pad
            box = (
                x - grow + min(sx, 0),
                y - grow + min(sy, 0),
                x + text_w + grow + max(sx, 0),
                y + text_h + grow + max(sy, 0),
            )
            boxes.append(TextBox(f"drawtext={args}", label, box))
        elif name == "overlay":
            over = inputs[1] if len(inputs) > 1 else None
            if over not in sizes:
                raise SafeZoneError(f"overlay of [{over}] has no fixed size to check")
            ow, oh = sizes[over]
            names = dict(frame, w=ow, h=oh, overlay_w=ow, overlay_h=oh)
            x = evaluate(_unquote(opts.get("x", opts.get("#0", "0"))), names)
            y = evaluate(_unquote(opts.get("y", opts.get("#1", "0"))), names)
            boxes.append(TextBox(f"overlay={args}", f"overlay [{over}]", (x, y, x + ow, y + oh)))
    return boxes


def _backing_opacity(colour: str) -> float:
    """The opacity of a drawtext ``boxcolor`` if it is black, else 0 (not a dark backing)."""
    name, _, alpha = colour.partition("@")
    if name.strip().lower() not in ("black", "0x000000", "#000000"):
        return 0.0
    try:
        return float(alpha) if alpha else 1.0
    except ValueError:
        return 0.0


def check_filter_graph(
    graph: str, width: int, height: int, measure: Optional[Measure] = None
) -> List[TextBox]:
    """Raise :class:`SafeZoneError` unless every ``drawtext`` and ``overlay`` in
    ``graph`` sits wholly inside the safe zone of a ``width`` x ``height`` reel, and
    every ``drawtext`` has a dark backing box and a readable size. Returns the
    boxes it checked."""
    boxes = text_boxes(graph, width, height, measure)
    for item in boxes:
        check_box(item.label, item.box, width, height)
    return boxes
