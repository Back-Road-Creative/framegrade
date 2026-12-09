"""The day's phone photos from Drive (``--photos-drive-folder``): full size, named by
capture time, the newest edit of each, and timed by the name when Drive kept no EXIF
time, so the GPX track places them."""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from gomoveshift.journal_day import photos as ph
from gomoveshift.journal_day import photos_drive as pd
from gomoveshift.journal_day import track as tk
from tests.test_journal_day import _scene

FIXTURE = Path(__file__).parent / "fixtures" / "gpx" / "20261205.gpx"
DAY = date(2026, 12, 5)


def _entry(name, path=None, mod="2026-12-05T15:20:44Z", size=1000, id_=None):
    return {"name": name, "path": path or name, "id": "id-" + name if id_ is None else id_, "mod_time": mod,
            "size": size}  # fmt: skip


def test_for_day_takes_the_days_names_the_newest_edit_of_each_in_capture_order():
    entries = [
        _entry("20261205_143414~2.jpg", "Day20Test/20261205_143414~2.jpg"),
        _entry("20261205_092259.jpg", "Day20Test/20261205_092259.jpg"),
        _entry("20261205_092259~2.jpg", "Day20Test/20261205_092259~2.jpg"),
        _entry("20261205_092259~3.jpg", "Other/20261205_092259~3.jpg"),
        _entry("20261204_180000.jpg"),  # the day before
        _entry("Day20-photo01-092259.jpg"),  # a renamed copy, not the phone's file
        _entry("20261205_100000.png"),  # not a photo the phone takes
        _entry("20261205_110000.jpg", id_=""),  # no id: cannot be read
    ]
    chosen = pd.for_day(entries, DAY)
    assert [e["path"] for e in chosen] == [
        "Other/20261205_092259~3.jpg",
        "Day20Test/20261205_143414~2.jpg",
    ]


class FakeDrive:
    def __init__(self, entries):
        self.entries, self.downloaded, self.listed = entries, [], []

    def list_tree(self, suffixes, max_depth):
        self.listed.append((tuple(suffixes), max_depth))
        return self.entries

    def download(self, file_id, dest_dir):
        self.downloaded.append(file_id)
        path = Path(dest_dir) / "copy.jpg"
        Image.fromarray(_scene(1)).save(path, "JPEG")
        return path


def test_fetch_copies_the_days_photos_under_their_own_names(tmp_path):
    drive = FakeDrive(
        [
            _entry("20261205_092259~2.jpg"),
            _entry("20261205_092259.jpg"),
            _entry("20261201_090000.jpg"),
        ]
    )
    paths, warnings = pd.fetch(drive, DAY, tmp_path / "photos")
    assert [p.name for p in paths] == ["20261205_092259~2.jpg"]
    assert drive.downloaded == ["id-20261205_092259~2.jpg"]
    assert [p.name for p in ph.list_photos(tmp_path / "photos")] == ["20261205_092259~2.jpg"]
    assert not [p for p in (tmp_path / "photos").iterdir() if p.is_dir()]
    assert warnings == [] and drive.listed == [(pd.SUFFIXES + pd.VIDEO_SUFFIXES, pd.MAX_DEPTH)]


def test_fetch_refuses_a_folder_that_already_holds_photos(tmp_path):
    folder = tmp_path / "photos"
    folder.mkdir()
    Image.fromarray(_scene(2)).save(folder / "01-site.jpg", "JPEG")
    with pytest.raises(ValueError, match="already holds photos"):
        pd.fetch(FakeDrive([_entry("20261205_092259.jpg")]), DAY, folder)


def test_fetch_leaves_out_an_oversized_file_and_says_when_none_is_there(tmp_path):
    drive = FakeDrive([_entry("20261205_092259.jpg", size=pd.MAX_BYTES + 1)])
    paths, warnings = pd.fetch(drive, DAY, tmp_path / "photos")
    assert paths == [] and drive.downloaded == []
    assert any("left out" in w for w in warnings) and any(
        "no photo named 20261205_*" in w for w in warnings
    )


def test_fetch_says_how_many_of_the_days_videos_were_left_out(tmp_path):
    drive = FakeDrive(
        [
            _entry("20261205_092259.jpg"),
            _entry("20261205_101010.mp4"),
            _entry("20261205_111111.MOV"),
            _entry("20261204_101010.mp4"),  # another day's video: not counted
        ]
    )
    paths, warnings = pd.fetch(drive, DAY, tmp_path / "photos")
    assert [p.name for p in paths] == ["20261205_092259.jpg"]
    assert drive.downloaded == ["id-20261205_092259.jpg"]
    assert [w for w in warnings if "video" in w] == [
        "photos on Drive: 2 video(s) from 2026-12-05 left out; this reel is photos only"
    ]


def test_fetch_names_how_many_photos_the_limits_leave_out(tmp_path, monkeypatch):
    monkeypatch.setattr(pd, "MAX_FILES", 2)
    drive = FakeDrive(
        [_entry(f"20261205_09000{i}.jpg") for i in range(4)]
        + [_entry("20261205_095959.jpg", size=pd.MAX_BYTES + 1)]
    )
    paths, warnings = pd.fetch(drive, DAY, tmp_path / "photos")
    assert len(paths) == 2  # 5 named: the first 2 read, 3 cut
    assert any("3 left out" in w and "only the first 2" in w for w in warnings)


