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
from _quote_helpers import quote_record, quote_source
from _reel_preview_helpers import preview_reel
from PIL import Image

from gomoveshift.journal_day import ai, build, checks, places, site
from gomoveshift.journal_day import photos as ph
from gomoveshift.journal_day import regions as rg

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


def test_regions_by_gps_reads_the_admin_codes(counties_gaz):
    kenmare = (51.88, -9.58)
    pts = [KILCROHANE, kenmare, (51.58, -9.70), None]
    assert places.regions_by_gps(counties_gaz, pts, "Ireland") == ["Cork", "Kerry"]  # most first
    assert places.regions_by_gps(counties_gaz, [(53.35, -6.26)], "Ireland") == []  # nothing near
    assert places.country_by_gps(counties_gaz, [KILCROHANE]) == "Ireland"


def test_regions_by_gps_also_reads_counties_coded_as_adm1(tmp_path):
    gaz = tmp_path / "IE-old.txt"
    gaz.write_text(
        _geonames_row(1, "Cork", 51.97, -8.58, "ADM1", "04", "")
        + _geonames_row(2, "Kilcrohane", 51.5786, -9.7044, "PPL", "04", ""),
        encoding="utf-8",
    )
    assert places.regions_by_gps(gaz, [KILCROHANE], "Ireland") == ["Cork"]


def test_place_line_from_regions():
    assert rg.place_line("Ireland", []) == "Ireland"
    assert rg.place_line("Ireland", ["Cork"]) == "County Cork"
    assert rg.place_line("Ireland", ["Cork", "Kerry"]) == "County Cork and County Kerry"
    assert rg.place_line("Ireland", ["Cork", "Kerry", "Clare", "Galway"]) == (
        "County Cork, County Kerry and County Clare"
    )
    assert rg.place_line("United States", ["North Carolina"]) == "North Carolina"
    assert rg.place_line("", []) == ""


def test_hashtags_list_country_then_area_then_every_region_once():
    assert build.hashtags("Ireland", ["Cork", "Kerry", "Cork"]) == (
        "#Ireland #CountyCork #CountyKerry"
    )
    assert build.hashtags("United States", ["North Carolina"], "Blue Ridge") == (
        "#UnitedStates #BlueRidge #NorthCarolina"
    )
    assert rg.tag("Dún Laoghaire") == "#DunLaoghaire"


def test_region_rules_live_in_one_table():
    assert rg.label("Ireland", "Co. Cork") == "County Cork"
    assert rg.label("Northern Ireland", "Antrim") == "County Antrim"
    assert rg.label("Canada", "Nova Scotia") == "Nova Scotia"
    assert rg.valid_region("Ireland", "Cork") == ""
    assert "not a region of Ireland" in rg.valid_region("Ireland", "Ohio")
    assert rg.valid_region("United States", "North Carolina", {"North Carolina"}) == ""
    assert "admin region" in rg.valid_region("United States", "Narnia", {"North Carolina"})
    assert rg.valid_region("United States", "Narnia") == ""  # nothing to check against


# --- checks -----------------------------------------------------------------


def _draft(**kw):
    base = dict(
        heading="Day 12: Kilcrohane",
        paragraphs=[
            {"text": "We walked 2 km (about 1.2 miles) from Kilcrohane.", "photos": ["IMG_0.jpg"]}
        ],
        place_line="Kilcrohane, Sheep's Head",
        social_text="We walked from Kilcrohane.",
        country="Ireland",
        region="Cork",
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
        (
            "We walked 5 km (about 3.1 miles) from Kilcrohane.",
            "numbers not in the notes or facts: 5",
        ),
        ("The pier at Kilcrohane was built in 1890.", "numbers not in the notes or facts: 1890"),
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
            {
                "text": "When the wind rose later on, we headed back for tea.",
                "photos": ["P3"],
            },
        ],
        "place_line": "Kilcrohane, Sheep's Head",
        "social_text": "We walked from Kilcrohane along the shore.",
        "country": "Ireland",
        "region": "Cork",
        "area": "Sheep's Head",
        "faces": ["P4"],
        "photo_alts": [{"photo": "P1", "alt": "A stone pier on calm water"}],
        "suggested_facts": [
            {"fact": "The pier was rebuilt in 1890.", "source_url": "https://example.org/pier"}
        ],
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
        NOTES, cands, client=SimpleNamespace(messages=FakeMessages()), model="claude-haiku-4-5"
    )
    assert len(calls) == 1 and calls[0]["model"] == "claude-haiku-4-5"
    assert calls[0]["output_config"]["format"]["type"] == "json_schema"
    assert sum(1 for c in calls[0]["messages"][0]["content"] if c["type"] == "image") == 4
    assert draft.paragraphs[0]["photos"] == [cands[0].id, cands[1].id]
    assert draft.faces == [cands[3].id]
    assert draft.usage["usd"] == pytest.approx(0.013)  # Haiku 4.5: $1 in, $5 out per MTok
    assert draft.alts == {cands[0].id: "A stone pier on calm water"}
    assert draft.suggested_facts[0]["source_url"] == "https://example.org/pier"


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
    assert seen["cmd"][:2] == ["claude", "-p"] and "sonnet" in seen["cmd"]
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
        hints={
            "place": "Kilcrohane, Sheep's Head",
            "country": "Ireland",
            "county": "Cork",
            "area": "Sheep's Head",
        },
        reel_video_id="1AbCdEfGhIjK",
    )
    assert result.errors == [], result.errors
    picks = _written_picks(out)
    post = (picks / "post.txt").read_text()
    assert post.startswith("# Kilcrohane\n")  # the notes' "Day 12:" is left out
    n = len(list(picks.glob("*.jpg")))
    assert n == 5 and all(f"[photo {i}]" in post for i in range(1, n + 1))  # look-alike dropped
    assert post.index("We walked") < post.index("[photo 1]")  # words first, then their photos
    caps = json.loads((out / "captions.json").read_text())
    fb, ig = caps["facebook"]["caption"], caps["instagram"]["caption"]
    assert fb.startswith("Kilcrohane, Sheep's Head") and fb.endswith(
        "Full story: gomoveshift.com (Journeys)\n\n#Ireland #SheepsHead #CountyCork"
    )
    assert ig.endswith("#Ireland #SheepsHead #CountyCork\n\nFull story at the link in our bio.")
    assert "We walked 2 km" in fb  # the website's own first words
    assert "https://" not in caps["facebook"]["first_comment"]
    assert "https://" not in caps["instagram"]["first_comment"]
    reel = json.loads((out / "day-reel-request.json").read_text())
    # No platforms (always all three) and no time: day-reels books it after the photo post.
    assert "platforms" not in reel and "at" not in reel
    assert reel["recording_date"] == "2025-09-20" and reel["caption"] == ig
    record = json.loads((out / "run.json").read_text())
    # The notes name Kilcrohane, but notes never place a photo (owner, 2026-12-05):
    # IMG_0's own EXIF GPS is not a Google Photos original, so it takes the county.
    row = next(p for p in record["photos"] if p["id"] == "IMG_0.jpg")
    assert (row["place"], row["place_source"], row["place_label"]) == (
        None,
        "county",
        "County Cork",
    )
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
    assert not list(out.glob("* post picks")) and not (out / "captions.json").exists()
    assert "Blocked" in (out / "review.html").read_text()


# Named out of time order, as the owner chose them on the journal page; 03 is a
# softer look-alike of 04 that a normal run drops.
KEPT = ["01-IMG_3", "02-IMG_0", "03-IMG_1b", "04-IMG_1", "05-IMG_4", "06-IMG_2"]


def _kept_run(day, tmp_path, keep):
    folder = tmp_path / "chosen"
    folder.mkdir()
    for name in KEPT:
        (folder / f"{name}.jpg").write_bytes((day.folder / f"{name[3:]}.jpg").read_bytes())
    seen = {}

    def runner(cmd, **kw):
        seen["prompt"] = cmd[2]
        data = dict(_model_json(), faces=[], photo_alts=[])
        data["paragraphs"][0]["photos"], data["paragraphs"][1]["photos"] = ["P2", "P4"], ["P1"]
        return SimpleNamespace(
            returncode=0, stdout=json.dumps({"result": json.dumps(data)}), stderr=""
        )

    hints = {"place": "Kilcrohane, Sheep's Head", "country": "Ireland", "county": "Cork"}
    out = tmp_path / "out"
    result = build.run(
        folder, NOTES, 12, out, "ireland-2026-11", backend="claude-cli", runner=runner,
        gazetteer=day.gaz, hints=dict(hints, area="Sheep's Head"), keep_photos=keep,
    )  # fmt: skip
    return result, out, seen


