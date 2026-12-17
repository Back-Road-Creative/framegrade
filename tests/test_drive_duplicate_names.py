"""No step picks one of several same-named Drive files by chance.

Drive lets two files in one folder share a name. Every step that finds a Drive file
by its name must refuse the item when more than one file answers to that name (the
same name, a case variant, or for requests a Drive ``"name (1)"`` copy): nothing is
uploaded, read or rendered for it, and one message names the clash. These tests fail
if a picker takes the first (or last) of several matches, or a duplicate gets through.
Fakes only; no network."""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from gomoveshift import drive_names
from gomoveshift.pipeline import uploader as up
from gomoveshift.pipeline.uploader import (
    AmbiguousDriveNameError,
    DriveUploadError,
    PipelineUploader,
    _escape_drive_query_value,
)

PACKAGE = Path(up.__file__).resolve().parents[1]

# --- the shared rule ------------------------------------------------------------


def test_case_and_unicode_variants_are_one_name():
    assert drive_names.ambiguous(["01.jpg", "01.JPG", "02.jpg"]) == [["01.JPG", "01.jpg"]]
    assert drive_names.ambiguous(["Café.jpg", "Café.jpg"]) != []


def test_the_same_exact_name_twice_is_a_clash():
    assert drive_names.ambiguous(["post.txt", "post.txt"]) == [["post.txt", "post.txt"]]


def test_drive_copies_count_only_where_asked():
    names = ["x.json", "x (1).json", "y (2)", "y"]
    assert drive_names.ambiguous(names) == []
    assert drive_names.ambiguous(names, copies=True) == [["x (1).json", "x.json"], ["y", "y (2)"]]


def test_distinct_names_pass():
    assert drive_names.ambiguous(["01.jpg", "02.jpg", "01.jpeg", "a (b).jpg"], copies=True) == []


def test_the_refusal_names_every_clash():
    text = drive_names.refusal("Day 3", [["a.jpg", "A.jpg"], ["b.txt", "b.txt"]])
    assert "a.jpg / A.jpg" in text and "b.txt / b.txt" in text and "nothing was picked" in text


# --- the Drive uploader ---------------------------------------------------------


def _uploader(tmp_path):
    creds, token = tmp_path / "credentials.json", tmp_path / "token.json"
    creds.write_text('{"installed":{}}')
    token.write_text("{}")
    return PipelineUploader(credentials_path=creds, token_path=token)


@pytest.fixture(autouse=True)
def _no_credential_refresh(monkeypatch):
    monkeypatch.setattr(PipelineUploader, "_refresh_credentials_if_needed", lambda self: None)


class _Exec:
    def __init__(self, result=None, exc=None):
        self._result, self._exc = result, exc

    def execute(self):
        if self._exc is not None:
            raise self._exc
        return self._result


class _Chunk:
    def __init__(self, file_id):
        self._file_id = file_id

    def next_chunk(self):
        return None, {"id": self._file_id}


class FakeDrive:
    """Drive's ``files()`` over a list of items, duplicates allowed (as Drive allows).

    Answers the uploader's two query shapes: one name in a folder, and a whole
    folder (paged, ``page`` items at a time)."""

    def __init__(self, items=(), *, page=1000, list_error=None):
        self.items = [dict(i) for i in items]  # {"id", "name", "parent", "size"?, "folder"?}
        self.page = page
        self.list_error = list_error
        self.created, self.updated, self.lists = [], [], []

    def files(self):
        return SimpleNamespace(list=self._list, create=self._create, update=self._update)

    def permissions(self):
        return SimpleNamespace(create=lambda **kw: _Exec({"id": "perm"}))

    def _list(self, q=None, fields=None, spaces=None, pageSize=None, pageToken=None):  # noqa: N803
        self.lists.append(q)
        if self.list_error is not None:
            return _Exec(exc=self.list_error)
        matches = []
        for item in self.items:
            folder = item.get("folder", False)
            name_q = f"name='{_escape_drive_query_value(item['name'])}' "
            one = f"{name_q}and '{item['parent']}' in parents and trashed=false"
            folder_q = (
                f"name='{item['name']}' and mimeType='application/vnd.google-apps.folder' "
                f"and trashed=false and '{item['parent']}' in parents"
            )
            whole = f"'{item['parent']}' in parents and trashed=false"
            if (q == one and not folder) or (q == folder_q and folder) or q == whole:
                matches.append(
                    {
                        k: v
                        for k, v in item.items()
                        if k in ("id", "name", "size", "md5Checksum", "createdTime")
                    }
                )
        if pageSize is None:
            return _Exec({"files": matches})
        start = int(pageToken or 0)
        body = {"files": matches[start : start + self.page]}
        if start + self.page < len(matches):
            body["nextPageToken"] = str(start + self.page)
        return _Exec(body)

    def _create(self, body=None, media_body=None, fields=None):
        self.created.append(body)
        if "mimeType" in body:
            return _Exec({"id": "newfolder"})
        return _Chunk("new")

    def _update(self, fileId=None, media_body=None, fields=None):  # noqa: N803
        self.updated.append(fileId)
        return _Chunk(fileId)