def test_fetch_counts_the_oversized_photos(tmp_path):
    drive = FakeDrive(
        [
            _entry("20261205_092259.jpg"),
            _entry("20261205_092300.jpg", size=pd.MAX_BYTES + 1),
            _entry("20261205_092301.jpg", size=pd.MAX_BYTES + 1),
        ]
    )
    paths, warnings = pd.fetch(drive, DAY, tmp_path / "photos")
    assert len(paths) == 1
    assert any("2 photo(s) over 80 MB left out" in w for w in warnings)


def test_rclone_drive_lists_the_tree_read_only():
    from gomoveshift.publishing.day_reels import RcloneDrive

    seen = {}

    def runner(argv, env, **kw):
        seen["argv"], seen["scope"] = argv, env["RCLONE_CONFIG_GMSDAYREELS_SCOPE"]
        listing = [
            {"Name": "20261205_092259~2.jpg", "Path": "Day20Test/20261205_092259~2.jpg",
             "ID": "1abc", "ModTime": "2026-12-05T15:20:44Z", "Size": 9330059, "IsDir": False},
            {"Name": "notes.txt", "Path": "notes.txt", "ID": "2", "IsDir": False},
            {"Name": "Day20Test", "Path": "Day20Test", "IsDir": True},
        ]  # fmt: skip
        return SimpleNamespace(returncode=0, stdout=json.dumps(listing), stderr="")

    drive = RcloneDrive(folder_id="1AbCdEfGhIjKlMn", token=json.dumps({"refresh_token": "t"}),
                        runner=runner)  # fmt: skip
    assert drive.list_tree((".jpg",), 3) == [
        {"name": "20261205_092259~2.jpg", "path": "Day20Test/20261205_092259~2.jpg",
         "id": "1abc", "mod_time": "2026-12-05T15:20:44Z", "size": 9330059}
    ]  # fmt: skip
    argv = seen["argv"]
    assert argv[1] == "lsjson" and "-R" in argv and argv[argv.index("--max-depth") + 1] == "3"
    assert seen["scope"] == "drive.readonly"


def test_a_photo_without_exif_time_is_timed_by_its_name_and_placed_by_the_track(tmp_path):
    path = tmp_path / "20261205_103000~2.jpg"
    Image.fromarray(_scene(3)).save(path, "JPEG")  # no EXIF at all, as a stripped copy
    assert ph.read_capture_time(path) == datetime(2026, 12, 5, 10, 30)
    photo = ph.measure(path)
    assert photo.taken == datetime(2026, 12, 5, 10, 30) and photo.taken_from_name
    ph.capture_order([photo])
    assert photo.time_source == ph.TIME_NAME
    utc, _ = tk.photo_utc(photo, tk.zone_named("Europe/Dublin"))
    assert utc == datetime(2026, 12, 5, 10, 30, tzinfo=timezone.utc)
    track, _ = tk.load_track([FIXTURE])
    assert track.match(utc) is not None


@pytest.mark.parametrize(
    "name", ["IMG_1234.jpg", "20261305_103000.jpg", "20261205_103000_x.jpg", "x20261205_103000.jpg"]
)
def test_other_names_give_no_time(name):
    assert ph.time_from_name(Path(name)) is None


def test_the_exif_time_wins_over_the_name(tmp_path):
    path = tmp_path / "20261205_103000.jpg"
    exif = Image.Exif()
    exif.get_ifd(0x8769)[36867] = "2026:12:05 09:00:00"
    Image.fromarray(_scene(4)).save(path, "JPEG", exif=exif)
    photo = ph.measure(path)
    assert photo.taken == datetime(2026, 12, 5, 9, 0) and not photo.taken_from_name


def test_cli_needs_both_flags_and_an_empty_folder(tmp_path, monkeypatch):
    from gomoveshift.cli.handlers import journal_day as jd

    args = SimpleNamespace(
        photos=str(tmp_path / "p"), photos_drive_folder=None, photos_date="2026-12-05"
    )
    with pytest.raises(ValueError, match="needs --photos-drive-folder"):
        jd._photos_from_drive(args)
    args = SimpleNamespace(
        photos=str(tmp_path / "p"), photos_drive_folder="1AbCdEfGhIjKlMn", photos_date=None
    )
    with pytest.raises(ValueError, match="needs --photos-date"):
        jd._photos_from_drive(args)
    args.photos_date = "5 Dec"
    with pytest.raises(ValueError, match="not a YYYY-MM-DD"):
        jd._photos_from_drive(args)
    args.photos_date = "2026-12-05"
    drive = FakeDrive([_entry("20261205_092259.jpg")])
    monkeypatch.setattr(jd, "_readonly_drive", lambda *a: drive)
    jd._photos_from_drive(args)
    assert [p.name for p in ph.list_photos(tmp_path / "p")] == ["20261205_092259.jpg"]
    with pytest.raises(ValueError, match="already holds photos"):
        jd._photos_from_drive(args)
    empty = SimpleNamespace(photos=str(tmp_path / "q"), photos_drive_folder="1AbCdEfGhIjKlMn",
                            photos_date="2026-12-05")  # fmt: skip
    monkeypatch.setattr(jd, "_readonly_drive", lambda *a: FakeDrive([]))
    with pytest.raises(ValueError, match="none for 2026-12-05"):
        jd._photos_from_drive(empty)


