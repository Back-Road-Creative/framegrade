"""Every clock, schedule and report runs in the brand's configured zone (owner rule: no hardcoded
places, trips, dates or time zones; 2026-12-04).

Before: ``schedule_constants.EST``, the Facebook plays series, the evidence export, the console's
queue days, its Schedule/Status pages, the phone push and the publish plan each carried a fixed
``America/New_York``. A brand configured for any other zone still got New York days and hours.
Now each reads ``brand.yaml``'s ``seo: cadence: timezone:`` (``brand_policy.brand_time_zone``),
and nothing falls back to a fixed zone.

The scan below keeps it that way: no ``America/New_York`` and no ``ZoneInfo("<literal>")`` in
package or tool code outside tests, bar the allow-list (each entry is a platform's own clock,
never the brand's).
"""

from __future__ import annotations

import ast
import inspect
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[1]
SHIPPED_BRAND = REPO / "gomoveshift" / "console" / "brands" / "gomoveshift" / "brand.yaml"

#: Code that may name a zone literally, and why. A third party's own clock, never the brand's.
ALLOWED_ZONE_LITERALS = {
    "gomoveshift/publishing/youtube_adapter.py": "YouTube's daily quota resets at Pacific "
    "midnight (Google's clock, not the brand's)",
    "gomoveshift/tracking/facebook_history.py": "Meta reports Page insights days in Pacific time",
    "gomoveshift/tracking/collector.py": "Meta's Page insights day is a Pacific day",
}
_CODE_SUFFIXES = {".py", ".html", ".js", ".sh", ".j2", ".jinja"}
_FIXED_ZONE = re.compile(r"America/New_York|ZoneInfo\(\s*[\"']")

# One instant whose local day and hour differ between the brand zone used here and New York.
_INSTANT = "2026-12-04T20:00:00+00:00"  # Tokyo: Sat 2026-12-05 05:00 JST; New York: Fri 15:00


def test_no_fixed_time_zone_in_package_or_tool_code():
    found = []
    for base in ("gomoveshift", "tools"):
        for path in sorted((REPO / base).rglob("*")):
            rel = path.relative_to(REPO).as_posix()
            if path.suffix not in _CODE_SUFFIXES or not path.is_file():
                continue
            if re.search(r"(^|/)tests?/|(^|/)test_[^/]*$|(^|/)conftest\.py$", rel):
                continue
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if _FIXED_ZONE.search(line) and rel not in ALLOWED_ZONE_LITERALS:
                    found.append(f"{rel}:{n}: {line.strip()}")
    assert not found, (
        "a fixed time zone in code (use brand_policy.brand_time_zone, or pass the brand's zone "
        "in):\n" + "\n".join(found)
    )


def test_allow_list_has_no_stale_entries():
    for rel in ALLOWED_ZONE_LITERALS:
        text = (REPO / rel).read_text(encoding="utf-8")
        assert _FIXED_ZONE.search(text), f"{rel} no longer names a zone: drop it from the list"


def _brand_dir(tmp_path: Path, zone_line: str) -> Path:
    text = SHIPPED_BRAND.read_text(encoding="utf-8")
    text, n = re.subn(r"(?m)^(\s*)timezone:.*$", lambda m: zone_line.format(m[1]), text)
    assert n == 1, "the shipped brand.yaml names its zone once"
    host = tmp_path / "brands"
    (host / "gomoveshift").mkdir(parents=True)
    (host / "gomoveshift" / "brand.yaml").write_text(text, encoding="utf-8")
    return host


@pytest.fixture
def tokyo_brand(tmp_path, monkeypatch):
    monkeypatch.setenv("GMS_BRANDS_DIR", str(_brand_dir(tmp_path, "{}timezone: Asia/Tokyo")))
    return tmp_path


def test_brand_time_zone_is_the_configured_zone(tokyo_brand):
    from gomoveshift.publishing.brand_policy import brand_time_zone

    assert brand_time_zone().key == "Asia/Tokyo"