def _file(tmp_path, name, data=b"payload"):
    path = tmp_path / "local" / name
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(data)
    return path


def test_two_same_named_files_are_never_reused_or_updated(tmp_path):
    drive = FakeDrive(
        [
            {"id": "a", "name": "short_01.mp4", "parent": "F", "size": "7"},
            {"id": "b", "name": "short_01.mp4", "parent": "F", "size": "3"},
        ]
    )
    with pytest.raises(AmbiguousDriveNameError, match="short_01.mp4"):
        _uploader(tmp_path)._upload_file(drive, _file(tmp_path, "short_01.mp4"), "F", False)
    assert drive.created == [] and drive.updated == [], "the first match must not be taken"


def test_one_same_named_file_is_still_reused(tmp_path):
    drive = FakeDrive([{"id": "a", "name": "short_01.mp4", "parent": "F", "size": "7"}])
    link = _uploader(tmp_path)._upload_file(drive, _file(tmp_path, "short_01.mp4"), "F", False)
    assert "a" in link and drive.created == [] and drive.updated == []


def test_a_failed_lookup_uploads_nothing(tmp_path):
    drive = FakeDrive(list_error=RuntimeError("Drive down"))
    with pytest.raises(DriveUploadError, match="no second copy"):
        _uploader(tmp_path)._upload_file(drive, _file(tmp_path, "short_01.mp4"), "F", False)
    assert drive.created == [], "a create beside a file the lookup missed makes a duplicate"


def test_two_same_named_folders_are_never_picked(tmp_path):
    drive = FakeDrive(
        [
            {"id": "f1", "name": "Shorts", "parent": "P", "folder": True},
            {"id": "f2", "name": "Shorts", "parent": "P", "folder": True},
        ]
    )
    with pytest.raises(AmbiguousDriveNameError, match="Shorts"):
        _uploader(tmp_path)._find_or_create_folder(drive, "Shorts", "P")
    assert drive.created == []


def test_one_folder_is_still_found(tmp_path):
    drive = FakeDrive([{"id": "f1", "name": "Shorts", "parent": "P", "folder": True}])
    assert _uploader(tmp_path)._find_or_create_folder(drive, "Shorts", "P") == "f1"


def _batch_uploader(tmp_path, drive, monkeypatch):
    uploader = _uploader(tmp_path)
    sent = []
    monkeypatch.setattr(uploader, "_build_drive_service", lambda: drive)
    monkeypatch.setattr(uploader, "_get_client", lambda: drive)
    monkeypatch.setattr(uploader, "_get_or_create_folder_path", lambda d, path: "F")
    monkeypatch.setattr(
        uploader, "_upload_file", lambda d, path, folder, share=True: sent.append(path.name) or "L"
    )
    uploader._creds = None
    return uploader, sent


CASE_CLASH = [
    {"id": "a", "name": "short_01.mp4", "parent": "F"},
    {"id": "b", "name": "SHORT_01.mp4", "parent": "F"},
]


def test_a_shorts_folder_with_a_case_variant_uploads_nothing(tmp_path, monkeypatch):
    shorts = tmp_path / "shorts"
    shorts.mkdir()
    for name in ("short_01.mp4", "short_02.mp4"):
        (shorts / name).write_bytes(b"x")
    uploader, sent = _batch_uploader(tmp_path, FakeDrive(CASE_CLASH), monkeypatch)
    with pytest.raises(AmbiguousDriveNameError, match="SHORT_01.mp4 / short_01.mp4"):
        uploader.upload_shorts_from_dir(str(shorts), project_name="t", max_workers=1)
    assert sent == [], "no partial batch: the clean short_02 must not go either"


def test_two_local_files_one_drive_name_upload_nothing(tmp_path, monkeypatch):
    first = _file(tmp_path, "a.mp4")
    other = tmp_path / "other" / "A.mp4"
    other.parent.mkdir()
    other.write_bytes(b"x")
    uploader, sent = _batch_uploader(tmp_path, FakeDrive(), monkeypatch)
    with pytest.raises(AmbiguousDriveNameError, match="A.mp4 / a.mp4"):
        uploader.upload_shorts_by_paths([str(first), str(other)], folder_id="F")
    assert sent == []


