"""``gomoveshift drill``: one failure injected into a rehearsal, and what the system did.

Each drill runs the rehearsal (:mod:`.run`) on its own fresh copy with one fault, or,
where a whole day can't carry the fault, calls the guarding code itself ("unit"). It
records the fault, what should happen (the reel recovers and posts, or the owner's
phone is told BEFORE the slot when the reel can't make it), what did happen, and the
alert text or the recovery evidence. A drill that fails is a gap: fix it with a test.

The control drill runs first: its booked slot is the deadline the others' alerts are
judged against (a reel a fault stops from queueing has no slot of its own).
"""

from __future__ import annotations

import json
import shutil
import tempfile
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from .fakes import Fault
from .run import PLATFORMS, Options, Rehearsal, Report, _when

DRILL_SCHEMA = "gms.drills/v1"


@dataclass
class DrillResult:
    name: str
    fault: str
    expected: str
    actual: str
    alert: str
    #: True passed, False failed (a gap), None pending (the code it drills has not landed).
    ok: Optional[bool]
    level: str  # "rehearsal" (a whole day on a copy) or "unit" (the guarding code itself)
    slot_at: str = ""

    @property
    def verdict(self) -> str:
        return {True: "PASS", False: "FAIL", None: "PENDING"}[self.ok]

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Drill:
    name: str
    fault: str
    expected: str
    #: The rehearsal's options for this fault (rehearsal drills).
    options: Optional[Callable[["Day"], Options]] = None
    #: ``judge(rehearsal, report, deadline) -> (ok, actual, alert)`` (rehearsal drills).
    judge: Optional[Callable[[Rehearsal, Report, Optional[datetime]], tuple]] = None
    #: ``unit(workdir) -> (ok, actual, alert)`` (unit drills).
    unit: Optional[Callable[[Path], tuple]] = None


@dataclass
class Day:
    """What a drill runs on: a copy root and the day it rehearses."""

    root: Path
    day_link: str
    render: Optional[Path]
    start: datetime
    deadline: Optional[datetime] = None
    drain_minute: int = 5


# --- judging -------------------------------------------------------------------------


def _posted(r: Rehearsal) -> Dict[str, str]:
    return {p: s.at for p, s in r.reels_sent().items()}


def _said(alerts: Sequence[Dict[str, Any]]) -> str:
    return " | ".join(f"{a['kind']} at {a['at']}: {a['reason'][:240]}" for a in alerts[:3])


def _warned(r: Rehearsal, deadline: Optional[datetime], kinds=None) -> List[Dict[str, Any]]:
    """Alerts before ``deadline`` about this reel or day (or of ``kinds``)."""
    early = r.alerted_before(deadline) if deadline else []
    if kinds:
        return [a for a in early if any(k in a["kind"] for k in kinds)]
    return r.about_this_reel(early)


def _stopped_and_warned(r: Rehearsal, report: Report, deadline, kinds=None) -> tuple:
    """Expected: nothing posts, and the phone is told before the slot."""
    posted, warned = _posted(r), _warned(r, deadline, kinds)
    actual = (f"posted {sorted(posted)}" if posted else "nothing posted") + (
        "; warned before the slot" if warned else "; no warning before the slot"
    )
    return (not posted and bool(warned)), actual, _said(warned)


def _recovered(r: Rehearsal, report: Report, deadline, within=timedelta(hours=1)) -> tuple:
    """Expected: every platform posts, by ``within`` after the slot."""
    posted = _posted(r)
    slot = r.slot or deadline
    late = [p for p, at in posted.items() if slot and _when(at) > slot + within]
    missing = [p for p in PLATFORMS if p not in posted]
    ok = not missing and not late
    actual = f"posted {', '.join(f'{p} {posted[p]}' for p in sorted(posted)) or 'nothing'}"
    if missing:
        actual += f"; not posted: {', '.join(missing)}"
    if late:
        actual += f"; more than {within} late: {', '.join(late)}"
    return ok, actual, _said(r.about_this_reel(r.alerts()))


