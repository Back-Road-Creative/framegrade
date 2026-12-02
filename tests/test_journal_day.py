"""``gomoveshift journal-day`` (gomoveshift/journal_day/): photo measures, place
matching, the AI step with fake clients, the checks, the build and the signed site client."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from PIL import Image

from gomoveshift.journal_day import ai, build, checks, places, site
from gomoveshift.journal_day import photos as ph

KILCROHANE = (51.5786, -9.7044)


def _scene(seed: int, size=(640, 480)) -> np.ndarray:
    rng = np.random.default_rng(seed)
    img = np.full((size[1], size[0], 3), 120, np.uint8)
    for _ in range(40):
        colour = tuple(int(c) for c in rng.integers(30, 230, 3))
        x, y = int(rng.integers(0, size[0])), int(rng.integers(0, size[1]))
        cv2.rectangle(
            img,
            (x, y),
            (x + int(rng.integers(20, 160)), y + int(rng.integers(20, 160))),
            colour,
            -1,
        )
    return img


def _dms(value: float):
    value = abs(value)
    d = int(value)
    m = int((value - d) * 60)
    s = (value - d - m / 60) * 3600
    return (Fraction(d), Fraction(m), Fraction(s).limit_denominator(1000))


def _save(path: Path, rgb: np.ndarray, taken: datetime | None = None, gps=None) -> Path:
    im = Image.fromarray(rgb)
    exif = Image.Exif()
    if taken:
        exif[306] = taken.strftime("%Y:%m:%d %H:%M:%S")
    if gps:
        exif.get_ifd(0x8825).update(
            {
                1: "N" if gps[0] >= 0 else "S",
                2: _dms(gps[0]),
                3: "E" if gps[1] >= 0 else "W",
                4: _dms(gps[1]),
            }
        )
    im.save(path, "JPEG", quality=95, exif=exif)
    return path


@pytest.fixture
def day(tmp_path):
    folder = tmp_path / "photos"
    folder.mkdir()
    t0 = datetime(2025, 9, 20, 10, 0)
    for i in range(5):
        _save(
            folder / f"IMG_{i}.jpg",
            _scene(i),
            t0 + timedelta(minutes=10 * i),
            KILCROHANE if i == 0 else None,
        )
    # A softer copy of IMG_1 shot 20 s later: a look-alike that must lose.
    _save(
        folder / "IMG_1b.jpg",
        cv2.GaussianBlur(_scene(1), (9, 9), 0),
        t0 + timedelta(minutes=10, seconds=20),
    )
    gaz = tmp_path / "IE.txt"
    gaz.write_text(
        "1\tKilcrohane\tKilcrohane\tCill Chrócháin\t51.5786\t-9.7044\n"
        "2\tBantry\tBantry\t\t51.6801\t-9.4526\n",
        encoding="utf-8",
    )
    return SimpleNamespace(folder=folder, gaz=gaz, t0=t0)


NOTES = """# Day 12: Kilcrohane

We walked 2 km from Kilcrohane along the shore. The water was calm.

