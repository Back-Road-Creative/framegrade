"""Instagram's five-hashtag cap (``gomoveshift/instagram_hashtags.py``).

Builders trim an Instagram caption to five (5 passes, 6 is trimmed); every publish
gate refuses six (CSV write, ``validate_payloads``, enqueue, the reel/photo
deliveries and the Graph clients). Facebook and YouTube are untouched. The first
comment carries no hashtags: Instagram counts caption + first comment together.
"""

from __future__ import annotations

import json
from unittest.mock import Mock

import pytest

from gomoveshift.instagram_hashtags import (
    INSTAGRAM_MAX_HASHTAGS,
    InstagramHashtagCapError,
    assert_instagram_hashtags_within_cap,
    cap_instagram_hashtags,
    count_instagram_hashtags,
    instagram_hashtags_in,
    trim_instagram_caption,
)

FIVE = "#Glenveagh #Letterkenny #CountyDonegal #Ireland #RoadTrip"
SIX = FIVE + " #POVDriving"


def test_the_cap_is_five():
    assert INSTAGRAM_MAX_HASHTAGS == 5


# --- counting -----------------------------------------------------------------


def test_counting_skips_entities_url_fragments_and_bare_numbers():
    text = "Day 3 &#39;s view https://x.com/page#top #1 #Kerry mid#word #2026Trip"
    assert instagram_hashtags_in(text) == ["#Kerry", "#2026Trip"]


def test_a_repeated_tag_counts_twice():
    assert count_instagram_hashtags("#Kerry #kerry") == 2


# --- the builder's trim: 5 passes, 6 is trimmed --------------------------------


def test_five_hashtags_pass_the_trim_unchanged():
    caption = f"Out in Glenveagh.\n\n{FIVE}"
    assert trim_instagram_caption(caption) == caption


def test_six_hashtags_are_trimmed_to_five_keeping_the_specific_ones():
    caption = f"Out in Glenveagh.\n\n#RoadTrip #POVDriving {FIVE.replace(' #RoadTrip', '')} #Travel"
    out = trim_instagram_caption(
        caption, keep_first=["#Glenveagh", "#Ireland", "#Letterkenny", "#CountyDonegal"]
    )
    tags = instagram_hashtags_in(out)
    assert len(tags) == 5
    assert {"#Glenveagh", "#Letterkenny", "#CountyDonegal", "#Ireland"} <= set(tags)
    assert out.startswith("Out in Glenveagh.\n\n")
    # The survivors keep their written order; the generic dropped is the later one.
    assert tags == ["#RoadTrip", "#Glenveagh", "#Letterkenny", "#CountyDonegal", "#Ireland"]


def test_trim_drops_a_line_it_empties_and_a_repeat():
    caption = "Words.\n\n#A #B #C\n\n#D #E #a #F"
    out = trim_instagram_caption(caption)
    assert instagram_hashtags_in(out) == ["#A", "#B", "#C", "#D", "#E"]
    assert out == "Words.\n\n#A #B #C\n\n#D #E"


def test_cap_refuses_a_limit_above_five():
    with pytest.raises(ValueError, match="at most 5"):
        cap_instagram_hashtags(["#a"] * 3, limit=6)
    assert cap_instagram_hashtags(["#A", "#B"], limit=0) == []


# --- the publish gate: 5 passes, 6 is refused ---------------------------------


def test_gate_passes_five_and_refuses_six():
    assert_instagram_hashtags_within_cap(FIVE)
    with pytest.raises(InstagramHashtagCapError, match="6 hashtags"):
        assert_instagram_hashtags_within_cap(SIX)


def test_gate_counts_caption_and_first_comment_together():
    assert_instagram_hashtags_within_cap("#A #B #C", "#D #E")
    with pytest.raises(InstagramHashtagCapError, match=r"3 in the caption \+ 3 in the first"):
        assert_instagram_hashtags_within_cap("#A #B #C", "#D #E #F")


# --- the Shorts generator -----------------------------------------------------


def _gen(**kwargs):
    from gomoveshift.pipeline.social_generator import SocialGenerator

    kwargs.setdefault("location", "Glenveagh, Letterkenny, County Donegal, Ireland")
    # road_name + county give the title composer enough distinct frames for a batch.
    return SocialGenerator(
        project_name="ig_cap",
        series_part=1,
        terrain_type="coastal",
        road_name="R251",
        county="County Donegal",
        **kwargs,
    )