def test_keep_photos_places_every_photo_in_name_order(day, tmp_path):
    result, out, seen = _kept_run(day, tmp_path, keep=True)
    assert result.errors == [], result.errors
    names = [f"{n}.jpg" for n in KEPT]
    assert [p.id for p in result.picked] == names  # Nothing dropped, order as named.
    post = (_written_picks(out) / "post.txt").read_text()
    lines = [x for x in post.splitlines() if x.startswith("[photo")]
    assert lines == [f"[photo {i}]" for i in range(1, 7)]
    # The model's placement stands where it keeps the order: 01 (its P1, second
    # paragraph) moves up to the first, where 02 and 04 sit; 05 and 06 join the last.
    paras = result.draft.paragraphs
    assert paras[0]["photos"] == names[:4] and paras[1]["photos"] == names[4:]
    assert "place every photo, in label order" in seen["prompt"]
    record = {p["id"]: p for p in json.loads((out / "run.json").read_text())["photos"]}
    assert record["03-IMG_1b.jpg"]["duplicate_of"] is None
    # Time order still comes from each photo's own capture time; the notes place no
    # photo (owner, 2026-12-05), and with no GPS from any source it takes the county.
    assert record["02-IMG_0.jpg"]["place"] is None
    assert record["02-IMG_0.jpg"]["place_source"] == "county"
    by_time = sorted(record, key=lambda n: record[n]["taken"])
    assert [record[n]["order"] for n in by_time] == sorted(p["order"] for p in record.values())
    assert by_time[0] == "02-IMG_0.jpg" and record["01-IMG_3.jpg"]["number"] == 1


def test_without_keep_photos_the_day_is_picked_as_before(day, tmp_path):
    result, out, _ = _kept_run(day, tmp_path, keep=False)
    record = {p["id"]: p for p in json.loads((out / "run.json").read_text())["photos"]}
    assert record["03-IMG_1b.jpg"]["duplicate_of"] == "04-IMG_1.jpg"
    assert [p.id for p in result.picked] != [f"{n}.jpg" for n in KEPT]


def test_parser_accepts_journal_day():
    from gomoveshift.cli.parser import _build_parser  # loads the whole CLI

    args = _build_parser().parse_args(["journal-day", "p", "--notes", "n.txt", "--day", "12"])
    assert (args.command, args.day, args.ai, args.apply) == ("journal-day", 12, "claude-cli", False)
    assert args.keep_photos is False
    kept = _build_parser().parse_args(["journal-day", "p", "--notes", "n", "--keep-photos"])
    assert kept.keep_photos is True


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
            n = path.rsplit("/", 1)[1]
            prev = self.days.get(n)
            if entry.get("draft") and prev and prev.get("draft") is not True:
                del entry["draft"]  # an edit never takes a public day back off
            self.days[n] = entry
            # A site that knows drafts names ``draft`` in its answer (gomoveshiftsite #352).
            payload = {"ok": True, "day": int(n), "draft": entry.get("draft") is True}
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
    done = site.publish(client, "ireland-2026-11", 12, _picks(tmp_path), draft=False)
    assert done == {
        "heading": "Day 12: Kilcrohane",
        "photos": 2,
        "replaced": False,
        "draft": False,
        "was_public": False,
        "site_has_drafts": True,
    }
    assert "draft" not in fake.days["12"], "draft=False saves the day public"
    assert fake.days["12"]["text"].startswith("[photo 1]")
    assert [m for m, _ in fake.calls] == ["GET", "POST", "POST", "POST", "GET"]


# 2026-12-04: the site holds draft days off the public page until the day's Approve
# (gomoveshiftsite #352, media bridge day approval). A save is a draft by default, so that
# Approve gates the website too; the result is what the site kept, never what was asked.
def test_a_save_is_a_draft_by_default_and_reports_what_the_site_kept(tmp_path):
    fake = FakeSite()
    client = site.JournalClient("https://gomoveshift.com", "k", session=fake)
    done = site.publish(client, "ireland-2026-11", 12, _picks(tmp_path))
    assert fake.days["12"]["draft"] is True
    assert done["draft"] is True and done["site_has_drafts"] is True


class NoDrafts(FakeSite):
    """A site without drafts: it drops the flag, shows the day at once, and answers a
    save with no ``draft`` field."""

    def request(self, method, url, data=None, headers=None, timeout=None):
        if data and b'"draft"' in data:
            entry = json.loads(data)
            entry.pop("draft")
            n = url.rsplit("/", 1)[1]
            self.days[n] = entry
            self.calls.append((method, url))
            payload = {"ok": True, "day": int(n)}
            return SimpleNamespace(status_code=200, text=json.dumps(payload), json=lambda: payload)
        return super().request(method, url, data, headers, timeout)


def test_a_site_without_drafts_is_reported_public_and_says_it_has_none(tmp_path):
    client = site.JournalClient("https://gomoveshift.com", "k", session=NoDrafts())
    done = site.publish(client, "ireland-2026-11", 12, _picks(tmp_path))
    assert done["draft"] is False and done["was_public"] is False
    assert done["site_has_drafts"] is False


def test_an_edit_of_a_public_day_stays_public(tmp_path):
    fake = FakeSite({"12": {"heading": "Day 12", "text": "", "photos": []}})
    client = site.JournalClient("https://gomoveshift.com", "k", session=fake)
    done = site.publish(client, "ireland-2026-11", 12, _picks(tmp_path), replace=True)
    assert done["draft"] is False and done["was_public"] is True


def _save_cli(tmp_path, monkeypatch, argv, publish_result):
    from gomoveshift.cli.handlers import journal_day as jd
    from gomoveshift.cli.parser import _build_parser

    args = _build_parser().parse_args(
        ["journal-day", "p", "--notes", "n.txt", "--day", "12", *argv]
    )
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    (out / "captions.json").write_text(
        json.dumps(
            {
                "facebook": {"caption": "Words\n\n#Tag", "first_comment": "Day 12 in full"},
                "instagram": {"caption": "Words\n\nFull story at the link in our bio."},
                "journal_url": build.journal_url("ireland-2026-11", 12),
            }
        )
    )
    from gomoveshift.journal_day import captions_inbox

    monkeypatch.setattr(captions_inbox, "inbox_dir", lambda: tmp_path / "captions-inbox")
    args.trip, args.reel_video = "ireland-2026-11", None
    result = SimpleNamespace(
        warnings=[], errors=[], picks=tmp_path / "picks", draft=None, picked=[]
    )
    monkeypatch.setattr(jd, "journal_secret", lambda: "k")
    calls = []

    def fake_publish(client, slug, n, picks, **kw):
        calls.append(kw)
        return {"photos": 2, **publish_result(kw)}

    monkeypatch.setattr(site, "publish", fake_publish)
    return jd, args, out, result, calls


def test_the_cli_saves_a_draft_by_default_and_says_what_waits_for_approve(
    tmp_path, monkeypatch, capsys
):
    jd, args, out, result, calls = _save_cli(
        tmp_path,
        monkeypatch,
        ["--apply"],
        lambda kw: {"draft": kw["draft"], "was_public": False, "site_has_drafts": True},
    )
    assert args.public is False
    assert jd._report(build, site, args, out, result) == 0
    assert calls[-1]["draft"] is True
    text = capsys.readouterr().out
    assert "day 12 saved as draft, not public yet: it goes public on the day's Approve" in text
    assert "photo post: waits for the day's Approve on the phone" in text
    assert "WARNING" not in text


def test_public_opts_out(tmp_path, monkeypatch, capsys):
    jd, args, out, result, calls = _save_cli(
        tmp_path,
        monkeypatch,
        ["--apply", "--public"],
        lambda kw: {"draft": kw["draft"], "was_public": False, "site_has_drafts": True},
    )
    assert jd._report(build, site, args, out, result) == 0
    assert calls[-1]["draft"] is False
    text = capsys.readouterr().out
    assert "day 12 saved (2 photos)" in text and "saved as draft" not in text
    assert "photo post: the media bridge drafts it" in text and "WARNING" not in text


def test_a_site_without_drafts_falls_back_to_public_with_one_warning(tmp_path, monkeypatch, capsys):
    """Never exit 3: the day must not be stuck before the site has drafts."""
    jd, args, out, result, calls = _save_cli(
        tmp_path,
        monkeypatch,
        ["--apply"],
        lambda kw: {"draft": False, "was_public": False, "site_has_drafts": False},
    )
    assert jd._report(build, site, args, out, result) == 0
    text = capsys.readouterr().out
    warnings = [line for line in text.splitlines() if line.startswith("WARNING")]
    assert len(warnings) == 1, text
    assert "PUBLIC now" in warnings[0] and "does not support draft days" in warnings[0]
    assert "saved as draft" not in text and "day 12 saved (2 photos)" in text


def test_an_edit_of_a_public_day_notes_it_stayed_public(tmp_path, monkeypatch, capsys):
    jd, args, out, result, _ = _save_cli(
        tmp_path,
        monkeypatch,
        ["--apply", "--replace"],
        lambda kw: {"draft": False, "was_public": True, "site_has_drafts": True},
    )
    assert jd._report(build, site, args, out, result) == 0
    text = capsys.readouterr().out
    assert "already public, so the site kept it public" in text and "WARNING" not in text