Later the wind came up and we went back for tea."""


# --- photos -----------------------------------------------------------------


def test_sharp_beats_soft_and_dark_exposes_badly(tmp_path):
    sharp = ph.measure(_save(tmp_path / "a.jpg", _scene(3)))
    soft = ph.measure(_save(tmp_path / "b.jpg", cv2.GaussianBlur(_scene(3), (15, 15), 0)))
    dark = ph.measure(_save(tmp_path / "c.jpg", (_scene(3) * 0.08).astype(np.uint8)))
    assert sharp.score > soft.score
    assert dark.exposure < sharp.exposure


def test_exif_time_and_gps_round_trip(tmp_path):
    taken = datetime(2025, 9, 20, 14, 5, 0)
    taken_back, gps = ph.read_exif(_save(tmp_path / "g.jpg", _scene(1), taken, KILCROHANE))
    assert taken_back == taken
    assert gps == pytest.approx(KILCROHANE, abs=1e-3)
    assert ph.read_exif(_save(tmp_path / "n.jpg", _scene(1))) == (None, None)


def test_look_alike_keeps_the_better_shot(day):
    measured = [ph.measure(p) for p in ph.list_photos(day.folder)]
    ph.mark_duplicates(measured)
    by = {p.id: p for p in measured}
    assert by["IMG_1b.jpg"].duplicate_of == "IMG_1.jpg"
    assert by["IMG_1.jpg"].duplicate_of is None
    assert sum(1 for p in measured if p.duplicate_of) == 1


def test_export_drops_exif(tmp_path):
    src = _save(tmp_path / "g.jpg", _scene(1), datetime(2025, 9, 20), KILCROHANE)
    ph.export_jpeg(src, tmp_path / "out.jpg", 300)
    out = Image.open(tmp_path / "out.jpg")
    assert max(out.size) == 300
    assert not out.getexif().get_ifd(0x8825)


# --- places -----------------------------------------------------------------


def test_photo_takes_only_a_place_the_notes_name(day):
    note_places = places.places_in_notes(day.gaz, NOTES)
    assert [p.name for p in note_places] == ["Kilcrohane"]
    near = ph.Photo(path=Path("a.jpg"), gps=(51.58, -9.70))
    bantry = ph.Photo(path=Path("b.jpg"), gps=(51.6801, -9.4526))  # Bantry: not in the notes
    places.assign([near, bantry], note_places)
    assert near.place == "Kilcrohane" and bantry.place is None


def _geonames_row(gid, name, lat, lon, code, a1, a2):
    """One row in GeoNames dump layout (19 tab-separated columns)."""
    cols = [
        str(gid),
        name,
        name,
        "",
        str(lat),
        str(lon),
        "A" if code.startswith("ADM") else "P",
        code,
        "IE",
        "",
        a1,
        a2,
        "",
        "",
        "0",
        "",
        "",
        "Europe/Dublin",
        "2024-01-01",
    ]
    return "\t".join(cols) + "\n"


@pytest.fixture
def counties_gaz(tmp_path):
    """Provinces as ADM1 and counties as ADM2, as the IE dump codes them."""
    gaz = tmp_path / "IE-admin.txt"
    gaz.write_text(
        _geonames_row(1, "Munster", 52.3, -8.6, "ADM1", "M", "")
        + _geonames_row(2, "County Cork", 51.97, -8.58, "ADM2", "M", "04")
        + _geonames_row(3, "Kerry", 52.17, -9.62, "ADM2", "M", "11")
        + _geonames_row(4, "Kilcrohane", 51.5786, -9.7044, "PPL", "M", "04")
        + _geonames_row(5, "Kenmare", 51.8801, -9.5835, "PPL", "M", "11"),
        encoding="utf-8",
    )
    return gaz


def test_counties_by_gps_reads_the_admin_codes(counties_gaz):
    kenmare = (51.88, -9.58)
    found = places.counties_by_gps(counties_gaz, [KILCROHANE, kenmare, (51.58, -9.70), None])
    assert found == ["Cork", "Kerry"]  # most photos first
    assert places.counties_by_gps(counties_gaz, [(53.35, -6.26)]) == []  # Dublin: nothing near


def test_counties_by_gps_also_reads_counties_coded_as_adm1(tmp_path):
    gaz = tmp_path / "IE-old.txt"
    gaz.write_text(
        _geonames_row(1, "Cork", 51.97, -8.58, "ADM1", "04", "")
        + _geonames_row(2, "Kilcrohane", 51.5786, -9.7044, "PPL", "04", ""),
        encoding="utf-8",
    )
    assert places.counties_by_gps(gaz, [KILCROHANE]) == ["Cork"]


def test_place_line_from_counties():
    assert places.place_line_from([]) == "Ireland"
    assert places.place_line_from(["Cork"]) == "County Cork"
    assert places.place_line_from(["Cork", "Kerry"]) == "County Cork and County Kerry"
    assert places.place_line_from(["Cork", "Kerry", "Clare", "Galway"]) == (
        "County Cork, County Kerry and County Clare"
    )


def test_hashtags_list_every_county_once():
    assert build.hashtags("Cork", "", ["Kerry", "Cork"]) == "#Ireland #CountyCork #CountyKerry"


# --- checks -----------------------------------------------------------------


def _draft(**kw):
    base = dict(
        heading="Day 12: Kilcrohane",
        paragraphs=[
            {"text": "We walked 2 km (about 1.2 miles) from Kilcrohane.", "photos": ["IMG_0.jpg"]}
        ],
        place_line="Kilcrohane, Sheep's Head",
        social_text="We walked from Kilcrohane.",
        county="Cork",
        area="Sheep's Head",
    )
    base.update(kw)
    return ai.Draft(**base)


def _cands():
    return [ph.Photo(path=Path(f"IMG_{i}.jpg"), width=4, height=3) for i in range(3)]


@pytest.mark.parametrize(
    "text,expected",
    [
        ("We walked 2 km.", "We walked 2 km (about 1.2 miles)."),
        (
            "The cliff is 470 m high and it was 9°C.",
            "The cliff is 470 m (about 1,540 feet) high and it was 9°C (about 48°F).",
        ),
        ("We walked 2 km (1.2 miles).", "We walked 2 km (1.2 miles)."),
        ("It was about 8 to 9°C.", "It was about 8 to 9°C (about 46 to 48°F)."),
    ],
)
def test_add_units_fills_the_missing_unit(text, expected):
    assert checks.add_units(text) == expected
    assert checks.unit_problems(checks.add_units(text)) == []
    assert checks.added_numbers(checks.add_units(text), text) == []


def test_clean_draft_passes():
    errors, _ = checks.check(_draft(), _cands(), NOTES, places="Kilcrohane")
    assert errors == []


@pytest.mark.parametrize(
    "text,expected",
    [
        ("We walked 2 km from Kilcrohane.", "needs both units"),
        ("We walked 5 km (about 3.1 miles) from Kilcrohane.", "numbers not in the notes: 5"),
        ("The pier at Kilcrohane was built in 1890.", "numbers not in the notes: 1890"),
        ("We met Father Murphy at Kilcrohane.", "names not in the notes or facts: Father, Murphy"),
        ("A stunning walk from Kilcrohane.", "brochure words: stunning"),
    ],
)
def test_checks_refuse_what_he_did_not_write(text, expected):
    errors, _ = checks.check(
        _draft(paragraphs=[{"text": text, "photos": ["IMG_0.jpg"]}]), _cands(), NOTES
    )
    assert any(expected in e for e in errors), errors


def test_checks_refuse_bad_labels_repeats_and_faces():
    draft = _draft(
        paragraphs=[
            {"text": "We walked from Kilcrohane.", "photos": ["IMG_0.jpg", "IMG_0.jpg", "?P9"]}
        ],
        faces=["IMG_0.jpg"],
    )
    errors, _ = checks.check(draft, _cands(), NOTES)
    joined = " | ".join(errors)
    assert (
        "don't exist: ?P9" in joined
        and "used twice: IMG_0.jpg" in joined
        and "face placed" in joined
    )


def test_name_from_the_facts_file_is_allowed():
    draft = _draft(
        paragraphs=[{"text": "We walked to Srón Bhroin from Kilcrohane.", "photos": ["IMG_0.jpg"]}]
    )
    assert checks.check(draft, _cands(), NOTES)[0]
    assert checks.check(draft, _cands(), NOTES, facts="Brandon Point = Srón Bhroin")[0] == []


# --- AI backends --------------------------------------------------------------


def _model_json():
    return {
        "heading": "Day 12: Kilcrohane",
        "paragraphs": [
            {
                "text": "We walked 2 km (about 1.2 miles) from Kilcrohane along the shore.",
                "photos": ["P1", "p2"],
            },
            {"text": "Later the wind came up and we went back for tea.", "photos": ["P3"]},
        ],
        "place_line": "Kilcrohane, Sheep's Head",
        "social_text": "We walked from Kilcrohane along the shore.",
        "county": "Cork",
        "area": "Sheep's Head",
        "faces": ["P4"],
    }


def test_api_backend_sends_one_request_and_maps_labels(day):
    calls = []

    class FakeMessages:
        def create(self, **kw):
            calls.append(kw)
            return SimpleNamespace(
                stop_reason="end_turn",
                content=[SimpleNamespace(type="text", text=json.dumps(_model_json()))],
                usage=SimpleNamespace(input_tokens=8000, output_tokens=1000),
            )

    cands = [ph.measure(p) for p in ph.list_photos(day.folder)][:4]
    draft = ai.via_api(
        NOTES, cands, client=SimpleNamespace(messages=FakeMessages()), model="test-haiku"
    )
    assert len(calls) == 1 and calls[0]["model"] == "test-haiku"
    assert calls[0]["output_config"]["format"]["type"] == "json_schema"
    assert sum(1 for c in calls[0]["messages"][0]["content"] if c["type"] == "image") == 4
    assert draft.paragraphs[0]["photos"] == [cands[0].id, cands[1].id]
    assert draft.faces == [cands[3].id]
    assert draft.usage["usd"] == pytest.approx(0.0013)


def test_api_backend_stops_on_refusal(day):
    fake = SimpleNamespace(
        messages=SimpleNamespace(create=lambda **kw: SimpleNamespace(stop_reason="refusal"))
    )
    with pytest.raises(RuntimeError, match="declined"):
        ai.via_api(NOTES, [ph.measure(ph.list_photos(day.folder)[0])], client=fake, model="m")


def test_api_backend_needs_a_model_id_from_the_environment(day, monkeypatch):
    monkeypatch.delenv(ai.MODEL_ENV, raising=False)
    with pytest.raises(RuntimeError, match=ai.MODEL_ENV):
        ai.via_api(NOTES, [], client=object())


def test_cli_backend_reads_the_result_envelope(day):
    seen = {}

    def runner(cmd, **kw):
        seen["cmd"] = cmd
        out = {"result": "Here it is:\n" + json.dumps(_model_json()), "total_cost_usd": 0.004}
        return SimpleNamespace(returncode=0, stdout=json.dumps(out), stderr="")

    cands = [ph.measure(p) for p in ph.list_photos(day.folder)][:4]
    draft = ai.via_cli(NOTES, cands, run=runner)
    assert seen["cmd"][:2] == ["claude", "-p"] and "haiku" in seen["cmd"]
    assert draft.backend == "claude-cli" and draft.usage["usd"] == 0.004
    assert draft.paragraphs[1]["photos"] == [cands[2].id]


# --- build -----------------------------------------------------------------


def test_dry_run_without_ai_writes_a_ready_day(day, tmp_path):
    out = tmp_path / "out"
    result = build.run(
        day.folder,
        NOTES,
        12,
        out,
        "ireland-2026-11",
        gazetteer=day.gaz,
        hints={"place": "Kilcrohane, Sheep's Head", "county": "Cork", "area": "Sheep's Head"},
        reel_video_id="1AbCdEfGhIjK",
    )
    assert result.errors == [], result.errors
    picks = out / "Day 12 post picks"
    post = (picks / "post.txt").read_text()
    assert post.startswith("# Day 12: Kilcrohane\n")
    n = len(list(picks.glob("*.jpg")))
    assert n == 5 and all(f"[photo {i}]" in post for i in range(1, n + 1))  # look-alike dropped
    assert post.index("[photo 1]") < post.index("We walked")
    caps = json.loads((out / "captions.json").read_text())
    fb, ig = caps["facebook"]["caption"], caps["instagram"]["caption"]
    assert fb.startswith("Kilcrohane, Sheep's Head") and fb.endswith(
        "#Ireland #CountyCork #SheepsHead"
    )
    assert "Full story at the link in our bio." in ig and ig.endswith("#SheepsHead")
    assert caps["facebook"]["first_comment"].endswith("/journeys/ireland-2026-11/#day-12")
    reel = json.loads((out / "day-reel-request.json").read_text())
    assert (
        reel["platforms"] == ["facebook", "instagram", "youtube"]
        and reel["recording_date"] == "2025-09-20"
    )
    record = json.loads((out / "run.json").read_text())
    assert next(p for p in record["photos"] if p["id"] == "IMG_0.jpg")["place"] == "Kilcrohane"
    assert (out / "review.html").exists()


def test_a_failed_check_writes_nothing_to_publish(day, tmp_path):
    def runner(cmd, **kw):
        data = _model_json()
        data["paragraphs"][0]["text"] = (
            "We walked 2 km (about 1.2 miles); the pier dates from 1890."
        )
        return SimpleNamespace(
            returncode=0, stdout=json.dumps({"result": json.dumps(data)}), stderr=""
        )

    out = tmp_path / "out"
    result = build.run(
        day.folder, NOTES, 12, out, "ireland-2026-11", backend="claude-cli", runner=runner
    )
    assert any("1890" in e for e in result.errors)
    assert not (out / "Day 12 post picks").exists() and not (out / "captions.json").exists()
    assert "Blocked" in (out / "review.html").read_text()


def test_parser_accepts_journal_day():
    from gomoveshift.cli.parser import _build_parser  # loads the whole CLI

    args = _build_parser().parse_args(["journal-day", "p", "--notes", "n.txt", "--day", "12"])
    assert (args.command, args.day, args.ai, args.apply) == ("journal-day", 12, "claude-cli", False)


# --- site -----------------------------------------------------------------


def test_signature_signs_method_path_time_and_body():
    import hashlib
    import hmac

    secret = "-".join(["fixture", "secret", "for", "tests", "only"])
    body = '{"heading":"Dingle","text":"Rain, then sun.\\n\\nChowder at noon.","photos":[]}'
    path = "/api/journal/ireland-2026-11/day/3"
    sig = site.sign(secret, "POST", path, "1795000000", body)
    message = "\n".join(["POST", path, "1795000000", body]).encode()
    assert sig == hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()
    assert sig != site.sign(secret, "POST", path, "1795000001", body)


class FakeSite:
    def __init__(self, days=None):
        self.days, self.calls, self.keys = dict(days or {}), [], 0

    def request(self, method, url, data=None, headers=None, timeout=None):
        path = url.split("gomoveshift.com", 1)[1]
        body = (data or b"").decode()
        assert headers["X-Journal-Sig"] == site.sign(
            "k", method, path, headers["X-Journal-Ts"], body
        )
        self.calls.append((method, path))
        if method == "GET":
            payload = {"days": self.days}
        elif path.endswith("/photo"):
            self.keys += 1
            payload = {"key": f"{self.keys:016x}"}
        else:
            entry = json.loads(body)
            self.days[path.rsplit("/", 1)[1]] = entry
            payload = {"ok": True}
        return SimpleNamespace(status_code=200, text=json.dumps(payload), json=lambda: payload)


def _picks(tmp_path):
    picks = tmp_path / "Day 12 post picks"
    picks.mkdir()
    for i in (1, 2):
        _save(picks / f"{i:02d}.jpg", _scene(i))
    (picks / "post.txt").write_text(
        "# Day 12: Kilcrohane\n\n[photo 1]\nWe walked.\n[photo 2]\nTea.\n"
    )
    return picks


def test_publish_uploads_saves_and_reads_back(tmp_path):
    fake = FakeSite()
    client = site.JournalClient(
        "https://gomoveshift.com", "k", session=fake, clock=lambda: 1795000000
    )
    done = site.publish(client, "ireland-2026-11", 12, _picks(tmp_path))
    assert done == {"heading": "Day 12: Kilcrohane", "photos": 2, "replaced": False}
    assert fake.days["12"]["text"].startswith("[photo 1]")
    assert [m for m, _ in fake.calls] == ["GET", "POST", "POST", "POST", "GET"]


def test_publish_refuses_an_existing_day_without_replace(tmp_path):
    fake = FakeSite({"12": {"heading": "Day 12", "text": "", "photos": []}})
    client = site.JournalClient("https://gomoveshift.com", "k", session=fake)
    with pytest.raises(site.JournalError, match="already on the site"):
        site.publish(client, "ireland-2026-11", 12, _picks(tmp_path))
    assert [m for m, _ in fake.calls] == ["GET"]


@pytest.mark.parametrize(
    "origin",
    [
        "http://gomoveshift.com",
        "https://gomoveshift.com/journal",
        "https://gomoveshift.com?x=1",
        "https:// gomoveshift.com",
        "https://[gomoveshift.com",
        "gomoveshift.com",
    ],
)
def test_client_refuses_an_origin_that_is_not_bare_https(origin):
    with pytest.raises(site.JournalError, match="https"):
        site.JournalClient(origin, "k", session=object())


def test_client_needs_https_and_a_secret():
    site.JournalClient("https://gomoveshift.com/", "k", session=object())
    with pytest.raises(site.JournalError):
        site.JournalClient("http://gomoveshift.com", "k", session=object())
    with pytest.raises(site.JournalError, match="GMS_JOURNAL_SECRET"):
        site.JournalClient("https://gomoveshift.com", "", session=object())


# --- used-media ledger --------------------------------------------------------


def test_ledger_matches_a_posted_copy_of_the_original(tmp_path):
    from gomoveshift.journal_day import used_media as um

    original = _save(tmp_path / "orig.jpg", _scene(7, size=(1600, 1200)))
    posted = tmp_path / "01.jpg"
    ph.export_jpeg(original, posted, 800)  # smaller, no EXIF, like a post pick
    other = ph.measure(_save(tmp_path / "other.jpg", _scene(8)))
    with um.UsedMedia(tmp_path / "used.sqlite") as led:
        # 01.jpg hashes the same as orig.jpg, so it is one row, not two.
        assert led.record_folder(tmp_path, "journal:t/day-1")[0] == 2
        led.forget("journal:t/day-1")
        led.record(ph.measure(posted).phash, "journal:t/day-1", str(posted))
        assert led.record(ph.measure(posted).phash, "journal:t/day-1", "again") is False
        assert led.match(ph.measure(original).phash).use == "journal:t/day-1"
        assert led.match(other.phash) is None
        assert led.match(ph.measure(original).phash, ignore_use="journal:t/day-1") is None


def _second_shot(path: Path, scene: np.ndarray, taken: datetime) -> Path:
    """The same scene reframed a little: 8 bits from the original, so not a
    near-identical copy (5 bits) but within the second-shot rule (16 bits)."""
    return _save(path, np.ascontiguousarray(scene[:, 80:]), taken)


def test_ledger_counts_a_second_shot_of_a_used_scene_as_used(tmp_path):
    from gomoveshift.journal_day import used_media as um

    t0 = datetime(2026, 11, 20, 12, 0)
    scene = _scene(1, size=(1600, 1200))
    first = ph.measure(_save(tmp_path / "a.jpg", scene, t0))
    with um.UsedMedia(tmp_path / "used.sqlite") as led:
        led.record(first.phash, "journal:t/day-5", "a.jpg", first.taken)
        soon = ph.measure(_second_shot(tmp_path / "b.jpg", scene, t0 + timedelta(seconds=20)))
        bits = ph.hamming(first.phash, soon.phash)
        assert um.MATCH_BITS < bits <= um.BURST_BITS  # bytes and hash both differ
        assert led.match(soon.phash, soon.taken).use == "journal:t/day-5"
        assert led.match(soon.phash, t0 + timedelta(minutes=10)) is None  # not the same moment
        assert led.match(soon.phash) is None  # no time, no second-shot rule
        assert led.uses()[0].taken == t0


def test_backfill_from_a_posted_folder_takes_times_from_the_originals(tmp_path):
    from gomoveshift.cli.handlers.journal_day import cmd_used_media
    from gomoveshift.journal_day import used_media as um

    t0 = datetime(2026, 11, 20, 12, 0)
    scene = _scene(1, size=(1600, 1200))
    originals, posted = tmp_path / "camera", tmp_path / "Day 5 post picks"
    originals.mkdir()
    posted.mkdir()
    _save(originals / "IMG_1.jpg", scene, t0)
    _save(originals / "IMG_2.jpg", _scene(2, size=(1600, 1200)), t0 + timedelta(hours=1))
    ph.export_jpeg(originals / "IMG_1.jpg", posted / "01.jpg", 800)  # no EXIF
    _save(posted / "02.jpg", _scene(9))  # no original: kept, but without a time
    led = tmp_path / "used.sqlite"
    args = SimpleNamespace(
        action="add", folder=posted, use="journal:t/day-5", ledger=led, originals=originals
    )
    assert cmd_used_media(args) == 0
    with um.UsedMedia(led) as ledger:
        times = {Path(u.source).name: u.taken for u in ledger.uses()}
        assert times == {"01.jpg": t0, "02.jpg": None}
        soon = ph.measure(_second_shot(tmp_path / "b.jpg", scene, t0 + timedelta(seconds=30)))
        assert ledger.match(soon.phash, soon.taken).use == "journal:t/day-5"


def test_a_version_1_ledger_is_upgraded_in_place(tmp_path):
    import sqlite3

    from gomoveshift.journal_day import used_media as um

    db = tmp_path / "used.sqlite"
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE used_media (phash TEXT NOT NULL, use TEXT NOT NULL, "
        "source TEXT NOT NULL, recorded_at TEXT NOT NULL, PRIMARY KEY (phash, use))"
    )
    con.execute("INSERT INTO used_media VALUES ('00000000000000ff', 'journal:t/day-1', 'x', 't')")
    con.execute("PRAGMA user_version = 1")
    con.commit()
    con.close()
    with um.UsedMedia(db) as led:
        assert [(u.phash, u.taken) for u in led.uses()] == [(0xFF, None)]
        assert led.db.execute("PRAGMA user_version").fetchone()[0] == um.SCHEMA_VERSION


def test_ledger_refuses_a_newer_schema(tmp_path):
    import sqlite3

    from gomoveshift.journal_day import used_media as um

    db = tmp_path / "used.sqlite"
    sqlite3.connect(db).execute("PRAGMA user_version = 99")
    with pytest.raises(RuntimeError, match="newer"):
        um.UsedMedia(db)


def test_a_used_photo_is_left_out_and_the_new_picks_are_recorded(day, tmp_path):
    from gomoveshift.journal_day import used_media as um

    with um.UsedMedia(tmp_path / "used.sqlite") as led:
        used = ph.measure(day.folder / "IMG_2.jpg")
        led.record(used.phash, "journal:ireland-2026-11/day-3", "IMG_2.jpg")
        out = tmp_path / "out"
        result = build.run(
            day.folder,
            NOTES,
            12,
            out,
            "ireland-2026-11",
            backend="none",
            gazetteer=day.gaz,
            hints={"place": "Kilcrohane, Sheep's Head", "county": "Cork", "area": "Sheep's Head"},
            used=led,
        )
        assert not result.errors, result.errors
        record = json.loads((out / "run.json").read_text())
        img2 = next(p for p in record["photos"] if p["id"] == "IMG_2.jpg")
        assert img2["used_in"] == "journal:ireland-2026-11/day-3" and img2["number"] is None
        assert "already used: journal:ireland-2026-11/day-3" in (out / "review.html").read_text()
        picked = [p for p in record["photos"] if p["number"]]
        uses = {u.use for u in led.uses()}
        assert picked and uses == {
            "journal:ireland-2026-11/day-3",
            "journal:ireland-2026-11/day-12",
        }
        # Rebuilding the same day does not exclude its own earlier picks.
        again = build.run(
            day.folder,
            NOTES,
            12,
            tmp_path / "out2",
            "ireland-2026-11",
            backend="none",
            gazetteer=day.gaz,
            hints={"place": "Kilcrohane, Sheep's Head", "county": "Cork", "area": "Sheep's Head"},
            used=led,
        )
        again_numbers = [
            p["id"]
            for p in json.loads((tmp_path / "out2" / "run.json").read_text())["photos"]
            if p["number"]
        ]
        assert sorted(again_numbers) == sorted(p["id"] for p in picked)


def test_used_media_cli_add_check_forget(day, tmp_path, capsys):
    from gomoveshift.cli.handlers.journal_day import cmd_used_media

    led = tmp_path / "used.sqlite"

    def run(action, folder=None, use=""):
        return cmd_used_media(SimpleNamespace(action=action, folder=folder, use=use, ledger=led))

    assert run("add", day.folder) == 2  # --use is required
    assert run("add", day.folder, "recap:ireland-2026-11/southwest") == 0
    capsys.readouterr()
    assert run("check", day.folder) == 0
    assert "0 unused, 6 already used" in capsys.readouterr().out
    assert run("forget", use="recap:ireland-2026-11/southwest") == 0
    run("check", day.folder)
    assert "6 unused, 0 already used" in capsys.readouterr().out


def test_parser_accepts_used_media_and_ledger_flags():
    from gomoveshift.cli.parser import _build_parser

    args = _build_parser().parse_args(["used-media", "add", "d", "--use", "journal:t/day-1"])
    assert (args.command, args.action, args.use) == ("used-media", "add", "journal:t/day-1")
    args = _build_parser().parse_args(
        ["journal-day", "p", "--notes", "n", "--day", "1", "--no-used-ledger"]
    )
    assert args.no_used_ledger and args.used_ledger is None


# --- the signing key and the reel hand-over ------------------------------------


def test_signing_key_comes_from_env_then_the_sops_file(tmp_path, monkeypatch):
    from gomoveshift.cli.handlers import journal_day as jd
    from gomoveshift.pipeline import uploader

    enc = tmp_path / "journal_secret.json.enc"
    monkeypatch.setenv("GMS_JOURNAL_SECRET_ENC", str(enc))
    monkeypatch.delenv("GMS_JOURNAL_SECRET", raising=False)
    assert jd.journal_secret() == ""  # nothing stored: the client refuses later
    enc.write_text("sealed")
    monkeypatch.setattr(uploader, "sops_decrypt_json", lambda path: {"journal_secret": " k1 "})
    assert jd.journal_secret() == "k1"
    monkeypatch.setenv("GMS_JOURNAL_SECRET", "from-env")
    assert jd.journal_secret() == "from-env"


def test_journal_secret_stores_the_key_and_never_prints_it(tmp_path, monkeypatch, capsys):
    import io

    from gomoveshift.cli.handlers import journal_day as jd
    from gomoveshift.pipeline import _yt_creds, uploader

    enc = tmp_path / "journal_secret.json.enc"
    monkeypatch.setenv("GMS_JOURNAL_SECRET_ENC", str(enc))
    monkeypatch.delenv("GMS_JOURNAL_SECRET", raising=False)
    stored = {}
    monkeypatch.setattr(_yt_creds, "sops_age_recipients", lambda path: ["age1x"])
    monkeypatch.setattr(
        uploader,
        "sops_encrypt_json",
        lambda data, path, age_recipients=None: stored.update(
            data=data, path=path, r=age_recipients
        ),
    )
    monkeypatch.setattr("sys.stdin", io.StringIO("test-value-1\n"))
    assert jd.cmd_journal_secret(SimpleNamespace(check=False)) == 0
    assert stored == {"data": {jd.SOPS_ENTRY: "test-value-1"}, "path": enc, "r": ["age1x"]}
    monkeypatch.setattr("sys.stdin", io.StringIO("\n"))
    assert jd.cmd_journal_secret(SimpleNamespace(check=False)) == 2
    saved = tmp_path / "journal-key.txt"
    saved.write_text("\ufefftest-value-2\r\n", encoding="utf-8")  # Notepad's BOM and CRLF
    assert jd.cmd_journal_secret(SimpleNamespace(check=False, from_file=saved)) == 0
    assert stored["data"] == {jd.SOPS_ENTRY: "test-value-2"} and not saved.exists()
    out = capsys.readouterr().out
    assert "test-value-1" not in out and "test-value-2" not in out


def test_apply_hands_the_reel_to_day_reels_for_all_three(tmp_path, monkeypatch, capsys):
    from gomoveshift.cli.handlers import day_reels as dr_cli
    from gomoveshift.cli.handlers import journal_day as jd

    out = tmp_path / "out"
    out.mkdir()
    (out / "captions.json").write_text(
        json.dumps({"instagram": {"caption": "Day 15. Full story at the link in our bio."}})
    )
    (out / "run.json").write_text(json.dumps({"photos": [{"taken": "2026-11-30T10:00:00"}]}))
    video = tmp_path / "reel.mp4"
    video.write_bytes(b"reel")
    inbox = tmp_path / "inbox"
    monkeypatch.setattr(dr_cli, "local_inbox_dir", lambda: inbox)
    args = SimpleNamespace(
        trip="ireland-2026-11",
        day=15,
        reel_video=video,
        reel_title="Day 15 Recap",
        recording_date=None,
        no_used_ledger=True,
    )
    assert jd._hand_over_reel(build, args, out) == 0
    doc = json.loads((inbox / "ireland-2026-11-day15.json").read_text())
    assert doc["platforms"] == ["facebook", "instagram", "youtube"]
    assert doc["title_card"] == "Day 15 Recap" and doc["recording_date"] == "2026-11-30"
    assert doc["journal_url"].endswith("#day-15")
    assert (inbox / "ireland-2026-11-day15.mp4").read_bytes() == b"reel"
    assert jd._hand_over_reel(build, args, out) == 4  # never queued twice
    assert "already" in capsys.readouterr().out


def test_parser_accepts_journal_secret_and_reel_video(tmp_path):
    from gomoveshift.cli.parser import _build_parser

    p = _build_parser()
    assert p.parse_args(["journal-secret", "--check"]).check is True
    assert p.parse_args(["journal-secret", "--from-file", "k.txt"]).from_file == Path("k.txt")
    a = p.parse_args(
        [
            "journal-day",
            str(tmp_path),
            "--notes",
            "n.txt",
            "--day",
            "15",
            "--reel-video",
            "r.mp4",
            "--reel-title",
            "Day 15 Recap",
        ]
    )
    assert a.reel_video == Path("r.mp4") and a.reel_title == "Day 15 Recap"


def test_a_reel_made_of_clips_already_posted_is_refused(tmp_path, monkeypatch, capsys):
    from gomoveshift.cli.handlers import day_reels as dr_cli
    from gomoveshift.cli.handlers import journal_day as jd
    from gomoveshift.journal_day import used_media as um

    out = tmp_path / "out"
    out.mkdir()
    (out / "captions.json").write_text(json.dumps({"instagram": {"caption": "Day."}}))
    video = tmp_path / "reel.mp4"
    video.write_bytes(b"reel")
    monkeypatch.setattr(dr_cli, "local_inbox_dir", lambda: tmp_path / "inbox")
    frames = [0x0F0F0F0F0F0F0F0F, 0x00FF00FF00FF00FF, 0x3333333333333333]
    monkeypatch.setattr(um, "video_frame_hashes", lambda video: list(frames))
    ledger = tmp_path / "used.sqlite"

    def args(day):
        return SimpleNamespace(
            trip="ireland-2026-11",
            day=day,
            reel_video=video,
            reel_title=None,
            recording_date="2026-11-30",
            used_ledger=ledger,
            no_used_ledger=False,
        )

    assert jd._hand_over_reel(build, args(15), out) == 0
    with um.UsedMedia(ledger) as led:
        assert {u.use for u in led.uses()} == {"reel:ireland-2026-11/day-15"}
        assert um.reused_reel(led, frames, "reel:ireland-2026-11/day-15") == ""  # its own rebuild
        led.record(0x1, "journal:ireland-2026-11/day-16", "photo.jpg")
    assert jd._hand_over_reel(build, args(16), out) == 4
    assert "already went out in reel:ireland-2026-11/day-15" in capsys.readouterr().out
    assert not (tmp_path / "inbox" / "ireland-2026-11-day16.json").exists()


def test_video_frame_hashes_samples_the_video(tmp_path):
    import shutil
    import subprocess

    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not installed")
    from gomoveshift.journal_day import used_media as um

    clip = tmp_path / "c.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=s=320x240:d=5",
            "-pix_fmt",
            "yuv420p",
            str(clip),
        ],
        check=True,
    )
    hashes = um.video_frame_hashes(clip)
    assert 2 <= len(hashes) <= 4


RECAP_NOTES = """# Day 15: A rained-in day