def test_generated_instagram_caption_keeps_place_and_region_within_five():
    gen = _gen()
    for post in gen.generate_all(num_shorts=4):
        index = post.short_index
        tags = instagram_hashtags_in(post.captions["instagram"])
        assert len(tags) <= INSTAGRAM_MAX_HASHTAGS, post.captions["instagram"]
        assert "#Glenveagh" in tags and "#Ireland" in tags, tags
        assert post.caption == post.captions["instagram"]
        assert count_instagram_hashtags(post.first_comment) == 0, post.first_comment
        # Facebook and YouTube keep their own shapes: Facebook's tags are its own
        # composer's (an experiment arm may give it more than two), untrimmed.
        from gomoveshift.publishing.experiments import hashtag_mode_for

        mode = hashtag_mode_for(gen.experiments, post.experiment_arms, "facebook")
        fb = gen._platform_hashtags("facebook", index, False, limit=2, hashtag_mode=mode)
        assert instagram_hashtags_in(post.captions["facebook"]) == fb
        assert count_instagram_hashtags(post.captions["youtube"]) == 0


def test_a_hand_caption_with_six_hashtags_is_trimmed_on_instagram_only(tmp_path):
    import yaml

    hand = f"Glenveagh in the rain {SIX.replace('#Glenveagh ', '#Gweedore ')}"
    titles = tmp_path / "titles.yaml"
    titles.write_text(yaml.safe_dump({1: {"title": "Glenveagh drive", "caption": hand}}))
    post = _gen(titles_file=titles).generate_post(short_index=1)
    assert count_instagram_hashtags(post.captions["instagram"]) <= INSTAGRAM_MAX_HASHTAGS
    assert "#Ireland" in post.captions["instagram"]
    # Facebook still carries every hashtag the hand caption wrote.
    for tag in instagram_hashtags_in(hand):
        assert tag in post.captions["facebook"], (tag, post.captions["facebook"])
    assert post.captions["youtube"].startswith(hand.strip())


def test_interactive_first_comment_names_the_place_and_carries_no_hashtags(tmp_path):
    import yaml

    titles = tmp_path / "titles.yaml"
    titles.write_text(yaml.safe_dump({1: {"title": "Somewhere scenic", "interactive": True}}))
    gen = _gen(titles_file=titles)
    post = gen.generate_post(short_index=1)
    assert post.first_comment == f"📍 {gen.social_location_full}"
    assert count_instagram_hashtags(post.first_comment) == 0


# --- other builders -----------------------------------------------------------


def test_day_reel_instagram_caption_is_trimmed_and_facebook_keeps_all():
    from gomoveshift.publishing import day_reels

    caption = f"A wet day on the hill.\n\n{SIX}"
    ig = day_reels.reel_caption(caption)
    assert instagram_hashtags_in(ig) == instagram_hashtags_in(FIVE)
    assert ig.endswith(day_reels.BIO_LINE)
    assert instagram_hashtags_in(day_reels.without_bio(caption)) == instagram_hashtags_in(SIX)


def test_journal_day_instagram_caption_keeps_country_first_within_five():
    from gomoveshift.journal_day import build

    tags = build.instagram_hashtags(
        "Ireland", ["Donegal", "Sligo", "Leitrim", "Mayo", "Galway"], "Slieve League"
    )
    found = instagram_hashtags_in(tags)
    assert len(found) == 5
    assert found[0] == "#Ireland" and "#SlieveLeague" in found
    full = instagram_hashtags_in(
        build.hashtags(
            "Ireland", ["Donegal", "Sligo", "Leitrim", "Mayo", "Galway"], "Slieve League"
        )
    )
    assert len(full) == 7  # Facebook's line keeps them all
    assert found == [t for t in full if t in found]  # order kept


def test_asset_plan_trims_instagram_and_leaves_facebook(monkeypatch, tmp_path):
    from gomoveshift.publishing import asset_plan

    assert asset_plan._instagram_payload("t", "d", f"Words {SIX}") == {"caption": f"Words {FIVE}"}
    assert asset_plan._instagram_payload("t", "d", f"Words {FIVE}") == {"caption": f"Words {FIVE}"}
    assert asset_plan._facebook_payload(f"Words {SIX}") == {"description": f"Words {SIX}"}