def test_a_reel_after_a_draft_save_says_it_waits_for_the_day(tmp_path, monkeypatch, capsys):
    jd, args, out, result, _ = _save_cli(
        tmp_path,
        monkeypatch,
        ["--apply"],
        lambda kw: {"draft": kw["draft"], "was_public": False, "site_has_drafts": True},
    )
    args.reel_video = str(tmp_path / "reel.mp4")
    handed = []

    def hand_over(build_, args_, out_, day_public=True):
        handed.append(day_public)
        return 0

    monkeypatch.setattr(jd, "_hand_over_reel", hand_over)
    assert jd._report(build, site, args, out, result) == 0
    assert handed == [False], "a draft day is not public: the reel must not say it goes now"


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
            hints={
                "place": "Kilcrohane, Sheep's Head",
                "country": "Ireland",
                "county": "Cork",
                "area": "Sheep's Head",
            },
            used=led,
        )
        assert not result.errors, result.errors
        record = json.loads((out / "run.json").read_text())
        img2 = next(p for p in record["photos"] if p["id"] == "IMG_2.jpg")
        assert img2["used_in"] == "journal:ireland-2026-11/day-3" and img2["number"] is None
        assert "already used: journal:ireland-2026-11/day-3" in (out / "review.html").read_text()
        picked = [p for p in record["photos"] if p["number"]]
        # A dry run records nothing: rows are written only after --apply saves the day.
        assert picked and {u.use for u in led.uses()} == {"journal:ireland-2026-11/day-3"}
        assert build.record_used(led, "ireland-2026-11", 12, result.picked) == len(picked)
        assert {u.use for u in led.uses()} == {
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
            hints={
                "place": "Kilcrohane, Sheep's Head",
                "country": "Ireland",
                "county": "Cork",
                "area": "Sheep's Head",
            },
            used=led,
        )
        again_numbers = [
            p["id"]
            for p in json.loads((tmp_path / "out2" / "run.json").read_text())["photos"]
            if p["number"]
        ]
        assert sorted(again_numbers) == sorted(p["id"] for p in picked)
        # Saving the same day again replaces its rows instead of adding to them.
        build.record_used(led, "ireland-2026-11", 12, again.picked[:1])
        day12 = [u for u in led.uses() if u.use == "journal:ireland-2026-11/day-12"]
        assert len(day12) == 1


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
    preview_reel(args, out)
    assert jd._hand_over_reel(build, args, out) == 0
    doc = json.loads((inbox / "ireland-2026-11-day15.json").read_text())
    assert "platforms" not in doc
    assert doc["title_card"] == "Day 15 Recap" and doc["recording_date"] == "2026-11-30"
    assert doc["journal_url"].endswith("#day-15")
    assert (inbox / "ireland-2026-11-day15.mp4").read_bytes() == b"reel"
    assert jd._hand_over_reel(build, args, out) == 4  # never queued twice
    assert "already" in capsys.readouterr().out


def test_a_reel_handed_over_for_a_draft_day_says_it_holds_until_public(
    tmp_path, monkeypatch, capsys
):
    from gomoveshift.cli.handlers import day_reels as dr_cli
    from gomoveshift.cli.handlers import journal_day as jd

    out = tmp_path / "out"
    out.mkdir()
    (out / "captions.json").write_text(json.dumps({"instagram": {"caption": "Day 15."}}))
    video = tmp_path / "reel.mp4"
    video.write_bytes(b"reel")
    monkeypatch.setattr(dr_cli, "local_inbox_dir", lambda: tmp_path / "inbox")
    args = SimpleNamespace(
        trip="ireland-2026-11",
        day=15,
        reel_video=video,
        reel_title="Day 15",
        recording_date="2026-11-30",
        no_used_ledger=True,
    )
    preview_reel(args, out)
    assert jd._hand_over_reel(build, args, out, day_public=False) == 0
    text = capsys.readouterr().out
    assert "holds until day 15 is public on the site (the day's Approve)" in text
    assert "it goes to Facebook" not in text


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

    preview_reel(args(15), out)
    assert jd._hand_over_reel(build, args(15), out) == 0
    with um.UsedMedia(ledger) as led:
        assert {u.use for u in led.uses()} == {"reel:ireland-2026-11/day-15"}
        assert um.reused_reel(led, frames, "reel:ireland-2026-11/day-15") == ""  # its own rebuild
        led.record(0x1, "journal:ireland-2026-11/day-16", "photo.jpg")
    preview_reel(args(16), out)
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
    result = build.run(
        day.folder, RECAP_NOTES, 15, out, "ireland-2026-11", gazetteer=counties_gaz,
        gps_originals=day.folder,
    )  # fmt: skip
    assert result.errors == [], result.errors
    assert result.draft.place_line == "County Cork" and result.draft.region == "Cork"
    assert result.draft.country == "Ireland"  # from the gazetteer's country code
    assert any("GPS" in w and "County Cork" in w for w in result.warnings)
    assert not any(w.startswith("no region") for w in result.warnings)
    fb = json.loads((out / "captions.json").read_text())["facebook"]["caption"]
    assert fb.startswith("County Cork\n") and fb.endswith("#Ireland #CountyCork")


def test_recap_day_with_no_gps_region_names_the_country_and_warns(day, tmp_path):
    out = tmp_path / "recap-nogaz"
    result = build.run(
        day.folder, RECAP_NOTES, 15, out, "ireland-2026-11", hints={"country": "Ireland"}
    )
    assert result.errors == [], result.errors
    assert result.draft.place_line == "Ireland"
    assert any("no photo GPS matched a region" in w for w in result.warnings)
    assert any(w.startswith("no region") for w in result.warnings)


def test_a_day_with_no_country_anywhere_is_blocked(day, tmp_path):
    result = build.run(day.folder, RECAP_NOTES, 15, tmp_path / "o", "ireland-2026-11")
    assert any(e.startswith("no country") for e in result.errors)
    assert not (tmp_path / "o" / "captions.json").exists()


def test_place_given_in_the_notes_is_left_alone(day, counties_gaz, tmp_path):
    result = build.run(
        day.folder,
        NOTES,
        12,
        tmp_path / "o",
        "ireland-2026-11",
        gazetteer=counties_gaz,
        hints={
            "place": "Kilcrohane, Sheep's Head",
            "country": "Ireland",
            "county": "Cork",
            "area": "Sheep's Head",
        },
        gps_originals=day.folder,
    )
    assert result.draft.place_line == "Kilcrohane, Sheep's Head" and result.draft.more_regions == []
    # No region fill from GPS; the pre-Approve GPS alerts (no GPS, not the original) aside.
    alerts = ("no GPS for ", "not the original: ")
    assert not any("GPS" in w for w in result.warnings if not w.startswith(alerts))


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
    # The words come first, then the photos they describe (JP, 2026-12-11).
    assert (
        post.index("A stop")
        < post.index("[photo 1]")
        < post.index("So here")
        < post.index("[photo 2]")
    )


def test_without_ai_spreads_photos_when_the_notes_mark_none(day):
    cands = [ph.measure(p) for p in ph.list_photos(day.folder)][:4]
    draft = ai.without_ai("# Day\n\nOne.\n\nTwo.\n\n[photo 99]\nThree.", cands)
    assert sum(len(p["photos"]) for p in draft.paragraphs) == len(cands)
    assert [p["text"] for p in draft.paragraphs] == ["One.", "Two.", "Three."]


# --- anywhere, not just Ireland: a journey day in North Carolina ----------------

BOONE = (36.2168, -81.6746)
BLOWING_ROCK = (36.1351, -81.6779)  # about 9 km south of Boone

US_NOTES = """# Day 3: Boone

We walked around Boone in the Blue Ridge in the morning.

Later we drove up the hill for lunch."""


def _us_row(gid, name, lat, lon, code, a1):
    return _geonames_row(gid, name, lat, lon, code, a1, "").replace("\tIE\t", "\tUS\t", 1)


@pytest.fixture
def us_day(tmp_path):
    folder = tmp_path / "us-photos"
    folder.mkdir()
    t0 = datetime(2026, 6, 3, 9, 0)
    for i in range(3):
        _save(folder / f"IMG_{i}.jpg", _scene(10 + i), t0 + timedelta(minutes=15 * i), BOONE)
    gaz = tmp_path / "US.txt"
    gaz.write_text(
        _us_row(1, "North Carolina", 35.5, -79.4, "ADM1", "NC")
        + _us_row(2, "Boone", *BOONE, "PPL", "NC")
        + _us_row(3, "Blowing Rock", *BLOWING_ROCK, "PPL", "NC"),
        encoding="utf-8",
    )
    return SimpleNamespace(folder=folder, gaz=gaz)


def _us_model(**over):
    data = {
        "heading": "Day 3: Boone",
        "paragraphs": [
            {"text": "We walked around Boone in the Blue Ridge in the morning.", "photos": ["P1"]},
            {"text": "Later we drove up the hill for lunch.", "photos": ["P2"]},
        ],
        "place_line": "Boone",
        "social_text": "We walked around Boone in the morning.",
        "country": "United States",
        "region": "North Carolina",
        "area": "Blue Ridge",
        "faces": [],
        "photo_alts": [],
        "suggested_facts": [],
    }
    data.update(over)
    return data


