"""The rehearsal's fakes record what each platform would have received, inject a
fault where a drill asks, and answer like the live site."""

from __future__ import annotations

from gomoveshift.publishing.rehearsal import fakes


def test_the_fake_graph_records_a_reel_and_injects_a_fault():
    rec = fakes.Recorder()
    graph = fakes.FakeGraph(rec)
    rec.faults.append(fakes.Fault("instagram.container", (400, {"error": {"code": 4}}), 1))
    base = f"https://{fakes.GRAPH_HOST}/v21.0/{fakes.FAKE_IG_USER_ID}"
    failed = graph.request("post", f"{base}/media", data={"media_type": "REELS", "caption": "x"})
    assert failed.status_code == 400 and rec.faults[0].hits == 1
    made = graph.request(
        "post", f"{base}/media", data={"media_type": "REELS", "caption": "x"}
    ).json()
    graph.request("post", made["uri"], data=b"video bytes")
    out = graph.request("post", f"{base}/media_publish", data={"creation_id": made["id"]}).json()
    [sent] = rec.sent
    assert sent.platform == "instagram" and sent.surface == "reel" and sent.target == out["id"]
    assert sent.media_sha256 == fakes.sha256_of(b"video bytes") and sent.caption == "x"


def test_the_fake_site_answers_like_the_live_one():
    rec = fakes.Recorder()
    site = fakes.FakeSite(rec, '{"trips": []}', {"trip-a": ["3"]})
    assert (
        site.answer("GET", "https://x/journal-trips.json", {"User-Agent": "Python-urllib/3"})[0]
        == 403
    )
    assert site.answer("GET", "https://x/journal-trips.json", {"User-Agent": "gms"}) == (
        200,
        b'{"trips": []}',
    )
    site.status = 403
    assert site.answer("GET", "https://x/journal-trips.json", {"User-Agent": "gms"})[0] == 403