def test_plan_builder_trims_a_legacy_eight_tag_caption_keeping_the_region():
    from gomoveshift.publishing.plan_builder import _instagram_caption

    legacy = (
        "Out in Ballina.\n\n#RoadTrip #POV #Travel #Ballina #Explore #Nature #CountyMayo #Ireland"
    )
    out = _instagram_caption(legacy, ("Ballina, County Mayo, Ireland",))
    tags = instagram_hashtags_in(out)
    assert len(tags) == 5
    assert {"#Ballina", "#Ireland", "#CountyMayo"} <= set(tags)


def test_photo_caption_hashtags_are_capped_at_five():
    from gomoveshift.pipeline.photos.caption_generator import _sanitize_hashtags

    assert len(_sanitize_hashtags([f"tag{i}" for i in range(12)])) == INSTAGRAM_MAX_HASHTAGS


# --- Metricool CSV: the builder trims, the write refuses ----------------------


def test_csv_cells_trim_caption_and_first_comment_together():
    from gomoveshift.pipeline.csv_generator import instagram_csv_cells

    text, comment = instagram_csv_cells(f"Words {FIVE}", "Link https://x #A #B", instagram=True)
    assert count_instagram_hashtags(text, comment) == 5 and comment == "Link https://x"
    text, comment = instagram_csv_cells("Words #A #B", "Link #C #D #E #F", instagram=True)
    assert count_instagram_hashtags(text, comment) == 5
    # Not posting to Instagram: nothing changes.
    assert instagram_csv_cells(SIX, "#X", instagram=False) == (SIX, "#X")


def test_csv_write_gate_passes_five_and_refuses_six_on_instagram_rows_only():
    from gomoveshift.pipeline.csv_generator import (
        _assert_metricool_rows_within_instagram_hashtag_cap as gate,
    )

    gate([{"Instagram": "TRUE", "Text": FIVE, "First Comment Text": ""}])
    gate([{"Instagram": "FALSE", "Text": SIX, "First Comment Text": "#More"}])
    with pytest.raises(InstagramHashtagCapError):
        gate([{"Instagram": "TRUE", "Text": SIX, "First Comment Text": ""}])
    with pytest.raises(InstagramHashtagCapError):
        gate([{"Instagram": "TRUE", "Text": FIVE, "First Comment Text": "#More"}])


# --- publish gates ------------------------------------------------------------


def _payloads(ig="", fb="", yt_desc=""):
    from gomoveshift.publishing.models import (
        FacebookPayload,
        InstagramPayload,
        PlatformPayloads,
        YouTubePayload,
    )

    return PlatformPayloads(
        youtube=YouTubePayload(title="t", description=yt_desc, tags=(), category=""),
        instagram=InstagramPayload(caption=ig),
        facebook=FacebookPayload(description=fb),
        tiktok=None,
    )


def test_validate_payloads_refuses_six_instagram_hashtags_only():
    from gomoveshift.publishing.models import PayloadLimitError, validate_payloads

    many = " ".join(f"#Tag{i}" for i in range(12))
    validate_payloads(_payloads(ig=FIVE, fb=many, yt_desc=many))
    with pytest.raises(PayloadLimitError, match="6 hashtags"):
        validate_payloads(_payloads(ig=SIX))


def test_enqueue_refuses_a_plan_whose_instagram_caption_has_six(tmp_path, monkeypatch):
    from gomoveshift.publishing import drive_cadence

    # lf_index 1 makes these drive Shorts, which the owner's cadence keeps off Instagram;
    # this test is about the hashtag cap, so the drive cap is lifted here.
    monkeypatch.setattr(drive_cadence, "refuses_platform", lambda *a, **k: False)
    from gomoveshift.publishing.enqueue_from_plan import (
        PublishPlanSidecarError,
        enqueue_from_plan_sidecar,
    )
    from gomoveshift.publishing.queue import open_queue_db

    def record(caption, index):
        return {
            "project_name": "p",
            "lf_index": 1,
            "short_index": index,
            "reviewed_plan_hash": f"h{index}",
            "routes": {"selected": ["facebook", "instagram"]},
            "schedule": {"scheduled_at_utc": "2026-09-07T16:00:00+00:00"},
            "payloads": {"instagram": {"caption": caption}, "facebook": {"description": SIX}},
            "first_comment_by_platform": {"facebook": "Day 1 in full: https://x"},
        }

    conn = open_queue_db(tmp_path / "q")
    ok = tmp_path / "ok.json"
    ok.write_text(json.dumps({"shorts": [record(FIVE, 1)]}), encoding="utf-8")
    assert enqueue_from_plan_sidecar(conn, ok, review=False).enqueued_count == 2
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"shorts": [record(SIX, 2)]}), encoding="utf-8")
    with pytest.raises(PublishPlanSidecarError, match="6 hashtags"):
        enqueue_from_plan_sidecar(conn, bad, review=False)
    assert conn.execute("SELECT COUNT(*) FROM deliveries WHERE short_index=2").fetchone()[0] == 0