def _cli(*replies):
    calls = []

    def runner(cmd, **kw):
        calls.append(cmd)
        reply = replies[min(len(calls), len(replies)) - 1]
        text = reply if isinstance(reply, str) else json.dumps(reply)
        return SimpleNamespace(returncode=0, stdout=json.dumps({"result": text}), stderr="")

    runner.calls = calls
    return runner


def _us_run(us_day, out, notes=US_NOTES, **over):
    return build.run(
        us_day.folder,
        notes,
        3,
        out,
        "usa-2026-06",
        backend="claude-cli",
        gazetteer=us_day.gaz,
        runner=_cli(_us_model(**over)),
        gps_originals=us_day.folder,  # the fixture's photos stand for the originals
    )


def test_a_us_day_keeps_a_place_named_in_the_notes_and_near_the_photos(us_day, tmp_path):
    result = _us_run(us_day, tmp_path / "o")
    assert result.errors == [], result.errors
    assert result.draft.place_line == "Boone" and result.draft.country == "United States"
    assert result.place_notes == []
    caps = json.loads((tmp_path / "o" / "captions.json").read_text())
    assert caps["facebook"]["caption"].startswith("Boone\n")
    assert caps["facebook"]["caption"].endswith("#UnitedStates #BlueRidge #NorthCarolina")
    assert caps["place"] == {
        "line": "Boone",
        "country": "United States",
        "region": "North Carolina",
        "area": "Blue Ridge",
        "hashtags": ["#UnitedStates", "#BlueRidge", "#NorthCarolina"],
    }


def test_a_us_place_the_notes_never_name_falls_back_to_the_state(us_day, tmp_path):
    result = _us_run(us_day, tmp_path / "o", place_line="Blowing Rock", area="Grandfather")
    assert result.errors == [], result.errors
    assert result.draft.place_line == "North Carolina" and result.draft.area == ""
    record = json.loads((tmp_path / "o" / "run.json").read_text())
    assert any("Blowing Rock" in n and "not named" in n for n in record["place_notes"])
    assert any("Grandfather" in n for n in record["place_notes"])
    caption = json.loads((tmp_path / "o" / "captions.json").read_text())["facebook"]["caption"]
    assert caption.startswith("North Carolina\n") and caption.endswith(
        "#UnitedStates #NorthCarolina"
    )


def test_a_us_place_named_but_far_from_every_photo_falls_back_to_the_state(us_day, tmp_path):
    notes = US_NOTES + "\n\nWe skipped Blowing Rock this time."
    result = _us_run(us_day, tmp_path / "o", notes=notes, place_line="Blowing Rock")
    assert result.draft.place_line == "North Carolina"
    assert any("km from the nearest placed photo" in n for n in result.place_notes)


def test_check_place_names_reads_the_text_and_the_distance(us_day):
    assert places.check_place_names("Boone", US_NOTES, us_day.gaz, [BOONE]) == []
    far = places.check_place_names("Blowing Rock", "Blowing Rock", us_day.gaz, [BOONE])
    assert far and "km" in far[0]
    assert places.check_place_names("Asheville", US_NOTES)[0].endswith(
        "is not named in the notes or facts"
    )
    assert places.check_place_names("Asheville", US_NOTES, exempt=["Asheville"]) == []


# --- the model's reply is checked against the schema, with one retry ----------


def test_a_reply_that_breaks_the_schema_is_retried_once_with_the_reason(day):
    bad = _model_json()
    del bad["suggested_facts"]
    runner = _cli(bad, _model_json())
    cands = [ph.measure(p) for p in ph.list_photos(day.folder)][:4]
    draft = ai.via_cli(NOTES, cands, run=runner)
    assert len(runner.calls) == 2 and draft.country == "Ireland"
    prompt = runner.calls[1][2]
    assert "previous answer was refused" in prompt and "suggested_facts" in prompt


@pytest.mark.parametrize(
    "bad",
    [
        "no json here",
        {**_model_json(), "photo_alts": [{"photo": "P1", "alt": "x" * 126}]},
        {**_model_json(), "suggested_facts": [{"fact": "f", "source_url": "http://a.org"}]},
        {**_model_json(), "suggested_facts": [{"fact": "f", "source_url": "https://a.org"}] * 4},
    ],
)
def test_a_reply_that_breaks_the_schema_twice_fails_closed(day, tmp_path, bad):
    runner = _cli(bad, bad)
    cands = [ph.measure(p) for p in ph.list_photos(day.folder)][:4]
    with pytest.raises(RuntimeError, match="twice"):
        ai.via_cli(NOTES, cands, run=runner)
    assert len(runner.calls) == 2


def test_the_api_backend_retries_once_then_fails_closed(day):
    replies = [{"heading": "only a heading"}, _model_json()]
    calls = []

    class FakeMessages:
        def create(self, **kw):
            calls.append(kw)
            text = json.dumps(replies[min(len(calls), len(replies)) - 1])
            return SimpleNamespace(
                stop_reason="end_turn",
                content=[SimpleNamespace(type="text", text=text)],
                usage=SimpleNamespace(input_tokens=1000, output_tokens=100),
            )

    cands = [ph.measure(p) for p in ph.list_photos(day.folder)][:4]
    client = SimpleNamespace(messages=FakeMessages())
    draft = ai.via_api(NOTES, cands, client=client, model="claude-haiku-4-5")
    assert len(calls) == 2 and draft.usage["usd"] == pytest.approx(0.003)
    assert "previous answer was refused" in json.dumps(calls[1]["messages"])
    replies[1] = replies[0]
    calls.clear()
    with pytest.raises(RuntimeError, match="twice"):
        ai.via_api(NOTES, cands, client=client, model="claude-haiku-4-5")
    assert len(calls) == 2


def test_an_unknown_model_is_not_priced():
    usage = ai._api_usage("claude-unknown-9", SimpleNamespace(input_tokens=1, output_tokens=1))
    assert usage["usd"] is None
    assert ai._api_usage(
        "claude-haiku-4-5-20251001", SimpleNamespace(input_tokens=10**6, output_tokens=0)
    )["usd"] == pytest.approx(1.0)


# --- suggested facts, the word diff and the photo descriptions -------------------


def test_word_diff_marks_what_the_model_added_and_dropped():
    diff = checks.word_diff(
        "We walked to the pier, it was calm.", "We walked to the old pier. Calm."
    )
    assert ("+", "old") in diff and any(op == "-" and "was" in w for op, w in diff)
    assert checks.inserted_words("We walked to the pier.", "We walked to the old pier.") == ["old"]
    assert checks.inserted_words("a b", "a b the and", "") == [], "stopwords are not content"
    assert checks.inserted_words("pier", "old pier", "The old pier.") == [], "facts count"


def test_review_shows_the_diff_and_the_suggested_facts_but_never_inserts_them(day, tmp_path):
    out = tmp_path / "o"
    data = _model_json()
    data["paragraphs"][1]["text"] = "Later the strong wind came up and we went back for tea."
    result = build.run(
        day.folder,
        NOTES,
        12,
        out,
        "ireland-2026-11",
        backend="claude-cli",
        gazetteer=day.gaz,
        hints={"country": "Ireland", "region": "Cork", "area": "Sheep's Head"},
        runner=_cli(data),
    )
    assert result.errors == [], result.errors
    html = (out / "review.html").read_text()
    assert "Changes from your notes" in html and "<ins>strong</ins>" in html
    assert "Suggested facts" in html and "https://example.org/pier" in html
    assert "1890" not in (_written_picks(out) / "post.txt").read_text()
    record = json.loads((out / "run.json").read_text())
    assert record["inserted_words"] == ["strong"]
    assert record["draft"]["suggested_facts"][0]["fact"] == "The pier was rebuilt in 1890."
    assert any(w.startswith("words not in your notes") for w in result.warnings)


def test_a_photo_description_that_adds_a_fact_is_dropped_and_a_good_one_is_sent(day, tmp_path):
    data = _model_json()
    data["photo_alts"] = [
        {"photo": "P1", "alt": "A stone pier on calm water"},
        {"photo": "P2", "alt": "The pier, built in 1890"},
    ]
    out = tmp_path / "o"
    result = build.run(
        day.folder,
        NOTES,
        12,
        out,
        "ireland-2026-11",
        backend="claude-cli",
        hints={"country": "Ireland", "region": "Cork", "area": "Sheep's Head"},
        runner=_cli(data),
    )
    assert result.errors == [], result.errors
    assert any("photo description dropped" in w for w in result.warnings)
    alts = json.loads((out / "captions.json").read_text())["alts"]
    assert list(alts.values()) == ["A stone pier on calm water"]


