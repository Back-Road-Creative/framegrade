"""The day reel's on-screen Irish quote: who it may come from, which one wins, and the gate.

A day reel may show one short quote after its title card (``day_reels``: placed where it
covers no scenery, inside the platforms' safe zone, readable on any background). This
module decides *which* quote, and refuses one that breaks the rules. The AI suggests
candidates once, before the owner's Approve; code decides.

**Who.** Irish musicians and songwriters as well as poets and authors. Each candidate
carries a source kind (:data:`SOURCE_KINDS`: a song lyric, a poem or prose) and a tier
(:data:`TIERS`), the owner's preference order (Dec 6 2026):

1. ``own_song``: Dave King's (Flogging Molly) and Christy Moore's own songs;
2. ``performed_original``: the original Irish songwriters (traditional or older) of
   songs they perform;
3. ``irish_songwriter``: other Irish songwriters;
4. ``poet_author``: poets and authors.

Songs come before poems and books because they read plainer.

**Which one wins** (:func:`rank`). Fit first: a candidate fits by the words of what the
clip shows (``shows``) that its own ``themes`` share; one with no shared word never
shows. Every candidate within :data:`FIT_BAND` of the best fit is comparable; among
those the tier decides, then the rights (a public-domain or traditional line beats a
copyrighted one), then the closer fit, then the plainer words (:func:`readability`).
A candidate clearly worse in fit never wins on its tier.

**The gate** (:func:`problems`), run on every day-reel request that names a quote:

* a source kind, a tier that suits it, and a rights field (:data:`RIGHTS`);
* attribution: the author or artist and the work (song, poem or book), and the year
  where known; it is shown on screen after the words (:func:`shown_text`);
* a copyrighted line is at most :data:`COPYRIGHTED_MAX_WORDS` words;
* plain and short (:data:`MAX_WORDS` words, :data:`MAX_MEAN_LETTERS` letters a word);
* verified word for word against its cited source page (:func:`verify`, run once by
  ``pick``, before the Approve): the record names the page and its sha256;
* fits the clip: at least one word of what the clip shows is in its themes;
* names its places: ``places`` lists every place its words name (``[]`` when none).

**Places** (:mod:`.quote_places`). A quote whose words or shown title name a specific
place is picked only for a clip in that place's county (``pick --county``, the county
the reel's place line uses): the AI's ``places`` list and a gazetteer scan of the text
and title, together; a place elsewhere, or one the gazetteer can't place, refuses the
candidate and the next one is tried. ``day_reels`` checks it again at the render against
the clip's own county, so a hand-entered quote can't slip past.

No copyrighted lyric is kept in this repository: the curated pool
(:mod:`.reel_quote_pool`) holds public-domain lines only, and a copyrighted line is
found and verified against its source page at run time.

``python -m gomoveshift.publishing.reel_quote pick --shows sea,mountains --county
"County Donegal" [--gazetteer IE.txt] [--candidates FILE.json] --out QUOTE.json`` ranks the pool and the suggested candidates,
verifies the winner against its source and writes its record for ``journal-day
--reel-quote-source``. ``... brief`` prints what the AI is told to suggest.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import sys
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable, Iterable, List, Optional, Sequence, Tuple

RECORD_SCHEMA = "gms.reel_quote/v1"
SOURCE_KINDS = ("song_lyric", "poem", "prose")
#: The owner's preference order, first wins (Dec 6 2026).
TIERS = ("own_song", "performed_original", "irish_songwriter", "poet_author")
SONG_TIERS = ("own_song", "performed_original", "irish_songwriter")
#: Whose own songs come first: Dave King (Flogging Molly) and Christy Moore.
OWN_SONG_ARTISTS = ("Dave King", "Christy Moore")
#: Who performs a ``performed_original`` song: one of the above, or Dave King's band.
PERFORMERS = (*OWN_SONG_ARTISTS, "Flogging Molly")
RIGHTS = ("public_domain", "traditional", "copyrighted")
FREE_RIGHTS = ("public_domain", "traditional")
#: A copyrighted line is one short line: at most this many words, always attributed.
COPYRIGHTED_MAX_WORDS = 12
#: Any quote: short and plain enough to read in its 5 seconds.
MAX_WORDS = 20
MAX_MEAN_LETTERS = 6.0
#: Fits within this much of the best fit are comparable (fit runs 0..1).
FIT_BAND = 0.2
MAX_FIELD_CHARS = 60
MAX_THEMES = 12
#: Most places one quote's ``places`` may list.
MAX_PLACES = 8
#: Said in ``pick``'s log for a candidate refused for a place it names.
PLACE_REFUSED = "refused for a place it names"
_FETCH_MAX_BYTES = 4 << 20
_FETCH_TIMEOUT_S = 30
_SHA256 = re.compile(r"[0-9a-f]{64}")
_THEME = re.compile(r"[a-z][a-z-]{1,23}")
#: The keys a request's ``quote_source`` may hold (the record less its text).
SOURCE_KEYS = (
    "kind", "tier", "author", "work", "year", "rights", "performed_by",
    "source_url", "themes", "shows", "fits", "verified", "places",
)  # fmt: skip


def words(text: str) -> List[str]:
    """``text``'s words for comparison: lower case, apostrophes dropped (so ``o'`` and
    ``o’`` match), every other mark a word break."""
    flat = re.sub(r"['‘’ʼ`]", "", text.lower())
    return re.findall(r"[^\W_]+", flat)


def appears_in(text: str, source_text: str) -> bool:
    """True when ``text``'s words stand in ``source_text`` in order, none added or left
    out (word for word; case, punctuation and apostrophes aside)."""
    want, have = words(text), words(source_text)
    if not want:
        return False
    n = len(want)
    return any(have[i : i + n] == want for i in range(len(have) - n + 1))


def readability(text: str) -> float:
    """0..1, higher reads easier: fewer words and shorter ones."""
    ws = words(text)
    if not ws:
        return 0.0
    mean = sum(len(w) for w in ws) / len(ws)
    score = 1.0 - 0.5 * min(1.0, len(ws) / MAX_WORDS) - 0.5 * min(1.0, max(0.0, mean - 3.0) / 4.0)
    return round(max(0.0, score), 4)


def attribution(source: dict) -> str:
    """``Author, Work (Year)``; the year only where known."""
    text = f"{source['author'].strip()}, {source['work'].strip()}"
    year = source.get("year")
    return f"{text} ({year})" if isinstance(year, int) and not isinstance(year, bool) else text


def shown_text(text: str, source: Optional[dict]) -> str:
    """What the reel burns: the words, then the attribution. With no source, the words
    alone (the request gate refuses a quote without one)."""
    text = " ".join((text or "").split())
    if not text or not source:
        return text
    return f"{text} — {attribution(source)}"


def fit(themes: Iterable[str], shows: Iterable[str]) -> Tuple[float, List[str]]:
    """``(score, shared)``: the share of what the clip shows that ``themes`` name."""
    shown = {s.strip().lower() for s in shows if s.strip()}
    shared = sorted(shown & {t.strip().lower() for t in themes if t.strip()})
    return (round(len(shared) / len(shown), 4) if shown else 0.0), shared


def _line(value, field: str, out: list) -> None:
    if not isinstance(value, str) or not value.strip():
        out.append(f"no {field}")
    elif len(value) > MAX_FIELD_CHARS or "\n" in value:
        out.append(f"{field} must be one line of at most {MAX_FIELD_CHARS} characters")


def _themes(value, field: str, out: list) -> List[str]:
    if (
        not isinstance(value, list)
        or not value
        or len(value) > MAX_THEMES
        or not all(isinstance(t, str) and _THEME.fullmatch(t) for t in value)
    ):
        out.append(f"{field} must be 1 to {MAX_THEMES} plain lower-case words")
        return []
    return list(value)


def _is_https(url) -> bool:
    if not isinstance(url, str) or len(url) > 500 or re.search(r"[\s<>\"]", url):
        return False
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    return parts.scheme == "https" and bool(parts.hostname) and "." in (parts.hostname or "")


def candidate_problems(text: str, source: dict) -> List[str]:
    """What is wrong with a candidate before it is verified or fitted: its words, kind,
    tier, rights, attribution and cited source. [] when nothing."""
    out: List[str] = []
    if not isinstance(source, dict):
        return ["the quote has no source record"]
    text = " ".join(text.split()) if isinstance(text, str) else ""
    ws = words(text)
    if not ws:
        out.append("the quote has no words")
    kind, tier, rights = source.get("kind"), source.get("tier"), source.get("rights")
    if kind not in SOURCE_KINDS:
        out.append(f"kind must be one of {', '.join(SOURCE_KINDS)}")
    if tier not in TIERS:
        out.append(f"tier must be one of {', '.join(TIERS)}")
    elif kind in SOURCE_KINDS and (tier in SONG_TIERS) != (kind == "song_lyric"):
        out.append(f"tier {tier} does not suit a {kind}")
    if rights is None:
        out.append(f"no rights field (one of {', '.join(RIGHTS)})")
    elif rights not in RIGHTS:
        out.append(f"rights must be one of {', '.join(RIGHTS)}")
    _line(source.get("author"), "author (attribution)", out)
    _line(source.get("work"), "work (attribution: the song, poem or book)", out)
    year = source.get("year")
    this_year = datetime.now(timezone.utc).year
    if year is not None and (
        not isinstance(year, int) or isinstance(year, bool) or not 500 <= year <= this_year
    ):
        out.append("year must be a whole year, or left out when unknown")
    performers = source.get("performed_by", [])
    if not isinstance(performers, list) or not all(isinstance(p, str) for p in performers):
        out.append("performed_by must be a list of names")
        performers = []
    author = (
        (source.get("author") or "").strip().lower()
        if isinstance(source.get("author"), str)
        else ""
    )
    own = {a.lower() for a in OWN_SONG_ARTISTS}
    if tier == "own_song" and author not in own:
        out.append(f"own_song is for {' or '.join(OWN_SONG_ARTISTS)}'s own songs")
    if tier == "performed_original":
        if author in own:
            out.append(
                "performed_original is for the song's original songwriter, not the performer"
            )
        if not {p.strip().lower() for p in performers} & {p.lower() for p in PERFORMERS}:
            out.append(f"performed_original needs performed_by naming {', '.join(PERFORMERS)}")
    if not _is_https(source.get("source_url")):
        out.append("source_url must be the https page the words were verified against")
    if rights == "copyrighted" and len(ws) > COPYRIGHTED_MAX_WORDS:
        out.append(f"a copyrighted line is at most {COPYRIGHTED_MAX_WORDS} words ({len(ws)} given)")
    if len(ws) > MAX_WORDS:
        out.append(f"at most {MAX_WORDS} words ({len(ws)} given): not one short readable line")
    if ws and sum(len(w) for w in ws) / len(ws) > MAX_MEAN_LETTERS:
        out.append(f"words too long to read at a glance (over {MAX_MEAN_LETTERS:g} letters each)")
    _themes(source.get("themes"), "themes", out)
    listed = source.get("places")
    if listed is None:
        out.append("no places list (every place the quote's words name; [] when none)")
    elif (
        not isinstance(listed, list)
        or len(listed) > MAX_PLACES
        or not all(
            isinstance(p, str) and p.strip() and len(p) <= MAX_FIELD_CHARS and "\n" not in p
            for p in listed
        )
    ):
        out.append(
            f"places must be a list of at most {MAX_PLACES} place names, each one line of "
            f"at most {MAX_FIELD_CHARS} characters"
        )
    unknown = set(source) - set(SOURCE_KEYS) - {"text", "schema"}
    if unknown:
        out.append(f"unknown field(s): {', '.join(sorted(unknown))}")
    return out


def problems(text: str, source: dict) -> List[str]:
    """The request gate: :func:`candidate_problems`, plus the source verification and
    the fit to the clip. [] when the quote may be shown."""
    out = candidate_problems(text, source)
    if not isinstance(source, dict):
        return out
    themes = source.get("themes") if isinstance(source.get("themes"), list) else []
    shows = _themes(source.get("shows"), "shows (what the clip shows)", out)
    fits = source.get("fits")
    if not isinstance(fits, list) or not fits:
        out.append("fits must name what the clip shows that the quote is about; none fits")
    elif not set(fits) <= set(themes) & set(shows):
        out.append("fits must be words both the quote's themes and the clip's shows name")
    verified = source.get("verified")
    if not isinstance(verified, dict):
        out.append("not verified word for word against its source (run reel_quote pick)")
    else:
        if verified.get("url") != source.get("source_url"):
            out.append("verified.url is not the cited source_url")
        if not isinstance(verified.get("sha256"), str) or not _SHA256.fullmatch(verified["sha256"]):
            out.append("verified.sha256 must be the source page's sha256")
        try:
            when = datetime.fromisoformat(str(verified.get("checked_at")))
            if when.tzinfo is None:
                raise ValueError
        except ValueError:
            out.append("verified.checked_at must be a time with a UTC offset")
    return out


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in ("br", "p", "div", "li", "tr", "h1", "h2", "h3", "dd", "dt"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def page_text(body: bytes) -> str:
    """The readable text of a fetched page (HTML tags, scripts and styles dropped)."""
    raw = body.decode("utf-8", errors="replace")
    if "<" not in raw:
        return html.unescape(raw)
    parser = _Text()
    parser.feed(raw)
    return "".join(parser.parts)


def fetch(url: str) -> bytes:
    """The page at ``url`` (https only), at most a few MB."""
    if not _is_https(url):
        raise ValueError(f"{url!r}: not an https page")
    request = urllib.request.Request(url, headers={"User-Agent": "gomoveshift-reel-quote/1"})
    with urllib.request.urlopen(request, timeout=_FETCH_TIMEOUT_S) as response:  # noqa: S310
        return response.read(_FETCH_MAX_BYTES)


def verify(
    text: str, source_url: str, get: Optional[Callable[[str], bytes]] = None, now=None
) -> dict:
    """The verification record when ``text`` stands word for word on ``source_url``.
    Raises ``ValueError`` naming why not (the page could not be read, or the words are
    not on it)."""
    try:
        body = (get or fetch)(source_url)
    except Exception as exc:  # any failed read: unverified, never assumed
        raise ValueError(f"source {source_url} could not be read: {exc}") from None
    if not appears_in(text, page_text(body)):
        raise ValueError(f"the words are not on {source_url} word for word")
    when = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    return {"url": source_url, "sha256": hashlib.sha256(body).hexdigest(), "checked_at": when}


@dataclass(frozen=True)
class Ranked:
    record: dict
    fit: float
    shared: Tuple[str, ...]
    readability: float
    comparable: bool

    def key(self) -> tuple:
        rec = self.record
        return (
            0 if self.comparable else 1,
            TIERS.index(rec["tier"]),
            0 if rec["rights"] in FREE_RIGHTS else 1,
            -self.fit,
            -self.readability,
            rec["text"],
        )


def rank(candidates: Sequence[dict], shows: Sequence[str]) -> Tuple[List[Ranked], List[str]]:
    """``(ranked, refused)``: the candidates that pass :func:`candidate_problems` and
    share a word with ``shows``, best first (see the module doc); and a line for each
    one left out, saying why. Deterministic: the same input ranks the same way."""
    scored, refused = [], []
    for rec in candidates:
        text = rec.get("text") if isinstance(rec, dict) else None
        label = repr((text or "")[:40])
        found = candidate_problems(text or "", rec if isinstance(rec, dict) else None)
        if found:
            refused.append(f"{label}: " + "; ".join(found))
            continue
        score, shared = fit(rec["themes"], shows)
        if not shared:
            refused.append(f"{label}: fits nothing the clip shows")
            continue
        scored.append((rec, score, shared))
    best = max((s for _, s, _ in scored), default=0.0)
    ranked = [
        Ranked(
            {**rec, "text": " ".join(rec["text"].split())},
            score,
            tuple(shared),
            readability(rec["text"]),
            score >= best - FIT_BAND,
        )
        for rec, score, shared in scored
    ]
    return sorted(ranked, key=Ranked.key), refused


def _fits_screen(text: str) -> None:
    from .day_reels import MAX_QUOTE_CHARS, quote_lines

    if len(text) > MAX_QUOTE_CHARS:
        raise ValueError(f"over {MAX_QUOTE_CHARS} characters")
    quote_lines(text)


def _screen(shown: str) -> None:
    from .day_reels import quote_lines

    quote_lines(shown)


PlaceCheck = Callable[[str, dict], Tuple[List[str], List[str]]]


def place_check(county: str, gazetteer: Optional[Path]) -> PlaceCheck:
    """The place rule for a clip in ``county`` (:func:`quote_places.check`): ``(text,
    source) -> (places named, problems)``."""
    from . import quote_places

    def check(text: str, source: dict) -> Tuple[List[str], List[str]]:
        return quote_places.check(text, source, county=county, gazetteer=gazetteer)

    return check


def pick(
    candidates: Sequence[dict],
    shows: Sequence[str],
    get: Optional[Callable[[str], bytes]] = None,
    now=None,
    *,
    places: PlaceCheck,
) -> Tuple[Optional[dict], List[str]]:
    """``(record, log)``: the best-ranked candidate whose words and title name no place
    outside the clip's county (``places``, :func:`place_check`), whose words are verified
    on its source page and whose words and attribution fit the screen, as a record for a
    request's quote (its ``places`` every place it names); ``None`` when none qualifies.
    ``log`` says what was left out and why."""
    ranked, log = rank(candidates, shows)
    for item in ranked:
        rec = item.record
        label = repr(rec["text"][:40])
        named, wrong = places(rec["text"], rec)
        if wrong:
            log.append(f"{label}: {PLACE_REFUSED}: " + "; ".join(wrong))
            continue
        try:
            _fits_screen(rec["text"])
            _screen(shown_text(rec["text"], rec))
        except ValueError as exc:
            log.append(f"{label}: does not fit the screen ({exc})")
            continue
        try:
            verified = verify(rec["text"], rec["source_url"], get, now)
        except ValueError as exc:
            log.append(f"{label}: {exc}")
            continue
        out = {k: rec[k] for k in SOURCE_KEYS if k in rec}
        out.update(
            schema=RECORD_SCHEMA,
            text=rec["text"],
            shows=sorted({s.strip().lower() for s in shows if s.strip()}),
            fits=list(item.shared),
            verified=verified,
            places=list(named),
        )
        found = problems(out["text"], out)
        if found:  # never expected: the gate is the last word
            log.append(f"{label}: " + "; ".join(found))
            continue
        log.append(
            f"picked {label}: tier {rec['tier']}, {rec['rights']}, fit {item.fit:g} "
            f"({', '.join(item.shared)}), readability {item.readability:g}"
        )
        return out, log
    return None, log


def request_source(record: dict) -> dict:
    """A picked record as a day-reel request's ``quote_source`` (its text is the
    request's ``quote``)."""
    return {k: record[k] for k in SOURCE_KEYS if k in record}