def _no_network():
    return Mock(
        post=Mock(side_effect=AssertionError("sent")), get=Mock(side_effect=AssertionError("sent"))
    )


def test_reels_adapter_refuses_six_before_any_request():
    from gomoveshift.publishing.instagram_adapter import (
        InstagramHashtagCapRefusedError,
        InstagramPermanentError,
        InstagramReelsAdapter,
    )
    from gomoveshift.publishing.models import InstagramPayload

    creds = {"ig_user_id": "1", "page_access_token": "t", "graph_version": "v21.0"}
    session = _no_network()
    adapter = InstagramReelsAdapter(creds, session=session)
    with pytest.raises(InstagramHashtagCapRefusedError) as raised:
        adapter.create_container(InstagramPayload(caption=f"Words {SIX}"))
    assert isinstance(raised.value, InstagramPermanentError)
    with pytest.raises(InstagramHashtagCapRefusedError):
        adapter.post_comment("m-1", SIX)
    with pytest.raises(InstagramHashtagCapRefusedError):
        adapter.edit_comment("c-1", SIX, object_id="m-1")
    session.post.assert_not_called()
    session.get.assert_not_called()

    ok = Mock(
        post=Mock(
            return_value=Mock(status_code=200, json=Mock(return_value={"id": "c", "uri": "u"}))
        )
    )
    InstagramReelsAdapter(creds, session=ok).create_container(InstagramPayload(caption=FIVE))
    assert ok.post.call_args.kwargs["data"]["caption"] == FIVE


def test_photo_clients_refuse_six_before_any_request():
    from gomoveshift.publishing.instagram_photo_client import InstagramPhotoClient
    from gomoveshift.publishing.photo_graph_client import MetaPhotoGraphClient

    creds = {"ig_user_id": "1", "page_access_token": "t", "graph_version": "v21.0"}
    client = InstagramPhotoClient(creds, session=_no_network())
    with pytest.raises(InstagramHashtagCapError):
        client.create_photo_container("https://x/a.jpg", SIX)
    with pytest.raises(InstagramHashtagCapError):
        client.create_carousel(["1", "2"], SIX)
    graph = MetaPhotoGraphClient(creds, session=_no_network(), site_root=object())
    with pytest.raises(InstagramHashtagCapError):
        graph.create_single_container("https://x/a.jpg", SIX)
    with pytest.raises(InstagramHashtagCapError):
        graph.create_carousel_parent_container(("1", "2"), SIX)


def test_photo_adapter_refuses_six_on_instagram_not_facebook():
    from types import SimpleNamespace

    from gomoveshift.publishing.photo_adapter import PhotoCarouselAdapter

    record = SimpleNamespace(
        short_index=1,
        payloads=SimpleNamespace(
            instagram=SimpleNamespace(caption=SIX), facebook=SimpleNamespace(description=SIX)
        ),
    )
    with pytest.raises(InstagramHashtagCapError):
        PhotoCarouselAdapter(Mock(), "instagram")._caption(record)
    assert PhotoCarouselAdapter(Mock(), "facebook")._caption(record) == SIX


# --- from #900: text_format's cap and its source gates --------------------------------
# #900 landed a parallel cap on main (``text_format.INSTAGRAM_MAX_HASHTAGS`` and
# ``cap_hashtags``). The constant now re-exports the shared one; ``cap_hashtags`` keeps its
# own semantics (distinct, case-insensitive) but no Instagram path uses it.

import ast  # noqa: E402
from pathlib import Path  # noqa: E402

REPO = Path(__file__).resolve().parents[1]


