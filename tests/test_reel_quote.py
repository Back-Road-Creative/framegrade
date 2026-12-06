"""The day reel's Irish quote: preference order, rights cap, attribution, verification.

Owner, Dec 6 2026: add Irish musicians and songwriters alongside poets and authors, Dave
King's (Flogging Molly) and Christy Moore's own songs first, then the original Irish
songwriters of songs they perform, then other Irish songwriters, then poets and
authors; songs read plainer. Every line here is invented placeholder text: no
copyrighted lyric is written into the repository.
"""

import json
import random
from pathlib import Path

import pytest

from _quote_helpers import PLACEHOLDER_URL, quote_record, quote_source
from gomoveshift.publishing import day_reels, reel_quote, reel_quote_pool

URL = "https://example.org/songs/placeholder"
#: A tiny GeoNames-layout fixture: no network, no real dump.
GAZ = Path(__file__).parent / "fixtures" / "geonames_IE_quote_places.txt"
#: The place rule for a clip in County Donegal (these lines name no place).
IN_DONEGAL = reel_quote.place_check("County Donegal", GAZ)
PAGE = (
    b"<html><body><h1>Placeholder Air</h1><p>The grey road runs on to the sea,<br>"
    b"and the gulls go home with me.</p><script>var x = 'the sea';</script></body></html>"
)


def cand(text, **over):
    rec = {
        "text": text,
        "kind": "song_lyric",
        "tier": "irish_songwriter",
        "author": "Test Songwriter",
        "work": "Placeholder Air",
        "rights": "public_domain",
        "source_url": URL,
        "themes": ["sea", "road"],
        "places": [],
    }
    rec.update(over)
    return rec


# --- the gate ----------------------------------------------------------------------


def test_a_copyrighted_line_is_one_short_line():
    twelve = " ".join(["word"] * reel_quote.COPYRIGHTED_MAX_WORDS)
    assert reel_quote.candidate_problems(twelve, cand(twelve, rights="copyrighted")) == []
    over = twelve + " more"
    found = reel_quote.candidate_problems(over, cand(over, rights="copyrighted"))
    assert any("copyrighted line is at most 12 words" in p for p in found)
    # The same 13 words in the public domain are fine.
    assert reel_quote.candidate_problems(over, cand(over)) == []


def test_a_song_lyric_without_a_rights_field_is_refused():
    rec = cand("Placeholder words by the sea")
    del rec["rights"]
    assert any("no rights field" in p for p in reel_quote.candidate_problems(rec["text"], rec))
    rec["rights"] = "unknown"
    assert any("rights must be" in p for p in reel_quote.candidate_problems(rec["text"], rec))


@pytest.mark.parametrize("field", ["author", "work"])
def test_a_quote_without_attribution_is_refused(field):
    rec = cand("Placeholder words by the sea", **{field: ""})
    assert any(f"no {field}" in p for p in reel_quote.candidate_problems(rec["text"], rec))


def test_the_tier_must_suit_the_kind_and_the_artist():
    t = "Placeholder words by the sea"
    assert any("does not suit" in p for p in reel_quote.candidate_problems(t, cand(t, kind="poem")))
    poem = cand(t, kind="poem", tier="poet_author")
    assert reel_quote.candidate_problems(t, poem) == []
    own = cand(t, tier="own_song")
    assert any("own songs" in p for p in reel_quote.candidate_problems(t, own))
    assert reel_quote.candidate_problems(t, cand(t, tier="own_song", author="Christy Moore")) == []
    assert reel_quote.candidate_problems(t, cand(t, tier="own_song", author="Dave King")) == []
    orig = cand(t, tier="performed_original", author="Traditional")
    assert any("performed_by" in p for p in reel_quote.candidate_problems(t, orig))
    orig["performed_by"] = ["Flogging Molly"]
    assert reel_quote.candidate_problems(t, orig) == []


def test_a_long_or_hard_line_is_refused_as_unreadable():
    long_line = " ".join(["word"] * (reel_quote.MAX_WORDS + 1))
    assert any(
        "at most 20 words" in p for p in reel_quote.candidate_problems(long_line, cand(long_line))
    )
    hard = "Incomprehensibly multitudinous perambulations"
    assert any("too long to read" in p for p in reel_quote.candidate_problems(hard, cand(hard)))


