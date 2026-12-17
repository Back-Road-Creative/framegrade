"""Trip and county playlist layer (``pipeline/playlist_registry.py``) and its
nightly diff (``playlist_reconciler.compute_registry_plan`` /
``reconcile_registry``).

Every title here is derived from journey data; nothing is typed in."""

from __future__ import annotations

import ast
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from gomoveshift.pipeline import playlist_reconciler as pr
from gomoveshift.pipeline import playlist_registry as reg

REPO = Path(__file__).resolve().parents[1]


# ----------------------------------------------------------------- fixtures


def _journey(root: Path, slug: str, title: str, start: str, end: str, videos=(), **extra):
    journeys = root / "content" / "journeys"
    journeys.mkdir(parents=True, exist_ok=True)
    lines = ["---", f'title: "{title}"']
    for key, value in extra.items():
        lines.append(f"{key}: {value}")
    lines += ["trip:", f"  start_date: {start}", f"  end_date: {end}", "days:", "  - day: 1"]
    if videos:
        lines.append("    videos:")
        lines += [f"      - youtube_id: {vid}" for vid in videos]
    lines += ["---", "body"]
    (journeys / f"{slug}.md").write_text("\n".join(lines) + "\n")


@pytest.fixture
def site(tmp_path):
    _journey(tmp_path, "ireland-2025-09", "Ireland — September 2025", "2025-09-03", "2025-09-20")
    _journey(
        tmp_path,
        "ireland-2026-11",
        "Ireland — November 2026",
        "2026-11-28",
        "2026-12-14",
        videos=["listedVid"],
    )
    _journey(tmp_path, "appalachia-2026-03", "Appalachia: spring", "2026-03-02", "2026-03-09")
    _journey(tmp_path, "draft-trip", "Draft", "2026-05-01", "2026-05-02", draft="true")
    (tmp_path / "content" / "journeys" / "_index.md").write_text("---\ntitle: x\n---\n")
    return tmp_path


@pytest.fixture
def trips(site):
    return reg.load_trips(site)


def _config(site_path="", enabled=True, site_url=""):
    return SimpleNamespace(
        playlist_reconciler=SimpleNamespace(registry_enabled=enabled, site_path=str(site_path)),
        drive=SimpleNamespace(site_url=site_url),
    )


class _Call:
    def __init__(self, result):
        self._result = result

    def execute(self):
        return self._result


class FakeYouTube:
    """Playlists keyed by id; records every write."""

    def __init__(self, playlists=None, items=None):
        self.playlists_by_id = dict(playlists or {})  # id -> {"title", "description"}
        self.items = {pid: set(v) for pid, v in (items or {}).items()}
        self.writes: list[tuple] = []
        self._next = 0

    # resource accessors
    def playlists(self):
        return self

    def playlistItems(self):  # noqa: N802 -- googleapiclient spelling
        return _Items(self)

    def list(self, part, mine, maxResults, pageToken=None):  # noqa: N803
        items = [
            {"id": pid, "snippet": {"title": p["title"], "description": p["description"]}}
            for pid, p in self.playlists_by_id.items()
        ]
        return _Call({"items": items})

    def update(self, part, body):
        self.writes.append(("update", body["id"], body["snippet"]["title"]))
        self.playlists_by_id[body["id"]].update(body["snippet"])
        return _Call({"id": body["id"]})

    def insert(self, part, body):
        self._next += 1
        pid = f"PLnew{self._next}"
        self.writes.append(("create", pid, body["snippet"]["title"], body["status"]))
        self.playlists_by_id[pid] = dict(body["snippet"])
        return _Call({"id": pid})


class _Items:
    def __init__(self, yt):
        self.yt = yt

    def list(self, part, playlistId, videoId):  # noqa: N803
        hit = videoId in self.yt.items.get(playlistId, set())
        return _Call({"items": [{"id": "x"}] if hit else []})

    def insert(self, part, body):
        snippet = body["snippet"]
        pid, vid = snippet["playlistId"], snippet["resourceId"]["videoId"]
        self.yt.writes.append(("item", pid, vid))
        self.yt.items.setdefault(pid, set()).add(vid)
        return _Call({})