def _recovered_or_told(r: Rehearsal, report: Report, deadline) -> tuple:
    """Expected: it recovers by an hour after the slot, or the phone is told."""
    ok, actual, alert = _recovered(r, report, deadline)
    if ok:
        return ok, actual, alert
    told = r.about_this_reel(r.alerts())
    return bool(told), actual, _said(told)


def _step(report: Report, name: str) -> str:
    found = [s for s in report.steps if s.name == name]
    return f"{name}: {found[-1].evidence[:240]}" if found else f"{name}: not run"


# --- the rehearsal drills ------------------------------------------------------------


def _graph_error(code: int, message: str, status: int = 400):
    return (status, {"error": {"code": code, "message": message, "type": "OAuthException"}})


def _base(day: Day, **changes) -> Options:
    return Options(
        render=day.render, start=day.start, deadline=day.deadline,
        drain_minute=day.drain_minute, expect_quiet=False, **changes,
    )  # fmt: skip


def _receipt_red(r: Rehearsal) -> None:
    receipt = Path(r.options.render).parent / "day_reel_receipt.json"
    doc = json.loads(receipt.read_text(encoding="utf-8"))
    for name in list(doc.get("privacy_classes") or {})[:1]:
        doc["privacy_classes"][name]["state"] = "failed"
    receipt.write_text(json.dumps(doc), encoding="utf-8")


def _text_refused(renderer: Callable) -> Callable:
    """The render's site-text burn, refused by the minimum-size rule (#794) for a quote
    whose word cannot fit a line at the minimum size: the real check, as the burn runs
    it, raised the way the burn raises it."""
    from .. import day_reels

    def render(source, output, mask, **shown):
        try:
            day_reels.quote_lines("A Supercalifragilisticexpialidociousness of switchbacks")
        except ValueError as exc:
            raise RuntimeError(f"site text burn refused: {exc}") from None
        return renderer(source, output, mask, **shown)

    return render


def _public_after(hours: float) -> Callable[[Rehearsal], None]:
    """The day goes public ``hours`` after the rehearsal starts (the day's Approve)."""

    def tick(r: Rehearsal) -> None:
        if r.box.now() >= r.options.start + timedelta(hours=hours):
            slug, n = _slug_and_day(r.day_link)
            if n not in r.box.site.public.setdefault(slug, []):
                r.box.site.public[slug].append(n)

    return tick


def _slug_and_day(link: str):
    from .run import _slug_and_day as split

    return split(link)


def seed_youtube_sibling(r: Rehearsal) -> None:
    """Another Short already published on YouTube in the reel's slot hour (YouTube
    keeps one Short per hour): written into the COPY's queue, a drill's setup only."""
    from ..queue import open_queue_db

    slot = r.slot_or_deadline()
    if slot is None:
        return
    conn = open_queue_db(r.root / "queue")
    try:
        with conn:
            conn.execute(
                "INSERT INTO deliveries (project_name, short_index, platform, plan_hash, status, "
                "scheduled_at, platform_published_at, published_at, created_at, updated_at) "
                "VALUES ('rehearsal-sibling-short', 1, 'youtube', 'rehearsal', 'published', "
                "?, ?, ?, ?, ?)",
                (slot.isoformat(),) * 5,
            )
    finally:
        conn.close()