def test_photos_and_single_files_are_gated_too(tmp_path, monkeypatch):
    drive = FakeDrive(CASE_CLASH)
    uploader, sent = _batch_uploader(tmp_path, drive, monkeypatch)
    photo = _file(tmp_path, "short_01.mp4")
    with pytest.raises(AmbiguousDriveNameError):
        uploader.upload_photos([str(photo)], manifest_path=str(tmp_path / "m.json"))
    with pytest.raises(AmbiguousDriveNameError):
        uploader.upload_single_file(str(photo))
    assert sent == []


def test_a_clash_on_a_later_page_is_still_found(tmp_path, monkeypatch):
    items = [{"id": f"i{n}", "name": f"other_{n}.mp4", "parent": "F"} for n in range(5)]
    items += CASE_CLASH
    drive = FakeDrive(items, page=2)
    uploader, sent = _batch_uploader(tmp_path, drive, monkeypatch)
    with pytest.raises(AmbiguousDriveNameError):
        uploader.upload_shorts_by_paths([str(_file(tmp_path, "short_01.mp4"))], folder_id="F")
    assert sent == [] and len(drive.lists) == 4


def test_an_unreadable_listing_uploads_nothing(tmp_path, monkeypatch):
    uploader, sent = _batch_uploader(tmp_path, MagicMock(), monkeypatch)
    with pytest.raises(DriveUploadError, match="could not be read"):
        uploader.upload_shorts_by_paths([str(_file(tmp_path, "a.mp4"))], folder_id="F")
    assert sent == []


def test_a_clean_folder_uploads_every_file(tmp_path, monkeypatch):
    drive = FakeDrive([{"id": "a", "name": "short_01.mp4", "parent": "F"}])
    uploader, sent = _batch_uploader(tmp_path, drive, monkeypatch)
    paths = [str(_file(tmp_path, n)) for n in ("short_01.mp4", "short_02.mp4")]
    assert uploader.upload_shorts_by_paths(paths, folder_id="F") == ["L", "L"]
    assert sent == ["short_01.mp4", "short_02.mp4"]


# --- every Drive name lookup in the package is a gated one ----------------------

#: The only functions allowed to list Drive files by name or folder: each refuses a
#: name more than one file answers to (tests above). A new lookup must join them,
#: gated and tested, or this test fails.
GATED_DRIVE_LISTS = {
    ("pipeline/uploader.py", "_find_or_create_folder"),
    ("pipeline/uploader.py", "_find_existing_drive_file"),
    ("pipeline/uploader.py", "_refuse_ambiguous_names"),
}


def _functions(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node


def _calls(node, attr):
    return [
        c
        for c in ast.walk(node)
        if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute) and c.func.attr == attr
    ]


def _is_files_list(call):
    owner = call.func.value
    return (
        isinstance(owner, ast.Call)
        and isinstance(owner.func, ast.Attribute)
        and owner.func.attr == "files"
    )


def test_every_drive_file_listing_is_a_gated_one():
    found = set()
    for path in PACKAGE.rglob("*.py"):
        rel = path.relative_to(PACKAGE).as_posix()
        for fn in _functions(path):
            if any(_is_files_list(c) for c in _calls(fn, "list")):
                found.add((rel, fn.name))
    assert found == GATED_DRIVE_LISTS, (
        "a Drive files().list() outside the gated lookups: refuse a name more than one "
        f"file answers to (gomoveshift.drive_names) and add it here: {sorted(found)}"
    )


def test_every_read_by_name_checks_the_names_first():
    readers = []
    for path in PACKAGE.rglob("*.py"):
        for fn in _functions(path):
            if fn.name == "read_request" or not _calls(fn, "read_request"):
                continue
            # collapse_entries is the same gate: it refuses every name whose copies differ.
            gated = any(
                isinstance(c.func.value, ast.Name) and c.func.value.id == "drive_names"
                for attr in ("ambiguous", "collapse_entries")
                for c in _calls(fn, attr)
            )
            readers.append((path.relative_to(PACKAGE).as_posix(), fn.name, gated))
    assert readers, "the scan found no reader: it no longer sees the code"
    ungated = [r for r in readers if not r[2]]
    assert ungated == [], f"reads a Drive file by name without the same-name gate: {ungated}"