def test_the_text_format_cap_is_the_shared_one():
    from gomoveshift import instagram_hashtags
    from gomoveshift.pipeline import text_format

    assert text_format.INSTAGRAM_MAX_HASHTAGS == 5
    assert text_format.INSTAGRAM_MAX_HASHTAGS is instagram_hashtags.INSTAGRAM_MAX_HASHTAGS


def test_cap_hashtags_keeps_first_five_wherever_they_stand():
    from gomoveshift.pipeline.text_format import cap_hashtags

    text = "Body text.\n\n#A #B #C #D #E #F #G\n\nFull story at the link in our bio."
    assert cap_hashtags(text) == (
        "Body text.\n\n#A #B #C #D #E\n\nFull story at the link in our bio."
    )
    assert cap_hashtags("x #A #B") == "x #A #B"  # untouched under the cap
    # a number sign is not a hashtag; a repeat of a kept tag is not a new one
    assert cap_hashtags("Stop #2 #A #a #B #C #D #E #F") == "Stop #2 #A #a #B #C #D #E"
    # a line left holding only removed tags collapses
    assert cap_hashtags("x\n\n#A #B #C #D #E\n#F #G\n\nend") == "x\n\n#A #B #C #D #E\n\nend"


def test_day_reel_instagram_caption_is_capped():
    from gomoveshift.pipeline.text_format import hashtags_in
    from gomoveshift.publishing import day_reels

    caption = (
        "Fanad Head in the wind.\n\n#Ireland #Donegal #Fanad #Lighthouse #Atlantic #Coast #Wild"
    )
    out = day_reels.reel_caption(caption)
    assert len(hashtags_in(out)) == INSTAGRAM_MAX_HASHTAGS
    assert out.endswith(day_reels.BIO_LINE)
    assert hashtags_in(out)[0] == "#Ireland"


def test_journal_instagram_caption_is_capped_facebook_is_not():
    from gomoveshift.journal_day import ai, build
    from gomoveshift.pipeline.text_format import hashtags_in

    draft = ai.Draft(
        heading="Day 6",
        paragraphs=[],
        place_line="County Donegal and County Sligo",
        social_text="A long day on the coast.",
        country="Ireland",
        region="Donegal",
        area="Wild Atlantic Way",
        more_regions=["Sligo", "Leitrim", "Mayo", "Galway"],
    )
    out = build.captions(draft, "ireland-2026-11", 6)
    ig = hashtags_in(out["instagram"]["caption"])
    assert len(ig) == INSTAGRAM_MAX_HASHTAGS
    assert ig[0] == "#Ireland"  # the country tag still leads
    assert len(hashtags_in(out["facebook"]["caption"])) > INSTAGRAM_MAX_HASHTAGS


def _int_args(path: Path, func_attr: str) -> list:
    tree = ast.parse(path.read_text())
    found = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == func_attr
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == "instagram"
        ):
            for kw in node.keywords:
                if kw.arg == "limit":
                    found.append(kw.value)
    return found


def test_short_instagram_caption_uses_the_constant():
    """Mechanical gate: the Instagram call of ``_platform_hashtags`` passes the
    shared constant, never a literal that could drift above Instagram's cap."""
    limits = _int_args(REPO / "gomoveshift/pipeline/social_generator.py", "_platform_hashtags")
    assert limits, "no Instagram _platform_hashtags call found"
    for value in limits:
        assert isinstance(value, ast.Name) and value.id == "INSTAGRAM_MAX_HASHTAGS"


def test_instagram_first_comment_uses_the_constant():
    """#900 capped each first comment at 5 on its own; the cap counts the caption and the
    first comment together, so both first comments now carry none (stricter than #900's
    ``hashtags[:INSTAGRAM_MAX_HASHTAGS]`` / ``cap_hashtags(`` source checks it replaces)."""
    src = (REPO / "gomoveshift/pipeline/social_generator.py").read_text()
    assert "hashtags[:15]" not in src
    orchestrator = (REPO / "gomoveshift/pipeline/photos/orchestrator.py").read_text()
    assert 'first_comment = f"More photos from this journey: {journey_url}"' in orchestrator
    gen = _gen()
    for interactive in (False, True):
        comment = gen._build_first_comment(None, 1, interactive=interactive)
        assert count_instagram_hashtags(comment) == 0, comment