def test_a_brand_naming_no_zone_or_an_unknown_one_is_refused(tmp_path, monkeypatch):
    from gomoveshift.publishing.brand_policy import brand_time_zone, display_time_zone

    monkeypatch.setenv("GMS_BRANDS_DIR", str(_brand_dir(tmp_path / "a", "{}# no zone")))
    with pytest.raises(ValueError, match="never guessed"):
        brand_time_zone()
    assert display_time_zone() is timezone.utc  # shown in UTC, which its label says
    monkeypatch.setenv("GMS_BRANDS_DIR", str(_brand_dir(tmp_path / "b", "{}timezone: Mars/Base")))
    with pytest.raises(ValueError, match="not a known zone"):
        brand_time_zone()


def test_the_console_queue_days_and_pages_follow_the_brand_zone(tokyo_brand):
    from gomoveshift.console import reconcile, schedule_model

    assert reconcile._day({"scheduled_at": _INSTANT}) == "2026-12-05"
    assert schedule_model.brand_local(_INSTANT) == "2026-12-05 05:00 JST"
    assert schedule_model.brand_zone_name() == "Asia/Tokyo"


def test_the_phone_push_shows_the_slot_in_the_brand_zone(tokyo_brand):
    from gomoveshift.console import notify

    assert notify._brand_local(_INSTANT) == "Sat Dec 5, 5:00 AM JST"


def test_the_evidence_export_and_plays_series_count_brand_zone_days(tokyo_brand):
    from gomoveshift.tracking import evidence_export
    from gomoveshift.tracking.facebook_series import facebook_reel_plays_series
    from gomoveshift.tracking.observation import ObservationStatus

    slot = evidence_export._slot(_INSTANT, None)
    assert (slot["weekday"], slot["hour_local"]) == (5, 5)  # Saturday, 05:00
    entry = {
        "status": ObservationStatus.MEASURED, "post_id": "p1", "fetched_at": _INSTANT,
        "event_at": "2026-12-04T19:00:00+00:00", "cumulative": {"reel_total_plays": 10},
    }  # fmt: skip
    record = SimpleNamespace(shorts=[SimpleNamespace(observation_log={"facebook": [entry]})])
    assert facebook_reel_plays_series([record]) == {"2026-12-05": 10.0}


def test_the_schedule_zone_is_read_from_the_brand_at_import(tokyo_brand):
    """``schedule_constants.EST``/``BRAND_TZ`` (every slot the pipeline plans) come from the
    brand's yaml, read in a fresh interpreter so no other test's import is disturbed."""
    code = (
        "from gomoveshift.pipeline import schedule_constants as s;print(s.BRAND_TZ.key, s.EST.key)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, env=dict(os.environ),
        cwd=REPO, check=True,
    )  # fmt: skip
    assert out.stdout.split()[-2:] == ["Asia/Tokyo", "Asia/Tokyo"]


def test_the_slot_store_mirror_books_in_the_cadence_zone():
    """``seo_slots`` books ``schedule.sqlite3`` in the zone the cadence it just read carries."""
    src = (REPO / "gomoveshift" / "pipeline" / "seo_slots.py").read_text(encoding="utf-8")
    for fn in ("book_in_store", "move_claims"):
        node = next(
            n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.FunctionDef) and n.name == fn
        )
        stores = [
            n for n in ast.walk(node)
            if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "ScheduleStore"
        ]  # fmt: skip
        assert stores, fn
        for call in stores:
            assert ast.unparse(call.args[1]) == "cadence.tz", f"{fn}: {ast.unparse(call)}"


def test_the_publish_plan_takes_the_brand_zone_from_its_caller():
    from gomoveshift.publishing.plan_builder import build_publish_plan

    param = inspect.signature(build_publish_plan).parameters["display_timezone"]
    assert param.default is inspect.Parameter.empty, "no default zone for the publish plan"
    src = (REPO / "gomoveshift" / "pipeline" / "drive_phases" / "phase_d.py").read_text("utf-8")
    calls = [
        n for n in ast.walk(ast.parse(src))
        if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "build_publish_plan"
    ]  # fmt: skip
    assert calls
    for call in calls:
        kw = {k.arg: ast.unparse(k.value) for k in call.keywords}
        assert kw.get("display_timezone") == "brand_time_zone().key"