# ----------------------------------------------------------------- titles


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        (date(2025, 9, 3), date(2025, 9, 20), "Sep 2025"),
        (date(2026, 11, 28), date(2026, 12, 14), "Nov–Dec 2026"),
        (date(2024, 12, 28), date(2025, 1, 4), "Dec 2024–Jan 2025"),
    ],
)
def test_month_span(start, end, expected):
    assert reg.month_span(start, end) == expected


def test_load_trips_derives_names_countries_and_skips_drafts(trips):
    by_slug = {t.slug: t for t in trips}
    assert set(by_slug) == {"ireland-2025-09", "ireland-2026-11", "appalachia-2026-03"}
    assert [t.slug for t in trips][0] == "ireland-2025-09"  # sorted by start
    assert reg.trip_title(by_slug["ireland-2026-11"]) == "Ireland Road Trip – Nov–Dec 2026"
    assert reg.trip_title(by_slug["ireland-2025-09"]) == "Ireland Road Trip – Sep 2025"
    assert reg.trip_title(by_slug["appalachia-2026-03"]) == "Appalachia Road Trip – Mar 2026"
    assert by_slug["ireland-2026-11"].country == "ireland"
    assert by_slug["ireland-2026-11"].video_ids == frozenset({"listedVid"})


def test_load_trips_without_site_is_empty(tmp_path):
    assert reg.load_trips(None) == []
    assert reg.load_trips(tmp_path) == []


def test_description_carries_key_and_journal_link(trips):
    trip = next(t for t in trips if t.slug == "ireland-2026-11")
    desc = reg.trip_description(trip, "https://example.test/")
    assert reg.key_of(desc) == "trip/ireland-2026-11"
    assert "https://example.test/journeys/ireland-2026-11/" in desc
    assert reg.key_of(reg.county_description("donegal")) == "county/donegal"
    assert reg.key_of("no key here") is None


# ----------------------------------------------------------------- facts


def test_irish_counties_in():
    assert reg.irish_counties_in(["Glenveagh, County Donegal"]) == ["donegal"]
    assert reg.irish_counties_in(["Sligo to Donegal"]) == ["sligo", "donegal"]
    # more than two is a list of places, not where a drive was
    assert reg.irish_counties_in(["Sligo, Mayo, Galway and Clare"]) == []
    assert reg.irish_counties_in(["", "no county"]) == []


def test_trip_verdict_journey_listed_beats_dates(trips):
    v = reg.trip_verdict("listedVid", "2025-09-05", "ireland", trips)
    assert (v.slug, v.reason) == ("ireland-2026-11", "journey-listed")


def test_trip_verdict_sept_2025_never_lands_in_2026(trips):
    v = reg.trip_verdict("v", "2025-09-10", "ireland", trips)
    assert v.slug == "ireland-2025-09"
    assert v.reason == "recording-date"


def test_trip_verdict_home_drive_and_unresolved(trips):
    assert reg.trip_verdict("v", "2026-06-01", "usa", trips).reason == "home-drive"
    assert reg.trip_verdict("v", "2026-06-01", "usa", trips).resolved
    unresolved = reg.trip_verdict("v", "2026-06-01", "ireland", trips)
    assert unresolved.slug is None and not unresolved.resolved
    assert reg.trip_verdict("v", "", "ireland", trips).reason.startswith("unresolved")
    late = reg.trip_verdict("v", "2026-12-01", "ireland", trips, published_at="2026-11-01")
    assert late.slug is None and "after publishing" in late.reason


def test_trip_verdict_refuses_overlap_and_country_mismatch(site):
    _journey(site, "ireland-dup", "Ireland — dup", "2026-12-01", "2026-12-02")
    trips = reg.load_trips(site)
    with pytest.raises(reg.AmbiguousTripError):
        reg.trip_verdict("v", "2026-12-01", "ireland", trips)
    with pytest.raises(reg.TripCountryMismatchError):
        reg.trip_verdict("v", "2026-11-30", "usa", trips)


# ----------------------------------------------------------------- apply