def test_save_day_sends_alts_and_the_place_only_when_there_is_something_to_send(tmp_path):
    fake = FakeSite()
    client = site.JournalClient("https://gomoveshift.com", "k", session=fake)
    place = {
        "line": "Boone",
        "country": "United States",
        "region": "North Carolina",
        "area": "",
        "hashtags": ["#UnitedStates", "#NorthCarolina", "not a tag", "#Bad-Tag"],
    }
    done = site.publish(
        client, "usa-2026-06", 3, _picks(tmp_path), alts={"01.jpg": " A  pier "}, place=place
    )
    assert done["photos"] == 2, "the read-back tolerates alts and the place"
    saved = fake.days["3"]
    assert saved["photos"][0]["alt"] == "A pier" and "alt" not in saved["photos"][1]
    assert saved["place"] == {
        "line": "Boone",
        "country": "United States",
        "region": "North Carolina",
        "hashtags": ["#UnitedStates", "#NorthCarolina"],
    }
    bare = FakeSite()
    client = site.JournalClient("https://gomoveshift.com", "k", session=bare)
    client.save_day("usa-2026-06", 4, "Day 4", "", ["a" * 16], alts=[""], place={"line": " "})
    assert bare.days["4"] == {"heading": "Day 4", "text": "", "photos": [{"key": "a" * 16}]}


# --- the journey and day come from the site's trip list ----------------------------

TRIPS = json.dumps(
    {
        "trips": [
            {"slug": "ireland-2026-11", "start": "2026-11-01", "days": 20},
            {"slug": "usa-2026-06", "start": "2026-06-01", "days": 10},
            {"slug": "bad slug", "start": "2026-06-01"},
        ]
    }
)


def test_the_day_is_counted_from_the_journeys_start():
    from datetime import date

    assert site.resolve_trip_day(TRIPS, None, [date(2026, 6, 3)], None) == ("usa-2026-06", 3)
    assert site.resolve_trip_day(TRIPS, "ireland-2026-11", [date(2026, 11, 12)], None) == (
        "ireland-2026-11",
        12,
    )
    assert site.resolve_trip_day(TRIPS, None, [date(2026, 6, 3), date(2026, 6, 4)], 7) == (
        "usa-2026-06",
        7,
    )


@pytest.mark.parametrize(
    "slug, dates, day, needle",
    [
        (None, ["2026-06-03", "2026-06-04"], None, "pass --day"),
        (None, ["2026-08-01"], None, "pass --trip"),
        (None, [], None, "capture date"),
        ("nope-2026", ["2026-06-03"], None, "not in the site's trip list"),
        ("usa-2026-06", ["2026-05-20"], None, "predate"),
    ],
)
def test_an_ambiguous_day_says_what_to_pass(slug, dates, day, needle):
    from datetime import date

    with pytest.raises(site.JournalError, match=needle):
        site.resolve_trip_day(TRIPS, slug, [date.fromisoformat(d) for d in dates], day)


def test_the_trip_list_is_fetched_without_redirects_or_signing():
    seen = {}

    class Session:
        def get(self, url, **kw):
            seen.update(url=url, **kw)
            return SimpleNamespace(status_code=200, text=TRIPS)

    assert site.fetch_trips("https://gomoveshift.com/", session=Session()) == TRIPS
    assert seen["url"] == "https://gomoveshift.com/journal-trips.json"
    assert seen["allow_redirects"] is False
    down = SimpleNamespace(get=lambda url, **kw: SimpleNamespace(status_code=503, text=""))
    with pytest.raises(site.JournalError, match="HTTP 503"):
        site.fetch_trips("https://gomoveshift.com", session=down)
    with pytest.raises(site.JournalError, match="malformed"):
        site.resolve_trip_day("[]", None, [], None)


def test_the_facts_file_defaults_to_verified_facts_beside_the_notes(tmp_path):
    from gomoveshift.cli.handlers import journal_day as jd

    notes = tmp_path / "day3.md"
    args = SimpleNamespace(facts="", notes=str(notes))
    assert jd._facts_path(args) is None
    (tmp_path / "verified-facts.md").write_text("Boone is in Watauga County.")
    assert jd._facts_path(args) == tmp_path / "verified-facts.md"
    assert jd._facts_path(SimpleNamespace(facts="other.md", notes=str(notes))) == Path("other.md")


def test_the_reel_hand_over_passes_the_journeys_country(tmp_path, monkeypatch):
    from gomoveshift.cli.handlers import day_reels as dr_cli
    from gomoveshift.cli.handlers import journal_day as jd

    out = tmp_path / "out"
    out.mkdir()
    (out / "captions.json").write_text(json.dumps({"instagram": {"caption": "Day 3."}}))
    (out / "run.json").write_text(json.dumps({"photos": [], "draft": {"country": "United States"}}))
    video = tmp_path / "reel.mp4"
    video.write_bytes(b"reel")
    monkeypatch.setattr(dr_cli, "local_inbox_dir", lambda: tmp_path / "inbox")
    args = SimpleNamespace(
        trip="usa-2026-06",
        day=3,
        reel_video=video,
        reel_title=None,
        recording_date="2026-06-03",
        no_used_ledger=True,
    )
    preview_reel(args, out)
    assert jd._hand_over_reel(build, args, out) == 0
    doc = json.loads((tmp_path / "inbox" / "usa-2026-06-day3.json").read_text())
    assert doc["country"] == "United States"


def test_parser_takes_country_and_region_and_computes_the_day_by_default():
    from gomoveshift.cli.parser import _build_parser

    args = _build_parser().parse_args(["journal-day", "p", "--notes", "n.txt"])
    assert (args.day, args.trip, args.country, args.region) == (None, None, None, None)
    args = _build_parser().parse_args(
        ["journal-day", "p", "--notes", "n", "--country", "United States", "--region", "Ohio"]
    )
    assert (args.country, args.region) == ("United States", "Ohio")
    old = _build_parser().parse_args(["journal-day", "p", "--notes", "n", "--county", "Cork"])
    assert old.region == "Cork", "--county still works"


# --- the trip's posting window and time zone --------------------------------------

ZONED_TRIPS = json.dumps(
    {
        "trips": [
            {
                "slug": "usa-2026-06",
                "start": "2026-06-01",
                "days": 10,
                "timezone": "America/New_York",
            },
            {"slug": "odd-2026-08", "start": "2026-08-01", "days": 5, "timezone": "Not/AZone"},
        ]
    }
)


def test_a_day_is_inside_the_trip_from_start_through_start_plus_days_minus_one():
    from datetime import date

    assert site.resolve_trip_day(ZONED_TRIPS, None, [date(2026, 6, 10)], None) == (
        "usa-2026-06",
        10,
    )
    with pytest.raises(site.JournalError, match="pass --trip"):
        site.resolve_trip_day(ZONED_TRIPS, None, [date(2026, 6, 11)], None)
    with pytest.raises(site.JournalError, match="10-day window"):
        site.resolve_trip_day(ZONED_TRIPS, "usa-2026-06", [date(2026, 6, 11)], None)


def test_capture_times_become_dates_in_the_trips_time_zone():
    from datetime import timezone as tz

    # 02:30 UTC on 4 June is still 3 June in New York.
    late = datetime(2026, 6, 4, 2, 30, tzinfo=tz.utc)
    assert site.resolve_trip_day(ZONED_TRIPS, None, [late], None) == ("usa-2026-06", 3)
    # A camera's plain local time is already the trip's local time.
    assert site.resolve_trip_day(ZONED_TRIPS, None, [datetime(2026, 6, 3, 23, 30)], None) == (
        "usa-2026-06",
        3,
    )
    # An unknown zone reads as UTC, the site's default.
    early = datetime(2026, 8, 2, 23, 30, tzinfo=tz(timedelta(hours=-4)))
    assert site.resolve_trip_day(ZONED_TRIPS, None, [early], None) == ("odd-2026-08", 3)


def test_capture_time_carries_the_cameras_utc_offset(tmp_path):
    path = tmp_path / "a.jpg"
    exif = Image.Exif()
    exif.get_ifd(0x8769).update({36867: "2026:06:03 22:30:00", 36881: "-04:00"})
    Image.fromarray(_scene(1)).save(path, "JPEG", exif=exif)
    taken = ph.read_capture_time(path)
    assert taken.utcoffset() == timedelta(hours=-4) and taken.hour == 22
    plain = _save(tmp_path / "b.jpg", _scene(2), datetime(2026, 6, 3, 9, 0))
    assert ph.read_capture_time(plain) == datetime(2026, 6, 3, 9, 0)


# --- the phone review file, exact diff, compound "foot" ---------------------------


def test_foot_pedals_are_counted_not_measured():
    text = "He had 4 foot pedals, two for each foot, and kept alternating."
    assert checks.unit_problems(text) == []
    assert checks.add_units(text) == text
    assert checks.unit_problems("It was a 4 foot wall.") != [], "a length still needs both units"
    assert checks.added_numbers(text, "He had 4 foot pedals.") == []


def test_word_diff_marks_a_changed_capital_or_comma():
    diff = checks.word_diff("Inside a man worked.", "Inside, a man worked.")
    assert diff == [("-", "Inside"), ("+", "Inside,"), ("=", "a man worked.")]
    assert checks.inserted_words("Inside a man worked.", "Inside, a man worked.") == []


