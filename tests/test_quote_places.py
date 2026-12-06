"""A reel quote that names a place is shown only on a clip in that place's county.

Owner, Dec 6 2026: a "Cliffs of Dooneen" quote was rejected for a Donegal reel; Dooneen
is in Kerry. The places come from the AI pick step's own list and a scan of the words and
the shown title against the gazetteer; each must lie in the clip's county. All place data
here is a tiny GeoNames-layout fixture: no network, no real dump, and every quote line is
invented placeholder text.
"""

import json
from pathlib import Path

from _quote_helpers import quote_source
from gomoveshift.publishing import day_reels, quote_places, reel_quote, reel_quote_pool

GAZ = Path(__file__).parent / "fixtures" / "geonames_IE_quote_places.txt"
URL = "https://example.org/songs/placeholder"
DOONEEN = "Down by the Cliffs of Dooneen"
ARDARA = "The long road home to Ardara"
PLAIN = "The grey road runs on to the sea"
PAGE = f"<html><body><p>{DOONEEN},<br>{ARDARA},<br>{PLAIN}.</p></body></html>".encode()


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


def _pick(candidates, county):
    return reel_quote.pick(
        candidates, ["sea"], {URL: PAGE}.__getitem__, places=reel_quote.place_check(county, GAZ)
    )


# --- the picker ---------------------------------------------------------------------


def test_cliffs_of_dooneen_is_refused_on_a_donegal_clip():
    record, log = _pick([cand(DOONEEN, places=["Cliffs of Dooneen"])], "County Donegal")
    assert record is None
    refusal = next(line for line in log if reel_quote.PLACE_REFUSED in line)
    assert "Dooneen" in refusal and "County Kerry" in refusal and "County Donegal" in refusal


def test_cliffs_of_dooneen_passes_on_a_kerry_clip():
    record, _log = _pick([cand(DOONEEN, places=["Cliffs of Dooneen"])], "County Kerry")
    assert record is not None and record["text"] == DOONEEN
    assert record["places"] == ["Cliffs of Dooneen"]
    assert reel_quote.problems(record["text"], reel_quote.request_source(record)) == []


def test_a_donegal_town_passes_on_a_donegal_reel():
    record, _log = _pick([cand(ARDARA, places=["Ardara"])], "County Donegal")
    assert record is not None and record["places"] == ["Ardara"]
    # The county's own name, however the place line writes it, passes too.
    assert quote_places.outside_county(["Donegal"], "Co. Donegal", GAZ) == []
    assert quote_places.outside_county(["County Donegal"], "Donegal", GAZ) == []


def test_a_place_free_quote_passes():
    record, _log = _pick([cand(PLAIN)], "County Donegal")
    assert record is not None and record["places"] == []


def test_an_unresolvable_place_is_refused():
    record, log = _pick([cand(PLAIN, places=["Atlantis Bay"])], "County Donegal")
    assert record is None
    assert any("'Atlantis Bay' can't be placed in a county" in line for line in log)
    # A name the gazetteer knows but can place in no county is refused as well.
    found = quote_places.outside_county(["Rockall"], "County Donegal", GAZ)
    assert found and "can't be placed in a county" in found[0]


def test_the_ai_saying_no_places_does_not_hide_one_the_words_name():
    record, log = _pick([cand(DOONEEN, places=[])], "County Donegal")
    assert record is None
    assert any("'Dooneen' is in County Kerry" in line for line in log)


def test_the_shown_title_is_scanned_too():
    named, found = quote_places.check(
        PLAIN, cand(PLAIN, work="The Rose of Tralee"), county="County Donegal", gazetteer=GAZ
    )
    assert named == ["Tralee"] and "County Kerry" in found[0]


def test_countries_and_common_words_are_not_places():
    text = "Erin, the sea and the hills of Ireland"
    rec = cand(text, places=["Ireland", "Éire", "Erin", "the sea", "hills", "road"])
    assert quote_places.check(text, rec, county="County Donegal", gazetteer=GAZ) == ([], [])


def test_a_name_shared_with_a_place_in_another_county_is_refused():
    found = quote_places.outside_county(["Newtown"], "County Donegal", GAZ)
    assert found and "County Kerry" in found[0] and "clip's county too" in found[0]


def test_a_place_in_another_county_named_by_its_county_is_refused():
    assert "County Kerry" in quote_places.outside_county(["Kerry"], "County Donegal", GAZ)[0]


def test_a_lower_case_listing_of_a_known_place_is_still_checked():
    named, found = quote_places.check(
        PLAIN, cand(PLAIN, places=["cliffs of dooneen"]), county="County Donegal", gazetteer=GAZ
    )
    assert named == ["cliffs of dooneen"] and "County Kerry" in found[0]