def test_ensure_playlist_renames_never_forks(trips):
    trip = next(t for t in trips if t.slug == "ireland-2026-11")
    old_desc = reg.trip_description(trip).replace("Nov–Dec", "Nov")
    yt = FakeYouTube({"PL1": {"title": "Ireland Road Trip – Nov 2026", "description": old_desc}})
    existing = reg.list_registry_playlists(yt)
    pid = reg.ensure_playlist(
        yt, existing, trip.key, reg.trip_title(trip), reg.trip_description(trip)
    )
    assert pid == "PL1"
    assert yt.writes == [("update", "PL1", "Ireland Road Trip – Nov–Dec 2026")]
    # same again: nothing written
    reg.ensure_playlist(yt, existing, trip.key, reg.trip_title(trip), reg.trip_description(trip))
    assert len(yt.writes) == 1


def test_ensure_playlist_creates_public_when_absent():
    yt = FakeYouTube()
    pid = reg.ensure_playlist(yt, {}, "county/donegal", "County Donegal", "d")
    assert yt.writes == [("create", pid, "County Donegal", {"privacyStatus": "public"})]


def test_two_playlists_with_one_key_are_refused():
    desc = reg.county_description("donegal")
    yt = FakeYouTube(
        {"PL1": {"title": "a", "description": desc}, "PL2": {"title": "b", "description": desc}}
    )
    with pytest.raises(RuntimeError, match="two playlists"):
        reg.list_registry_playlists(yt)


def test_preflight_off_is_a_no_op(site):
    _journey(site, "ireland-dup", "Ireland — dup", "2026-12-01", "2026-12-02")
    meta = {"recording_date": "2026-12-01", "region": "ireland"}
    assert reg.preflight(meta, _config(site, enabled=False)).reason == "registry off"
    with pytest.raises(reg.AmbiguousTripError):
        reg.preflight(meta, _config(site, enabled=True))


def test_rehearsal_donegal_day_reel_files_trip_and_county(site):
    """A Donegal reel filmed 2026-12-03: trip playlist created with the derived
    title, and the existing County Donegal playlist gets it too."""
    yt = FakeYouTube(
        {"PLdon": {"title": "County Donegal", "description": reg.county_description("donegal")}}
    )
    meta = {
        "format": "shorts",
        "region": "ireland",
        "location": "Glenveagh, County Donegal",
        "recording_date": "2026-12-03",
    }
    targets = reg.file_upload(yt, "reel1", meta, _config(site))
    created = [w for w in yt.writes if w[0] == "create"]
    assert [w[2] for w in created] == ["Ireland Road Trip – Nov–Dec 2026"]
    assert targets == [created[0][1], "PLdon"]
    assert ("item", "PLdon", "reel1") in yt.writes
    # idempotent: a second filing writes nothing new
    before = len(yt.writes)
    reg.file_upload(yt, "reel1", meta, _config(site))
    assert len(yt.writes) == before


def test_file_upload_never_creates_county_and_skips_superlong(site):
    yt = FakeYouTube()
    meta = {
        "format": "lf",
        "region": "ireland",
        "location": "County Sligo",
        "recording_date": "2026-11-30",
    }
    reg.file_upload(yt, "v", meta, _config(site))
    assert not any(w[0] == "create" and w[2].startswith("County") for w in yt.writes)
    yt2 = FakeYouTube()
    assert reg.file_upload(yt2, "v", {**meta, "format": "superlong"}, _config(site)) == []
    assert yt2.writes == []
    assert reg.file_upload(yt2, "v", meta, _config(site, enabled=False)) == []


# ----------------------------------------------------------------- nightly diff


def _video(vid, title, kind, recorded, published="2026-12-05T10:00:00Z"):
    return {
        "id": vid,
        "title": title,
        "category": kind,
        "published_at": published,
        "privacy_status": "public",
        "recording_date": recorded,
    }


def _plan(videos, trips, live=None, registry_live=None, **kw):
    kw.setdefault("county_min_long_forms", 2)
    kw.setdefault("max_inserts", 100)
    return pr.compute_registry_plan(videos, live or {}, {}, trips, registry_live or {}, **kw)