DRILLS: List[Drill] = [
    Drill("control", "none", "posts on all three at the slot; stories, comments; no alarm",
          options=lambda d: replace(_base(d), expect_quiet=True),
          judge=lambda r, rep, dl: (rep.ok, _step(rep, "at the slot"),
                                    _said(r.about_this_reel(r.alerts())))),
    Drill("approval_missing", "the owner never approves",
          "nothing posts; the phone is asked for the approval before the slot",
          options=lambda d: _base(d, approve=False), judge=_stopped_and_warned),
    Drill("approval_old_format", "the approval carries the old free-text evidence",
          "record-approval refuses it; nothing posts; asked again before the slot",
          options=lambda d: _base(d, approval_evidence="approved on the day page by the owner"),
          judge=_stopped_and_warned),
    Drill("approval_other_render", "the approval names another render's sha256",
          "the approval does not cover this render: refused; nothing posts; warned",
          options=lambda d: _base(d, approval_sha="0" * 64), judge=_stopped_and_warned),
    Drill("receipt_red", "the render's privacy receipt goes red (a class failed)",
          "refused at queue time; nothing posts; warned before the slot",
          options=lambda d: _base(d, before_queue=_receipt_red), judge=_stopped_and_warned),
    Drill("text_refused_at_render", "the quote has a word too long to fit at the minimum text size (#794)",
          "the render is refused before encoding (never shrunk); nothing posts; warned before the slot",
          options=lambda d: _base(d, wrap_renderer=_text_refused),
          judge=_stopped_and_warned),
    Drill("photo_post_missing", "the day's photo post never goes live",
          "the reel waits for it; warned before the slot",
          options=lambda d: _base(d, photo_post=False), judge=_stopped_and_warned),
    Drill("day_not_public_then_public", "the journal day is private at queue time, public 2 h later",
          "the reel waits, then queues and posts at its slot",
          options=lambda d: _base(d, day_public=False, on_tick=_public_after(2)),
          judge=_recovered),
    Drill("day_never_public", "the journal day never goes public",
          "nothing posts; warned before the slot",
          options=lambda d: _base(d, day_public=False), judge=_stopped_and_warned),
    Drill("journal_link_403", "the site answers 403 to every read",
          "nothing posts unproven; warned before the slot",
          options=lambda d: _base(d, site_status=403), judge=_stopped_and_warned),
    Drill("worker_down", "the drain's cron stops 3 h before the slot, back 1 h after",
          "dispatch_stalled reaches the phone before the slot; posts once the drain is back",
          options=lambda d: _base(d, worker_down=(timedelta(hours=-3), timedelta(hours=1))),
          judge=lambda r, rep, dl: _worker_down(r, rep, dl)),
    Drill("stale_install", "the installed version is behind the pinned one",
          "install_deferred reaches the phone before the slot",
          options=lambda d: _base(d, versions=("0.0.1", "9.9.9")),
          judge=lambda r, rep, dl: _stopped_or_posted_warned(r, rep, dl, ["install_deferred"])),
    Drill("meta_rate_limit", "Facebook answers code 4 (app limit) twice, Instagram 429 once, at the slot",
          "retried on later passes and posted, or the phone is told",
          options=lambda d: _base(d, faults=[
              Fault("facebook.reel_start", _graph_error(4, "Application request limit reached"), 2),
              Fault("instagram.container", _graph_error(4, "Application request limit reached", 429), 1),
          ]), judge=_recovered_or_told),
    Drill("youtube_upload_error", "YouTube's upload answers 500 once",
          "retried and posted, or the phone is told",
          options=lambda d: _base(d, faults=[Fault("youtube.insert", (500, {"error": {"message": "backendError"}}), 1)]),
          judge=_recovered_or_told),
    Drill("instagram_retry_loop", "Instagram's upload connection breaks on four passes",
          "a fresh container each pass; posted, or delivery_retry_stuck reaches the phone",
          options=lambda d: _base(d, faults=[Fault("instagram.upload", ConnectionError("connection reset by peer"), 4)]),
          judge=_recovered_or_told),
    Drill("first_comment_failing", "every first-comment post fails",
          "the reels still post; the phone is told the comment failed",
          options=lambda d: _base(d, faults=[
              Fault(f"{p}.comment_post", (500, {"error": {"code": 2, "message": "Service temporarily unavailable"}}), 99)
              for p in ("facebook", "youtube")
          ]), judge=lambda r, rep, dl: _comment_told(r, rep)),
    Drill("story_share_off", "Meta's own Facebook reel story never appears",
          "the pipeline posts the Facebook story once itself (#795), or the phone is told",
          options=lambda d: _base(d, facebook_auto_story=False),
          judge=lambda r, rep, dl: _story_told(r, rep)),
    Drill("youtube_split_slot", "another Short already holds the slot hour on YouTube",
          "all three post in the same hour, or the phone is told before the slot",
          options=lambda d: _base(d, after_approval=seed_youtube_sibling),
          judge=lambda r, rep, dl: _not_split(r, rep, dl)),
]  # fmt: skip