We stayed in and looked back over the week."""


def test_recap_day_with_no_place_takes_the_county_from_gps(day, counties_gaz, tmp_path):
    out = tmp_path / "recap"
    result = build.run(day.folder, RECAP_NOTES, 15, out, "ireland-2026-11", gazetteer=counties_gaz)
    assert result.errors == [], result.errors
    assert result.draft.place_line == "County Cork" and result.draft.county == "Cork"
    assert any("GPS" in w and "County Cork" in w for w in result.warnings)
    assert not any(w.startswith("no county") for w in result.warnings)
    fb = json.loads((out / "captions.json").read_text())["facebook"]["caption"]
    assert fb.startswith("County Cork\n") and fb.endswith("#Ireland #CountyCork")


def test_recap_day_with_no_gps_county_says_ireland_and_warns(day, tmp_path):
    out = tmp_path / "recap-nogaz"
    result = build.run(day.folder, RECAP_NOTES, 15, out, "ireland-2026-11")
    assert result.errors == [], result.errors
    assert result.draft.place_line == "Ireland"
    assert any("no photo GPS matched a county" in w for w in result.warnings)
    assert any(w.startswith("no county") for w in result.warnings)


def test_place_given_in_the_notes_is_left_alone(day, counties_gaz, tmp_path):
    result = build.run(
        day.folder,
        NOTES,
        12,
        tmp_path / "o",
        "ireland-2026-11",
        gazetteer=counties_gaz,
        hints={"place": "Kilcrohane, Sheep's Head", "county": "Cork", "area": "Sheep's Head"},
    )
    assert (
        result.draft.place_line == "Kilcrohane, Sheep's Head" and result.draft.more_counties == []
    )
    assert not any("GPS" in w for w in result.warnings)


def test_without_ai_puts_photos_where_the_notes_mark_them(day):
    cands = [ph.measure(p) for p in ph.list_photos(day.folder)][:4]
    in_time = sorted(cands, key=lambda p: (p.taken is None, p.taken, p.id))
    notes = (
        "# Up the road\n\nA long wet drive first.\n\n"
        "[photo 1]\nA stop at the memorial.\n\n"
        "[photo 2]\n[photo 3]\n[photo 9]\n[photo 2]\nSo here we are."
    )
    draft = ai.without_ai(notes, cands)
    assert [p["photos"] for p in draft.paragraphs] == [
        [],
        [in_time[0].id],
        [in_time[1].id, in_time[2].id],
    ]  # out-of-range 9 and the repeat of 2 are dropped; photo 4 isn't marked so isn't used
    assert [p["text"] for p in draft.paragraphs] == [
        "A long wet drive first.",
        "A stop at the memorial.",
        "So here we are.",
    ]
    assert draft.social_text == "A long wet drive first."
    numbering = {pid: i for i, pid in enumerate([in_time[0].id, in_time[1].id, in_time[2].id], 1)}
    post = build.post_text(draft, numbering)
    assert post.index("[photo 1]") < post.index("A stop") < post.index("[photo 2]")


def test_without_ai_spreads_photos_when_the_notes_mark_none(day):
    cands = [ph.measure(p) for p in ph.list_photos(day.folder)][:4]
    draft = ai.without_ai("# Day\n\nOne.\n\nTwo.\n\n[photo 99]\nThree.", cands)
    assert sum(len(p["photos"]) for p in draft.paragraphs) == len(cands)
    assert [p["text"] for p in draft.paragraphs] == ["One.", "Two.", "Three."]