def test_the_brand_zone_follows_an_edit(tokyo_brand, monkeypatch):
    from gomoveshift.publishing import brand_policy

    yaml_path = Path(os.environ["GMS_BRANDS_DIR"]) / "gomoveshift" / "brand.yaml"
    assert brand_policy.brand_time_zone().key == "Asia/Tokyo"
    yaml_path.write_text(
        yaml_path.read_text(encoding="utf-8").replace("Asia/Tokyo", "Pacific/Auckland"),
        encoding="utf-8",
    )
    stat = yaml_path.stat()
    os.utime(yaml_path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    assert brand_policy.brand_time_zone().key == "Pacific/Auckland"
    assert datetime.fromisoformat(_INSTANT).astimezone(brand_policy.brand_time_zone()).hour == 9


# 2026-12-04 follow-up: ``EST``/``BRAND_TZ`` were bound to a ``ZoneInfo`` once at import, so a
# long-running process (the console, a drive run) kept the old zone after ``brand.yaml``
# changed. They now read the brand's zone at each use; every ``from ... import EST`` follows.
def test_the_schedule_zone_follows_a_brand_edit_without_a_restart(tokyo_brand):
    from gomoveshift.pipeline import content_ledger, schedule_constants
    from gomoveshift.pipeline.schedule_constants import EST

    yaml_path = Path(os.environ["GMS_BRANDS_DIR"]) / "gomoveshift" / "brand.yaml"
    instant = datetime.fromisoformat(_INSTANT)
    assert EST.key == "Asia/Tokyo" and str(schedule_constants.BRAND_TZ) == "Asia/Tokyo"
    assert instant.astimezone(EST).isoformat() == "2026-12-05T05:00:00+09:00"
    yaml_path.write_text(
        yaml_path.read_text(encoding="utf-8").replace("Asia/Tokyo", "Pacific/Auckland"),
        encoding="utf-8",
    )
    stat = yaml_path.stat()
    os.utime(yaml_path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    for zone in (EST, schedule_constants.BRAND_TZ, content_ledger.EST):
        assert zone.key == "Pacific/Auckland"
        assert instant.astimezone(zone).isoformat() == "2026-12-05T09:00:00+13:00"
    assert datetime(2026, 12, 5, 9, 0, tzinfo=EST) == instant


def test_the_live_zone_behaves_as_the_zone_it_stands_for(tokyo_brand):
    import pickle
    from zoneinfo import ZoneInfo

    from gomoveshift.publishing.brand_policy import LiveBrandZone

    live = LiveBrandZone()
    tokyo = ZoneInfo("Asia/Tokyo")
    assert live == tokyo and tokyo == live and hash(live) == hash(tokyo)
    assert live != ZoneInfo("Europe/Dublin")
    stamp = datetime(2026, 12, 5, 5, 0, tzinfo=live)
    assert stamp.utcoffset() == tokyo.utcoffset(stamp) and stamp.tzname() == "JST"
    assert pickle.loads(pickle.dumps(stamp)) == stamp  # noqa: S301 -- our own bytes
    # A fold in a zone that has one is kept both ways.
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv(
            "GMS_BRANDS_DIR",
            str(_brand_dir(tokyo_brand / "dub", "{}timezone: Europe/Dublin")),
        )
        back = datetime(2026, 10, 25, 0, 30, tzinfo=timezone.utc).astimezone(live)
        assert (back.hour, back.fold) == (1, 0)
        later = datetime(2026, 10, 25, 1, 30, tzinfo=timezone.utc).astimezone(live)
        assert (later.hour, later.fold) == (1, 1)


def test_the_brand_yaml_is_found_by_the_brand_slug_not_a_literal():
    """``seo_slots._brand_yaml`` and the schedule seed name the brand by ``BRAND_SLUG``."""
    found = []
    for path in sorted((REPO / "gomoveshift").rglob("*.py")):
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"""brand_dir\(\s*["']gomoveshift["']""", line):
                found.append(f"{path.relative_to(REPO)}:{n}: {line.strip()}")
    assert not found, "use brand_policy.BRAND_SLUG:\n" + "\n".join(found)