def _worker_down(r: Rehearsal, report: Report, deadline) -> tuple:
    warned = _warned(r, deadline, ["dispatch_stalled"])
    ok, actual, _ = _recovered(r, report, deadline, within=timedelta(hours=2))
    actual += (
        "; dispatch_stalled before the slot" if warned else "; no dispatch_stalled before the slot"
    )
    return ok and bool(warned), actual, _said(warned)


def _stopped_or_posted_warned(r: Rehearsal, report: Report, deadline, kinds) -> tuple:
    warned = _warned(r, deadline, kinds)
    posted = _posted(r)
    actual = f"posted {sorted(posted)}; " + (
        "warned before the slot" if warned else "no warning before the slot"
    )
    return bool(warned), actual, _said(warned)


def _comment_told(r: Rehearsal, report: Report) -> tuple:
    posted = _posted(r)
    told = [
        a
        for a in r.about_this_reel(r.alerts())
        if "comment" in f"{a['kind']} {a['reason']}".lower()
    ]
    actual = f"posted {sorted(posted)}; " + (
        "comment failure told" if told else "comment failure not told"
    )
    return len(posted) == len(PLATFORMS) and bool(told), actual, _said(told)


def _story_told(r: Rehearsal, report: Report) -> tuple:
    fb = [s for s in r.rec.sent if s.platform == "facebook" and s.surface == "story"]
    told = [a for a in r.alerts() if "story" in f"{a['kind']} {a['reason']}".lower()]
    actual = f"facebook stories posted by the pipeline: {len(fb)}; " + _step(report, "stories")
    return len(fb) == 1 or bool(told), actual, _said(told)


def _not_split(r: Rehearsal, report: Report, deadline) -> tuple:
    posted = _posted(r)
    hours = {_when(at).replace(minute=0, second=0, microsecond=0) for at in posted.values()}
    warned = _warned(r, deadline)
    split = len(hours) > 1 or len(posted) < len(PLATFORMS)
    actual = (
        "posted "
        + ", ".join(f"{p} {posted[p]}" for p in sorted(posted))
        + ("; split across hours" if split else "; one hour")
    )
    return (not split) or bool(warned), actual, _said(warned or r.about_this_reel(r.alerts()))


# --- the unit drills -----------------------------------------------------------------


def _unit_cached_master(work: Path) -> tuple:
    """A day master blurred under one set of blur inputs, reused after they change."""
    from ...config import Config
    from ...pipeline import blur_gate

    master = work / "day_master.mp4"
    master.write_bytes(b"master")
    before = Config()
    blur_gate.mark_applied(master, before)
    after = Config()
    after.drive.blur_face_conf = before.drive.blur_face_conf + 0.05
    reason = blur_gate.master_blur_inputs_changed(after, master)
    if not blur_gate.blur_required(after):
        return False, "blur is not required under the default config: nothing to check", ""
    return (
        reason is not None,
        f"master_blur_inputs_changed: {reason or 'reused as is'}",
        reason or "",
    )


def _unit_small_text(work: Path) -> tuple:
    """A quote too long for the minimum size, and the place label's backing box (#794)."""
    from .. import day_reels

    refused = ""
    try:
        day_reels.quote_lines(
            "Supercalifragilisticexpialidociouslyunbelievablylongwordthatneverfits"
        )
    except ValueError as exc:
        refused = str(exc)
    vf = day_reels.place_filter("Vernon County", (1080, 1920))
    backed = "box=1" in vf
    actual = f"too-long word: {'refused (' + refused + ')' if refused else 'accepted'}; place label backed: {backed}"
    return bool(refused) and backed, actual, refused


