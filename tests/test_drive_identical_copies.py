"""Byte-identical same-name Drive copies count as one file; only differing copies refuse.

Drive's ``md5Checksum`` plus ``size`` decide. The oldest copy (``createdTime``, then
the smallest id) is used and the extras are logged at WARNING. A copy with no
``md5Checksum`` is never assumed identical. Fakes only; no network."""

from __future__ import annotations

import json
import logging
from datetime import date
from types import SimpleNamespace

import pytest

from gomoveshift import drive_names
from gomoveshift.journal_day import gpx_drive, photos_drive
from gomoveshift.pipeline.uploader import AmbiguousDriveNameError
from tests.test_drive_duplicate_names import (  # noqa: F401  (the autouse fixture)
    FakeDrive,
    _batch_uploader,
    _file,
    _no_credential_refresh,
    _uploader,
)

DATA = b"payload"  # 7 bytes
SUM = "a" * 32


def _copy(id_, md5=SUM, size="7", created="2026-12-01T10:00:00Z", name="short_01.mp4"):
    item = {"id": id_, "name": name, "parent": "F", "size": size, "createdTime": created}
    if md5 is not None:
        item["md5Checksum"] = md5
    return item


# --- the shared rule ------------------------------------------------------------


def test_collapse_keeps_the_oldest_then_the_smallest_id_and_warns(caplog):
    files = [
        _copy("z", created="2026-12-01T10:00:00Z"),
        _copy("b", created="2026-12-02T10:00:00Z"),
        _copy("a", created="2026-12-02T10:00:00Z"),
    ]
    with caplog.at_level(logging.WARNING, logger="gomoveshift.drive_names"):
        kept, extras = drive_names.collapse_identical(files, "Drive folder F")
    assert kept["id"] == "z" and [e["id"] for e in extras] == ["a", "b"]
    warned = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warned) == 1 and "short_01.mp4" in warned[0]
    assert "id a" in warned[0] and "id b" in warned[0]


def test_collapse_ties_on_time_go_to_the_smallest_id():
    kept, _ = drive_names.collapse_identical([_copy("b"), _copy("a")])
    assert kept["id"] == "a"


@pytest.mark.parametrize(
    "other",
    [_copy("b", md5="b" * 32), _copy("b", size="8"), _copy("b", md5=None)],
    ids=["different md5", "different size", "no md5"],
)
def test_collapse_refuses_copies_that_differ_or_have_no_md5(other):
    assert drive_names.collapse_identical([_copy("a"), other]) is None


def test_no_md5_on_either_copy_is_never_identical():
    assert drive_names.collapse_identical([_copy("a", md5=None), _copy("b", md5=None)]) is None


# --- the uploader's existing-copy lookup ---------------------------------------


def test_identical_copies_are_one_file_nothing_new_is_made(tmp_path, caplog):
    drive = FakeDrive([_copy("b"), _copy("a", created="2026-12-02T10:00:00Z")])
    with caplog.at_level(logging.WARNING):
        link = _uploader(tmp_path)._upload_file(
            drive, _file(tmp_path, "short_01.mp4", DATA), "F", False
        )
    assert "b" in link, "the oldest copy is the one reused"
    assert drive.created == [] and drive.updated == [], "no upload, no second copy"
    assert any("id a" in r.getMessage() for r in caplog.records if r.levelno == logging.WARNING)


def test_identical_copies_of_a_changed_local_file_update_only_the_kept_one(tmp_path):
    drive = FakeDrive([_copy("b"), _copy("a", created="2026-12-02T10:00:00Z")])
    _uploader(tmp_path)._upload_file(
        drive, _file(tmp_path, "short_01.mp4", b"longer data"), "F", False
    )
    assert drive.updated == ["b"] and drive.created == []


def test_copies_that_differ_are_refused_before_any_upload(tmp_path):
    drive = FakeDrive([_copy("a"), _copy("b", md5="b" * 32, size="3")])
    with pytest.raises(AmbiguousDriveNameError, match="short_01.mp4"):
        _uploader(tmp_path)._upload_file(drive, _file(tmp_path, "short_01.mp4", DATA), "F", False)
    assert drive.created == [] and drive.updated == []


def test_a_copy_without_an_md5_is_refused(tmp_path):
    drive = FakeDrive([_copy("a"), _copy("b", md5=None)])
    with pytest.raises(AmbiguousDriveNameError):
        _uploader(tmp_path)._upload_file(drive, _file(tmp_path, "short_01.mp4", DATA), "F", False)
    assert drive.created == [] and drive.updated == []


# --- the batch gate ---------------------------------------------------------------


def test_the_batch_gate_lets_identical_copies_through(tmp_path, monkeypatch):
    drive = FakeDrive([_copy("a"), _copy("b")])
    uploader, sent = _batch_uploader(tmp_path, drive, monkeypatch)
    uploader.upload_shorts_by_paths([str(_file(tmp_path, "short_01.mp4", DATA))], folder_id="F")
    assert sent == ["short_01.mp4"]


def test_the_batch_gate_refuses_differing_copies_before_any_upload(tmp_path, monkeypatch):
    drive = FakeDrive([_copy("a"), _copy("b", md5="b" * 32)])
    uploader, sent = _batch_uploader(tmp_path, drive, monkeypatch)
    with pytest.raises(AmbiguousDriveNameError, match="short_01.mp4"):
        uploader.upload_shorts_by_paths([str(_file(tmp_path, "short_01.mp4", DATA))], folder_id="F")
    assert sent == []