def test_registry_plan_county_threshold_and_trip(trips):
    videos = [
        _video("a", "Glenveagh to Gweedore, County Donegal, Ireland", "real_lf", "2026-12-02"),
        _video("b", "Fanad Head, County Donegal, Ireland", "real_lf", "2026-12-01"),
        _video("c", "Strandhill, County Sligo, Ireland", "real_lf", "2026-11-29"),
    ]
    plan = _plan(videos, trips)
    assert plan["counties"] == {"donegal": 2, "sligo": 1}
    assert "county/donegal" in plan["keys"] and "county/sligo" not in plan["keys"]
    assert "trip/ireland-2026-11" in plan["keys"]
    # filmed order: c (Nov 29) first, then b, then a
    order = [i["video_id"] for i in plan["inserts"] if i["key"] == "trip/ireland-2026-11"]
    assert order == ["c", "b", "a"]


def test_registry_plan_excludes_superlong_and_stream(trips):
    videos = [
        _video("s", "Part 1, County Donegal, Ireland", "real_lf", "2026-12-02"),
        _video("m", "West NC Mountains Cam", "stream", "2026-12-02"),
    ]
    plan = _plan(videos, trips, live={pr.PL_IRELAND_SUPERLONG: {"s"}})
    assert plan["inserts"] == []
    assert all(r["trip_evidence"].startswith("excluded") for r in plan["rows"])


def test_registry_plan_skips_live_members_caps_and_reports_refusals(site):
    _journey(site, "ireland-dup", "Ireland — dup", "2026-12-01", "2026-12-02")
    trips = reg.load_trips(site)
    videos = [
        _video("x", "A Drive, County Donegal, Ireland", "real_lf", "2026-12-01"),
        _video("y", "A Drive, County Donegal, Ireland", "real_lf", "2026-11-29"),
        _video("z", "A Drive, County Donegal, Ireland", "real_lf", "2026-11-30"),
    ]
    plan = _plan(videos, trips, registry_live={"trip/ireland-2026-11": {"z"}}, max_inserts=2)
    refused = [r for r in plan["rows"] if r["video_id"] == "x"][0]
    assert refused["trip_evidence"].startswith("refused")
    assert plan["planned_total"] > len(plan["inserts"]) == 2
    assert ("z", "trip/ireland-2026-11") not in {(i["video_id"], i["key"]) for i in plan["inserts"]}


def test_reconcile_registry_refuses_without_journeys(tmp_path, monkeypatch):
    monkeypatch.delenv("GMS_SITE_PATH", raising=False)
    cfg = SimpleNamespace(site_path=str(tmp_path))
    with pytest.raises(RuntimeError, match="no journeys"):
        pr.reconcile_registry(FakeYouTube(), cfg, apply=False)


# ----------------------------------------------------------------- CLI


def test_cli_registry_apply_refused_while_disabled(capsys):
    from gomoveshift.cli.handlers.reconcile_playlists import run_reconcile_playlists

    cfg = SimpleNamespace(
        max_inserts_per_run=40,
        newest_first=True,
        backfill_since="2026-01-01",
        overrides_path="",
        registry_enabled=False,
    )
    rc = run_reconcile_playlists(apply=True, registry=True, reconciler_config=cfg, service=object())
    assert rc == 2
    assert "registry_enabled is false" in capsys.readouterr().err


def test_cli_registry_dry_run_prints_summary(monkeypatch, capsys, tmp_path):
    from gomoveshift.cli.handlers.reconcile_playlists import run_reconcile_playlists

    seen = {}

    def fake(service, config, *, apply, now=None, site_url="", report=None):
        seen.update(apply=apply, report=report)
        return {
            "planned": 4,
            "planned_total": 4,
            "applied": 0,
            "skipped": 0,
            "playlists": [{"key": "trip/x", "action": "create", "title": "X Road Trip – Sep 2025"}],
            "verdicts": {"recording-date": 4},
            "report": str(report),
        }

    monkeypatch.setattr(pr, "reconcile_registry", fake)
    cfg = SimpleNamespace(registry_enabled=False, overrides_path="")
    rc = run_reconcile_playlists(
        apply=False,
        registry=True,
        report=tmp_path / "r.csv",
        reconciler_config=cfg,
        service=object(),
    )
    out = capsys.readouterr().out
    assert rc == 0 and seen["apply"] is False
    assert "REGISTRY_PLAYLIST create trip/x" in out
    assert "Registry: planned=4 of 4" in out and "(dry-run)" in out