def _unit_place_minimum(work: Path) -> tuple:
    """A place label too long for the line: is it refused, or burned ever smaller?"""
    from .. import day_reels

    place = "Township of " + "Long Name " * 18
    frame = (1080, 1920)
    try:
        boxes = day_reels.text_boxes(frame, place=place.strip())
        day_reels.check_text_boxes(boxes, frame)
    except ValueError as exc:
        return True, f"refused: {exc}", str(exc)
    size = day_reels.place_font_size(place.strip())
    px = boxes["place"][3]
    return (
        False,
        (
            f"a {len(place.strip())}-character place is burned at font size {size} "
            f"(a {px} px tall box), below the quote's minimum {day_reels._QUOTE_MIN_FONT_SIZE}: "
            "the place line has no minimum size"
        ),
        "",
    )


def _unit_photo_story(work: Path) -> tuple:
    """Does anything in this package post or check a photo post's story?"""
    import ast

    package = Path(__file__).resolve().parents[2]
    callers = []
    for path in package.rglob("*.py"):
        if "rehearsal" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "Content":
                kinds = [k.value for k in node.keywords if k.arg == "kind"]
                if any(isinstance(k, ast.Constant) and k.value == "photo" for k in kinds):
                    callers.append(str(path.relative_to(package.parent)))
    actual = (
        ("photo stories posted from " + ", ".join(callers))
        if callers
        else (
            "no code here posts or checks a photo post's story: meta_surfaces.post_stories runs only "
            "for day reels (dispatch-queue); the photo post is the media bridge's"
        )
    )
    return bool(callers), actual, ""


# --- photo placement (pending: the code lands on fix/pre-approve-artifacts) -----------

#: The branch that brings the photo post's placement (Google Photos pull, the journey
#: base's county, the preview's "county only" flag). Until it lands these drills report
#: PENDING; their judgement (:func:`check_photo_placement`) is written and tested now.
PLACEMENT_BRANCH = "fix/pre-approve-artifacts"
#: GPS that counts as the camera's own. GPS read from a mail or a Drive copy is not:
#: those sources rewrite or invent it.
TRUSTED_GPS = ("camera",)


def check_photo_placement(
    placed: Sequence[Dict[str, Any]],
    *,
    notes: str,
    journey_county: str,
    preview: Dict[str, Any],
    stalled: bool = False,
    posted_wrong_place: bool = False,
) -> List[str]:
    """Every way the placement broke the owner's rules; empty when it held.

    ``placed``: the day's photos in the order the run shows them, each
    ``{"name", "captured_at", "label", "gps": (lat, lon) | None, "gps_source"}``;
    ``journey_county`` comes from the journey config (never written here);
    ``preview`` the preview's flags. A label may name only a place the notes name,
    or one the photo's OWN camera GPS backs; with neither, it is the journey base's
    county, and the preview says "county only"."""
    problems: List[str] = []
    times = [str(p.get("captured_at") or "") for p in placed]
    if any(not t for t in times):
        problems.append("a photo has no capture time to order by")
    elif times != sorted(times, key=lambda t: _when(t)):
        problems.append(f"photos are not in capture-time order: {[p['name'] for p in placed]}")
    lowered = " ".join(notes.lower().split())
    unbacked = False
    for photo in placed:
        label = str(photo.get("label") or "").strip()
        trusted = photo.get("gps") is not None and photo.get("gps_source") in TRUSTED_GPS
        in_notes = bool(label) and label.lower() in lowered
        if label and label != journey_county and not in_notes and not trusted:
            problems.append(
                f"{photo['name']}: label {label!r} is not in the notes and no camera GPS backs it"
                + (f" (its GPS came from {photo.get('gps_source')}, which is ignored)"
                   if photo.get("gps") is not None else "")
            )  # fmt: skip
        if not trusted and not in_notes:
            unbacked = True
            if label != journey_county:
                problems.append(
                    f"{photo['name']}: with no place in the notes and no camera GPS the label "
                    f"must be the journey base's county {journey_county!r}, not {label!r}"
                )
    if unbacked and preview.get("county_only") is not True:
        problems.append('the preview does not carry the "county only" flag')
    if stalled:
        problems.append("the run stalled (the photo pull never finished or failed)")
    if posted_wrong_place:
        problems.append("a post went out with a wrong place")
    return problems