def test_picks_folder_carries_the_phone_review(day, tmp_path):
    out = tmp_path / "o"
    data = _model_json()
    data["paragraphs"][1]["text"] = "Later the strong wind came up and we went back for tea."
    result = build.run(
        day.folder,
        NOTES,
        12,
        out,
        "ireland-2026-11",
        backend="claude-cli",
        gazetteer=day.gaz,
        hints={"country": "Ireland", "region": "Cork", "area": "Sheep's Head"},
        runner=_cli(data),
    )
    assert result.errors == [], result.errors
    review = json.loads((_written_picks(out) / build.REVIEW_FILE).read_text())
    assert review["schema"] == build.REVIEW_SCHEMA and review["day"] == 12
    assert review["trip"] == "ireland-2026-11"
    assert ["+", "strong"] in review["changes"]
    assert any(op == "=" for op, _ in review["changes"])
    assert review["suggested_facts"][0]["source_url"] == "https://example.org/pier"
    assert review["place"]["hashtags"][0] == "#Ireland" and review["place"]["region"] == "Cork"
    caps = json.loads((out / "captions.json").read_text())
    assert review["alts"] == caps["alts"]
    assert any(w.startswith("words not in your notes") for w in review["warnings"])


def _quote_day(day, tmp_path, quote, source=None):
    out = tmp_path / "out"
    result = build.run(
        day.folder,
        NOTES,
        12,
        out,
        "ireland-2026-11",
        gazetteer=day.gaz,
        hints={"place": "Kilcrohane", "country": "Ireland", "county": "Cork"},
        reel_video_id="1AbCdEfGhIjK",
        reel_quote=quote,
        reel_quote_source=source,
    )
    return out, result


def test_a_reel_quote_goes_into_the_day_reel_request(day, tmp_path):
    # Intentionally changed (Irish quote gate, Dec 6 2026): a quote carries its source.
    source = quote_source()
    out, result = _quote_day(day, tmp_path, "  There's hope   with the sea.  ", source)
    assert result.errors == [], result.errors
    reel = json.loads((out / "day-reel-request.json").read_text())
    assert reel["quote"] == "There's hope with the sea."
    assert reel["quote_source"] == source


def test_a_reel_quote_without_its_source_is_an_error_not_a_request(day, tmp_path):
    out, result = _quote_day(day, tmp_path, "There's hope with the sea.")
    assert any("day-reel request not written" in e and "no source" in e for e in result.errors)
    assert not (out / "day-reel-request.json").exists()


def test_a_reel_quote_day_reels_would_refuse_is_an_error_not_a_request(day, tmp_path):
    out, result = _quote_day(day, tmp_path, "x" * 200)
    assert any("day-reel request not written" in e for e in result.errors)
    assert not (out / "day-reel-request.json").exists()


def test_a_drive_reel_request_carries_place_at_and_the_stated_photo_post_time(day, tmp_path):
    out = tmp_path / "out"
    result = build.run(
        day.folder,
        NOTES,
        12,
        out,
        "ireland-2026-11",
        gazetteer=day.gaz,
        hints={"place": "Kilcrohane", "country": "Ireland", "county": "Cork"},
        reel_video_id="1AbCdEfGhIjK",
        reel_place="County Cork",
        reel_at="2026-12-04T19:00:00+00:00",
        reel_photo_post_at="2026-12-04T09:30:00+00:00",
    )
    assert result.errors == [], result.errors
    reel = json.loads((out / "day-reel-request.json").read_text())
    assert reel["place"] == "County Cork" and reel["at"] == "2026-12-04T19:00:00+00:00"
    assert reel["photo_post_at"] == "2026-12-04T09:30:00+00:00"


def test_a_naive_stated_photo_post_time_is_an_error_not_a_request(day, tmp_path):
    out = tmp_path / "out"
    result = build.run(
        day.folder,
        NOTES,
        12,
        out,
        "ireland-2026-11",
        gazetteer=day.gaz,
        hints={"place": "Kilcrohane", "country": "Ireland", "county": "Cork"},
        reel_video_id="1AbCdEfGhIjK",
        reel_photo_post_at="2026-12-04T09:30:00",
    )
    assert any("photo_post_at" in e and "UTC offset" in e for e in result.errors)
    assert not (out / "day-reel-request.json").exists()


def test_a_handed_over_reel_carries_its_quote(tmp_path, monkeypatch):
    from gomoveshift.cli.handlers import day_reels as dr_cli
    from gomoveshift.cli.handlers import journal_day as jd

    out = tmp_path / "out"
    out.mkdir()
    (out / "captions.json").write_text(json.dumps({"instagram": {"caption": "Day 19."}}))
    video = tmp_path / "reel.mp4"
    video.write_bytes(b"reel")
    inbox = tmp_path / "inbox"
    monkeypatch.setattr(dr_cli, "local_inbox_dir", lambda: inbox)
    record = tmp_path / "quote.json"
    record.write_text(json.dumps(quote_record("There's hope with the sea.")))
    args = SimpleNamespace(
        trip="ireland-2026-11",
        day=19,
        reel_video=video,
        reel_title=None,
        reel_quote="There's hope with the sea.",
        reel_quote_source=record,
        recording_date="2026-12-04",
        no_used_ledger=True,
    )
    preview_reel(args, out)
    assert jd._hand_over_reel(build, args, out) == 0
    doc = json.loads((inbox / "ireland-2026-11-day19.json").read_text())
    assert doc["quote"] == "There's hope with the sea."
    assert doc["quote_source"]["author"] == "Test Songwriter"


def test_a_handed_over_quote_without_its_record_is_refused(tmp_path, monkeypatch, capsys):
    from gomoveshift.cli.handlers import day_reels as dr_cli
    from gomoveshift.cli.handlers import journal_day as jd

    out = tmp_path / "out"
    out.mkdir()
    (out / "captions.json").write_text(json.dumps({"instagram": {"caption": "Day 19."}}))
    video = tmp_path / "reel.mp4"
    video.write_bytes(b"reel")
    inbox = tmp_path / "inbox"
    monkeypatch.setattr(dr_cli, "local_inbox_dir", lambda: inbox)
    args = SimpleNamespace(
        trip="ireland-2026-11", day=19, reel_video=video, reel_title=None,
        reel_quote="There's hope with the sea.", recording_date="2026-12-04",
        no_used_ledger=True,
    )  # fmt: skip
    assert jd._hand_over_reel(build, args, out) == 4
    assert "--reel-quote-source" in capsys.readouterr().out
    assert not inbox.exists() or not list(inbox.iterdir())


def test_parser_accepts_a_reel_quote(tmp_path):
    from gomoveshift.cli.parser import _build_parser

    a = _build_parser().parse_args(
        ["journal-day", str(tmp_path), "--notes", "n.txt", "--reel-quote", "A walk is a story."]
    )
    assert a.reel_quote == "A walk is a story."
    b = _build_parser().parse_args(["journal-day", str(tmp_path), "--notes", "n.txt"])
    assert b.reel_quote is None


def test_the_cleanup_prompt_interprets_dictated_notes_rather_than_transcribing_them():
    # Owner, Dec 4 2026: notes are free-flow dictation; a cleanup that keeps his
    # phrasing reads "like someone ignorant is writing it".
    from gomoveshift.journal_day import ai

    rule = ai.SYSTEM.split("\n2.")[0]
    assert "free-flow dictation" in rule
    assert "interpret them, don't transcribe them" in rule
    assert "Keep his words" not in ai.SYSTEM
    # The guard rails stay: nothing invented, no brochure words.
    assert "Add nothing he did not write" in ai.SYSTEM
    assert "No brochure words" in rule


def test_parser_accepts_a_reel_quote_source(tmp_path):
    from gomoveshift.cli.parser import _build_parser

    a = _build_parser().parse_args(
        ["journal-day", str(tmp_path), "--notes", "n.txt", "--reel-quote-source", "q.json"]
    )
    assert a.reel_quote_source == Path("q.json")


def test_a_reel_quote_without_its_record_stops_the_run_before_any_work():
    from gomoveshift.cli.handlers import journal_day as jd

    args = SimpleNamespace(reel_quote="There's hope with the sea.")
    with pytest.raises(ValueError, match="--reel-quote-source"):
        jd._build_options(args)


# --- preview.html -----------------------------------------------------------


def test_a_dry_run_writes_a_self_contained_preview(day, tmp_path):
    out = tmp_path / "out"
    result = build.run(
        day.folder,
        NOTES,
        12,
        out,
        "ireland-2026-11",
        gazetteer=day.gaz,
        hints={"place": "Kilcrohane, Sheep's Head", "country": "Ireland", "county": "Cork"},
        facts="The pier was rebuilt in 1890 <b>.",
    )
    assert result.errors == [], result.errors
    page = (out / "preview.html").read_text(encoding="utf-8")
    assert "file://" not in page
    # Self-contained: nothing is fetched when it opens (no stylesheet or font link).
    assert "<link" not in page and "googleapis" not in page
    assert "Preview only" in page and "nothing published" in page
    import html as _html

    for para in result.draft.paragraphs:
        assert _html.escape(para["text"]) in page
    caps = json.loads((out / "captions.json").read_text())
    assert _html.escape(caps["facebook"]["caption"]) in page
    assert _html.escape(caps["instagram"]["caption"]) in page
    assert _html.escape(caps["facebook"]["first_comment"]) in page
    placed = sum(len(p["photos"]) for p in result.draft.paragraphs)
    assert placed >= 1
    assert page.count('<img src="data:image/jpeg;base64,') >= placed
    assert "Facts used" in page and "1890 &lt;b&gt;" in page
    record = json.loads((out / "run.json").read_text())
    assert record["preview"] == "preview.html"