def load_record(path: Path) -> dict:
    """A picked quote record (``pick --out``). Raises ``ValueError`` naming what the gate
    refuses."""
    try:
        record = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path}: not a quote record ({exc})") from None
    if not isinstance(record, dict) or record.get("schema") != RECORD_SCHEMA:
        raise ValueError(f"{path}: not a {RECORD_SCHEMA} record")
    found = problems(record.get("text") or "", request_source(record))
    if found:
        raise ValueError(f"{path}: " + "; ".join(found))
    return record


#: The health incident raised once when every candidate a clip could take was refused
#: and at least one for a place it names: the reel goes out with no quote.
NO_QUOTE_KIND = "reel_quote_none_for_county"


def _configured_gazetteer() -> Optional[Path]:
    try:
        from ..config import get_config

        configured = str(getattr(get_config().photos, "gazetteer", "") or "").strip()
    except Exception:  # noqa: BLE001 -- no config: --gazetteer is then needed
        return None
    return Path(configured) if configured else None


def _alert_no_quote(out: Path, county: str, refused: List[str]) -> None:
    """One health incident per quote record path: the reel has no quote because every
    candidate was refused, some for a place outside ``county``. Raised once: a re-run
    for the same record leaves the incident as it is."""
    from ..health.store import (
        default_data_root,
        default_incidents_dir,
        new_incident,
        safe_name,
        write_row,
    )

    name = f"{NO_QUOTE_KIND}_{safe_name(str(Path(out).resolve()))}.json"
    try:
        incidents = default_incidents_dir(default_data_root())
        if (incidents / name).exists():
            return
        row = new_incident(
            NO_QUOTE_KIND,
            f"{NO_QUOTE_KIND}:{Path(out).resolve()}",
            name,
            datetime.now(timezone.utc).isoformat(timespec="seconds"),
            county=county,
            record=str(out),
            refused=refused,
            detail=(
                f"No reel quote for a clip in {county}: every candidate was refused, "
                f"{len(refused)} for a place outside it. The reel goes out with no quote; "
                "suggest a quote that names no place, or one in its county, and pick again."
            ),
        )
        write_row(incidents, row)
    except OSError as exc:
        print(f"warning: could not record the no-quote alert: {exc}", file=sys.stderr)