# --- the owner's hand edit, then a reply asking for a fix (pending: workspaces) ------

#: Where the email approval flow lives: the workspaces repository, feat/email-approval.
EMAIL_APPROVAL_BRANCH = "workspaces feat/email-approval"


class EmailApprovalFlow:
    """The interface the drill needs from the email approval flow (a stub here; the
    workspaces side provides the real one):

    - ``preview()`` -> ``{"order": [photo ids], "text": str, "sent_at": iso}``, the last
      preview sent to the owner;
    - ``hand_edit(order, text)``: the owner edits the day by hand (the page or app);
    - ``reply(text)`` -> ``{"refused": bool, "reason": str}``: the owner's mail reply;
    - ``previews()`` -> every preview sent, oldest first."""

    def preview(self) -> Dict[str, Any]:
        raise NotImplementedError

    def hand_edit(self, order: List[str], text: str) -> None:
        raise NotImplementedError

    def reply(self, text: str) -> Dict[str, Any]:
        raise NotImplementedError

    def previews(self) -> List[Dict[str, Any]]:
        raise NotImplementedError


def check_hand_edit_then_fix(flow: EmailApprovalFlow) -> List[str]:
    """Drive ``flow``: a hand edit, then a reply asking for a fix. The fix must be
    refused, the hand-edited order and text kept exactly, and a new preview sent."""
    problems: List[str] = []
    before = flow.preview()
    order = list(reversed(before["order"]))
    text = before["text"] + " (edited by hand)"
    flow.hand_edit(order, text)
    sent_before = len(flow.previews())
    answer = flow.reply("Please fix the second paragraph and swap the first two photos.")
    if not answer.get("refused"):
        problems.append("the reply's fix was applied over the hand edit, not refused")
    after = flow.preview()
    if after["order"] != order:
        problems.append(f"the hand-edited order changed: {after['order']} != {order}")
    if after["text"] != text:
        problems.append("the hand-edited text changed")
    if len(flow.previews()) <= sent_before:
        problems.append("no new preview was sent after the refused fix")
    return problems


def _pending_email_flow(work: Path) -> tuple:
    return (
        None,
        (
            f"pending: the email approval flow is in {EMAIL_APPROVAL_BRANCH}; this drill needs "
            "an EmailApprovalFlow adapter over it (preview, hand_edit, reply, previews); the "
            "judgement (check_hand_edit_then_fix) is ready and tested"
        ),
        "",
    )


def _pending_placement(work: Path) -> tuple:
    return (
        None,
        (
            f"pending: the placement code is on {PLACEMENT_BRANCH}, which has not landed "
            "on origin; the judgement (check_photo_placement) is ready and tested"
        ),
        "",
    )


UNIT_DRILLS: List[Drill] = [
    Drill("cached_day_master_blur", "a cached day master was blurred under other blur settings",
          "the master is re-encoded, never reused", unit=_unit_cached_master),
    Drill("text_too_small_or_unbacked", "a quote word too long for the minimum text size; the place label's backing",
          "refused before encoding (never shrunk); place text on a backing box", unit=_unit_small_text),
    Drill("place_label_minimum_size", "a place label far too long for its line",
          "refused before encoding, as a quote is; never burned unreadably small",
          unit=_unit_place_minimum),
    Drill("hand_edit_then_reply_fix", "the owner edits the day by hand, then replies asking for a fix",
          "the fix is refused; his order and text are left exactly as he edited them; a new preview is sent",
          unit=_pending_email_flow),
    Drill("story_missing_on_photo_post", "the day's photo post gets no story",
          "a photo post's stories are posted or checked, or the phone is told", unit=_unit_photo_story),
    Drill("photo_notes_no_places_photos_down",
          "notes name no place, and the Google Photos pull times out or fails",
          "photos in capture-time order; every label the journey base's county from the journey "
          "config; the preview flagged county only; no stall, no wrong place posted",
          unit=_pending_placement),
    Drill("photo_foreign_gps_ignored", "photo files carry GPS that came from a mail or Drive",
          "that GPS is ignored: labels as for a photo with no GPS (the journey base's county)",
          unit=_pending_placement),
]  # fmt: skip

