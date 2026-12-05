"""``gomoveshift rehearse``: one day reel, end to end, on a copy, at a simulated clock.

The steps are the ones the posting machine takes, through the same entry points:

1. **copy** -- the data root is a copy, never the live queue (:func:`.sandbox.refuse_live`).
2. **request** -- the day's reel request in the copy's local inbox (or its rows, when
   the copy has it queued already).
3. **queue** -- ``day_reels.process_requests`` (the hourly ``day-reels --apply``): the
   site and photo-post checks, the render (or the render file given, reused), the
   sidecar, and the queue rows on every platform, with the slot the scheduler books.
4. **queue-time checks** -- the drain's own hold check, asked at queue time.
5. **approval** -- the owner's approval through ``day-reels record-approval`` with the
   day page's signed evidence (simulated when the copy has none on record).
6. **before the slot** -- a dispatch pass just before the slot posts nothing.
7. **at the slot** -- ``dispatch-queue --apply`` at the slot: the reel on Facebook,
   Instagram and YouTube, the stories, the Meta first comments.
8. **next day** -- a pass a day later: the YouTube first comment.
9. **never twice** -- one more pass sends nothing.

Each step records pass or fail with its evidence; the report adds the slot and the
simulated post time per platform, what each platform would have received, every
alert raised, every outbound call refused and every write refused.
"""

from __future__ import annotations

import contextlib
import io
import json
import shutil
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .fakes import FakeSite, Fault, Recorder, sha256_of
from .sandbox import Sandbox, mirror_credentials, queue_dir, refuse_live, rehearsal_config, spool_db

REPORT_SCHEMA = "gms.rehearsal/v1"
PLATFORMS = ("facebook", "instagram", "youtube")
#: The drain's cron runs hourly, "for example at :05" (docs/social-publishing-dispatch.md);
#: ``--drain-minute`` sets the posting machine's own minute.
DRAIN_MINUTE = 5
#: Before the slot, the rehearsal runs the hourly cycle (day-reels, drain, health) for at
#: most this long; earlier hours repeat the same checks.
LEAD = timedelta(hours=4)
#: YouTube's first comment is due a day after publish (youtube_comments).
NEXT_DAY = timedelta(hours=24)
#: Hours of day-reels passes a reel held at queue time gets to clear (it is retried hourly).
QUEUE_HOURS = 6


@dataclass
class Step:
    name: str
    ok: Optional[bool]  # None: not run (an earlier step failed or it does not apply)
    evidence: str
    at: str = ""


@dataclass
class Options:
    """What a rehearsal changes from a plain run: the drills set these."""

    render: Optional[Path] = None
    #: When the rehearsal starts (the day-reels pass that queues the reel); now when None.
    start: Optional[datetime] = None
    #: When the day's photo post went live, used only when the copy's spool has none.
    photo_live: Optional[datetime] = None
    #: Approve as the owner when the copy has no decision on record.
    approve: bool = True
    #: The approval's evidence; the day page's current signed format when None.
    approval_evidence: Optional[str] = None
    #: The site shows the day public (as after the day's Approve).
    day_public: bool = True
    #: Every site read answers this HTTP status (a drill's 403).
    site_status: Optional[int] = None
    faults: List[Fault] = field(default_factory=list)
    facebook_auto_story: bool = True
    #: The drain's cron does not run in this window ``(from, to)`` relative to the slot
    #: (the health cron still does).
    worker_down: Optional[tuple] = None
    #: ``(installed, pinned)`` versions the health tick sees; the code root's own when None.
    versions: Optional[tuple] = None
    #: The code root the health tick reads (its venv, its pin); this package's when None.
    code_root: Optional[Path] = None
    #: When the slot the reel would book is known (a drill's control run): alerts are
    #: judged against it even when the reel is never queued.
    deadline: Optional[datetime] = None
    #: Called inside the sandbox before the queue step (a drill's own setup).
    before_queue: Optional[Callable[["Rehearsal"], None]] = None
    #: Called inside the sandbox right after the approval step.
    after_approval: Optional[Callable[["Rehearsal"], None]] = None
    #: Called inside the sandbox at the start of every hourly tick.
    on_tick: Optional[Callable[["Rehearsal"], None]] = None
    #: The minute past each hour the drain's cron runs at.
    drain_minute: int = DRAIN_MINUTE
    #: A plain run raises no alarm about the reel (a drill judges its own alarms).
    expect_quiet: bool = True
    #: Leave the copy without the day's photo post when its spool has none.
    photo_post: bool = True
    #: The render sha256 the simulated approval names; the queued render's when None.
    approval_sha: Optional[str] = None
    #: Wraps the queue step's renderer (a drill's failing render).
    wrap_renderer: Optional[Callable[[Callable], Callable]] = None


