"""``journal-day --apply`` leaves the day's captions for the media bridge, and
``journal-captions pending --json`` lists them (gomoveshift/journal_day/captions_inbox.py)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from gomoveshift.journal_day import build, captions_inbox, site

TRIP, DAY = "a-trip", 7
URL = build.journal_url(TRIP, DAY)


def caps(**changes):
    doc = {
        "facebook": {
            "caption": "Short words\n\n#Tag",
            "first_comment": f"Day {DAY} in full: {URL}",
        },
        "instagram": {"caption": "Short words\n\nFull story at the link in our bio.\n\n#Tag"},
        "journal_url": URL,
        "place": {"country": "Somewhere"},
        "alts": {"01.jpg": "a photo"},
    }
    doc.update(changes)
    return doc


def test_drop_writes_one_entry_per_day_and_a_later_save_replaces_it(tmp_path):
    path = captions_inbox.drop(tmp_path, caps(), TRIP, DAY, URL)
    assert path == tmp_path / f"{TRIP}-day{DAY}.json"
    newer = caps(instagram={"caption": "Newer words"})
    captions_inbox.drop(tmp_path, newer, TRIP, DAY, URL)
    assert [p.name for p in tmp_path.iterdir()] == [path.name]  # No temporary left.
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc == {
        "schema": captions_inbox.SCHEMA,
        "trip": TRIP,
        "day": DAY,
        "journal_url": URL,
        "facebook": caps()["facebook"],
        "instagram": {"caption": "Newer words"},
    }


@pytest.mark.parametrize(
    "bad",
    [
        {"journal_url": build.journal_url(TRIP, DAY + 1)},
        {"facebook": {"caption": "", "first_comment": "x"}},
        {"facebook": {"caption": "x"}},
        {"instagram": {}},
    ],
)
def test_drop_refuses_captions_that_are_not_this_days(tmp_path, bad):
    with pytest.raises(ValueError):
        captions_inbox.drop(tmp_path, caps(**bad), TRIP, DAY, URL)
    assert list(tmp_path.iterdir()) == []


def test_pending_lists_good_entries_and_names_the_rest(tmp_path):
    captions_inbox.drop(tmp_path, caps(), TRIP, DAY, URL)
    (tmp_path / "junk.json").write_text("{}")
    (tmp_path / "b-trip-day3.json").write_text("not json")
    moved = json.loads((tmp_path / f"{TRIP}-day{DAY}.json").read_text())
    (tmp_path / f"{TRIP}-day{DAY + 1}.json").write_text(json.dumps(moved))  # Name and day differ.
    entries, skipped = captions_inbox.pending(tmp_path)
    assert [(e["trip"], e["day"]) for e in entries] == [(TRIP, DAY)]
    assert sorted(skipped) == sorted(["junk.json", "b-trip-day3.json", f"{TRIP}-day{DAY + 1}.json"])
    assert captions_inbox.pending(tmp_path / "none") == ([], [])


def test_the_pending_command_prints_the_inbox_as_json(tmp_path, monkeypatch, capsys):
    from gomoveshift.cli import _COMMAND_MAP
    from gomoveshift.cli.parser import _build_parser

    monkeypatch.setattr(captions_inbox, "inbox_dir", lambda: tmp_path)
    captions_inbox.drop(tmp_path, caps(), TRIP, DAY, URL)
    args = _build_parser().parse_args(["journal-captions", "pending", "--json"])
    assert _COMMAND_MAP["journal-captions"](args) == 0
    found = json.loads(capsys.readouterr().out)
    assert found["schema"] == captions_inbox.PENDING_SCHEMA and found["skipped"] == []
    assert found["days"][0]["facebook"]["first_comment"] == f"Day {DAY} in full: {URL}"
    assert list(tmp_path.iterdir()) == [tmp_path / f"{TRIP}-day{DAY}.json"]  # Read-only.
    args = _build_parser().parse_args(["journal-captions"])
    assert (args.action, args.json) == ("pending", False)


def _apply(tmp_path, monkeypatch, publish):
    from gomoveshift.cli.handlers import journal_day as jd
    from gomoveshift.cli.parser import _build_parser

    args = _build_parser().parse_args(
        ["journal-day", "p", "--notes", "n.txt", "--day", str(DAY), "--apply"]
    )
    args.trip, args.reel_video = TRIP, None
    out = tmp_path / "out"
    out.mkdir()
    (out / "captions.json").write_text(json.dumps(caps()))
    inbox = tmp_path / "inbox"
    monkeypatch.setattr(captions_inbox, "inbox_dir", lambda: inbox)
    monkeypatch.setattr(jd, "journal_secret", lambda: "k")
    monkeypatch.setattr(site, "publish", publish)
    result = SimpleNamespace(
        warnings=[], errors=[], picks=tmp_path / "picks", draft=None, picked=[]
    )
    return jd._report(build, site, args, out, result), inbox


def test_apply_hands_the_saved_days_captions_to_the_media_bridge(tmp_path, monkeypatch, capsys):
    code, inbox = _apply(
        tmp_path,
        monkeypatch,
        lambda *a, **kw: {"photos": 2, "draft": True, "site_has_drafts": True},
    )
    assert code == 0
    entries, _ = captions_inbox.pending(inbox)
    assert entries[0]["facebook"] == caps()["facebook"]
    assert "captions: handed to the media bridge" in capsys.readouterr().out


def test_a_save_the_site_refused_hands_nothing_over(tmp_path, monkeypatch):
    def refused(*a, **kw):
        raise site.JournalError("no")

    code, inbox = _apply(tmp_path, monkeypatch, refused)
    assert code == 3 and not inbox.exists()