ALL: Dict[str, Drill] = {d.name: d for d in DRILLS + UNIT_DRILLS}


# --- running -------------------------------------------------------------------------


def run_one(drill: Drill, day: Day, config) -> DrillResult:
    if drill.unit is not None:
        work = Path(tempfile.mkdtemp(prefix=f"drill-{drill.name}-"))
        try:
            ok, actual, alert = drill.unit(work)
        except Exception as exc:  # noqa: BLE001 -- a drill that breaks is a failed drill
            ok, actual, alert = False, f"drill broke: {type(exc).__name__}: {exc}", ""
        finally:
            shutil.rmtree(work, ignore_errors=True)
        return DrillResult(
            drill.name, drill.fault, drill.expected, actual, alert,
            None if ok is None else bool(ok), "unit",
        )  # fmt: skip
    rehearsal = Rehearsal(day.day_link, day.root, config, drill.options(day))
    report = rehearsal.run()
    try:
        ok, actual, alert = drill.judge(rehearsal, report, day.deadline or rehearsal.slot)
    except Exception as exc:  # noqa: BLE001
        ok, actual, alert = False, f"judging broke: {type(exc).__name__}: {exc}", ""
    slot = rehearsal.slot or day.deadline
    return DrillResult(
        drill.name, drill.fault, drill.expected, actual, alert, bool(ok), "rehearsal",
        slot.isoformat() if slot else "",
    )  # fmt: skip


def run_drills(
    names: Sequence[str],
    config,
    make_day: Callable[[str], Day],
) -> List[DrillResult]:
    """Run ``names`` (the control first, for the deadline), each on a fresh day from
    ``make_day(name)``."""
    results: List[DrillResult] = []
    deadline = None
    if any(ALL[n].options for n in names):
        control_day = make_day("control")
        control = run_one(ALL["control"], control_day, config)
        deadline = _when(control.slot_at) if control.slot_at else None
        if "control" in names:
            results.append(control)
    for name in names:
        if name == "control":
            continue
        day = make_day(name)
        day.deadline = deadline
        results.append(run_one(ALL[name], day, config))
    return results


def render_table(results: Sequence[DrillResult]) -> str:
    passed = sum(r.ok is True for r in results)
    pending = sum(r.ok is None for r in results)
    lines = [
        f"DRILLS {'FAIL' if failed(results) else 'PASS'} ({passed}/{len(results)} passed"
        + (f", {pending} pending" if pending else "") + ")"
    ]  # fmt: skip
    for r in results:
        lines.append(f"  {r.verdict} {r.name} [{r.level}]")
        lines.append(f"       fault: {r.fault}")
        lines.append(f"       expected: {r.expected}")
        lines.append(f"       actual: {r.actual}")
        if r.alert:
            lines.append(f"       alert: {r.alert}")
    return "\n".join(lines)


def failed(results: Sequence[DrillResult]) -> List[DrillResult]:
    return [r for r in results if r.ok is False]


def as_json(results: Sequence[DrillResult]) -> Dict[str, Any]:
    return {
        "schema": DRILL_SCHEMA,
        "ok": not failed(results),
        "pending": [r.name for r in results if r.ok is None],
        "at": datetime.now(timezone.utc).isoformat(),
        "drills": [{**r.as_dict(), "verdict": r.verdict} for r in results],
    }
