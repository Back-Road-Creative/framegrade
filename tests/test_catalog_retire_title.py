"""``gomoveshift catalog-retire-title``: a title YouTube proves gone stops blocking reuse.

2026-12-01: a deleted video's title stayed in ``events.jsonl`` (the analytics ledger the
duplicate-title gates read), so the same title could never be reused. The retire command
looks the id up BY ID through ``fetch_catalog`` and records a ``video_gone`` event only when
the id was checked and the catalog did not return it; the ledger read then drops that id's
titles. Synthetic ids.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from gomoveshift.cli.handlers import catalog_fetch as h
from gomoveshift.cli.parser import _build_parser
from gomoveshift.pipeline import longform_metadata as lm

GONE, LIVE, OTHER = "goneVid0001", "liveVid0002", "otherVid003"
TITLE = "Ireland (Sep 16, 2025) in 4K"


class _Req:
    def __init__(self, payload):
        self.payload = payload

    def execute(self):
        return self.payload


class _Svc:
    """YouTube answers only for ids in ``live``; an id it does not know is simply absent."""

    def __init__(self, live=()):
        self.live, self.asked = set(live), []

    def videos(self):
        return self

    def list(self, *, part, id, maxResults):  # noqa: N803 -- mirrors the API kwarg
        ids = id.split(",")
        self.asked.append(ids)
        items = [
            {
                "id": i,
                "snippet": {"title": TITLE, "publishedAt": "2025-01-01T00:00:00Z"},
                "contentDetails": {"duration": "PT1M"},
                "status": {"privacyStatus": "public"},
            }
            for i in ids
            if i in self.live
        ]
        return _Req({"items": items})


def _ledger():
    return lm.DEFAULT_SEO_STORAGE / "gomoveshift" / "events.jsonl"


def _write(rows):
    path = _ledger()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(r.to_jsonl() + "\n" for r in rows), encoding="utf-8")


def _title_event(vid, title, n=[0]):  # noqa: B006 -- a counter for unique event ids
    from seo_manager.core.events import EventType, SEOEvent

    n[0] += 1
    data = {"title": title, **({"video_id": vid} if vid else {})}
    return SEOEvent(
        event_id=f"t{n[0]}",
        event_type=EventType.PERFORMANCE_UPDATED,
        site_id="gomoveshift",
        content_id=vid or "no-video-id",
        timestamp="2026-12-01T00:00:00",
        data=data,
    )


def _run(monkeypatch, svc, *argv):
    monkeypatch.setattr(h, "_build_readonly_youtube_service", lambda: svc)
    args = _build_parser().parse_args(["catalog-retire-title", *argv])
    return h.cmd_catalog_retire_title(args, SimpleNamespace())


def _gone_events():
    return [
        e
        for e in map(json.loads, _ledger().read_text().splitlines())
        if (e.get("data") or {}).get("type") == "video_gone"
    ]


@pytest.fixture(autouse=True)
def _ledger_rows():
    _write(
        [_title_event(GONE, TITLE), _title_event(GONE, "Old title"), _title_event(OTHER, "Keep")]
    )


def test_gone_id_dry_run_prints_and_records_nothing(monkeypatch, capsys):
    before = _ledger().read_text()
    rc = _run(monkeypatch, _Svc(), "--video-id", GONE, "--authorized-by", "JP 2026-12-01")
    assert rc == 0
    assert _ledger().read_text() == before
    out = capsys.readouterr().out
    assert GONE in out and TITLE in out and "dry run" in out.lower()


def test_gone_id_with_apply_appends_one_video_gone_event(monkeypatch):
    svc = _Svc()
    rc = _run(monkeypatch, svc, "--video-id", GONE, "--authorized-by", "JP 2026-12-01", "--apply")
    assert rc == 0
    assert svc.asked == [[GONE]]  # looked up by id, never enumerated
    (event,) = _gone_events()
    data = event["data"]
    assert data["video_id"] == GONE
    assert sorted(data["titles"]) == sorted([TITLE, "Old title"])
    assert data["authorized_by"] == "JP 2026-12-01"
    assert data["checked_at"].endswith("+00:00") or data["checked_at"].endswith("Z")
    assert event["content_id"] == GONE


def test_the_event_is_a_valid_store_line_not_a_quarantined_one():
    from seo_manager.storage.event_store import SEOEventStore

    lm.record_video_gone(GONE, [TITLE], "JP", "2026-12-01T00:00:00+00:00")
    store = SEOEventStore(lm.DEFAULT_SEO_STORAGE / "gomoveshift")
    kinds = [e.data.get("type") for e in store.get_by_content_id("gomoveshift", GONE)]
    assert "video_gone" in kinds  # a line the store keeps, not one it quarantines
    assert len(_gone_events()) == 1


def test_still_live_id_is_refused_and_nothing_is_recorded(monkeypatch, capsys):
    before = _ledger().read_text()
    rc = _run(
        monkeypatch, _Svc(live=[LIVE]), "--video-id", LIVE, "--authorized-by", "JP", "--apply"
    )
    assert rc != 0
    assert _ledger().read_text() == before
    assert "still" in capsys.readouterr().err.lower()


def test_an_id_the_catalog_did_not_check_is_refused(monkeypatch, capsys):
    before = _ledger().read_text()
    monkeypatch.setattr(h, "fetch_catalog", lambda *a, **k: {"videos": {}, "checked_ids": []})
    rc = _run(monkeypatch, _Svc(), "--video-id", GONE, "--authorized-by", "JP", "--apply")
    assert rc != 0
    assert _ledger().read_text() == before
    assert "not checked" in capsys.readouterr().err.lower()


def test_authorized_by_is_required():
    with pytest.raises(SystemExit):
        _build_parser().parse_args(["catalog-retire-title", "--video-id", GONE])


def test_ledger_read_drops_only_the_retired_ids_titles():
    assert lm.read_published_titles()[0] == {TITLE, "Old title", "Keep"}
    lm.record_video_gone(GONE, [TITLE, "Old title"], "JP", "2026-12-01T00:00:00+00:00")
    titles, status = lm.read_published_titles()
    assert status == lm.LEDGER_OK
    assert titles == {"Keep"}


def test_a_title_event_with_no_video_id_is_unaffected():
    with _ledger().open("a", encoding="utf-8") as fh:
        fh.write(_title_event(None, TITLE).to_jsonl() + "\n")
    lm.record_video_gone(GONE, [TITLE], "JP", "2026-12-01T00:00:00+00:00")
    assert TITLE in lm.read_published_titles()[0]


def test_known_channel_titles_does_not_readd_the_retired_title():
    snapshot = lm.DEFAULT_SEO_STORAGE / "live_catalog.latest.json"
    snapshot.write_text(
        json.dumps({"videos": {GONE: {"title": TITLE}, LIVE: {"title": "Alive"}}}),
        encoding="utf-8",
    )
    assert TITLE in lm.known_channel_titles()
    lm.record_video_gone(GONE, [TITLE, "Old title"], "JP", "2026-12-01T00:00:00+00:00")
    known = lm.known_channel_titles()
    assert TITLE not in known and "Old title" not in known
    assert {"Alive", "Keep"} <= known