def test_the_request_gate_wants_verification_and_a_fit_to_the_clip():
    text = "Placeholder words by the sea"
    assert reel_quote.problems(text, quote_source()) == []
    unverified = quote_source()
    del unverified["verified"]
    assert any("not verified" in p for p in reel_quote.problems(text, unverified))
    other_url = quote_source(verified={**quote_source()["verified"], "url": "https://x.example/"})
    assert any("not the cited source_url" in p for p in reel_quote.problems(text, other_url))
    assert any("none fits" in p for p in reel_quote.problems(text, quote_source(fits=[])))
    assert any("fits must" in p for p in reel_quote.problems(text, quote_source(fits=["hills"])))
    assert reel_quote.problems(text, None) == ["the quote has no source record"]


# --- verification against the cited source ------------------------------------


def test_words_are_verified_word_for_word_on_the_source_page():
    get = {URL: PAGE}.__getitem__
    rec = reel_quote.verify("the grey road runs on to the sea", URL, get)
    assert rec["url"] == URL and len(rec["sha256"]) == 64 and "+00:00" in rec["checked_at"]
    with pytest.raises(ValueError, match="word for word"):
        reel_quote.verify("The grey road runs to the sea", URL, get)  # a word left out
    with pytest.raises(ValueError, match="word for word"):
        reel_quote.verify("The grey road runs on to the blue sea", URL, get)  # one added


def test_a_source_that_cannot_be_read_never_verifies():
    def broken(url):
        raise OSError("connection refused")

    with pytest.raises(ValueError, match="could not be read"):
        reel_quote.verify("The grey road", URL, broken)


def test_apostrophes_and_punctuation_do_not_break_a_match():
    page = "Where the hills o’ home run down, to the shore."
    assert reel_quote.appears_in("where the hills o' home run down to the shore", page)
    assert not reel_quote.appears_in("where the hills of home run down", page)


# --- ranking ---------------------------------------------------------------------


def _ranked(cands, shows):
    ranked, _ = reel_quote.rank(cands, shows)
    return [r.record["text"] for r in ranked]


def test_the_owners_preference_order_decides_among_comparable_fits():
    own = cand("Own song placeholder by the sea", tier="own_song", author="Christy Moore",
               rights="copyrighted")  # fmt: skip
    orig = cand("Original placeholder by the sea", tier="performed_original",
                author="Traditional", rights="traditional", performed_by=["Christy Moore"])  # fmt: skip
    other = cand("Songwriter placeholder by the sea")
    poem = cand("Poet placeholder by the sea", kind="poem", tier="poet_author")
    order = _ranked([poem, other, orig, own], ["sea"])
    assert order == [own["text"], orig["text"], other["text"], poem["text"]]


def test_a_clearly_better_fit_beats_a_higher_tier():
    own = cand("Own song placeholder by the sea", tier="own_song", author="Dave King",
               themes=["sea"])  # fmt: skip
    poem = cand("Poet placeholder of sea hills road", kind="poem", tier="poet_author",
                themes=["sea", "hills", "road"])  # fmt: skip
    assert _ranked([own, poem], ["sea", "hills", "road"])[0] == poem["text"]


def test_a_public_domain_line_beats_a_copyrighted_one_at_comparable_fit():
    cr = cand("Copyrighted placeholder by the sea", rights="copyrighted")
    pd = cand("Public placeholder words by the sea", rights="public_domain")
    assert _ranked([cr, pd], ["sea"])[0] == pd["text"]


def test_a_plainer_line_wins_a_tie():
    plain = cand("Go on down to the sea")
    hard = cand("Contemplating tremendous oceanic horizons")
    assert _ranked([hard, plain], ["sea"])[0] == plain["text"]


def test_a_candidate_that_fits_nothing_the_clip_shows_is_left_out():
    ranked, refused = reel_quote.rank([cand("Placeholder by the hills", themes=["hills"])], ["sea"])
    assert ranked == [] and "fits nothing the clip shows" in refused[0]


def test_ranking_is_deterministic():
    cands = [cand(f"Placeholder number {n} by the sea", themes=["sea"]) for n in range(6)]
    first = _ranked(cands, ["sea"])
    shuffled = cands[:]
    random.Random(7).shuffle(shuffled)
    assert _ranked(shuffled, ["sea"]) == first


# --- pick: the AI suggests, code decides -------------------------------------------


def test_pick_skips_an_unverified_winner_and_records_the_next():
    unverified = cand("Own song placeholder by the sea", tier="own_song", author="Christy Moore",
                      rights="copyrighted", source_url="https://example.org/missing")  # fmt: skip
    verified = cand("The grey road runs on to the sea")
    pages = {URL: PAGE, "https://example.org/missing": b"<p>nothing here</p>"}
    record, log = reel_quote.pick(
        [unverified, verified], ["sea", "rain"], pages.__getitem__, places=IN_DONEGAL
    )
    assert record["text"] == verified["text"] and record["verified"]["url"] == URL
    assert record["fits"] == ["sea"] and record["shows"] == ["rain", "sea"]
    assert reel_quote.problems(record["text"], reel_quote.request_source(record)) == []
    assert any("not on https://example.org/missing" in line for line in log)
    shown = reel_quote.shown_text(record["text"], record)
    assert shown.endswith("— Test Songwriter, Placeholder Air")


