"""Stamp YouTube's own publish time onto site video entries.

Google Search Console flags a ``VideoObject`` with no ``uploadDate``. The site
template emits ``uploadDate`` verbatim from an optional ``published`` key
(``days[].videos[].published`` on journey pages, ``scenic_drive.published`` on
scenic-drive pages) and must never be fed the travel day. This pass writes that
key from the channel manifest's ``published_at`` (YouTube ``snippet.publishedAt``)
and from nothing else.

Rules: only for a manifest video that is ``public`` with a non-empty
``published_at``; an existing ``published`` is never overwritten; unknown and
non-public ids are counted, never failed on. The edit is textual -- one line
inserted after the ``youtube_id`` line -- so the rest of a hand-authored page
(front matter formatting, body, line endings) stays byte-identical.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .._atomic_write import atomic_write_text
from ..journal_publisher import journey_lock

_ID_LINE = re.compile(r"""^(?P<lead>\s*(?:-\s+)?)youtube_id:\s*["']?(?P<id>[\w-]+)["']?\s*$""")
_PUBLISHED_LINE = re.compile(r"^\s*(?:-\s+)?published:")


@dataclass
class StampResult:
    stamped: list[tuple[str, str]] = field(default_factory=list)  # (page, youtube_id)
    skipped_non_public: list[tuple[str, str]] = field(default_factory=list)
    unknown: list[tuple[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _page_paths(site_path: Path) -> list[Path]:
    content = site_path / "content"
    paths = set(content.glob("journeys/**/*.md")) | set(content.glob("*.md"))
    return sorted(p for p in paths if p.is_file())


def _front_matter_end(lines: list[str]) -> int | None:
    """Index of the closing ``---`` line, or None when there is no front matter."""
    if not lines or lines[0].rstrip("\r\n") != "---":
        return None
    for i in range(1, len(lines)):
        if lines[i].rstrip("\r\n") == "---":
            return i
    return None


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _has_published(lines: list[str], i: int, key_indent: int, end: int, dash: bool) -> bool:
    """Whether the mapping holding the ``youtube_id`` at ``i`` already has ``published``."""
    ahead = range(i + 1, end)
    back = [] if dash else range(i - 1, 0, -1)
    for rng in (ahead, back):
        for j in rng:
            text = lines[j]
            if not text.strip() or _indent(text) < key_indent:
                break
            if _indent(text) == key_indent and _PUBLISHED_LINE.match(text):
                return True
    return False


def _stamp_text(text: str, published: dict[str, str], page: str, result: StampResult):
    """Return the stamped text (or None when unchanged), recording outcomes."""
    lines = text.splitlines(keepends=True)
    end = _front_matter_end(lines)
    if end is None:
        return None
    out: list[str] = []
    changed = False
    for i, line in enumerate(lines):
        out.append(line)
        if i >= end:
            continue
        m = _ID_LINE.match(line.rstrip("\r\n"))
        if not m:
            continue
        lead, vid = m.group("lead"), m.group("id")
        dash = "-" in lead
        key_indent = len(lead)  # the column the mapping's keys sit at
        if _has_published(lines, i, key_indent, end, dash):
            continue
        stamp = published.get(vid)
        if stamp is None:
            continue
        eol = line[len(line.rstrip("\r\n")) :] or "\n"
        if not line.endswith(("\n", "\r")):
            out[-1] = line + eol  # last line of a file with no trailing newline
        out.append(f"{' ' * key_indent}published: '{stamp}'{eol}")
        result.stamped.append((page, vid))
        changed = True
    return "".join(out) if changed else None


def stamp_published(manifest: dict, site_path: Path, *, apply: bool) -> StampResult:
    """Add ``published`` to every site video entry lacking one. Never raises."""
    site_path = Path(site_path)
    result = StampResult()
    public: dict[str, str] = {}
    non_public: set[str] = set()
    for v in manifest.get("videos") or []:
        vid = v.get("id")
        if not vid:
            continue
        if v.get("privacy_status") == "public" and v.get("published_at"):
            public[str(vid)] = str(v["published_at"])
        else:
            non_public.add(str(vid))

    for path in _page_paths(site_path):
        page = str(path.relative_to(site_path / "content"))
        try:
            with journey_lock(path, skip_if_busy=True) as held:
                if not held:
                    result.warnings.append(
                        f"{page}: another writer holds this page's lock; skipped "
                        "-- the next sync stamps it."
                    )
                    continue
                # newline="" keeps CRLF files byte-identical.
                with path.open(encoding="utf-8", newline="") as fh:
                    text = fh.read()
                new_text = _stamp_text(text, public, page, result)
                _classify_rest(text, public, non_public, page, result)
                if new_text is not None and apply:
                    atomic_write_text(path, new_text)
        except (OSError, UnicodeDecodeError) as exc:
            result.warnings.append(f"{page}: could not be read/written ({exc}); skipped")
    return result


def _classify_rest(text, public, non_public, page, result: StampResult) -> None:
    """Count entries still lacking ``published`` that cannot be stamped."""
    lines = text.splitlines(keepends=True)
    end = _front_matter_end(lines)
    if end is None:
        return
    for i in range(1, end):
        m = _ID_LINE.match(lines[i].rstrip("\r\n"))
        if not m:
            continue
        vid, lead = m.group("id"), m.group("lead")
        if vid in public:
            continue
        if _has_published(lines, i, len(lead), end, "-" in lead):
            continue
        (result.skipped_non_public if vid in non_public else result.unknown).append((page, vid))
