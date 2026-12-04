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

from .fakes import Fault, FakeSite, Recorder, sha256_of
from .sandbox import Sandbox, mirror_credentials, queue_dir, refuse_live, rehearsal_config, spool_db

REPORT_SCHEMA = "gms.rehearsal/v1"
PLATFORMS = ("facebook", "instagram", "youtube")
#: The hourly drain's minute is not known here; a pass this long after the slot stands for it.
PASS_AFTER_SLOT = timedelta(seconds=30)
BEFORE_SLOT = timedelta(minutes=10)
#: YouTube's first comment is due a day after publish (youtube_comments).
NEXT_DAY = timedelta(hours=24, minutes=10)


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
    #: The posting machine's worker does not run at the slot: the first pass after it is
    #: this long after the slot.
    worker_down_for: Optional[timedelta] = None
    #: Called inside the sandbox before the queue step (a drill's own setup).
    before_queue: Optional[Callable[["Rehearsal"], None]] = None
    #: Called inside the sandbox right after the approval step.
    after_approval: Optional[Callable[["Rehearsal"], None]] = None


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
        return self.report(alerts)

    def _run(self) -> None:
        request = self._find_request()
        if request is None and not self.project:
            self.step("request", False, f"no day reel request or queued reel links {self.day_link}")
            return
        self._photo_post()
        if self.options.before_queue:
            self.options.before_queue(self)
        if not self._queue(request):
            return
        self._queue_time_checks()
        if not self._approve():
            self._passes()
            return
        if self.options.after_approval:
            self.options.after_approval(self)
        self._passes()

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
        from ..queue import open_queue_db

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
        when = self.options.photo_live or self.box.now()
        conn = open_queue_db(spool.parent)
        try:
            with conn:
                conn.execute(
                    "INSERT INTO deliveries (project_name, short_index, platform, plan_hash, status, "
                    "first_comment_text, published_at, created_at, updated_at) "
                    "VALUES ('rehearsal-photo-post', 1, 'facebook', 'rehearsal', 'published', ?, ?, ?, ?)",
                    (self.day_link, when.isoformat(), when.isoformat(), when.isoformat()),
                )
        finally:
            conn.close()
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

    def _queue(self, request) -> bool:
        from .. import day_reels
        from ..day_reels import process_requests

        if request is None:  # queued already: nothing to process
            return self.step("queue", True, f"{self.project} is in the copy's queue already")
        renderer, privacy = self._renderer()
        outcomes = process_requests(
            _OneRequest(self.inbox, self.request_file),
            state_dir=self.home / "day_reels",
            storage_path=queue_dir(self.root),
            apply=True,
            now_utc=self.box.now().replace(microsecond=0).isoformat(),
            renderer=renderer,
            privacy_reporter=privacy,
            gpu_lock=day_reels.no_gpu_lock,
        )
        text = "; ".join(f"{o.state} {o.name}: {o.reason}" for o in outcomes) or "no outcome"
        rows = self.rows()
        platforms = sorted({r["platform"] for r in rows})
        ok = platforms == sorted(PLATFORMS)
        if rows:
            self.slot = _when(rows[0]["scheduled_at"])
            text += f"; rows on {', '.join(platforms)} for {rows[0]['scheduled_at']}"
        return self.step("queue", ok, text)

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
            ok = decision["state"] == day_reel_gate.APPROVED and decision["media_sha256"] == self.sha
            return self.step("approval", ok, f"on record: {decision['state']} ({decision['evidence']})")
        if not self.options.approve:
            return self.step("approval", None, "no approval on record and none simulated")
        self.box.at(self.box.now() + timedelta(minutes=1))
        evidence = self.options.approval_evidence or page_evidence_for(self.day_link, self.box.now())
        args = _build_parser().parse_args(
            ["day-reels", "record-approval", "--project", self.project, "--sha256", self.sha,
             "--evidence", evidence]  # fmt: skip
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

    def _passes(self) -> None:
        if self.slot is None:
            self.step("slot", False, "no slot was booked")
            return
        sent_before = len(self.rec.sent)
        if self.box.now() < self.slot - BEFORE_SLOT:
            self.box.at(self.slot - BEFORE_SLOT)
            self.dispatch("before the slot")
            early = [s for s in self.rec.sent[sent_before:] if s.surface == "reel" and _mine(self, s)]
            self.step(
                "before the slot", not early,
                f"pass at {self.box.now().isoformat()}: " + (f"{len(early)} sent early" if early else "nothing of this reel sent"),
            )  # fmt: skip
        delay = self.options.worker_down_for or timedelta(0)
        self.box.at(self.slot + PASS_AFTER_SLOT + delay)
        if delay:
            self.simulated.append(f"the posting machine's worker did not run for {delay} after the slot")
        output = self.dispatch("at the slot")
        summary = [line for line in output.splitlines() if line.startswith("attempted=")]
        self._verify_posts(summary[-1] if summary else output.strip()[-300:])
        self.box.at(self.box.now() + timedelta(hours=1))
        self.dispatch("an hour after the slot")
        self._verify_stories()
        self.box.at(self.slot + NEXT_DAY + delay)
        self.dispatch("next day")
        self._verify_comments()
        count = len(self.rec.sent)
        self.box.at(self.box.now() + timedelta(hours=1))
        self.dispatch("next cycle")
        again = self.rec.sent[count:]
        self.step(
            "never twice", not again,
            "one more pass sent nothing" if not again else f"sent again: {[s.as_dict() for s in again]}",
        )  # fmt: skip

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
        """Every alert the owner would have had: phone pushes and health incidents."""
        found = []
        for push in self.box.pushes:
            reason = push.get("status") or push.get("message") or ""
            found.append(
                {"kind": push.get("event", ""), "project": push.get("project", ""),
                 "day_link": self.day_link, "slot_at": self.slot.isoformat() if self.slot else "",
                 "reason": reason, "at": push.get("at", ""), "source": "push"}  # fmt: skip
            )
        incidents = self.root / "incidents"
        for path in sorted(incidents.glob("*.json")) if incidents.is_dir() else ():
            try:
                row = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            found.append(
                {"kind": row.get("kind", ""), "project": row.get("project", ""),
                 "day_link": self.day_link, "slot_at": self.slot.isoformat() if self.slot else "",
                 "reason": str(row.get("detail") or row.get("reason") or ""),
                 "at": row.get("detected_at", ""), "source": "incident"}  # fmt: skip
            )
        return found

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
        lines.append(f"  alert {alert['kind']} at {alert['at']} ({alert['source']}): {alert['reason']}")
    for name, items in (("simulated", report.simulated), ("refused outbound", report.blocked_outbound),
                        ("refused write", report.refused_writes), ("dropped env", report.dropped_env)):  # fmt: skip
        for item in items:
            lines.append(f"  {name}: {item}")
    return "\n".join(lines)