def test_a_blocked_run_still_writes_the_preview(day, tmp_path):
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
    assert result.errors
    page = (out / "preview.html").read_text(encoding="utf-8")
    assert "file://" not in page and "1890" in page and "Blocked" in page


def test_a_run_with_no_photos_still_writes_a_preview(tmp_path):
    empty = tmp_path / "none"
    empty.mkdir()
    out = tmp_path / "out"
    result = build.run(empty, NOTES, 12, out, "ireland-2026-11")
    assert result.errors
    assert "Blocked" in (out / "preview.html").read_text(encoding="utf-8")


def test_the_summary_prints_the_preview_path(day, tmp_path, capsys):
    from gomoveshift.cli.handlers import journal_day as h

    out = tmp_path / "out"
    result = build.run(day.folder, NOTES, 12, out, "ireland-2026-11")
    args = SimpleNamespace(apply=False)
    try:
        h._report(build, site, args, out, result)
    except Exception:  # the rest of the summary is not under test
        pass
    printed = capsys.readouterr().out
    assert f"preview: {out / 'preview.html'}" in printed


# --- the draft must read as written prose, not dictation ---------------------

DICTATED = [
    "I'm out here at the waterfall, with the water coming down over the rocks below it.",
    "Now I'm headed on to The Pass.",
    "I got a picture of it.",
]
DICTATION_NOTES = (
    "So I'm out here at the waterfall and the water is coming down over the rocks "
    "below it and it is loud. Then on to The Pass."
)


@pytest.mark.parametrize("sentence", DICTATED)
def test_transcribed_flags_the_dictated_examples(sentence):
    assert checks.transcribed([{"text": sentence, "photos": []}], "") == [sentence]


def test_transcribed_flags_a_long_run_copied_from_the_notes():
    para = "The water was coming down over the rocks below it and it is loud, a long way."
    assert checks.transcribed([para], DICTATION_NOTES) == [para]


def test_transcribed_leaves_clean_written_prose_alone():
    clean = [
        {"text": "The falls drop over dark rocks into a loud pool.", "photos": []},
        {"text": "From there the road climbed on to The Pass.", "photos": ["P1"]},
    ]
    assert checks.transcribed(clean, DICTATION_NOTES) == []


def _dictated_json():
    data = _model_json()
    data["paragraphs"][1]["text"] = "Now I'm headed on to The Pass."
    return data


def test_a_transcribed_draft_is_retried_once_and_the_clean_one_used(day):
    runner = _cli(_dictated_json(), _model_json())
    cands = [ph.measure(p) for p in ph.list_photos(day.folder)][:4]
    draft = ai.via_cli(NOTES, cands, run=runner)
    assert len(runner.calls) == 2 and draft.warnings == []
    assert draft.paragraphs[1]["text"].startswith("When the wind")
    prompt = runner.calls[1][2]
    assert "Now I'm headed on to The Pass." in prompt and "past-tense" in prompt


def test_still_transcribed_after_the_retry_keeps_the_draft_with_a_warning(day):
    runner = _cli(_dictated_json(), _dictated_json())
    cands = [ph.measure(p) for p in ph.list_photos(day.folder)][:4]
    draft = ai.via_cli(NOTES, cands, run=runner)
    assert len(runner.calls) == 2
    assert draft.paragraphs[1]["text"] == "Now I'm headed on to The Pass."
    assert len(draft.warnings) == 1 and "Now I'm headed on to The Pass." in draft.warnings[0]


def test_the_api_backend_retries_a_transcribed_draft_too(day):
    replies = [_dictated_json(), _model_json()]

    class Messages:
        def create(self, **kw):
            text = json.dumps(replies.pop(0))
            return SimpleNamespace(
                stop_reason="end_turn",
                content=[SimpleNamespace(type="text", text=text)],
                usage=SimpleNamespace(input_tokens=1, output_tokens=1),
            )

    cands = [ph.measure(p) for p in ph.list_photos(day.folder)][:4]
    draft = ai.via_api(NOTES, cands, client=SimpleNamespace(messages=Messages()), model="m")
    assert replies == [] and draft.warnings == []


def test_the_draft_defaults_to_sonnet_and_keeps_an_override(day):
    runner = _cli(_model_json(), _model_json())
    cands = [ph.measure(p) for p in ph.list_photos(day.folder)][:4]
    ai.via_cli(NOTES, cands, run=runner)
    assert runner.calls[0][runner.calls[0].index("--model") + 1] == "sonnet"
    ai.via_cli(NOTES, cands, run=runner, model="opus")
    assert runner.calls[1][runner.calls[1].index("--model") + 1] == "opus"


def test_the_rules_ask_for_past_tense_prose_and_a_whole_day_summary():
    assert "past tense" in ai.SYSTEM and "never narrate as dictation" in ai.SYSTEM.lower()
    assert "in order" in ai.SYSTEM and "whole day" in ai.SYSTEM


# Photo labels, not descriptions (JP 2026-12-06: listing what a photo shows "reads like AI").
@pytest.mark.parametrize(
    "alt",
    [
        "Green hills under low grey cloud with a winding road below",
        "Brown slopes, cloud and a lake",
        "A stream; conifers behind",
    ],
)
def test_a_photo_description_that_lists_what_is_seen_is_a_problem(alt):
    assert any("label" in p for p in checks.alt_problems(alt, NOTES, "", NOTES))


@pytest.mark.parametrize(
    "alt", ["Granny's Pass", "Sheep on the road", "A stone pier on calm water"]
)
def test_a_short_photo_label_passes(alt):
    assert checks.alt_problems(alt, "Granny's Pass, sheep, pier", "", "Granny's Pass") == []


def test_a_dropped_photo_description_falls_back_to_the_photos_place():
    draft = _draft()
    draft.alts = {"IMG_0.jpg": "Brown slopes, low cloud and a lake edged with conifers"}
    cands = _cands()
    cands[0].place = "Kilcrohane"
    warnings = build._check_alts(draft, cands, None, NOTES, "", f"{NOTES}\nKilcrohane")
    assert draft.alts == {"IMG_0.jpg": "Kilcrohane"}
    assert any("place label" in w for w in warnings)


def test_the_prompt_asks_for_a_label_and_forbids_listing_what_is_seen():
    rule = next(line for line in ai.SYSTEM.splitlines() if line.startswith("9."))
    assert "label" in rule and "never list" in rule.lower()
    assert "literal description" not in rule


def test_the_prompt_answers_a_question_the_notes_ask_from_facts():
    # Day 21: the notes said "We'll have to figure out what that is" about a carved
    # post; FACTS named the sculptor and the coin custom, but the draft left both out.
    rule = next(line for line in ai.SYSTEM.splitlines() if line.startswith("2."))
    assert "answer it" in rule and "FACTS" in rule
    assert "never write that it is unknown" in rule.lower()


# Day 21: the voice note said "I got a picture of it" about the farmer's sheep, but
# the sheep photo was left out of the post.
SAID_NOTES = (
    "Voice note 13:50\nI'm out here at the waterfall.\n\n"
    "Voice note 13:57\nThe local farmer was moving his sheep.\n"
    "I got a picture of it so yeah, now I'm headed to The Pass."
)


def _timed(*hm):
    return [
        ph.Photo(path=Path(f"T{h:02d}{m:02d}.jpg"), taken=datetime(2026, 12, 6, h, m))
        for h, m in hm
    ]


def test_a_picture_the_notes_say_he_took_is_the_photo_just_before_the_note():
    cands = _timed((13, 48), (13, 54), (14, 5))
    assert checks.said_photos(SAID_NOTES, cands) == {
        "T1354.jpg": "I got a picture of it so yeah, now I'm headed to The Pass."
    }


def test_notes_that_mention_no_picture_name_no_photo():
    cands = _timed((13, 48), (13, 54))
    assert checks.said_photos("Voice note 13:57\nThe farmer was moving sheep.", cands) == {}


def test_a_picture_too_long_before_the_note_is_not_matched():
    assert checks.said_photos(SAID_NOTES, _timed((13, 30))) == {}


def test_the_brief_asks_for_each_picture_he_says_he_took():
    text = ai.brief(SAID_NOTES, _timed((13, 48), (13, 54)))
    assert "PICTURES HE SAYS HE TOOK" in text and "P2" in text


def test_a_said_picture_left_out_of_the_post_is_a_warning():
    cands = _timed((13, 48), (13, 54))
    got = checks.unplaced_said(["T1348.jpg"], [], SAID_NOTES, cands)
    assert got and "T1354.jpg" in got[0] and "I got a picture of it" in got[0]
    assert checks.unplaced_said(["T1354.jpg"], [], SAID_NOTES, cands) == []