def test_no_gazetteer_or_no_county_fails_closed():
    assert quote_places.check(PLAIN, cand(PLAIN), county="County Donegal", gazetteer=None)[1]
    _named, found = quote_places.check(ARDARA, cand(ARDARA), county="", gazetteer=GAZ)
    assert found and "county is unknown" in found[0]


def test_the_picker_moves_on_to_the_next_candidate():
    first = cand(DOONEEN, tier="own_song", author="Christy Moore", places=["Cliffs of Dooneen"])
    record, log = _pick([first, cand(PLAIN)], "County Donegal")
    assert record["text"] == PLAIN
    assert any(reel_quote.PLACE_REFUSED in line and "Dooneen" in line for line in log)


def test_a_candidate_must_list_its_places():
    rec = cand(PLAIN)
    del rec["places"]
    assert any("no places list" in p for p in reel_quote.candidate_problems(PLAIN, rec))
    bad = cand(PLAIN, places="Ardara")
    assert any("places must be a list" in p for p in reel_quote.candidate_problems(PLAIN, bad))


def test_the_brief_asks_for_the_places():
    brief = reel_quote_pool.suggestion_brief()
    assert "places:" in brief and '"places": []' in brief


def test_no_quote_left_alerts_once_and_the_reel_goes_without(tmp_path, monkeypatch):
    incidents = tmp_path / "incidents"
    monkeypatch.setenv("GMS_HEALTH_INCIDENTS_DIR", str(incidents))
    monkeypatch.setattr(reel_quote, "fetch", {URL: PAGE}.__getitem__)
    monkeypatch.setattr(reel_quote_pool, "LINES", ())
    cands = tmp_path / "cands.json"
    cands.write_text(json.dumps([cand(DOONEEN, places=["Cliffs of Dooneen"])]))
    out = tmp_path / "quote.json"
    argv = ["pick", "--shows", "sea", "--county", "County Donegal", "--gazetteer", str(GAZ),
            "--candidates", str(cands), "--out", str(out)]  # fmt: skip
    assert reel_quote._main(argv) == 1 and not out.exists()
    rows = list(incidents.glob("*.json"))
    assert len(rows) == 1
    first = rows[0].read_text(encoding="utf-8")
    assert reel_quote.NO_QUOTE_KIND in first and "County Donegal" in first
    assert reel_quote._main(argv) == 1
    assert list(incidents.glob("*.json")) == rows and rows[0].read_text("utf-8") == first


def test_pick_refuses_to_run_without_a_gazetteer(tmp_path, monkeypatch):
    monkeypatch.setattr(reel_quote, "_configured_gazetteer", lambda: None)
    argv = ["pick", "--shows", "sea", "--county", "County Donegal", "--out", str(tmp_path / "q")]
    assert reel_quote._main(argv) == 2


# --- the render's own gate ----------------------------------------------------------


def _request(quote, source):
    doc = {
        "schema": day_reels.REQUEST_SCHEMA,
        "video_file_id": "1AbCdEfGhIjKlMnOp",
        "caption": "Day 10.",
        "recording_date": "2026-11-25",
        "quote": quote,
        "quote_source": source,
    }
    return day_reels.parse_request("r.json", json.dumps(doc))


def test_a_hand_entered_quote_cannot_slip_past_the_render():
    req = _request(DOONEEN, quote_source(places=[]))  # recorded as naming no place
    found = day_reels.quote_place_problems(req, lambda: "County Donegal", GAZ)
    assert found and "'Dooneen' is in County Kerry" in found[0]
    assert day_reels.quote_place_problems(req, lambda: "County Kerry", GAZ) == []


def test_the_render_asks_the_clip_county_only_for_a_quote_naming_a_place():
    asked = []

    def county():
        asked.append(1)
        return "County Donegal"

    req = _request(PLAIN, quote_source())
    assert day_reels.quote_place_problems(req, county, GAZ) == [] and not asked
    assert day_reels.quote_place_problems(req, county, None), "no gazetteer: refused"


def test_clip_county_reads_the_first_still_fix_and_fails_closed():
    seen = []

    def county_of(lat, lon):
        seen.append((lat, lon))
        return {"county": "County Donegal"}

    fixes = [(54.77, -8.41), (54.8, -8.3)]
    assert day_reels.clip_county(None, fixes, county_of=county_of) == "County Donegal"
    assert seen == [(54.77, -8.41)]
    assert day_reels.clip_county(None, [], county_of=county_of) == ""

    def broken(lat, lon):
        raise RuntimeError("geocoder down")

    assert day_reels.clip_county(None, fixes, county_of=broken) == ""
