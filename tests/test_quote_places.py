"""The reel quote's place gate (owner, 2026-12-06): a quote never names a place the
reel is not."""

from pathlib import Path

import pytest

from gomoveshift.publishing.quote_places import place_names, quote_place_problems


def _gaz(tmp_path: Path) -> Path:
    rows = [
        # geonameid, name, asciiname, alternates, lat, lon, class, code
        ("1", "Dooneen", "Dooneen", "", "52.4", "-9.9", "P", "PPL"),
        ("2", "Glengesh", "Glengesh", "", "54.7", "-8.4", "T", "PASS"),
        ("3", "Ardara", "Ardara", "", "54.76", "-8.41", "P", "PPL"),
        ("4", "Lisdoonvarna", "Lisdoonvarna", "", "53.03", "-9.29", "P", "PPL"),
        ("5", "Ireland", "Ireland", "", "53", "-8", "A", "PCLI"),
        ("6", "Inch", "Inch", "", "52.1", "-9.9", "P", "PPL"),
        ("7", "Gweedore", "Gaoth Dobhair", "", "55.05", "-8.23", "P", "PPL"),
    ]
    path = tmp_path / "IE.txt"
    path.write_text("\n".join("\t".join(r) for r in rows) + "\n", encoding="utf-8")
    return path


def test_dooneen_over_donegal_is_refused(tmp_path):
    problems = quote_place_problems(
        "And the cliffs of Dooneen", place="County Donegal", country="Ireland",
        gazetteer=_gaz(tmp_path),
    )  # fmt: skip
    assert len(problems) == 1 and "Dooneen" in problems[0]


def test_capitalised_run_caught_by_its_piece(tmp_path):
    problems = quote_place_problems(
        "Farewell to the Cliffs of Dooneen", place="County Donegal", gazetteer=_gaz(tmp_path)
    )
    assert problems and "Dooneen" in problems[0]


def test_place_free_line_passes_without_a_gazetteer():
    assert quote_place_problems("This road of mine", place="County Donegal") == []


def test_reel_own_county_town_and_country_are_allowed(tmp_path):
    gaz = _gaz(tmp_path)
    assert quote_place_problems("Home to Donegal", place="County Donegal", gazetteer=gaz) == []
    assert (
        quote_place_problems(
            "The hills of Ireland", place="County Donegal", country="Ireland", gazetteer=gaz
        )
        == []
    )
    assert quote_place_problems("Back in Ardara", place="Ardara", gazetteer=gaz) == []
    assert (
        quote_place_problems(
            "Over Glengesh", place="County Donegal", gazetteer=gaz, also_allowed=["Glengesh"]
        )
        == []
    )


def test_other_county_refused_even_without_gazetteer_file(tmp_path):
    problems = quote_place_problems(
        "The rare old Kerry hills", place="County Donegal", gazetteer=_gaz(tmp_path)
    )
    assert problems and "Kerry" in problems[0]


def test_opening_common_word_is_not_county_down(tmp_path):
    gaz = _gaz(tmp_path)
    assert (
        quote_place_problems("Down by the salley gardens", place="County Donegal", gazetteer=gaz)
        == []
    )
    # mid-line, capitalised, it is the county
    assert quote_place_problems("Sailing to Down", place="County Donegal", gazetteer=gaz)


def test_unchecked_capitals_fail_closed_without_gazetteer():
    problems = quote_place_problems("We sailed past Inchydoney", place="County Donegal")
    assert problems and "no gazetteer" in problems[0]


def test_irish_name_and_accents_matched(tmp_path):
    problems = quote_place_problems(
        "Ó Gaoth Dobhair go deo", place="County Kerry", gazetteer=_gaz(tmp_path)
    )
    assert problems and "Gaoth Dobhair" in problems[0]


def test_short_gazetteer_names_skipped(tmp_path):
    names = place_names(_gaz(tmp_path))
    assert "inch" in names and "dooneen" in names and "county donegal" in names


@pytest.mark.parametrize("quote", ["", "   "])
def test_empty_quote(quote):
    assert quote_place_problems(quote, place="County Donegal") == []


def test_day_reels_refuses_a_place_naming_quote_before_any_render(tmp_path, monkeypatch):
    """The pre-render gate in ``_process_one``: nothing is rendered or queued."""
    import json
    import subprocess
    from datetime import datetime, timezone

    from gomoveshift.publishing import day_reels
    from tests.test_day_reel_rules import _Drive, _process, _request

    def run(cmd, **kw):
        stream = {"codec_type": "video", "codec_name": "h264", "width": 1080, "height": 1920}
        return subprocess.CompletedProcess(
            cmd, 0, json.dumps({"format": {"duration": "21.0"}, "streams": [stream]}), ""
        )

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(day_reels, "draw_flag", lambda c, d: d / "flag.png", raising=False)
    live = datetime(2026, 11, 25, 6, tzinfo=timezone.utc)
    outcomes, seen = _process(
        tmp_path, _Drive(r=_request(quote="And the cliffs of Dooneen")), live=lambda link: live,
        gazetteer=_gaz(tmp_path),
    )  # fmt: skip
    assert [o.state for o in outcomes] == ["refused"]
    assert "Dooneen" in outcomes[0].reason and "not rendered" in outcomes[0].reason
    assert seen == []


def test_day_reel_title_is_never_a_bare_county():
    from gomoveshift.publishing.day_reels import day_reel_title

    cap = "County Donegal\n\nThe cows came down to the road. Then rain.\n\n#Ireland #Donegal"
    assert day_reel_title("Day 20", "County Donegal", cap, "2026-12-05") == (
        "Day 20: The cows came down to the road."
    )
    assert (
        day_reel_title(
            "Day 21: Assaranca Waterfall and Granny's Pass", "County Donegal", cap, "2026-12-06"
        )
        == "Day 21: Assaranca Waterfall and Granny's Pass, County Donegal"
    )
    named = "Assaranca Waterfall, County Donegal\n\nA lazy Sunday.\n\n#Ireland"
    assert day_reel_title("Day 21", "County Donegal", named, "2026-12-06") == (
        "Day 21: Assaranca Waterfall, County Donegal"
    )
    assert day_reel_title(
        "Day 21", "County Donegal", "County Donegal\n\n#Ireland", "2026-12-06"
    ) == ("Day 21, County Donegal, GoMoveShift")
    assert day_reel_title("Day 9 Donegal", "County Donegal", "Donegal", "2026-12-06") == (
        "Day 9, County Donegal, GoMoveShift"
    )