def test_no_flags_do_nothing(tmp_path):
    from gomoveshift.cli.handlers import journal_day as jd

    jd._photos_from_drive(
        SimpleNamespace(photos=str(tmp_path), photos_drive_folder=None, photos_date=None)
    )


class TreeDrive:
    def __init__(self, files):
        self.files, self.downloaded = files, []

    def list_tree(self, suffixes, max_depth):
        return [
            {"name": Path(path).name, "path": path, "id": path, "mod_time": mod, "size": len(text)}
            for path, (mod, text) in sorted(self.files.items())
            if path.lower().endswith(tuple(suffixes))
        ]

    def download(self, file_id, dest_dir):
        self.downloaded.append(file_id)
        path = Path(dest_dir) / "x.gpx"
        path.write_text(self.files[file_id][1])
        return path


def test_gpx_from_a_trip_folder_tree_by_id(tmp_path):
    from gomoveshift.journal_day import gpx_drive

    text = FIXTURE.read_text()
    drive = TreeDrive(
        {
            "Day20Test/20261205-125319 - Track2.gpx": ("2026-12-05T15:15:37Z", text),
            "Day17/20261202-090000 - Track1.gpx": ("2026-12-02T12:00:00Z", text),
        }
    )
    paths, warnings = gpx_drive.fetch(drive, [DAY], tmp_path / "gpx")
    assert [p.name for p in paths] == ["20261205-125319 - Track2.gpx"]
    assert drive.downloaded == ["Day20Test/20261205-125319 - Track2.gpx"]
    assert not [p for p in (tmp_path / "gpx").iterdir() if p.is_dir()]


def test_gpx_one_name_in_two_tree_folders_is_refused_before_any_read(tmp_path):
    from gomoveshift.journal_day import gpx_drive
    from gomoveshift.publishing.day_reels import DriveReadError

    text = FIXTURE.read_text()
    drive = TreeDrive(
        {
            "Day20Test/20261205-125319 - Track2.gpx": ("2026-12-05T15:15:37Z", text),
            "Day20Test/again/20261205-125319 - Track2.gpx": ("2026-12-05T15:15:37Z", text),
            "Day17/20261202-090000 - Track1.gpx": ("2026-12-02T12:00:00Z", text),
        }
    )
    old = tmp_path / "gpx" / "old.gpx"
    old.parent.mkdir()
    old.write_text(text)
    with pytest.raises(DriveReadError) as refused:
        gpx_drive.fetch(drive, [DAY], tmp_path / "gpx")
    assert "Day20Test/20261205-125319 - Track2.gpx" in str(refused.value)
    assert "Day20Test/again/20261205-125319 - Track2.gpx" in str(refused.value)
    assert drive.downloaded == []
    assert old.exists()


def test_day_photo_one_name_in_two_tree_folders_is_refused_before_any_read(tmp_path):
    from gomoveshift.publishing.day_reels import DriveReadError

    drive = TreeDrive(
        {
            "Day20/20261205_101010.jpg": ("2026-12-05T10:10:10Z", "a"),
            "Day20/copy/20261205_101010.JPG": ("2026-12-05T10:10:11Z", "b"),
            "Day20/20261205_111111.jpg": ("2026-12-05T11:11:11Z", "c"),
            "Day19/20261204_090000.jpg": ("2026-12-04T09:00:00Z", "d"),
        }
    )
    with pytest.raises(DriveReadError) as refused:
        pd.fetch(drive, DAY, tmp_path / "photos")
    assert "Day20/20261205_101010.jpg" in str(refused.value)
    assert "Day20/copy/20261205_101010.JPG" in str(refused.value)
    assert drive.downloaded == []


def test_day_photo_edits_are_distinct_names_and_another_days_copy_is_not_the_days():
    entries = [
        {
            "name": "20261205_101010.jpg",
            "path": "a/20261205_101010.jpg",
            "id": "1",
            "mod_time": "1",
            "size": 1,
        },
        {
            "name": "20261205_101010~2.jpg",
            "path": "a/20261205_101010~2.jpg",
            "id": "2",
            "mod_time": "2",
            "size": 1,
        },
        {
            "name": "20261204_090000.jpg",
            "path": "b/20261204_090000.jpg",
            "id": "3",
            "mod_time": "3",
            "size": 1,
        },
        {
            "name": "20261204_090000.jpg",
            "path": "c/20261204_090000.jpg",
            "id": "4",
            "mod_time": "4",
            "size": 1,
        },
    ]

    assert [e["id"] for e in pd.for_day(entries, DAY)] == ["2"]