def test_parser_has_registry_flags():
    from gomoveshift.cli import _build_parser

    args = _build_parser().parse_args(
        ["reconcile-playlists", "--registry", "--report", "/tmp/r.csv"]
    )
    assert args.registry is True and str(args.report) == "/tmp/r.csv"


# ----------------------------------------------------------------- gates


def _functions_calling(path: Path, attr: str) -> dict[str, set[str]]:
    """``{function name: {attribute calls in it}}`` for functions calling ``attr``."""
    tree = ast.parse(path.read_text())
    out = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            calls = {
                c.func.attr
                for c in ast.walk(node)
                if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
            }
            if attr in calls:
                out[node.name] = calls
    return out


# Callers of ``upload_video`` allowed to skip the trip preflight: name -> why.
# Empty today; an entry needs a reason a reviewer can check.
_PREFLIGHT_EXEMPT: dict[str, str] = {}


@pytest.mark.parametrize(
    "rel",
    [
        "gomoveshift/pipeline/drive_phases/youtube_uploader.py",
        "gomoveshift/publishing/youtube_adapter.py",
    ],
)
def test_every_upload_path_runs_the_trip_preflight(rel):
    """Mechanical gate: a new upload path that files a playlist cannot skip
    the trip contradiction check that runs before ``videos.insert``."""
    callers = _functions_calling(REPO / rel, "upload_video")
    callers.pop("upload_video", None)
    assert callers, f"no upload_video callers found in {rel}"
    for name, calls in callers.items():
        if name in _PREFLIGHT_EXEMPT:
            continue
        assert "preflight" in calls, f"{rel}:{name} uploads without playlist_registry.preflight"


def test_playlist_chokepoint_files_registry_layers():
    calls = _functions_calling(
        REPO / "gomoveshift/pipeline/drive_phases/youtube_uploader.py", "_file_registry_playlists"
    )
    assert "assign_video_to_resolved_playlist" in calls


def test_short_delivery_left_to_the_nightly_reconciler():
    """``youtube_short_delivery`` settles NOT_SENT permanently, so a refusal
    there would lose a reel; it files no playlist and the nightly run files it.
    If it ever starts filing playlists, it must preflight like the rest."""
    src = (REPO / "gomoveshift/publishing/youtube_short_delivery.py").read_text()
    assert "assign_video_to_resolved_playlist" not in src or "preflight" in src


def test_only_ensure_playlist_creates_or_renames():
    src = Path(reg.__file__).read_text()
    tree = ast.parse(src)
    writers = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            body = ast.unparse(node)
            if "playlists().insert" in body or "playlists().update" in body:
                writers.add(node.name)
    assert writers == {"ensure_playlist"}


def test_a_trip_name_that_already_says_road_trip_is_not_doubled():
    trip = reg.Trip(
        "ireland-2025-09", date(2025, 9, 1), date(2025, 9, 30), "Ireland Road Trip", "ireland"
    )
    assert reg.trip_title(trip) == "Ireland Road Trip – Sep 2025"
    lower = reg.Trip("rockies-2025", date(2025, 8, 1), date(2025, 8, 9), "Rockies road trip", None)
    assert reg.trip_title(lower) == "Rockies road trip – Aug 2025"


def test_a_live_journey_with_no_end_date_runs_for_its_journal_days(tmp_path):
    journeys = tmp_path / "content" / "journeys"
    journeys.mkdir(parents=True)
    (journeys / "ireland-2026-11.md").write_text(
        "---\ntitle: Ireland — November 2026\nlive_journal: true\nfinished: false\n"
        "trip:\n  start_date: '2026-11-16'\n  journal_days: 46\n---\nbody\n"
    )
    (trip,) = reg.load_trips(tmp_path)
    assert (trip.start, trip.end) == (date(2026, 11, 16), date(2026, 12, 31))
    assert reg.trip_title(trip) == "Ireland Road Trip – Nov–Dec 2026"


def test_a_finished_journey_with_no_end_date_is_still_skipped(tmp_path):
    journeys = tmp_path / "content" / "journeys"
    journeys.mkdir(parents=True)
    (journeys / "x.md").write_text(
        "---\ntitle: X\nlive_journal: true\nfinished: true\n"
        "trip:\n  start_date: '2026-11-16'\n  journal_days: 46\n---\nbody\n"
    )
    assert reg.load_trips(tmp_path) == []