def test_the_batch_gate_refuses_a_copy_with_no_md5(tmp_path, monkeypatch):
    drive = FakeDrive([_copy("a"), _copy("b", md5=None)])
    uploader, sent = _batch_uploader(tmp_path, drive, monkeypatch)
    with pytest.raises(AmbiguousDriveNameError):
        uploader.upload_shorts_by_paths([str(_file(tmp_path, "short_01.mp4", DATA))], folder_id="F")
    assert sent == []


def test_the_gate_asks_drive_for_the_checksum_fields(tmp_path):
    seen = []
    drive = FakeDrive([_copy("a")])
    real = drive._list
    drive._list = lambda **kw: seen.append(kw.get("fields")) or real(**kw)
    _uploader(tmp_path)._refuse_ambiguous_names(drive, "F", ["short_01.mp4"])
    assert "md5Checksum" in seen[0] and "createdTime" in seen[0]


# --- journal-day reads (rclone listing entries) ---------------------------------


def _entry(name, id_, md5=SUM, size=1000, path=None, mod="2026-12-05T15:00:00Z"):
    entry = {"name": name, "path": path or name, "id": id_, "mod_time": mod, "size": size}
    if md5:
        entry["md5Checksum"] = md5
    return entry


class _PhotoDrive:
    def __init__(self, entries):
        self.entries, self.downloaded = entries, []

    def list_tree(self, suffixes, max_depth):
        return self.entries

    def download(self, file_id, dest_dir):
        self.downloaded.append(file_id)
        path = dest_dir / "x.jpg"
        path.write_bytes(b"jpg")
        return path


DAY = date(2026, 12, 5)


def test_identical_photo_copies_are_one_photo(tmp_path):
    drive = _PhotoDrive(
        [
            _entry(
                "20261205_092259.jpg",
                "id2",
                path="B/20261205_092259.jpg",
                mod="2026-12-05T16:00:00Z",
            ),
            _entry("20261205_092259.jpg", "id1", path="A/20261205_092259.jpg"),
        ]
    )
    paths, _ = photos_drive.fetch(drive, DAY, tmp_path / "photos")
    assert drive.downloaded == ["id1"] and len(paths) == 1


def test_differing_photo_copies_are_refused_before_a_read(tmp_path):
    from gomoveshift.publishing.day_reels import DriveReadError

    drive = _PhotoDrive(
        [_entry("20261205_092259.jpg", "id1"), _entry("20261205_092259.jpg", "id2", md5="c" * 32)]
    )
    with pytest.raises(DriveReadError, match="more than one file answers to the same name"):
        photos_drive.fetch(drive, DAY, tmp_path / "photos")
    assert drive.downloaded == []


def test_photo_copies_without_md5_are_refused(tmp_path):
    from gomoveshift.publishing.day_reels import DriveReadError

    drive = _PhotoDrive(
        [
            _entry("20261205_092259.jpg", "id1", md5=None),
            _entry("20261205_092259.jpg", "id2", md5=None),
        ]
    )
    with pytest.raises(DriveReadError):
        photos_drive.fetch(drive, DAY, tmp_path / "photos")
    assert drive.downloaded == []


class _GpxDrive:
    def __init__(self, entries):
        self.entries, self.downloaded = entries, []

    def list_tree(self, suffixes, max_depth):
        return self.entries

    def download(self, file_id, dest_dir):
        self.downloaded.append(file_id)
        path = dest_dir / "t.gpx"
        path.write_text("<gpx/>")
        return path


def test_identical_gpx_copies_are_one_file(tmp_path):
    drive = _GpxDrive(
        [
            _entry("20261205.gpx", "g2", path="B/20261205.gpx"),
            _entry("20261205.gpx", "g1", path="A/20261205.gpx"),
        ]
    )
    paths, _ = gpx_drive.fetch(drive, [DAY], tmp_path / "dl")
    assert drive.downloaded == ["g1"] and len(paths) == 1


def test_differing_gpx_copies_are_refused_before_a_read(tmp_path):
    from gomoveshift.publishing.day_reels import DriveReadError

    drive = _GpxDrive([_entry("20261205.gpx", "g1"), _entry("20261205.gpx", "g2", md5="d" * 32)])
    with pytest.raises(DriveReadError, match="more than one file answers to the same name"):
        gpx_drive.fetch(drive, [DAY], tmp_path / "dl")
    assert drive.downloaded == []


def test_rclone_listing_asks_for_and_carries_the_md5():
    from gomoveshift.publishing.day_reels import RcloneDrive

    seen = {}

    def runner(argv, env, **kw):
        seen["argv"] = argv
        listing = [
            {"Name": "a.jpg", "Path": "a.jpg", "ID": "1", "Size": 5, "IsDir": False,
             "Hashes": {"md5": SUM}},
            {"Name": "b.jpg", "Path": "b.jpg", "ID": "2", "Size": 5, "IsDir": False},
        ]  # fmt: skip
        return SimpleNamespace(returncode=0, stdout=json.dumps(listing), stderr="")

    drive = RcloneDrive(folder_id="1AbCdEfGhIjKlMn", token=json.dumps({"refresh_token": "t"}),
                        runner=runner)  # fmt: skip
    found = drive.list_tree((".jpg",), 3)
    assert "--hash" in seen["argv"]
    assert found[0]["md5Checksum"] == SUM and "md5Checksum" not in found[1]
