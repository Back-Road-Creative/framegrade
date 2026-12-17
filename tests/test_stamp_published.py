"""Tests for the YouTube publish-date stamp pass (sync-site --journeys)."""

from __future__ import annotations

import textwrap

from gomoveshift.pipeline.journal_publisher import journey_lock
from gomoveshift.pipeline.site_sync.stamp_published import stamp_published

_JOURNEY = textwrap.dedent(
    """\
    ---
    title: "Trip — odd   spacing"
    tags: []
    days:
    - day_number: 1
      date: '2026-02-20'
      videos:
      - youtube_id: pubvid
        title: Public One
        duration: '13:22'
        publish_at: '2026-04-29T15:00:26Z'
      - youtube_id: privvid
        title: Private One
        duration: '9:18'
      - youtube_id: gonevid
        title: Missing One
        duration: '1:00'
      - youtube_id: donevid
        title: Already Stamped
        duration: '2:00'
        published: '2020-01-01T00:00:00Z'
    video_count: 4
    ---
    Body   text.
    """
)

_SCENIC = textwrap.dedent(
    """\
    ---
    title: "Scenic"
    date: 2026-05-01
    scenic_drive:
      start_location: "A, NC"
      youtube_id: "scenvid"
      distance_miles: 35
    ---
    Body.
    """
)

_MANIFEST = {
    "videos": [
        {"id": "pubvid", "privacy_status": "public", "published_at": "2026-04-29T15:00:26Z"},
        {"id": "privvid", "privacy_status": "private", "published_at": "2026-05-01T00:00:00Z"},
        {"id": "donevid", "privacy_status": "public", "published_at": "2026-06-01T00:00:00Z"},
        {"id": "scenvid", "privacy_status": "public", "published_at": "2026-03-02T12:00:00Z"},
    ]
}


def _site(tmp_path, journey=_JOURNEY, scenic=_SCENIC):
    (tmp_path / "content" / "journeys" / "archive").mkdir(parents=True)
    j = tmp_path / "content" / "journeys" / "trip.md"
    j.write_text(journey)
    a = tmp_path / "content" / "journeys" / "archive" / "old.md"
    a.write_text(journey.replace("pubvid", "pubvid2"))
    s = tmp_path / "content" / "scenic-drive.md"
    s.write_text(scenic)
    (tmp_path / "content" / "_index.md").write_text("---\ntitle: x\n---\n")
    return j, s


def test_stamps_public_only_and_never_overwrites(tmp_path):
    j, _ = _site(tmp_path)
    res = stamp_published(_MANIFEST, tmp_path, apply=True)
    text = j.read_text()
    assert "published: '2026-04-29T15:00:26Z'" in text
    assert text.count("published:") == 2  # pubvid stamped + donevid untouched
    assert "published: '2020-01-01T00:00:00Z'" in text
    assert "2026-06-01" not in text
    assert ("journeys/trip.md", "privvid") in res.skipped_non_public
    assert ("journeys/trip.md", "gonevid") in res.unknown
    assert ("journeys/trip.md", "donevid") not in res.stamped
    # archive pages are covered; pubvid2 is unknown to the manifest
    assert ("journeys/archive/old.md", "pubvid2") in res.unknown


def test_journey_other_bytes_unchanged(tmp_path):
    j, _ = _site(tmp_path)
    stamp_published(_MANIFEST, tmp_path, apply=True)
    stamped = [ln for ln in j.read_text().splitlines(keepends=True) if "published: '2026-04" in ln]
    assert stamped == ["    published: '2026-04-29T15:00:26Z'\n"]
    assert j.read_text().replace(stamped[0], "") == _JOURNEY


def test_scenic_drive_minimal_edit(tmp_path):
    _, s = _site(tmp_path)
    res = stamp_published(_MANIFEST, tmp_path, apply=True)
    new = "  published: '2026-03-02T12:00:00Z'\n"
    assert s.read_text() == _SCENIC.replace(
        '  youtube_id: "scenvid"\n', '  youtube_id: "scenvid"\n' + new
    )
    assert ("scenic-drive.md", "scenvid") in res.stamped
    again = stamp_published(_MANIFEST, tmp_path, apply=True)
    assert again.stamped == []


def test_scenic_existing_published_before_id_not_overwritten(tmp_path):
    scenic = _SCENIC.replace(
        '  youtube_id: "scenvid"\n', "  published: 'x'\n  youtube_id: \"scenvid\"\n"
    )
    _, s = _site(tmp_path, scenic=scenic)
    stamp_published(_MANIFEST, tmp_path, apply=True)
    assert s.read_text() == scenic


def test_crlf_preserved(tmp_path):
    _, s = _site(tmp_path)
    s.write_bytes(_SCENIC.replace("\n", "\r\n").encode())
    stamp_published(_MANIFEST, tmp_path, apply=True)
    assert b"  published: '2026-03-02T12:00:00Z'\r\n" in s.read_bytes()
    assert b"\r\n" in s.read_bytes() and s.read_bytes().count(b"\n") == s.read_bytes().count(
        b"\r\n"
    )


def test_dry_run_writes_nothing(tmp_path):
    j, s = _site(tmp_path)
    res = stamp_published(_MANIFEST, tmp_path, apply=False)
    assert j.read_text() == _JOURNEY and s.read_text() == _SCENIC
    assert len(res.stamped) == 2


def test_busy_lock_skipped_with_warning(tmp_path):
    j, s = _site(tmp_path)
    with journey_lock(j, skip_if_busy=True) as held:
        assert held
        res = stamp_published(_MANIFEST, tmp_path, apply=True)
    assert j.read_text() == _JOURNEY
    assert any("trip.md" in w and "lock" in w for w in res.warnings)
    assert "published: '2026-03-02" in s.read_text()  # other pages still stamped


def test_missing_content_dir_is_noop(tmp_path):
    res = stamp_published(_MANIFEST, tmp_path, apply=True)
    assert res.stamped == [] and res.warnings == []