def test_a_draft_leaving_out_a_said_picture_is_retried_with_it(day, monkeypatch):
    cands = [ph.measure(p) for p in ph.list_photos(day.folder)][:4]
    first, second = _model_json(), _model_json()
    first["faces"] = second["faces"] = []
    second["paragraphs"][1]["photos"] = ["P3", "P4"]
    monkeypatch.setattr(checks, "said_photos", lambda notes, c: {c[3].id: "I got a picture of it"})
    runner = _cli(first, second)
    draft = ai.via_cli(NOTES, cands, run=runner)
    assert len(runner.calls) == 2 and cands[3].id in draft.paragraphs[1]["photos"]
    assert "I got a picture of it" in runner.calls[1][2]


def test_the_face_rule_is_about_a_recognisable_face_not_a_distant_figure():
    rule = next(line for line in ai.SYSTEM.splitlines() if line.startswith("5."))
    assert "recognise" in rule and "distant" in rule


def test_a_photo_label_that_is_a_named_place_is_checked_whole(tmp_path):
    # Day 21: "Assaranca Waterfall" lost its first word and "Waterfall" matched a
    # townland 320 km away, so the label was dropped.
    gaz = tmp_path / "IE.txt"
    gaz.write_text("1\tWaterfall\tWaterfall\t\t51.86\t-8.60\n", encoding="utf-8")
    here = [(54.79, -8.40)]
    allowed = "Our first stop was Assaranca Waterfall."
    ok = places.check_place_names(
        "Assaranca Waterfall", allowed, gaz, here, skip_first_word=True, text_check=False
    )
    assert ok == []
    far = places.check_place_names(
        "Big Waterfall", allowed, gaz, here, skip_first_word=True, text_check=False
    )
    assert far and "Waterfall" in far[0]


def test_a_photo_label_that_is_a_common_word_in_the_notes_is_no_place(tmp_path):
    # Day 21: the label "Sheep" matched a place named Sheep 277 km away and was dropped,
    # though the notes say "moving his sheep": a word he uses in lower case is no name.
    gaz = tmp_path / "IE.txt"
    gaz.write_text("1\tSheep\tSheep\t\t52.10\t-9.90\n", encoding="utf-8")
    here = [(54.79, -8.40)]
    allowed = "The local farmer was moving his sheep."
    assert (
        places.check_place_names(
            "Sheep", allowed, gaz, here, skip_first_word=True, text_check=False
        )
        == []
    )


def test_a_place_the_notes_name_short_gets_its_full_name_from_the_facts():
    notes = "Leaving the waterfall headed towards The Pass. Now I'm headed to the Pass."
    facts = "- Granny's Pass, a mountain road through the Slievetooey range near Ardara."
    assert checks.full_names(notes, facts) == {"the Pass": "Granny's Pass"}
    assert checks.unnamed_places("Then we drove to the Pass.", notes, facts) == ["Granny's Pass"]
    assert checks.unnamed_places("Then up Granny's Pass.", notes, facts) == []
    assert checks.full_names("We walked the waterfall.", facts) == {}


def test_a_question_in_the_notes_is_listed_for_the_draft_to_answer():
    notes = (
        "Voice note 13:50\nPeople stuck coins in the cracks. We'll have to figure out "
        "what that is, it's right out in front.\nIt was lovely."
    )
    assert checks.asked(notes) == [
        "We'll have to figure out what that is, it's right out in front."
    ]
    assert checks.asked("Why is it called that? I loved it.") == ["Why is it called that?"]
    assert checks.asked("It was a lazy Sunday.") == []
    b = ai.brief(notes, [], facts="- Coin trees are an old custom.")
    assert "QUESTIONS HE ASKS" in b and "figure out what that is" in b


def _with_text(text):
    data = _model_json()
    data["faces"] = []
    data["paragraphs"][1]["text"] = text
    return data


def test_a_sentence_that_adds_a_scene_is_sent_back_once(day):
    cands = [ph.measure(p) for p in ph.list_photos(day.folder)][:4]
    notes = NOTES + "\nThe local farmer was moving his sheep."
    added = "The local farmer was moving his sheep, so the car waited while they passed by."
    clean = "The local farmer was moving his sheep."
    runner = _cli(_with_text(added), _with_text(clean))
    draft = ai.via_cli(notes, cands, run=runner)
    assert len(runner.calls) == 2 and draft.paragraphs[1]["text"] == clean
    assert "waited" in runner.calls[1][2] and "he did not say" in runner.calls[1][2]
    assert checks.added_sentences([{"text": clean}], notes) == []


def test_a_short_place_name_is_sent_back_for_its_full_name(day):
    cands = [ph.measure(p) for p in ph.list_photos(day.folder)][:4]
    notes = NOTES + "\nNow I'm headed to The Pass."
    facts = "- Granny's Pass, a mountain road near Ardara."
    runner = _cli(
        _with_text("Then I headed to the Pass."), _with_text("Then I headed to Granny's Pass.")
    )
    draft = ai.via_cli(notes, cands, facts=facts, run=runner)
    assert len(runner.calls) == 2 and "Granny's Pass" in draft.paragraphs[1]["text"]
    assert "Granny's Pass" in runner.calls[1][2]


# --- a day is named by its date, never "Day N" (owner, 2026-12-08) -------------

_KILCROHANE_HINTS = {
    "place": "Kilcrohane, Sheep's Head",
    "country": "Ireland",
    "county": "Cork",
    "area": "Sheep's Head",
}


@pytest.mark.parametrize(
    ("heading", "plain"),
    [
        ("Day 12: Kilcrohane", "Kilcrohane"),
        ("day 3 - Boone", "Boone"),
        ("Days 4-5: The Burren", "The Burren"),
        ("Day 21", ""),
        ("Daybreak at Kilcrohane", "Daybreak at Kilcrohane"),
        ("Day trip to Bantry", "Day trip to Bantry"),
        ("Kilcrohane", "Kilcrohane"),
    ],
)
def test_the_heading_loses_a_day_number_opener(heading, plain):
    from gomoveshift.journal_day.day_date import without_day_number

    assert without_day_number(heading) == plain


def test_the_picks_folder_and_heading_name_the_date_not_the_day_number(day, tmp_path):
    out = tmp_path / "out"
    result = build.run(
        day.folder, NOTES, 12, out, "ireland-2026-11", gazetteer=day.gaz, hints=_KILCROHANE_HINTS
    )
    assert result.errors == [], result.errors
    assert result.picks == out / "2025-09-20 post picks"
    assert not list(out.glob("Day * post picks"))
    post = (result.picks / "post.txt").read_text()
    assert post.startswith("# Kilcrohane\n") and "Day 12" not in post


def test_the_owners_recording_date_names_the_picks_folder(day, tmp_path):
    out = tmp_path / "out"
    result = build.run(
        day.folder, NOTES, 12, out, "ireland-2026-11", gazetteer=day.gaz,
        hints=_KILCROHANE_HINTS, recording_date="2025-09-21",
    )  # fmt: skip
    assert result.errors == [], result.errors
    assert result.picks == out / "2025-09-21 post picks"


def _written_picks(out):
    """The one picks folder a build wrote (named by the day's date)."""
    (folder,) = out.glob("* post picks")
    return folder


def _media_bridge_digest(held):
    """The digest svc-media-bridge's journal_cleanup._marker takes of the site's day."""
    import hashlib
    import json

    held = {k: v for k, v in held.items() if k != "draft"}
    return hashlib.sha256(json.dumps(held, sort_keys=True).encode()).hexdigest()


def test_a_day_changed_since_it_was_read_is_never_replaced(tmp_path):
    """A hand edit saved while the model wrote is refused before any upload."""
    read = {"heading": "Day 12", "text": "As read", "photos": [], "draft": True}
    fake = FakeSite({"12": dict(read, text="Edited by hand meanwhile")})
    client = site.JournalClient("https://gomoveshift.com", "k", session=fake)
    with pytest.raises(site.JournalError, match="changed on the site since it was read"):
        site.publish(
            client, "ireland-2026-11", 12, _picks(tmp_path), replace=True,
            expect_digest=_media_bridge_digest(read),
        )  # fmt: skip
    assert [m for m, _ in fake.calls] == ["GET"]
    assert fake.days["12"]["text"] == "Edited by hand meanwhile"


def test_an_unchanged_day_is_replaced_and_the_draft_flag_is_not_counted(tmp_path):
    read = {"heading": "Day 12", "text": "As read", "photos": [], "draft": True}
    fake = FakeSite({"12": dict(read, draft=False)})
    client = site.JournalClient("https://gomoveshift.com", "k", session=fake)
    done = site.publish(
        client, "ireland-2026-11", 12, _picks(tmp_path), replace=True,
        expect_digest=_media_bridge_digest(read),
    )  # fmt: skip
    assert done["replaced"] is True
    assert site.day_digest(None) == ""


def test_journal_day_takes_a_site_digest_and_refuses_a_bad_one():
    from gomoveshift.cli.parser import _build_parser

    good = "a" * 64
    base = ["journal-day", "photos", "--notes", "n.txt", "--apply", "--replace"]
    assert _build_parser().parse_args([*base, "--site-digest", good]).site_digest == good
    assert _build_parser().parse_args(base).site_digest is None
    with pytest.raises(SystemExit):
        _build_parser().parse_args([*base, "--site-digest", "not-a-digest"])