def test_pick_refuses_a_line_that_cannot_fit_the_screen_with_its_attribution():
    wide = cand(
        "The grey road runs on to the sea",
        work="Placeholder Song Title So Long It Cannot Fit On The Reel",
    )
    record, log = reel_quote.pick([wide], ["sea"], {URL: PAGE}.__getitem__, places=IN_DONEGAL)
    assert record is None and any("does not fit the screen" in line for line in log)


def test_pick_cli_writes_a_record_journal_day_accepts(tmp_path, monkeypatch):
    out = tmp_path / "quote.json"
    cands = tmp_path / "cands.json"
    cands.write_text(json.dumps([cand("The grey road runs on to the sea")]))
    monkeypatch.setattr(reel_quote, "fetch", {URL: PAGE}.__getitem__)
    monkeypatch.setattr(reel_quote_pool, "LINES", ())
    assert (
        reel_quote._main(
            [
                "pick",
                "--shows",
                "sea",
                "--county",
                "County Donegal",
                "--gazetteer",
                str(GAZ),
                "--candidates",
                str(cands),
                "--out",
                str(out),
            ]
        )  # fmt: skip
        == 0
    )
    assert reel_quote.load_record(out)["text"] == "The grey road runs on to the sea"


# --- the curated pool holds no copyrighted lyric -----------------------------------


def test_every_pooled_line_is_public_domain_attributed_and_fits_the_screen():
    assert reel_quote_pool.LINES, "the pool is not empty"
    for rec in reel_quote_pool.LINES:
        assert rec["rights"] in reel_quote.FREE_RIGHTS, rec["text"]
        assert reel_quote.candidate_problems(rec["text"], rec) == [], rec["text"]
        day_reels.quote_lines(rec["text"])
        day_reels.quote_lines(reel_quote.shown_text(rec["text"], rec))
        assert rec["source_url"].startswith("https://")
    for song in reel_quote_pool.SONGS:
        assert "text" not in song, "song hints carry no lyrics"


def test_the_brief_carries_the_preference_order_and_the_cap():
    brief = reel_quote_pool.suggestion_brief()
    for word in ("own_song", "performed_original", "irish_songwriter", "poet_author",
                 "Christy Moore", "Dave King", "Flogging Molly", "at most 12 words"):  # fmt: skip
        assert word in brief, word
    assert brief.index("own_song") < brief.index("performed_original") < brief.index("poet_author")


# --- day-reels enforces it on every request ---------------------------------------


def _request(**over):
    doc = {
        "schema": day_reels.REQUEST_SCHEMA,
        "video_file_id": "1AbCdEfGhIjKlMnOp",
        "caption": "Day 10.",
        "recording_date": "2026-11-25",
    }
    doc.update(over)
    return json.dumps(doc)


def test_a_request_quote_without_a_source_is_refused():
    with pytest.raises(ValueError, match="no source record"):
        day_reels.parse_request("r.json", _request(quote="Placeholder words by the sea"))


def test_a_source_without_a_quote_is_refused():
    with pytest.raises(ValueError, match="quote_source without a quote"):
        day_reels.parse_request("r.json", _request(quote_source=quote_source()))


def test_a_request_with_an_over_cap_copyrighted_line_is_refused():
    text = " ".join(["word"] * 13)
    with pytest.raises(ValueError, match="at most 12 words"):
        day_reels.parse_request(
            "r.json", _request(quote=text, quote_source=quote_source(rights="copyrighted"))
        )


def test_the_reel_shows_the_words_then_the_attribution():
    req = day_reels.parse_request(
        "r.json", _request(quote="Go on down to the sea", quote_source=quote_source(year=1850))
    )
    assert req.quote == "Go on down to the sea"
    assert req.quote_shown == "Go on down to the sea — Test Songwriter, Placeholder Air (1850)"


def test_a_record_file_the_gate_refuses_is_not_loaded(tmp_path):
    path = tmp_path / "q.json"
    path.write_text(json.dumps(quote_record("Go on down to the sea", rights=None)))
    with pytest.raises(ValueError, match="no rights field"):
        reel_quote.load_record(path)
    path.write_text(json.dumps(quote_record("Go on down to the sea")))
    assert reel_quote.load_record(path)["source_url"] == PLACEHOLDER_URL