def _main(argv=None) -> int:
    from . import reel_quote_pool

    parser = argparse.ArgumentParser(prog="reel_quote", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pick", help="rank, verify and write the reel's quote record")
    p.add_argument("--shows", required=True, help="what the clip shows, comma separated")
    p.add_argument(
        "--county",
        required=True,
        help="the clip's county, as the reel's place line has it (from its GPS or the day's "
        "notes): a quote naming a place elsewhere is refused",
    )
    p.add_argument(
        "--gazetteer",
        type=Path,
        default=None,
        help="the GeoNames country file the place labels use (default: photos.gazetteer)",
    )
    p.add_argument("--candidates", type=Path, default=None, help="suggested candidates (JSON list)")
    p.add_argument("--out", type=Path, required=True, help="the picked record, for journal-day")
    sub.add_parser("brief", help="print what the AI is asked to suggest")
    args = parser.parse_args(argv)
    if args.cmd == "brief":
        print(reel_quote_pool.suggestion_brief())
        return 0
    pool = [dict(c) for c in reel_quote_pool.LINES]
    if args.candidates is not None:
        try:
            more = json.loads(args.candidates.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"ERROR: --candidates {args.candidates}: {exc}", file=sys.stderr)
            return 2
        if not isinstance(more, list):
            print("ERROR: --candidates must hold a JSON list", file=sys.stderr)
            return 2
        pool += more
    gazetteer = args.gazetteer or _configured_gazetteer()
    if gazetteer is None or not Path(gazetteer).is_file():
        print(
            f"ERROR: no gazetteer file ({gazetteer or 'set photos.gazetteer or pass --gazetteer'}"
            "): the places a quote names can't be checked against the clip's county",
            file=sys.stderr,
        )
        return 2
    shows = [s for s in args.shows.split(",") if s.strip()]
    record, log = pick(pool, shows, places=place_check(args.county, Path(gazetteer)))
    for line in log:
        print(line)
    if record is None:
        print("no quote: none fits, verifies and passes the gate", file=sys.stderr)
        if any(PLACE_REFUSED in line for line in log):
            _alert_no_quote(args.out, args.county, [ln for ln in log if PLACE_REFUSED in ln])
        return 1
    args.out.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"shown: {shown_text(record['text'], record)}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_main())