@dataclass
class Report:
    schema: str
    day_link: str
    project: str
    ok: bool
    steps: List[Step]
    slot_at: str
    posted_at: Dict[str, str]
    received: List[Dict[str, Any]]
    alerts: List[Dict[str, Any]]
    blocked_outbound: List[str]
    refused_writes: List[str]
    simulated: List[str]
    dropped_env: List[str]
    injected: List[Dict[str, Any]]
    #: Each ``dispatch-queue --apply`` pass's own output, by when it ran.
    passes: Dict[str, str] = field(default_factory=dict)
    #: Health incidents on file at the end (an alert only once pushed: see ``alerts``).
    incidents: List[Dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


class Rehearsal:
    """One rehearsal's state; :func:`rehearse` runs it, a drill reads it afterwards."""

    def __init__(self, day_link: str, root: Path, config, options: Options) -> None:
        self.day_link = day_link.strip()
        self.root = refuse_live(root, config)
        self.options = options
        self.mirrored = mirror_credentials(config, self.root)
        self.config = rehearsal_config(config, self.root)
        self.rec = Recorder()
        self.rec.faults.extend(options.faults)
        self.steps: List[Step] = []
        self.simulated: List[str] = []
        self.project = ""
        self.sha = ""
        self.slot: Optional[datetime] = None
        self.box: Optional[Sandbox] = None
        self.request_file = ""
        #: Each dispatch pass's printed output, by its label (the report's evidence).
        self.outputs: Dict[str, str] = {}
        self.queue_log: List[str] = []

    # --- helpers ---------------------------------------------------------------------
    @property
    def home(self) -> Path:
        return self.root / "home"

    @property
    def inbox(self) -> Path:
        return self.home / "day_reels" / "inbox"

    def step(self, name: str, ok: Optional[bool], evidence: str) -> bool:
        at = self.box.now().isoformat() if self.box else ""
        self.steps.append(Step(name, ok, evidence, at))
        return bool(ok)

    def conn(self) -> sqlite3.Connection:
        from ..queue import open_queue_db

        return open_queue_db(queue_dir(self.root))

    def rows(self) -> List[Dict[str, Any]]:
        conn = self.conn()
        try:
            return [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM deliveries WHERE project_name=? AND shadow=0 ORDER BY id",
                    (self.project,),
                )
            ]
        finally:
            conn.close()

    def _site(self) -> FakeSite:
        trips = self.root / "site" / "journal-trips.json"
        text = trips.read_text(encoding="utf-8") if trips.is_file() else "{}"
        site = FakeSite(self.rec, text, {})
        site.status = self.options.site_status
        if self.options.day_public:
            slug, n = _slug_and_day(self.day_link)
            if slug:
                site.public.setdefault(slug, []).append(n)
        return site

    # --- the run ----------------------------------------------------------------------
    def run(self) -> Report:
        start = self.options.start or datetime.now(timezone.utc).replace(microsecond=0)
        creds = sorted(p.name for p in (self.root / "credentials").glob("*.enc"))
        self.step(
            "copy", True,
            f"data root {self.root} is a copy (not the live queue); credential files present: "
            + (", ".join(creds) or "none") + (f" (mirrored from the live machine: {', '.join(self.mirrored)})" if self.mirrored else ""),
        )  # fmt: skip
        self.box = Sandbox(
            self.root, self.config, start=start, site=self._site(), recorder=self.rec,
            facebook_auto_story=self.options.facebook_auto_story,
        )  # fmt: skip
        with self.box:
            try:
                self._run()
            except Exception as exc:  # noqa: BLE001 -- the report says where it stopped
                self.step("rehearsal", False, f"stopped: {type(exc).__name__}: {exc}")
            alerts = self.alerts()
            self._incidents = self.incidents()
        return self.report(alerts)

    def _seed_drain_history(self) -> None:
        """The posting machine's drain has been running hourly for days: its recorded
        passes are what ``queue_time.drain_period`` reads, so a copy with none would
        look like a drain of unknown rhythm (an hour), and a reel released after an
        outage of a few hours would count as late or not by where the simulated day
        happens to start. The last ``DRAIN_PERIOD_PASSES`` hourly passes before the
        start are written, as the live queue holds them."""
        from .. import queue_time

        now = self.box.now()
        last = self._hour(now) - timedelta(hours=1)
        conn = self.conn()
        try:
            for back in range(queue_time.DRAIN_PERIOD_PASSES):
                queue_time.record_pass(conn, (last - timedelta(hours=back)).isoformat())
        finally:
            conn.close()

    def _run(self) -> None:
        self._seed_drain_history()
        request = self._find_request()
        if request is None and not self.project:
            self.step("request", False, f"no day reel request or queued reel links {self.day_link}")
            return
        self._photo_post()
        if self.options.before_queue:
            self.options.before_queue(self)
        queued = self._queue_until_queued(request)
        if queued:
            self._queue_time_checks()
            approved = self._approve()
            if approved and self.options.after_approval:
                self.options.after_approval(self)
        self._cycles()

    # --- the hourly cycle: day-reels, the drain, the health tick -----------------------
    def tick(self, label: str) -> None:
        """One hour on the posting machine: the drain's pass (unless its cron is down)
        and the health check's tick, at the simulated now."""
        if self.options.on_tick:
            self.options.on_tick(self)
        if not self._worker_down():
            self.dispatch(label)
        else:
            self.outputs[label] = "(the drain's cron did not run)"
        self.health(label)

    def _worker_down(self) -> bool:
        window = self.options.worker_down
        if not window or self.slot_or_deadline() is None:
            return False
        start, end = window
        now = self.box.now()
        return self.slot_or_deadline() + start <= now < self.slot_or_deadline() + end

    def slot_or_deadline(self) -> Optional[datetime]:
        return self.slot or self.options.deadline

    def _hour(self, when: datetime) -> datetime:
        """The drain's next run at or after ``when`` (hourly, at ``drain_minute``)."""
        top = when.replace(minute=0, second=0, microsecond=0) + timedelta(
            minutes=self.options.drain_minute
        )
        return top if top >= when else top + timedelta(hours=1)

    def _cycles(self) -> None:
        target = self.slot_or_deadline()
        if target is None:
            self.step("slot", False, "no slot was booked and none is known to judge alerts against")
            return
        now = self._hour(self.box.now() + timedelta(minutes=1))
        if now < target - LEAD:
            self.box.at(now)
            self.tick("first hour after queueing")
            now = self._hour(target - LEAD)
        sent_before = len(self.rec.sent)
        while now < target:
            self.box.at(now)
            self.tick(f"{now.isoformat()} (before the slot)")
            now += timedelta(hours=1)
        early = [s for s in self.rec.sent[sent_before:] if s.surface == "reel" and _mine(self, s)]
        if self.slot is not None:
            self.step(
                "before the slot", not early,
                f"hourly passes up to the slot: {len(early)} sent early" if early
                else "hourly passes up to the slot sent nothing of this reel",
            )  # fmt: skip
        # The slot's own pass and the hours after it, until the reel is out (or 3 h late).
        for hour in range(4):
            self.box.at(now)
            self.tick(f"{now.isoformat()} (slot +{hour} h)")
            now += timedelta(hours=1)
            if self.slot is not None and len(self.reels_sent()) == len(PLATFORMS) and hour >= 1:
                break
        if self.slot is None:
            self.step("at the slot", False, "the reel was never queued")
            return
        self._verify_posts(_summary(self.outputs))
        self._verify_stories()
        self.box.at(self._hour(target + NEXT_DAY))
        self.tick("next day")
        self._verify_comments()
        count = len(self.rec.sent)
        self.box.at(self.box.now() + timedelta(hours=1))
        self.tick("next cycle")
        again = self.rec.sent[count:]
        self.step(
            "never twice", not again,
            "one more pass sent nothing" if not again else f"sent again: {[s.as_dict() for s in again]}",
        )  # fmt: skip
        if self.options.expect_quiet:
            noise = self.about_this_reel(self.alerts())
            self.step(
                "no false alarms", not noise,
                "no alert named this reel" if not noise
                else "; ".join(f"{a['kind']} at {a['at']}: {a['reason'][:200]}" for a in noise),
            )  # fmt: skip

    def about_this_reel(self, alerts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """The alerts that name this reel or its day (the rest are the copy's other work)."""
        # A request is named by its clip (``local:<clip>.json``) before it is queued as
        # ``day-reel-<clip>``: either names this reel.
        clip = (self.project or "").removeprefix("day-reel-")
        marks = [m for m in (self.project, clip, self.day_link) if m]
        return [a for a in alerts if any(m in f"{a['project']} {a['reason']}" for m in marks)]

    def health(self, label: str) -> None:
        """``health check``'s tick (its own hourly cron): every rule, and the pushes."""
        from ...health.check import run_check

        code_root = self.options.code_root or Path(__file__).resolve().parents[3]
        kwargs = {}
        if self.options.versions is not None:
            kwargs["versions_fn"] = lambda: tuple(self.options.versions)
            kwargs["running_fn"] = lambda: (None, None)
        try:
            out = run_check(
                self.config, incidents_dir=self.root / "incidents", jobs_dir=self.root / "jobs",
                code_root=code_root, staging_sha="rehearsal", now=self.box.now(),
                stages_root=self.root / "stages", youtube_fn=lambda: None, **kwargs,
            )  # fmt: skip
            self.outputs[f"health {label}"] = json.dumps(
                {k: out[k] for k in ("new", "pushed", "resolved", "notes")}, default=str
            )
        except Exception as exc:  # noqa: BLE001 -- the report shows a tick that broke
            self.outputs[f"health {label}"] = f"health check failed: {type(exc).__name__}: {exc}"

    def _find_request(self):
        from ..day_reels import parse_request

        found = None
        for path in sorted(self.inbox.glob("*.json")) if self.inbox.is_dir() else ():
            try:
                request = parse_request(path.name, path.read_text(encoding="utf-8"))
            except ValueError:
                continue
            if (request.journal_url or "").strip() == self.day_link:
                found = request
                self.request_file = path.name
                break
        if found is not None:
            self.project = f"day-reel-{found.video_file_id}"
            self.step("request", True, f"{found.name} in the local inbox: {self.project}")
            return found
        project = self._queued_project()
        if project:
            self.project = project
            self.step("request", True, f"already queued in the copy as {project}")
        return None

    def _queued_project(self) -> str:
        from .. import day_reel_gate

        conn = self.conn()
        try:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM deliveries WHERE project_name LIKE 'day-reel-%' AND shadow=0 "
                    "AND status NOT IN ('cancelled','failed_permanent') ORDER BY id DESC"
                )
            ]
        finally:
            conn.close()
        for row in rows:
            try:
                if day_reel_gate.journal_link(row) == self.day_link:
                    return row["project_name"]
            except Exception:  # noqa: BLE001,S112 -- an unreadable sidecar is another reel's
                continue
        return ""

    def _photo_post(self) -> None:
        """The day's photo post: the copy's spool says when it went live; with none,
        a simulated row (the media bridge's own) at ``photo_live`` or the start."""
        from ..day_reel_schedule import photo_post_live_at
        from .fixture import simulate_photo_post

        spool = spool_db(self.root)
        live = None
        if spool.is_file():
            try:
                live = photo_post_live_at(self.day_link, spool)
            except Exception:  # noqa: BLE001 -- unreadable spool: simulated below
                live = None
        if live is not None:
            self.step("photo post", True, f"the copy's spool has the day's photo post live at {live.isoformat()}")  # fmt: skip
            return
        if not self.options.photo_post:
            self.step(
                "photo post", None, "the copy's spool has no photo post for the day (left so)"
            )
            return
        when = self.options.photo_live or self.box.now()
        simulate_photo_post(spool, self.day_link, when)
        self.simulated.append(f"photo post live at {when.isoformat()} (the copy's spool had none)")
        self.step("photo post", True, f"simulated: the day's photo post live at {when.isoformat()}")

    def _renderer(self):
        from .. import day_reels

        render = self.options.render
        if render is None:
            return day_reels._default_renderer, day_reels._default_privacy_reporter
        given = Path(render)
        receipt = given.parent / "day_reel_receipt.json"
        doc = json.loads(receipt.read_text(encoding="utf-8")) if receipt.is_file() else {}
        # The queue step clears the reel's work folder first; the render given may be in it.
        render = self.root / "reused-render" / given.name
        render.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(given, render)

        def reuse(source, output, mask, **shown):
            shutil.copyfile(render, output)
            evidence = dict(doc.get("evidence") or {})
            evidence["reused_render"] = str(given)
            evidence["shown"] = shown
            return evidence

        if doc.get("privacy_classes"):
            classes = doc["privacy_classes"]
            return reuse, lambda blur: classes
        return reuse, day_reels._default_privacy_reporter

    def _fixture_place(self) -> dict:
        """The synthetic day's clip has no GPS tag: its place is found by the fixture's
        GPX at the clip's stated time (the real GPX rule, ``checked_place``). A copy of
        a real day has no ``gpx`` folder here and keeps the real place check."""
        from .. import day_reels
        from .fixture import FIXTURE_CLIP_TIME

        gpx = self.root / "gpx"
        if not gpx.is_dir():
            return {}

        def place_check(source, place):
            return day_reels.checked_place(
                source,
                place,
                gpx_dir=gpx,
                clip_time=lambda _p: FIXTURE_CLIP_TIME,
                county_of=lambda _lat, _lon: {"county": "County Donegal", "state": ""},
            )

        return {"place_check": place_check}

    def _queue(self, request) -> bool:
        from .. import day_reels
        from ..day_reels import process_requests

        renderer, privacy = self._renderer()
        if self.options.wrap_renderer:
            renderer = self.options.wrap_renderer(renderer)
        outcomes = process_requests(
            _OneRequest(self.inbox, self.request_file),
            state_dir=self.home / "day_reels",
            storage_path=queue_dir(self.root),
            apply=True,
            now_utc=self.box.now().replace(microsecond=0).isoformat(),
            renderer=renderer,
            privacy_reporter=privacy,
            gpu_lock=day_reels.no_gpu_lock,
            **self._fixture_place(),
        )
        # As ``day-reels --apply`` does: a refused or long-held reel reaches the phone.
        from ...cli.handlers.day_reels import _push_request_alerts

        _push_request_alerts(self.home / "day_reels", outcomes, self.box.now().isoformat())
        text = "; ".join(f"{o.state} {o.name}: {o.reason}" for o in outcomes) or "no outcome"
        rows = self.rows()
        platforms = sorted({r["platform"] for r in rows})
        if rows:
            self.slot = _when(rows[0]["scheduled_at"])
            text += f"; rows on {', '.join(platforms)} for {rows[0]['scheduled_at']}"
        self.queue_log.append(f"{self.box.now().isoformat()}: {text}")
        return platforms == sorted(PLATFORMS)

    def _queue_until_queued(self, request) -> bool:
        """The hourly ``day-reels --apply``: a reel held at queue time is tried again
        each hour (as on the posting machine) for ``QUEUE_HOURS``, the drain and the
        health check running in between."""
        if request is None:
            return self.step("queue", True, f"{self.project} is in the copy's queue already")
        for hour in range(QUEUE_HOURS + 1):
            if hour:
                self.box.at(self._hour(self.box.now()))
                self.tick(f"{self.box.now().isoformat()} (while the reel waits to queue)")
                self.box.at(self.box.now() + timedelta(minutes=50))
            if self._queue(request):
                return self.step("queue", True, " | ".join(self.queue_log))
        return self.step("queue", False, " | ".join(self.queue_log))

    def _queue_time_checks(self) -> None:
        from .. import day_reel_gate

        rows = self.rows()
        conn = self.conn()
        try:
            reason = day_reel_gate.hold_reason(conn, rows[0], day_public=lambda link: True)
        finally:
            conn.close()
        self.sha = day_reel_gate.render_sha256(rows[0])
        slot = self.slot.isoformat() if self.slot else "?"
        expected = "waiting for your approval"
        if reason is None:
            self.step("queue-time checks", True, f"nothing holds it; slot {slot}")
        elif expected in reason:
            self.step("queue-time checks", True, f"held only for the owner's approval; slot {slot}")
        else:
            self.step("queue-time checks", False, reason)

    def _approve(self) -> bool:
        from ...cli.handlers import day_reels as day_reels_cli
        from ...cli.parser import _build_parser
        from .. import day_reel_gate

        conn = self.conn()
        try:
            decision = day_reel_gate._decision(conn, self.project)
        finally:
            conn.close()
        if decision is not None:
            ok = (
                decision["state"] == day_reel_gate.APPROVED and decision["media_sha256"] == self.sha
            )
            return self.step(
                "approval", ok, f"on record: {decision['state']} ({decision['evidence']})"
            )
        if not self.options.approve:
            return self.step("approval", None, "no approval on record and none simulated")
        self.box.at(self.box.now() + timedelta(minutes=1))
        evidence = self.options.approval_evidence or page_evidence_for(
            self.day_link, self.box.now()
        )
        args = _build_parser().parse_args(
            [
                "day-reels",
                "record-approval",
                "--project",
                self.project,
                "--sha256",
                self.options.approval_sha or self.sha,
                "--evidence",
                evidence,
            ]  # fmt: skip
        )
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = day_reels_cli.cmd_day_reels(args, self.config)
        said = " ".join(out.getvalue().split())
        if self.options.approval_evidence is None:
            self.simulated.append("the owner's approval on the day page")
        return self.step("approval", rc == 0, f"record-approval exit {rc}: {said}")

    def dispatch(self, label: str) -> str:
        """One ``dispatch-queue --apply`` pass at the simulated now; its output."""
        from ...cli.handlers.dispatch_queue import cmd_dispatch_queue
        from ...cli.parser import _build_parser

        args = _build_parser().parse_args(["dispatch-queue", "--apply"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cmd_dispatch_queue(args, self.config)
        text = out.getvalue()
        self.outputs[label] = text
        self.rec.call("rehearsal", f"dispatch {label}", rc=rc, at=self.box.now().isoformat())
        return text

    def expected_words(self) -> Dict[str, str]:
        from ..day_reel_gate import _record, caption_for

        rows = self.rows()
        record = _record(rows[0])
        return {p: caption_for(record, p) for p in PLATFORMS}

    def reels_sent(self) -> Dict[str, Any]:
        return {s.platform: s for s in self.rec.sent if s.surface == "reel" and _mine(self, s)}

    def _verify_posts(self, summary: str) -> None:
        words = self.expected_words()
        sent = self.reels_sent()
        problems = []
        for platform in PLATFORMS:
            got = sent.get(platform) or next(
                (s for s in self.rec.sent if s.surface == "reel" and s.platform == platform
                 and words[platform] and s.caption == words[platform]),
                None,
            )  # fmt: skip
            if got is None:
                problems.append(f"{platform}: nothing sent")
                continue
            approved = {self.sha}
            if platform == "instagram" and self.sha in self.box.transcodes:
                approved.add(self.box.transcodes[self.sha])  # its in-spec copy of the approved file
            if got.media_sha256 not in approved:
                problems.append(f"{platform}: media {got.media_sha256[:12]} is not the approved render {self.sha[:12]}")  # fmt: skip
            if words[platform] and words[platform] != got.caption:
                problems.append(f"{platform}: words differ from the approved plan")
            if _when(got.at) < self.slot:
                problems.append(f"{platform}: sent at {got.at}, before its slot")
        status = {r["platform"]: r["status"] for r in self.rows()}
        evidence = f"{summary.strip()}; rows: {status}"
        if problems:
            evidence += "; " + "; ".join(problems)
        self.step("at the slot", not problems, evidence)

    def _verify_stories(self) -> None:
        from .. import meta_surfaces

        surfaces = meta_surfaces.brand_surfaces()
        conn = self.conn()
        try:
            meta_surfaces.init_ledger(conn)
            marks = {
                r["surface"]: r["state"]
                for r in conn.execute(
                    "SELECT surface, state FROM meta_surface_posts WHERE content_key=?",
                    (self.project,),
                )
            }
        finally:
            conn.close()
        stories = [s for s in self.rec.sent if s.surface == "story"]
        want = {p: surfaces["reel"].get(meta_surfaces.STORY[p]) for p in ("facebook", "instagram")}
        problems = []
        for platform, how in want.items():
            mark = marks.get(meta_surfaces.STORY[platform])
            if how == "pipeline" and mark not in (meta_surfaces.LIVE, meta_surfaces.ALREADY_LIVE):
                problems.append(f"{platform} story: {mark or 'not posted'}")
            if how == "auto" and mark != meta_surfaces.AUTO_VERIFIED:
                problems.append(f"{platform} story (Meta's own): {mark or 'not checked'}")
        evidence = f"surfaces {want}; ledger {marks}; stories sent {[s.platform for s in stories]}"
        if problems:
            evidence += "; " + "; ".join(problems)
        self.step("stories", not problems, evidence)

    def _verify_comments(self) -> None:
        rows = {r["platform"]: r for r in self.rows()}
        comments = [s for s in self.rec.sent if s.surface == "comment"]
        problems, said = [], []
        for platform, row in rows.items():
            text = (row.get("first_comment_text") or "").strip()
            if not text:
                continue
            got = [c for c in comments if c.platform == platform and c.caption.strip() == text]
            if not got:
                problems.append(f"{platform}: first comment not posted ({row.get('first_comment_error') or 'no error recorded'})")  # fmt: skip
            else:
                said.append(f"{platform} at {got[0].at}")
        evidence = "posted: " + (", ".join(said) or "none")
        if problems:
            evidence += "; " + "; ".join(problems)
        self.step("first comments", not problems, evidence)

    # --- the report --------------------------------------------------------------
    def alerts(self) -> List[Dict[str, Any]]:
        """Every alert that reached the owner's phone, in the ``queue alerts --json`` shape:
        the drain's and the health check's pushes (an incident is an alert once pushed)."""
        from ...console.notify import _readable

        found = []
        for push in self.box.pushes:
            event = str(push.get("event", ""))
            try:
                _, message, _ = _readable(event, push, str(push.get("status", "")))
            except Exception:  # noqa: BLE001 -- the raw status still says it
                message = str(push.get("status", ""))
            found.append(
                {
                    "kind": event,
                    "project": push.get("project") or push.get("incident") or "",
                    "day_link": self.day_link,
                    "slot_at": self.slot_or_deadline().isoformat()
                    if self.slot_or_deadline()
                    else "",
                    "reason": " ".join(str(message).split()),
                    "at": push.get("at", ""),
                }  # fmt: skip
            )
        return found

    def incidents(self) -> List[Dict[str, Any]]:
        from ...health.store import load_all

        rows, _ = load_all(self.root / "incidents")
        return [
            {
                k: r.get(k)
                for k in (
                    "kind",
                    "key",
                    "detected_at",
                    "pushed",
                    "pushed_at",
                    "resolved_at",
                    "detail",
                )
            }  # fmt: skip
            for r in rows
        ]

    def alerted_before(
        self, deadline: Optional[datetime] = None, kinds=None
    ) -> List[Dict[str, Any]]:
        """Alerts pushed before ``deadline`` (the slot), optionally only of ``kinds``."""
        deadline = deadline or self.slot_or_deadline()
        return [
            a for a in self.alerts()
            if a["at"] and deadline and _when(a["at"]) < deadline
            and (kinds is None or any(k in a["kind"] or k in a["project"] for k in kinds))
        ]  # fmt: skip

    def report(self, alerts: List[Dict[str, Any]]) -> Report:
        posted = {p: s.at for p, s in self.reels_sent().items()}
        ok = all(s.ok is not False for s in self.steps) and len(posted) == len(PLATFORMS)
        return Report(
            schema=REPORT_SCHEMA,
            day_link=self.day_link,
            project=self.project,
            ok=ok,
            steps=self.steps,
            slot_at=self.slot.isoformat() if self.slot else "",
            posted_at=posted,
            received=[s.as_dict() for s in self.rec.sent],
            alerts=alerts,
            blocked_outbound=list(self.box.blocked) if self.box else [],
            refused_writes=list(self.box.refused_writes) if self.box else [],
            simulated=self.simulated,
            dropped_env=list(self.box.dropped_env) if self.box else [],
            injected=list(self.rec.injected),
            passes=dict(self.outputs),
            incidents=getattr(self, "_incidents", []),
        )


class _OneRequest:
    """The copy's local inbox showing only the rehearsed day's request (the other
    days in it are not this rehearsal's to render or queue)."""

    def __init__(self, folder: Path, name: str) -> None:
        from ..day_reels import LOCAL_PREFIX, LocalInbox

        self._inbox = LocalInbox(folder)
        self._name = LOCAL_PREFIX + name

    def list_requests(self) -> list:
        return [n for n in self._inbox.list_requests() if n == self._name]

    def read_request(self, name: str) -> str:
        return self._inbox.read_request(name)

    def download(self, file_id: str, dest_dir: Path) -> Path:
        return self._inbox.download(file_id, dest_dir)


def _summary(outputs: Dict[str, str]) -> str:
    """The last drain summary line printed (``attempted=...``)."""
    for text in reversed(list(outputs.values())):
        lines = [line for line in text.splitlines() if line.startswith("attempted=")]
        if lines:
            return lines[-1]
    return ""


def _mine(rehearsal: Rehearsal, sent) -> bool:
    if not rehearsal.sha:
        return False
    if sent.surface != "reel":
        return True
    ours = {rehearsal.sha, rehearsal.box.transcodes.get(rehearsal.sha) if rehearsal.box else None}
    return sent.media_sha256 in ours


def _when(text: str) -> datetime:
    when = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _slug_and_day(link: str):
    import re

    found = re.search(r"/journeys/([a-z0-9-]{1,60})/#day-([0-9]{1,3})$", link or "")
    return (found[1], found[2]) if found else ("", "")


def page_evidence_for(link: str, when: datetime) -> str:
    """The day page's signed approval as the media bridge records it today
    (``day_reel_gate.PAGE_EVIDENCE``), for the simulated Approve."""
    slug, n = _slug_and_day(link)
    entry = sha256_of(f"rehearsal {link} {when.isoformat()}".encode())
    return (
        f"day page {slug}-{n}: signed approve at {int(when.timestamp())} by "
        f"rehearsal@rehearsal.invalid (entry sha256 {entry})"
    )


def rehearse(day_link: str, root: Path, config, options: Optional[Options] = None) -> Report:
    return Rehearsal(day_link, root, config, options or Options()).run()


def render_text(report: Report) -> str:
    """The report as the receipt reads: one line per step, then what went where."""
    lines = [f"REHEARSAL {'PASS' if report.ok else 'FAIL'} {report.day_link} ({report.project or 'no reel'})"]  # fmt: skip
    for step in report.steps:
        mark = {True: "PASS", False: "FAIL", None: "SKIP"}[step.ok]
        lines.append(f"  {mark:4} {step.name}: {step.evidence}")
    lines.append(f"  slot {report.slot_at or '-'}")
    for platform in PLATFORMS:
        lines.append(f"  posted {platform}: {report.posted_at.get(platform, 'not posted')}")
    for sent in report.received:
        words = " ".join(str(sent["caption"]).split())
        lines.append(
            f"  would receive: {sent['platform']} {sent['surface']} at {sent['at']}"
            + (f" media sha256 {sent['media_sha256']}" if sent["media_sha256"] else "")
            + (f" words {words[:120]!r}" if words else "")
        )
    for alert in report.alerts:
        lines.append(f"  alert {alert['kind']} at {alert['at']}: {alert['reason']}")
    for name, items in (("simulated", report.simulated), ("refused outbound", report.blocked_outbound),
                        ("refused write", report.refused_writes), ("dropped env", report.dropped_env)):  # fmt: skip
        for item in items:
            lines.append(f"  {name}: {item}")
    return "\n".join(lines)
