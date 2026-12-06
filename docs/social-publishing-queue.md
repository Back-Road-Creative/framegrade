# Social publishing queue

`gomoveshift/publishing/queue.py` is a durable, per-delivery SQLite spool —
the storage half of publishing. The planning half (`models.py`/`plan.py`)
is deliberately **not** imported here; `plan_hash` is a plain `str`.

## Storage & schema

`<config.seo.storage_path>/social_queue.sqlite3`, WAL mode (`storage_path`
resolved by callers, same pattern as `content_ledger._default_ledger_path`).
The DB file and its `.schema.lock` are `chmod`'d group-writable (`0o664`)
by whichever process creates them, regardless of that process's umask —
the spool may be shared by more than one OS user, and SQLite/`os.open` both request
0o664 explicitly, so an unmasked request is the only way another user
can still open it read-write. One row per `(project_name, short_index, platform, plan_hash)` (unique). A
partial unique index over non-terminal statuses enforces **at most one
ACTIVE delivery per `(project_name, short_index, platform)`** in the DB —
`enqueue()` with a different `plan_hash` while one is in flight raises
`sqlite3.IntegrityError`. A second, independent partial unique index over
`status='published'` rows enforces **never republish a delivered short**:
once a `(project_name, short_index, platform)` reaches `published` (a
terminal status the active index deliberately excludes, so a cancelled row
stays re-enqueueable), `enqueue()` with a new `plan_hash` for that same
3-tuple returns the existing published row's id and inserts nothing — never
raises, same idempotent shape as an exact 4-tuple match.

**Column contract — `platform_post_id` vs `permalink`:** `platform_post_id`
is ALWAYS a bare platform id (a YouTube playlist id, an Instagram media
id, …) — never JSON, never any other encoding. Every adapter writes the
same shape, so a reader (reconciliation, a status export, the "prove a
post published" runbook) never guesses a per-platform encoding. `permalink`
is a dedicated column holding the platform's public URL for the delivery
when the platform returns one (Instagram does; YouTube's playlist id is
not a permalink and the column stays `NULL` there). Both are set together
via `transition(..., platform_post_id=..., permalink=...)`.

**Column contract — `shadow`:** `0` (the default) is a real delivery; `1`
marks a REHEARSAL that must never be published. `dispatch._select_due`
filters `shadow = 0`, so a shadow row is invisible to every drain path —
the CLI, a scheduled drain, and any future worker — rather than being skipped inside
the drain loop where a different caller could bypass the check. That is the
difference between "shadow mode is safe" and "shadow mode is safe as long
as nobody runs `dispatch-queue --apply`". Set it with
`enqueue-plan --shadow`; rows written before this column existed default to
`0`, because they are live ammunition.

**Column contract — `sidecar_path`:** the exact publish-plan sidecar file
(`<project>_publish_plan.json`) a delivery was enqueued from, recorded by
`enqueue()` at insert time. A real run's sidecar lives in the run's OWN
output dir, not one shared flat directory, and a queue can hold deliveries
from several runs (or drives) at once — see "Enqueue from the publish-plan
sidecar" and `cli/handlers/dispatch_queue.SidecarRecordLoader` below.
`NULL` for a row enqueued before this column existed or by a caller that
doesn't know the sidecar's path.

**Column contract — `published_at` / `published_at_source`:** `published_at`
is the moment THIS QUEUE recorded the publication, never the platform's own
publish time — a human confirming a TikTok inbox draft
(`console.pubqueue.mark_published`) can click hours or days after the post
actually went live, and TikTok's `status/fetch` payload carries no
publication timestamp of its own, so no true platform time is available and
none is invented. `published_at_source` names which of four provenances set it — `PUBLISHED_AT_OPERATOR_CONFIRMED` (human click, least trustworthy), `PUBLISHED_AT_PLATFORM_RECONCILED` (delayed poll, unknown lag), `PUBLISHED_AT_PLATFORM_CONFIRMED` (call returned success, seconds-accurate), or `PUBLISHED_AT_PLATFORM_SCHEDULED` (the platform accepted it and named a later time). `transition(..., new_status="published")` raises unless one is passed; `NULL` predates this column, never guessed.

**Column contract — `platform_published_at`:** when the platform itself goes live with the delivery, as the platform stated. Distinct from `published_at`, which is when THIS queue handed it over. The YouTube path uploads with `status.publishAt` + `privacyStatus=private` (or, for a Short already due, `public`), so its insert returning success is an acceptance, not a publication — labelling that `platform_confirmed` ("within seconds of the real publish time") overstated the evidence by the whole length of the schedule, and the real instant, which YouTube had just been told, was thrown away. The adapter now records the same value it handed to `upload_video` (for a public upload, the moment it was sent), never a re-derived one, so the receipt and the API body cannot disagree.

**Facebook defers server-side as well.** `make_facebook_handler` never passed a
`scheduled_publish_time`, so `record.schedule` — the slot the scheduler picked for this short — was
ignored and every reel published the moment the queue drained it.
`facebook_adapter.due_schedule(record)` now resolves it: the per-platform slot
(`ScheduleWindow.scheduled_at_utc_by_platform["facebook"]`) wins over the shared one, because the plan builder
lists a platform there only when it actually resolved a different hour for it, so using the shared
slot would publish at a time the scheduler deliberately moved this platform off. A slot less than
`MIN_SCHEDULE_LEAD` (10 minutes) away returns `None` rather than raising: the queue drains *at* or
just after the slot, so "under ten minutes away" means the moment has arrived and publishing now IS
honouring the schedule — handing it to the API instead would raise `ScheduleWindowError`, which the
handler classifies as permanent, on every normal delivery. A slot past `MAX_SCHEDULE_LEAD` still
raises, because that is a genuine mistake and failing visibly beats publishing months early. The
`video_state`/`scheduled_publish_time` parameters stay an override for a caller that names both. A
reel the API merely *accepted* records `PUBLISHED_AT_PLATFORM_SCHEDULED` plus the same instant
handed to `finish_upload`; one that really published on the call keeps `platform_confirmed` and a
`NULL` `platform_published_at`.

`platform_published_at` is accepted by `transition()` only on the move to `"published"`, only alongside `PUBLISHED_AT_PLATFORM_SCHEDULED`, and that source in turn *requires* it: "scheduled" is a claim that a specific later time is known, and without one it says less than `platform_confirmed` while sounding like more. The other two platform sources already claim to be the publish moment, so carrying a second, different time beside one of them would be two claims about one event with nothing to say which a reader should believe. The value is parsed as ISO-8601 before it is stored — an unparseable string reads as a real platform receipt on every surface downstream. The console shows it: the delivery detail page labels the source "platform scheduled (publishes later)" and names both moments, and the queue list gives the `published` group a "Publishes at" column, because a scheduled row sits there for having finished with the QUEUE, not for being live. Until the console learned the source it fell through to "unknown (legacy)" — the most precise evidence this queue can hold, labelled as none at all. It ALTERs idempotently onto a live DB and stays `NULL` for legacy rows and for every path that publishes immediately: an honest unknown, never derived from `published_at`, which would be a fabricated platform receipt.

**Column contract — `destination_account`:** WHICH account the delivery landed on, as the adapter that published it held the identifier. `platform` says "facebook"; it does not say which Page, and until this column existed nothing did — `facebook_adapter` held `page_id` and `instagram_adapter` held `ig_user_id`, both taken from the brand's credentials at construction and both discarded once the post returned. So a published row proved a post existed and could not say whose feed it was in. That was tolerable while one operator ran one set of credentials; it is not, now that brands are a tenant boundary and credentials are rotated and mistyped. A delivery that went to the wrong Page was indistinguishable on every surface from one that went to the right one.

The value is read off the HTTP CLIENT (`FacebookReelsAdapter.account_id` / `InstagramReelsAdapter.account_id`), because the client is the object holding the credential that was actually used — the adapter above it never sees one. Both publish paths go through a local `_account_of`, which returns `None` for a client exposing no account identity (an injected test double, or a future client for a platform with no such notion); that tolerance is why a test pins `account_id` on each real client, since a rename would otherwise turn every receipt into `NULL` with nothing failing.

It is accepted by `transition()` only on the move to `"published"` — an account name on a queued or failed row claims something landed there when nothing did — and it is never re-derived later from whatever credentials are loaded now: those can have been rotated or corrected since, so a derived value would rewrite history to agree with the present configuration, which is exactly the question a reader is asking. A blank or whitespace-only value is REFUSED rather than stored: `""` is not an unknown, it is a stored answer that reads as one on every surface while being indistinguishable from a bug that dropped the real value. The once-only guarantee rides on the same CAS as `published_at` — the UPDATE is gated on a non-terminal status, so a reconcile running after a credential rotation cannot rewrite where the post actually went. It ALTERs idempotently onto a live DB and stays `NULL` for legacy rows.

**First comments — `first_comment_text` / `first_comment_posted_at` /
`first_comment_error` / `first_comment_attempts`:** every short published on YouTube, Instagram and
Facebook gets a first comment linking its full drive (the parent long-form
video): `🎬 Watch the full drive: https://youtu.be/<parent_lf_video_id>`,
built by the one function `first_comment.full_drive_comment_text`.
**TikTok gets none** — the Content Posting API has no comment endpoint, so
its rows never carry text.

- **Enqueue.** `enqueue_from_plan_sidecar` sets `first_comment_text` from
  the record's `parent_lf_video_id` for youtube/instagram/facebook rows and
  leaves it `NULL` for tiktok (a record without a parent id is warned about
  and left for backfill; it never blocks the enqueue). A row whose own slot
  (`scheduled_at_utc_by_platform`, else `scheduled_at_utc`) is before the
  record's `parent_lf_publish_at`, or where either time is missing or has no
  timezone, gets no text: a scheduled parent is private until it publishes, so
  the link would not play. `first_comment.parent_is_public_at` is the one rule;
  the Short's reviewed and plan descriptions use it too.
- **Backfill.** `enqueue_from_plan.backfill_first_comment_text` fills rows
  whose text is `NULL`/empty from the row's `sidecar_path` record (matched on
  project + `short_index`). Idempotent; a posted row is never touched; an
  unreadable sidecar, missing parent id, or a row whose `scheduled_at` is
  before the drive is public is skipped with a WARNING and never raises. `dispatch-queue` runs it once per run, before the drains, when any
  of the three platforms is routed `first_party`.
- **Selection.** `queue.select_due_first_comments` returns rows with a
  text, no `first_comment_posted_at`, a publish at least
  `FIRST_COMMENT_DELAY_S` (300s, 5 minutes) in the past, and a comment
  target. The publish age comes from a real labelled publish moment
  (`published_at` AND `published_at_source`). A `published` row with no
  source (published before `published_at_source` existed: early rows) is due once its `updated_at` and its
  `scheduled_at` (when set) are that old: the move to published stamps
  `updated_at` and later writes only move it forward, so it bounds the
  publish from above. The bare, unlabelled `published_at` is never
  trusted. At most `FIRST_COMMENT_BACKLOG_PER_PASS` (1) of these per
  platform per pass, untried rows first: all 20 at once would put the same
  link under every post within a minute. Each row carries
  `comment_target_id`: the YouTube **video** id (`platform_upload_id` —
  `platform_post_id` is the playlist there) or the IG media / FB reel id
  (`platform_post_id`). **A paused platform
  (`is_platform_paused`) is excluded**, so nothing comments while an
  operator hold is on.
- **Posting.** `youtube_comments.drain_first_comments` uses
  `commentThreads().list` then `commentThreads().insert` (needs
  `youtube.force-ssl`);
  `meta_comments.drain_meta_first_comments` calls
  `InstagramReelsAdapter.post_comment` / `FacebookReelsAdapter.post_comment`
  (`POST {graph}/{id}/comments`, needs `instagram_manage_comments` /
  `pages_manage_engagement`). Adapters are built lazily, only when a row is
  due, and only for platforms routed `first_party`.
- **Never a second copy.** Before each post the poster reads the comments
  already there: the Instagram/Facebook adapter `GET {graph}/{id}/comments`
  (at most `first_comment.COMMENT_CHECK_MAX_PAGES` pages of 100), YouTube
  `commentThreads().list` on the video (at most
  `youtube_comments.COMMENT_CHECK_MAX_PAGES` pages of 100, 1 quota unit a
  page). When one already carries exactly the text, it is recorded as the
  first comment and nothing is posted. So a comment the platform created
  whose answer was lost to a read timeout (Graph
  reads with a 30 s timeout, googleapiclient with 60 s) is found on the next
  pass, not posted again. A check that fails posts nothing and the row
  retries; past the page cap the post goes ahead. A 2xx answer that is not
  a JSON object with a `data` list counts as a failed check, never "no
  comments". The check sends the token as an `Authorization: OAuth` header,
  not in the query string, so a network error's URL cannot carry it into
  `first_comment_error`.
- **Errors.** A permission/scope error is recorded on `first_comment_error`,
  logged once per pass naming the permission, never raised, and the row stays
  retryable. Any other error is recorded and counted `failed` per row; one
  bad row never aborts the pass. Success sets `first_comment_posted_at`.
- **Giving up.** A refusal because of the post itself adds one to
  `first_comment_attempts`; after `FIRST_COMMENT_MAX_ATTEMPTS` (8) the row
  is never selected again. Its post is gone (a short taken down by hand)
  or closed to comments, and a scheduled pass would otherwise call the
  platform about it forever. YouTube: a 4xx such as 404 `videoNotFound` or
  403 `commentsDisabled`. Instagram/Facebook: the adapter's
  `*PermanentError` (a deleted reel is Graph code 100). Nothing else counts:
  a 5xx, a rate limit or spent quota, a lapsed token, a missing scope or a
  network failure says nothing about the post, so an overnight outage never
  uses up a live short's tries. A refused Meta token (`*AuthBlockedError`)
  also pauses that platform (`queue.pause_for_auth`), as the publish drain
  does, and the pass stops trying its other rows; resuming it makes them due.
- **Output.** Each drain prints `first_comment: posted=N failed=N
  [needs_reauth=1]` above the summary. A scheduler may keep only a pass's
  last line, so the summary line adds the two drains up too:
  `first_comment_posted=N first_comment_failed=N
  first_comment_needs_reauth=youtube,meta`, each only when non-zero
  (`meta` is the one Meta app behind Instagram and Facebook).

`open_queue_db` upgrades an existing DB file created before the
`permalink`, `shadow`, `sidecar_path`, `published_at_source`, or
`first_comment_*` columns existed: schema creation stays
`CREATE TABLE IF NOT EXISTS` (which never adds a column to a pre-existing
table), so it is followed by a `PRAGMA table_info` check that runs
`ALTER TABLE deliveries ADD COLUMN permalink TEXT` (and the equivalent for
`shadow`, `sidecar_path`, `published_at_source`, and the four
`first_comment_*` columns) when the column is missing.
`first_comment_attempts` is `INTEGER NOT NULL DEFAULT 0`, so rows already
in the queue read 0: a `NULL` is never under the cap and would stop every
first comment. No data-migration
path is needed for the initial column adds.

States: `queued -> staging -> staged -> submitting -> processing ->
published`; failures `retry_wait`, `auth_blocked`, `failed_permanent`.
Terminal (`published`, `failed_permanent`) is enforced in the `UPDATE ...
WHERE` clause itself, not just via `expected_status`.

## API & network I/O

`open_queue_db`, `enqueue`, `transition` (compare-and-set), `acquire_lease`,
`find_delivery` — see docstrings in `queue.py`. No network I/O may occur
under a write transaction: every function is one short statement inside its
own `with conn:` block with no callback seam.

## Enqueue from the publish-plan sidecar

`gomoveshift/publishing/enqueue_from_plan.py` — `enqueue_from_plan_sidecar(conn,
sidecar_path)` is the reader that bridges Phase D's
`<project_name>_publish_plan.json` sidecar (writer:
`_emit_publish_plan_sidecar` / `_serialize_publish_plan` in
`gomoveshift/pipeline/drive_phases/phase_d.py`) into this queue. For every
short in the sidecar, it calls `enqueue()` once per platform in that
short's `routes.selected` (a platform absent from `selected` gets no row),
using the record's `reviewed_plan_hash` as the queue's `plan_hash` and the
sidecar's own resolved path as `sidecar_path` — so the drain reads back
exactly the file that produced the row, never a directory guess.

- **Idempotent by construction**: re-running over the same sidecar enqueues
  zero new rows — `enqueue()` is already idempotent on the exact
  `(project_name, short_index, platform, plan_hash)` 4-tuple. The reader
  reports which rows were new vs. already present via `EnqueueResult`
  (`.enqueued`, `.already_present`, and the matching `_count` properties).
- **Plan-changed conflict surfaces loudly**: when a DIFFERENT `plan_hash` is
  already ACTIVE for the same `(project, short_index, platform)` —
  `enqueue()`'s `sqlite3.IntegrityError` — the reader re-raises as
  `DeliveryPlanConflictError`, naming the project, short index, platform,
  and both the active and incoming `plan_hash`. Never swallowed.
- **Final-text review at enqueue**: for every Short routed to YouTube, the reader asks
  `youtube_adapter.short_review_refusal` (the review dispatch runs) before spooling. A
  refused Short is enqueued on no platform; it is listed in `EnqueueResult.refused` and
  raises one `short_review_refused` health incident (`health.store.new_incident`, key
  `short_review_refused:<project>:<short_index>`, one open row however often enqueue
  re-runs, replaced only when the reason changes). The plan's other Shorts still enqueue.
  The row carries a `detail` line (project, Short index, reason) that `health check` pushes.
  The refused Shorts are also left out of `enqueue-plan`'s rolling-ceiling and anti-spam counts.
  `enqueue_from_plan_sidecar(..., review=False)` skips the check. `enqueue-plan`
  prints the refusals on a dry run (writing nothing) and on `--apply` (`refused=N`).
  The plan builder (`plan_builder.build_publish_plan`) first drops a Short's unreviewable
  tags with `reviewable_short_tags`, the filter `queue sync-plan-tags` applies, and logs
  a warning for a Short that still fails.
- **Which posts get stories**: every one. Owner, 2026-12-05: every Facebook and
  Instagram post and reel gets its stories, every time. The recurring story pass
  (`dispatch-queue`) and `queue share-story` select by delivery state, never by project
  name: any published, non-shadow Facebook or Instagram video delivery qualifies (day
  reels `day-reel-*`, `queue enqueue-asset` reels `asset:<sha8>`, long-form Shorts such
  as `nctopa-*` and `ireland-*`). Photo deliveries are left to the photo ledger
  (`meta_surfaces.photo_contents`), by upload kind. Once the feed delivery is confirmed
  published, the pass posts the Instagram story and checks Facebook's own card (posting
  it once if Meta made none), within `meta_surfaces.STORY_POST_WINDOW` (24 hours) of the
  feed post going live. A plan's first short is keyed by the bare project name, a later
  one `<project>#<short_index>`. The plan is the row's recorded sidecar path or, when that file is
  gone (the run's output moved), `<project>_publish_plan.json` under `seo.storage_path` or the
  output dir (`plan_io.resolve_plan_path`, also used by `drive_cadence`'s sidecar lookup). A post
  whose plan is still unreadable is reported ONCE as a `META STORY FAILED` alert
  (`meta_surfaces.note_plan_unreadable`, one `meta_surface_alerts` row per post) and the pass goes
  on; later passes stay quiet. The recurring pass leaves out,
  before reading any plan, a post whose every feed post went live more than
  `meta_surfaces.STORY_LIFETIME` (the window plus 2 hours) ago, so a months-old reel is
  neither read nor reported; `queue share-story` still finds any live post. `tests/test_reel_stories_hand_closed.py`
  walks every name shape and fails if a project-name filter returns.
- **The same content never queues twice under two names**: the queue's own
  uniqueness knows a row only by `(project, short_index, platform)`, and a day reel is
  `day-reel-<drive file id>`, so it and the drive Short of the same footage both went
  out. Every row now stores `content_sha256` (the record's media sha256) and, on
  YouTube, `content_title_key` (the title before its closing hashtags, whitespace
  collapsed, lowercased). A record whose sha or title another row on the same platform
  already holds under a different `(project, short_index)` is refused on every platform
  through the same path as a review refusal (`EnqueueResult.refused`, one
  `duplicate_content_refused` incident); the other records still enqueue. Only a row that
  is active, `published` or `missing_remote` counts (`queue.content_twin`); a `cancelled`
  or `failed_permanent` row, or a shadow row, blocks nothing. Rows queued before these
  columns existed hold `NULL` and are not compared. `day-reels` records such a reel as
  refused.
- **No two YouTube posts on one channel say the same thing**
  (`publishing/youtube_distinct.py`): two texts are near-identical when their fact words
  match (case, accents, punctuation, emoji, links, closing hashtags and filler such as
  "drive", "4k", "pov" dropped), or when both have ten or more and a word-level ratio of
  0.9 or more. A number is a fact: "Mar 5, 2nd stretch" and "Mar 5, 3rd stretch" are
  distinct, "Tryon" and "Tryon drive 🚗" are not. It compares the title and the
  description the adapter sends (a reviewed Short's `Drive through <place>` line, which
  now carries a stamped title's stamp and its other backed words -- "38 seconds", "on a
  Friday" -- so two drives filmed the same day, whose Shorts both open "Sep 19, 1st
  stretch", send different descriptions whenever their titles differ) over the channel's
  live rows: queued, in flight,
  and published in the last 60 days. Enqueue refuses such a Short like a twin (one
  `near_duplicate_text_refused` incident); the YouTube adapter re-checks against rows
  that reached YouTube before each insert; and every drain pass holds the later of two
  colliding queued rows. A hold parks the row at `needs_operator` with
  `error_class=near_duplicate_text` and the reason; it is never uploaded or deleted, and
  raises a `delivery_needs_operator` incident.
- **A near-identical Short heals itself before it is refused or held**
  (`publishing/youtube_text_heal.py`): enqueue and the drain sweep first try the
  generator's stamped title, `"{Mon} {D}, {N}th stretch: {body}"`, built from the Short's
  own recording day, its position in that day (`plan_bracket_sync.ordinal_basis`), its
  measured length and its title's place, with the generator's body templates, in a fixed
  order. A candidate is taken only when the final-text review agrees, the payload fits,
  no live title shares its first three words and the near-identical rule (unchanged)
  finds nothing near it; the sidecar then takes it atomically (`reviewed_plan_hash`
  kept). No model is called. When none passes, the Short is refused or held as before.
- **Refused or held Shorts run again once per release** (`publishing/refusal_rerun.py`):
  every enqueue refusal (`short_review_refused`, `duplicate_content_refused`,
  `near_duplicate_text_refused`) and every near-identical hold records the code that
  judged it (the installed `gomoveshift-video` version, `+<commit>` when readable) in the
  queue's `refusal_reruns` table, and the incident carries it too. Each
  `dispatch-queue --apply` pass runs every item not yet judged on the running code once
  through its normal path (`enqueue_from_plan_sidecar` with `only=`, or the
  near-identical check and heal for a hold), then records the running version: it never
  runs twice on one release. One that passes is queued for its plan slot (a hold goes
  back to `queued`) and its incident is resolved; one refused again keeps its incident,
  re-written (and pushed) only when the reason changed. A refusal from before this
  table counts as unjudged and runs once. Never run again: a Short with a `cancelled` row
  (the owner's Reject, a discarded day reel), a refusal incident a person resolved, rows
  parked at `needs_operator` for any other reason, and privacy holds (no refusal state).
  The three refusal kinds push as `health_short_not_queued`, once each.
- **Untrusted-input handling**: the sidecar is JSON on disk, so malformed
  JSON, a missing key, a wrong-typed field, or a platform outside
  `KNOWN_PLATFORMS` (`gomoveshift/publishing/models.py`) raises
  `PublishPlanSidecarError` naming the sidecar's file path — never a bare
  `KeyError`/`TypeError`.



## The `enqueue-plan` CLI command — and why the gate lives here

`gomoveshift enqueue-plan <pipeline_state.json>`
(`cli/handlers/enqueue_plan.py`) is what actually calls
`enqueue_from_plan_sidecar`. Before it existed the chain had a hole: Phase D
wrote the sidecar and `dispatch-queue` drained the queue, but nothing put
deliveries into it.

**Shorts publish automatically; no human review is required.** Every drive
runs `--no-review`, so no Gate C/D answer is recorded, and that absence does
not block the queue: shorts publish without a manual upload step.
A successful publish run (Phase D done, `youtube_upload` on, no skip flag)
calls this handler with `--apply` itself — `pipeline/auto_enqueue.py`, hooked
into `DriveOrchestrator.run` before the DoD validator. A refusal from it is a
run error, never a silent skip.

When a human *did* confirm Gate C/D, `review_gate` records
`gate_cd_confirmation_hash` over every `*_publish_plan.json` sidecar, and the
command still refuses when that confirmation carries no hash or the
recomputed hash no longer matches — the plan changed after it was reviewed,
so what was approved is not what would be published.

`--apply` also runs a series of whole-plan-refused gates, in order, before
any queue write — each reports every violation across every sidecar at
once (not just the first) and, on any hit, nothing is spooled: media
verification (`verify_media`), privacy status, the rolling 7-day
per-platform ceiling, the batch anti-spam gate, and
payload-field text limits (`publishing.models.validate_payloads`, limits
table in `pipeline.encoding_constants.PAYLOAD_LIMITS` next to the media
rendition limits): a short whose YouTube title/description/tags,
Instagram caption, Facebook description, or TikTok caption exceeds the
platform's documented length is refused here, before the platform API
ever sees it.

Dry-run by default, like `publish-journal` and `dispatch-queue`: without
`--apply` nothing is written. A run with no sidecar (every route `off`) is
success, not an error.

A `DeliveryPlanConflictError` stops the command rather than continuing to
the next sidecar: the plan moved under an in-flight delivery, and enqueuing
the remaining shorts would spool a partially-conflicting run.

### Shadow runs

`gomoveshift enqueue-plan <state> --apply --shadow` spools the whole plan
with `shadow = 1`. Every row is real — same plan hash, same platforms, same
idempotency — but no drain path can select it, so the run proves the chain
end to end and leaves nothing a scheduled drain can fire. `dispatch-queue` reports
the held-back count on its own line (`shadow (never published): N`) so the
rows do not read as stuck deliveries.

To promote a rehearsal to a real run, clear the shadow rows and re-enqueue
without `--shadow`; there is deliberately no in-place flip, because "make
this ammunition live" should be an explicit re-enqueue against a reviewed
plan, not a status update.

### End-to-end order

1. Phase D writes `<project>_publish_plan.json` (only when a route is `first_party`, and
   only on a publish pass: an audit pass never writes or rewrites it, so the plan this
   command reads is always one that the verified-place and hand-title gates enforced on).
2. Gate C/D — optional human review; when answered it records the confirmation hash.
3. `gomoveshift enqueue-plan <state> --apply` — run automatically at the end of a successful
   publish drive (`pipeline/auto_enqueue.py`); by hand only to re-spool. Spools deliveries (add `--shadow` to rehearse),
   recording each row's `sidecar_path`. `--max-shorts N` spools only the N lowest-ranked
   shorts (a scale-back). The cap is applied in memory over the approved plan: the sidecar is
   never rewritten, so a Gate C/D content hash keeps describing what a human reviewed, and
   enqueue-time media verification covers only the shorts that will actually be spooled.
   Editing a human-confirmed plan file to drop shorts instead flips that hash and the command
   refuses.
4. `gomoveshift dispatch-queue --apply` — drains them (also the scheduled path).
   `SidecarRecordLoader` resolves each delivery's record from its own
   `sidecar_path` when the column is set, falling back to
   `--sidecar-dir`/`<project>_publish_plan.json` only for rows that predate
   that column — so `--sidecar-dir` is no longer load-bearing for rows
   enqueued since the column was added, even when a run's output lives on a
   different drive than `seo.storage_path`.

## A delivery is not due before its planned publish time

`_select_due` gated only on `next_attempt_at`, which `enqueue` leaves NULL — so every queued row
was due the instant it was spooled. The plan's `schedule.scheduled_at_utc` lived only in the
sidecar and no drain path consulted it. **Only the YouTube adapter defers server-side**
(`publish_at`); Instagram and TikTok publish the moment they are called, and the Facebook handler
defaults to `video_state="PUBLISHED"`. (Facebook defers too now — see
`facebook_adapter.due_schedule` below.) One `dispatch-queue --apply` would therefore have dumped a
whole week of shorts at once.

- `enqueue` records `scheduled_at` on the row (nullable column, added by the same idempotent
  `ALTER TABLE` upgrade as `permalink`/`shadow`/`sidecar_path`).
- `_select_due` adds `AND (scheduled_at IS NULL OR scheduled_at <= now)`, so the gate lives in the
  SQL selection — no caller (CLI, a scheduled drain, a future worker) can publish early by taking a different
  path, exactly as with shadow rows.
- `enqueue_from_plan_sidecar` **refuses** a record with no `schedule.scheduled_at_utc` rather than
  spooling it as publish-immediately.
- `NULL` means a row enqueued before the column existed and stays due: stranding it silently is
  the same class of failure this guard prevents.
- `dispatch-queue` prints `not yet due (waiting for their slot): N, next <time>` so a correctly
  holding queue does not read as a stuck one.

The two times answer different questions: `next_attempt_at` is retry backoff, `scheduled_at` is
the plan's publish slot.

### Blackout dates

`_select_due` also excludes a row whose effective date (`scheduled_at`'s date, or `now`'s date for
a row with no recorded schedule) is one of the current brand's `policy.blackout` dates
(`publishing/brand_policy.py`, the brand-policy module). Same treatment as a paused
platform: no status change, no attempt bump, so the row is simply due again once the blackout date
passes. The console Publishing tab labels a held row `held: blackout`.

### Quiet after alert

`_select_due` also excludes, per platform, every non-terminal non-shadow row of a platform whose
most recent SUPPRESSED *alert* fired within `policy.quiet_after_alert_hours` hours of `now`
(`publishing/brand_policy.py`, the brand-policy module). The alert is the
`response_log` transition INTO `SUPPRESSED` (`dispatch.platform_quiet_alert_at`) — a scheduled
re-log while still SUPPRESSED does not restart the clock, and only `mode='live'` rows count. Same
treatment as blackout and a pause: no status change, no attempt bump. `quiet_after_alert_hours`
omitted/`None` costs zero queries. The console Publishing tab labels a held row `held: quiet`;
blackout wins when both apply.

### One slot, four platforms, four publish times

Instagram's best hour is not YouTube's, and the plan carried ONE `scheduled_at_utc` every row
copied. `ScheduleWindow.scheduled_at_utc_by_platform` carries the difference: a platform appears
**only when its hour differs** from the slot, so the map never restates the slot in every record.

`build_publish_plan(shorts_times_by_platform=…)` fills it, indexing each platform's window by the
short's ordinal **within its own publish day** (slots ranked by time). A window shorter than the
day's short count leaves the overflow shorts on the slot.

**No producer remains.** Phase D used to resolve the window per platform against the spool's
`slot_performance`/`audience_online` rows (the data path); Waypost now decides the region's shorts
hours (`shorts_times`), GMS moves no slot from a ranking, and `_emit_publish_plan_sidecar` passes no
map: every platform stays on the slot. The field and the reader below stay for a sidecar that
carries one.

`enqueue_from_plan_sidecar` reads the map per row and falls back to `scheduled_at_utc` for any
platform it does not name — never to `NULL`, which `_select_due` reads as "due now". A malformed
entry is refused, not dropped. An older sidecar loads with an empty map. The map only carries
a platform's hour to its row; it decides nothing.

## Long-form drive Shorts have one total cap (`publishing/drive_cadence.py`)

Owner decision, 2026-12-06: the Shorts cut from the old long-form drives (project name
`<project>_lfNN`) earn far less than the current trip posts on Facebook and YouTube, so
however many long-forms are queued, in total:

| Platform | Drive Shorts allowed |
|---|---|
| Instagram | 1 a day |
| YouTube | 1 every other day |
| Facebook | none |

Trip posts (day reels, `asset:` rows, the media bridge's photo posts) are never held.

**What counts as a drive Short.** A row whose project name ends `_lfNN`, or whose record in
its publish-plan sidecar (found by `sidecar_path` + `short_index`) has a `parent_lf_video_id`
or an `lf_index` of 1 or more. The queue normally holds long-form Shorts under the base
project (`nctopa-2026-03-05-rec0063`, short 18), so the sidecar record is the real test; asset
records (`lf_index` 0, empty parent) and `day-reel-` / `asset:` names stay trip. A row whose
sidecar can't be read (a plan on an unmounted drive) is logged and treated as not a drive
Short: the gate lets it post as before the cap, and the plan never moves or cancels it. Sidecars are read once per run.

* **Before every drain** (`dispatch-queue`, also printed by a dry run) each queued drive row
  over the cap moves to the first day it fits, at its own time of day (later by the hour while it would sit
  within 2 h of another post on that platform), through `plan_title_sync.move_delivery_slot` (publish
  plan and row together). One `DRIVE_CADENCE` line per move. Nothing is dropped: the slot
  only moves later. Published, uploaded or leased rows never move and count against the cap.
* **Facebook** takes no drive Shorts: queued ones are cancelled (re-enqueueable) and
  `enqueue-plan` skips the Facebook route of a drive record.
* **The gate** in `_select_due` refuses any drive row that would break the cap now, so a
  slot written by any other path still cannot post over it.

Days are UTC days, as `platform_daily_caps`. `trip_gap_hours` and `skip_at_trip_posts`
(no drive Short within N hours of a trip post; none on a day with N trip posts) exist and
are off: across 48 trip posts the data showed no effect of either. Turned on, they read
the photo-post spool (`GMS_PHOTO_POST_QUEUE_DB`) and hold drive rows while it can't be read.

## The queue must be the same database `enqueue-plan` wrote to

`seo.storage_path` defaults to the cwd-relative `./data/seo`, and the project `config.yaml` that
overrides it with the real absolute path is itself found as `Path("config.yaml")` (`Config.load`)
— also cwd-relative. `open_queue_db` creates what it does not find, so a drain started from the
wrong directory used to open an **empty** SQLite queue, print `non-terminal deliveries: none`
and exit 0: nothing published, forever, with a cheerful log line.

Two guards, both by construction:

- `dispatch-queue` refuses a **relative** `seo.storage_path` before opening any database.
- A scheduled drain should `cd` into the checkout directory before invoking the CLI (cron's cwd
  is the user's home), so the project `config.yaml` is the one found.

Run the drain from a released revision, not a development checkout that nothing keeps up to date.
Every tree that enqueues or drains must carry the same absolute queue and credentials paths in its
`config.yaml`. The CLI prints an `  error:` line above its summary for each failure, so a scheduler
that logs the output records a retry's reason.

## Where a delivery's media lives

Shorts **render** to `<stages_base>/day_<YYYY-MM-DD>/shorts/short_NN.mp4`, and `stages_base`
(`paths.gms_intermediate_dir`) is a staging directory on a fast local disk when the output sits on a
slow mount (by default under the cache home), so an unstable output mount cannot degrade a run.

That cache is **not** durable: a cache can be swept at any time, while a shorts ladder schedules out
to roughly **66 days**. A publish plan recording cache paths could therefore lose its media long
before its last delivery fires.

So Phase D copies each rendered short into the run's **output** dir
(`_persist_shorts_to_output` → `<output_base>/shorts/lf_NN/short_NN.mp4`) and the publish plan
records *that* path. Consequences worth knowing:

- The media sits beside the plan and its sidecar, on the drive you keep. Nothing the
  publish chain depends on lives in a cache any more.
- The copy is **unconditional**, not gated on a `first_party` route. A conditional artifact would
  make a run's output differ by config, and the Gate C/D hash covers that output.
- Only the finished shorts are copied (~37 MB each), never the multi-GB day masters — those stay in
  the cache and are still swept on the normal schedule.
- The copy is idempotent by size, so a resumed run does not rewrite gigabytes, and a truncated
  earlier copy is replaced rather than trusted.
- It never raises. A missing rendered short is logged and skipped: the CSV path does not need these
  copies, and a shorts shortfall already hard-fails at its own upstream gate.

## What a platform pause does and does not stop

`queue.pause_platform` stops **future pickup**: `dispatch._select_due` never selects a paused
platform's row, so the ordinary drain leaves it alone. `dispatch.reconcile_interrupted_attempts`
and `dispatch.reconcile_awaiting_manual` also check the pause, but each honors it differently,
because "stop touching this platform" means something different to each:

- `reconcile_interrupted_attempts` still **releases a stale lease** on a paused platform's row —
  that is bookkeeping about a worker that is provably dead, not a platform-facing action, and
  skipping it would leave the row wedged on a dead lease forever. What it will NOT do while
  paused is charge the attempt or drive the row toward `failed_permanent`: either would decide
  the delivery's outcome against a platform an operator deliberately told the system to leave
  alone, and a crash-looping worker must not be able to burn a paused platform's whole retry
  budget unattended.
- `reconcile_awaiting_manual` skips a paused platform's rows **entirely**, before it ever calls
  `poll`. Every action it takes — polling the platform's API, transitioning to `published` or
  `failed_permanent` — is itself a platform-facing decision, so unlike the lease case there is no
  bookkeeping-only half to salvage. `reconcile_awaiting_ig` does the same for Instagram.

Both reconcilers also take a pause themselves: when the platform refuses its access token
(`queue.is_auth_blocked`, the adapters' `queue_state = "auth_blocked"`), they pause it with
`queue.pause_for_auth`, exactly as the publish drain's handlers do, record one error line and stop
the pass for that platform rather than asking about every parked row.

A row already leased or in flight when the pause takes effect is never touched by any of the
three paths: the platform call it may be mid-flight on cannot be un-sent.

## Recovering a terminal row (`queue recover-terminal`)

`retry_delivery` and `cancel_delivery` refuse terminal rows by design, and raw SQL is not an
approved way past that. `gomoveshift queue recover-terminal --id N --authorized-by "<who/when>"
[--sidecar-dir DIR] [--apply]` is the audited one. It is an operator-only command: the hourly
drain never calls it (its automatic Instagram replacement, below, goes through the same insert), and each invocation handles exactly one named row. Without `--apply` it is
a dry run: every gate below runs (the same platform reads), it prints `dry run: delivery N passes
every recovery gate; nothing written` and exits 0, and nothing is written. Re-queueing any
specific row is the operator's per-row decision. It never edits row `N`: with `--apply`, on success it inserts ONE new
`queued` delivery for the same short and platform (`scheduled_at` = now, so the next drain takes
it), linked by `recovers_delivery_id`, carrying `recovery_authorized_by` and `recovery_evidence`
(JSON), and appends a `response_log` row (`action=recover_terminal`). The old row's status,
receipts, IDs and `attempt_count` stay byte-identical. Instagram recovers `failed_permanent`
rows; YouTube recovers `missing_remote` rows (next section's gates); any other platform or
pairing refuses.

For Instagram it refuses (one `REFUSED:` line, exit 1, nothing written) unless all hold:

1. the row is `failed_permanent` and not already recovered (the new row's `plan_hash` is
   `<old>#recovers-<id>`, so a second recovery violates `UNIQUE(project_name, short_index,
   platform, plan_hash)` -- impossible by construction, not by a racing check);
2. the old container (`platform_upload_id`) reads `EXPIRED` or not-found from Graph (NULL id =
   gone); any other state, including `PUBLISHED`, refuses;
3. a fresh scan of the account's last 50 media finds no caption-prefix (40 chars, whitespace and
   case folded) or sha256 match; an empty scan refuses because it cannot prove absence. Graph
   exposes no media hash, so the live fingerprint leg can only match when a client supplies one;
   the caption leg is the one that fires against the real account. A full page of 50 must reach
   back past the row's `created_at`, or the scan refuses: a post the failed attempt made could
   sit beyond it. `recover-terminal` and the automatic replacement therefore follow Graph's
   `paging.cursors.after` (`InstagramReelsAdapter.list_recent_media(until=created_at)`, the
   lister the reconcile also uses) page by page until the oldest media read is at or before
   `created_at`, the account runs out (then the scan is the whole account), or 500 media have
   been read (`MEDIA_SCAN_CAP`); only a scan that hits the cap short of `created_at` refuses;
4. the sidecar record loads and its media verifies and resolves to the same Instagram rendition
   path the drain uploads (`ensure_instagram_rendition`; never the over-cap master);
5. `dispatch.privacy_hold_reason` returns no hold (blur disabled by owner 2026-12-05); an absent
   attestation no longer refuses.

The Graph reads are `InstagramReelsAdapter.check_container_status` and `list_recent_media`
(read-only); tests inject fakes.

### Automatic replacement of a failed Instagram reel

The hourly drain does the same for a reel that just failed. Each `dispatch-queue --apply` pass
(after the YouTube repair, before the drain reads the queue) calls
`queue_slot_refill.replace_failed_instagram` on every non-shadow Instagram row that is
`failed_permanent`, went terminal within the last 7 days (`REPLACE_WINDOW`) and has no
recovery row. For each it runs the five gates above (the same `_instagram_gates`; Graph reads
only), and on a pass inserts ONE `queued` row through `recover_terminal_delivery` on the
pipeline route (so `queue_time.check_item` alerts instead of refusing), with
`recovery_authorized_by` set to `AUTO_REPLACE_AUTHORIZED_BY`. Its `scheduled_at` is the next
free time of the Short's regional Waypost shorts grid at least an hour ahead, in an hour no
other live Instagram row holds. The sidecar is not touched (its `publishAt` is the Short's
YouTube slot). Output: `IG_REPLACE <id> -> <slot> queued_as:<new id>`, or
`IG_REPLACE_REFUSED <id> <reason>` when a gate refuses (tried again next pass until the row
leaves the window; a container still not `EXPIRED` is the usual reason for the first hours).

Bound: one automatic replacement per original. A row that is itself a replacement made by this
gate, or recovers one, is never replaced again; the drain prints `QUEUE_SLOT_SKIPPED <id> its
automatic replacement already failed` and the failure stays for a person
(`recover-terminal`, or leave it). A person's own recovery row does not use the replacement
up, so a hand-recovered row that fails gets one automatic one. Never a shadow row, never an
older failure (those stay `recover-terminal`'s, one named row at a time), and a dry-run
`dispatch-queue` calls nothing. The anti-spam and weekly-ceiling gates run at enqueue and are
not re-run: the replacement carries the content that already passed them, and the platform's
own publishing limit still applies at publish.

For a YouTube `missing_remote` row it refuses unless all hold, in order:

1. the row is `missing_remote` and not already recovered (same construction as above);
2. a fresh `videos.list` on the old upload id still returns nothing; a video that is back
   refuses, and so does a lookup that errors (unknown is not gone);
3. the sidecar record loads and its media verifies (the file the drain uploads);
4. the plan's YouTube slot (`schedule.scheduled_at_utc`) is still ahead of now. A passed slot
   refuses: the drain would upload it public at once, late, instead of at a slot;
5. privacy, exactly as for Instagram;
6. the channel's last 200 uploads (`youtube_uploads_listing.list_uploads`) carry no video with the
   plan's exact title; an empty listing refuses because it cannot prove absence.

The recovered row is a fresh `queued` delivery with no upload id, so the next drain makes one
`videos.insert` and the post-upload verify runs on it like any other upload.

A YouTube `failed_permanent` row the final-text review refused (`error_class` contains
`FinalTextReview`, no upload id) recovers through the same gates plus one more: the review of the
Short as the sidecar would send it now must agree. Gate 4 differs for this row kind only: when its
slot has passed, recovery does not refuse but assigns the region's next free Waypost shorts slot
(below), writes it to the sidecar's `schedule.scheduled_at_utc` (the upload's `publishAt`, always
a future time) and books it as the new row's `scheduled_at`. A dry run names the slot and writes
nothing. A `missing_remote` row with a passed slot still refuses.

## Overdue manual TikTok slots (`queue reslot-overdue-manual`)

A TikTok row still `awaiting_manual_publish` more than 24 h past its slot is named by
`publishing-status` as `manual_publish_overdue`. `gomoveshift queue reslot-overdue-manual
[--id N]` lists each with its old slot and the proposed one (the region's next Waypost shorts
time, later than now + 20 minutes and not equal to another live TikTok row's slot); `--apply`
moves it with `reschedule_delivery`. In pack mode it first appends a `RESLOTTED` block to the
pack's `captions.txt` (`docs/social-publishing-tiktok.md`). Operator-only: the drain never
calls it, it posts nothing and renames no file. A refused row prints
`REFUSED: <id>: <reason>` and the exit code is 1; the others are still processed.

## Overdue YouTube Shorts (`queue reslot-overdue-youtube`)

A `queued` YouTube row with no upload id whose `scheduled_at` has passed would go up public
at once, late, rather than at a slot (the adapter never sends a past `publishAt`). `gomoveshift queue reslot-overdue-youtube [--id N]
[--apply]` lists each with its old slot and the proposed one: the next time in the region's
Waypost shorts list (`seo_slots.shorts_pool`, the allocator `reslot-overdue-manual` uses) at least
an hour ahead of now and not held by another YouTube row (any status except `cancelled`,
`failed_permanent`, `missing_remote`; a `published` row is a scheduled-private upload and keeps
its slot). `--apply` writes the sidecar's `scheduled_at_utc` first, then the row
(`reschedule_delivery`); every other routed platform keeps the slot it had
(`scheduled_at_utc_by_platform` is pinned). It is a dry run by default, operator-only, never
called by the drain, and writes nothing to YouTube. `recover-terminal` uses the same allocator
for a review-refused row (previous section). A refused row prints `REFUSED: <id>: <reason>` and
the exit code is 1; the others are still processed.

The console's "Move this slot" (`pubqueue.reschedule`) takes the same two steps through
`plan_title_sync.move_delivery_slot`: the plan first (YouTube's shared `scheduled_at_utc`, or
the platform's own `scheduled_at_utc_by_platform` entry, which its adapter publishes at), then
the row. `reschedule_delivery` stores every slot as UTC and refuses a time with no zone.

## A Short with no measured route (`queue remeasure-short-route`)

A Short planned before the zero-tolerance place gate has no `route_record` with `bins` in its
sidecar, so the gate refuses its title, description and tags (`place_outside_text`: "route
record has no 'bins'") and `recover-terminal` stops at the review gate. `gomoveshift queue
remeasure-short-route --id N --stages-dir <run>/_stages [--apply]` re-derives the record from
the sources a verifier re-measures from: the day's `gps_points_<date>.json` and the clip range in
`shorts_ost_audit_<date>.json` (rank read from the media file name), through the same
measurement the pipeline used. It refuses, writing nothing, when either file is gone, the rank's
parent LF or its range against the media duration (within 1 s) does not match, the clip holds no
GPS fix, or the record already has `bins`. Dry run by default; `--apply` writes only the
sidecar's `route_record` (never the queue, never YouTube). The place gate and
`recover-terminal`'s other gates then decide as usual.

Stages from a **re-render** (the original `_stages` are gone) re-plan the day's Shorts, so a rank no longer names the published clip. Pass `--rendered-shorts <that render's shorts dir>`: the clip measured is then the one whose re-rendered Short frame-matches the published media (`route_remeasure.media_signature`: 8 frames, 16×16 grey; a match is a distance ≤ 0.06, another clip ≥ 0.09). No match, two matches, or a clip between the two bounds is a refusal and nothing is written.

## Rewriting a published Facebook Reel's caption (`queue edit-facebook-caption`)

`gomoveshift queue edit-facebook-caption --id N [--text "..."] [--apply]` changes the description
of a Reel that already published, keeping the post. It refuses, writing nothing, unless the row
exists, is `facebook`, is `published` and holds a `platform_upload_id`.

The caption comes from what the Short's sidecar record can back
(`publishing/facebook_caption_edit.py`):

- **One measured county** in the Short's `sampled_regions` (a `"<Name> County, <State>"` label):
  the caption is built, never typed: `Passing through <county>. Filmed <Month Year>.` plus
  hashtags made from the county and state. `--text` is refused, so a Short with a measured place
  can get neither an unbacked place name nor a placeless label.
- **Two or more measured counties**: refused; one caption cannot name them.
- **No measured county** (a GPS-less Short): `--text` is required and must pass
  `placeless_label_claims_nothing`: claim-free placeless words only (for example `Somewhere On
  The Road`).

Dry run by default: it prints the upload id, the current caption from the sidecar, the new text
and its basis, with no network call. `--apply` loads the Meta credentials the way the dispatcher
does, `POST`s `description` to the video node (`FacebookReelsAdapter.update_description`, Page
token with `pages_manage_posts`), reads the description back, and only when it equals the new
text rewrites the sidecar's facebook payload atomically. A read-back mismatch exits 1 and leaves
the sidecar unchanged. It never changes the queue row and never deletes the post.

## A YouTube short the channel does not return (`missing_remote`)

`missing_remote` is a **terminal** status for a YouTube row the queue holds an upload id for
but the channel does not return. Nothing re-uploads, deletes or rewrites the remote video in
this wave: the row keeps its `platform_upload_id` as the receipt, `enqueue` returns the same
row for a re-plan with a new hash (so no fresh `queued` row slips in beside it), and
`publishing-status --validate` exits non-zero naming it and the command below. What to do
next is the operator's per-row decision: dry-run `gomoveshift queue recover-terminal --id N
--authorized-by "<who, when>"` (gates above), then re-run it with `--apply` to re-queue. A row with a recovery row linked to it no longer
counts as a validate problem; the new row is validated like any other.

Three writers move a row there, all through `queue.mark_missing_remote` (YouTube rows with an
upload id, from `uploaded` or `published` only; one `response_log` row per mark):

1. the adapter's post-upload verify (`docs/social-publishing-youtube.md`);
2. every non-dry-run `dispatch-queue` tick, beside the `CONFIRMED_LIVE` sweep:
   `confirm_scheduled_live` for each scheduled row it asks about, and
   `youtube_adapter.recheck_published_videos` for every `published` row on a slow rotation
   (one `videos.list` of up to 50 ids per tick, least recently seen first, each row at most
   once per 24 h, stamped in `remote_checked_at`; logs `PUBLISHED_RECHECK missing_remote=<n>`).
   An id the channel does not return is looked up once more after `VERIFY_RECHECK_SEC`;
   absent twice, its row is marked and one `youtube_video_missing` health incident is
   written. A lookup that raises proves nothing and changes nothing;
3. the catalog pass:

   ```bash
   gomoveshift catalog-fetch --out live_catalog.json --known-ids-from-queue
   gomoveshift queue mark-missing-remote --live-catalog live_catalog.json          # dry run
   gomoveshift queue mark-missing-remote --live-catalog live_catalog.json --apply
   ```

   `--known-ids-from-queue` makes the fetch look up every published or uploaded YouTube id
   in the queue by id, and the catalog records each one it asked about in `checked_ids`.
   Only an id in `checked_ids` and absent from `videos` is marked; a published row whose id
   the catalog never asked about is printed as `unchecked` and left alone, since absence
   from a channel listing proves nothing. A catalog with no `checked_ids` (written before the post-upload verify existed) is refused.

## A retitled short's plan title (`queue sync-plan-titles`)

`tools/retitle_apply.py` writes each applied title into the short's publish-plan sidecar in
the same step (docs/pipeline/77). For a retitle made before that, or a sync that failed:

```bash
gomoveshift queue sync-plan-titles --audit <worklist>.audit.jsonl          # dry run
gomoveshift queue sync-plan-titles --audit <worklist>.audit.jsonl --apply
```

Each video's newest `APPLIED` title in the audit log(s) becomes `payloads.youtube.title` in the
sidecar of every published YouTube delivery of that video. Local file writes only, never a
YouTube call; each write is re-parsed through `load_publish_plan` first and logged as one
`response_log` `sync_plan_title` row. `publishing-status --validate --live-catalog ...
--retitle-audit <log>` names a lagging plan as `plan_stale_retitled` (report-only) until it runs.

## A pre-review plan's tags (`queue sync-plan-tags`)

A sidecar written before the final-text tag review keeps tags the dispatcher's
`FinalTextReviewError` now refuses (`tag_unreviewable:<tag>`), so every queued YouTube short of
that plan fails at dispatch and burns its attempts. Re-derive them from the plan's own evidence:

```bash
gomoveshift queue sync-plan-tags            # dry run: lists each row's dropped tags
gomoveshift queue sync-plan-tags --apply
```

Each non-terminal YouTube row's `payloads.youtube.tags` is filtered through the same reviewer the
dispatcher uses (`reviewable_short_tags` against that short's sampled regions and roads). Local
file writes only, never a YouTube call; each write is re-parsed through `load_publish_plan` and
logged as one `response_log` `sync_plan_tags` row. Rows already `failed_permanent` are not
touched; recover those with `recover-terminal` only after confirming nothing posted.

## A queued bracket-route Short's text (`queue sync-bracket-short-text`)

A GPS-less drive's Shorts planned before the bracket-label fix are titled with the label's
destination alone ("Pennsylvania" for "Virginia to Pennsylvania") and carry no `bracket_route`,
so the Short review refuses each as `description_no_clip_place`. Rebuild their text from the
generator and the parent LF sidecar's bracket record:

```bash
gomoveshift queue sync-bracket-short-text --sidecar <project>_publish_plan.json            # dry run
gomoveshift queue sync-bracket-short-text --sidecar <project>_publish_plan.json --apply
```

A Short is rewritten only when it has no route record, its parent LF sidecar
(`<project>_lf{NN}_youtube.json`, beside the plan) holds a valid `drive_text_inputs.bracket_route`,
its `sampled_regions` is exactly `[label]`, and its old title carries the plan's own "Nth stretch"
stamp; anything else is reported `refused` and left untouched. The text comes from
`SocialGenerator(bracket_route=...)` over the parent LF, assembled by the plan builder: YouTube
title, description and tags are regenerated and the record is stored on the Short. Instagram,
Facebook and TikTok text is replaced only where it names the collapsed destination and not the
label. A rewritten Short must then pass `short_review_refusal`, or it is refused untouched. One
line per Short (`changed` / `unchanged` / `refused`, old -> new title). Local file writes only
(no queue row, no platform call); the plan is re-parsed by `load_publish_plan` before it replaces
the old file, and `reviewed_plan_hash` stays a stored field.

## A replace re-render (`rebuild_replaced_sidecar`)

A replace supersedes the project dir and re-renders every Short to the same output path, but the
replace run emits no `<project>_publish_plan.json` and enqueues nothing, so queued rows pointed at
a missing sidecar (`TransientMediaError` forever). `replace_rebuild.py::rebuild_replaced_sidecar(conn,
*, old_sidecar, new_sidecar, project, stages_dir, now, incidents_dir=None)` reads the OLD sidecar
from `_superseded/<at>/...` and writes the rebuilt one at the ORIGINAL path (tmp file then
`os.replace`), so rows' `sidecar_path` resolves again with no row edit. **Rebuild, then relink:**
every other field, `parent_lf_video_id` included, is kept; `relink_replaced_lf` rewrites it after.
It is not wired into `replace_scheduled`; the wiring unit calls it.

A Short is swapped (fresh `fingerprint_media`, `reviewed_plan_hash` recomputed with `review_hash`,
`consent_hash` moved only when it equalled the old derived hash) only when: the re-render is the
same clip (same parent LF; the stages' `shorts_ost_audit_<date>.json` window and the new media
agree with the old duration to `DURATION_TOLERANCE_S`); the new run's privacy attestation verifies
(`privacy_hold_reason`); `mask_frame_refusal` passes; the old hash was the derived one (a hand-set
hash needs a human re-review); and no queued row is inside the 24 h lead time. Otherwise it is
refused: its record keeps the OLD fingerprint (dispatch's media check then refuses the stale
bytes, never uploads them), its rows are unchanged, and one `replace_rebuild_refused` incident
shows in `gomoveshift status --json` (resolved when a later run swaps it).

Rows of a swapped Short that are queued, unleased and have no upload id move `plan_hash` in one
transaction with a `response_log` audit row (compare-and-set; commit, then `os.replace`; a crash
between leaves the old file or none and a rerun converges). Leased, in-flight and uploaded rows
are never changed and block that Short's swap; published and awaiting-manual rows are never
changed. Both are listed in `RebuildResult.untouched`. A rerun changes nothing.

**Media stall.** A delivery whose `TransientMediaError` persists until the backoff reaches its
ceiling (`dispatch.MEDIA_STALL_ATTEMPTS`, 7 attempts at 60 s doubling to the 3600 s cap) opens a
`delivery_media_stalled` incident in `status --json` at the end of the drain. The row keeps retrying
(the error is exempt from `max_attempts`) for up to `dispatch.UNCOUNTED_RETRY_BOUND` (24 h), then
parks at `needs_operator` and the incident becomes a `delivery_needs_operator` one; the incident
closes when the row no longer carries the error, i.e. after it uploads.

## A replaced long-form upload (`relink_replaced_lf`)

Replacing a still-scheduled long-form video uploads the re-render under a NEW id and deletes the
old one. `replace_relink.py::relink_replaced_lf(project, output_dir, id_map, *, conn, now,
dry_run=False)` takes `id_map = {old_id: (new_id, new_publish_at_iso_utc)}` (a bare-string value
raises `TypeError`; a missing or unzoned time is refused) and rewrites old -> new (token-bounded) and returns a `RelinkReport`. File stores
run first, the queue last, each in its own `try` (failures land in `report.errors`).

- **Queue** `first_comment_text` freezes on POSTING state, not status (a scheduled Short is
  `published` from upload while its comment still posts): rewritable iff unposted, under
  `FIRST_COMMENT_MAX_ATTEMPTS`, status not `failed_permanent` / `cancelled` / `missing_remote`,
  and no live lease (`queue.rewrite_unposted_first_comment`, a compare-and-set that also records
  the replaced text in `first_comment_prior_text`). Other rows are in `queue_skipped`; a posted
  comment is an operator item ("comment already live, links OLD"), never edited by a relink (when a
  drain recorded it as stale, pending and under its cap the item says the drain corrects it; otherwise it says to fix it by hand).
- **Drain guard**: both first-comment drains re-read the text right before posting and mark it
  posted only `WHERE first_comment_text = <posted text>`. Both also read the post's comments
  first and accept any prior text (`first_comment_prior_text`) as "already there" (YouTube:
  `_scan_first_comments`; Meta: `post_graph_comment(also_accept=...)`, which raises
  `PriorCommentLiveError` instead of posting beside it). The YouTube scan reads every bounded
  page when a prior text exists, so a replaced text live beside the new one is seen.
- **A stale comment is counted, filed and (YouTube) fixed.** When a replaced text is found live,
  or a post succeeded but the text CAS missed (a relink rewrote the row mid-post, or another
  drain already marked the row posted), the OLD comment links a deleted video.
  `queue.record_stale_live_comment` stores the live text, marks the row posted, sets
  `first_comment_error` to `stale comment live: links <old id>` and queues the fix in
  `first_comment_correction` (live comment id, `edit` to the intended NEW text, or `delete` for a
  duplicate). The drain counts it (`stale`, `first_comment_stale=N` on the summary line), adds an
  `errors` line and files one `first_comment_stale` health incident per delivery (visible in
  `gomoveshift status --json`). The NEXT YouTube drain (`first_comment_stale.run_corrections`,
  before it posts) edits the comment to the intended text or deletes the duplicate, clears the
  error and resolves the incident; a failure retries every pass, and only a platform refusal
  counts toward `FIRST_COMMENT_MAX_ATTEMPTS`. The Meta drain runs the same corrections first
  (`drain_meta_first_comments`): **Facebook** edits the Page's comment in place (`POST
  /{comment-id}` `message=`; if Graph refuses the edit it deletes and reposts as Instagram
  does), **Instagram** cannot edit a comment (the IG Comment node only hides/unhides), so
  `replace_graph_comment` reads every bounded page, deletes the stale comment, waits for Graph
  to confirm the delete (`success: true`), then posts the intended text unless one already
  says it: never two comments, never a post before the delete. A stale comment already gone
  (the post failed last pass) is only trusted when the read was complete; otherwise nothing is
  posted. Graph: <https://developers.facebook.com/docs/graph-api/reference/comment/>,
  <https://developers.facebook.com/docs/instagram-platform/instagram-graph-api/reference/ig-comment>.
- **A correction never deletes the intended comment or a stranger's.** Only our own comments are
  edited or deleted (YouTube: `authorChannelId.value` is our channel id, read on a replaced-text
  match; Meta: `from.id` is the Page / IG user id); with no author or no own id a replaced text
  fails closed. The check before a post counts a comment with the current text whoever wrote it. A
  live comment saying the row's text or a pending edit's `to` is adopted, never deleted. A row's
  other items wait for the pass after its first failed item.
- **Races never lose or delete the intended comment.** While a pending edit fixes a comment that
  says the row's text, the intended texts are the edits' `to` only, so a second stale duplicate
  gets a delete. Adopting a comment drops its own pending items and turns only the others into
  deletes. Applying an edit or a 404 unpost matches the item's `to` too: a relink that moved it
  mid-edit leaves it pending for the next pass. A 404 edit still runs the row's deletes. `forbidden`
  is a scope gap when posting but a refusal for a correction; a `channels.list` scope gap is a re-auth.
- **Own counter, own cap, never silent.** Corrections count in `first_comment_correction_attempts`;
  a refusal (403 `forbidden`, 400 `invalidValue`) counts, only `insufficientPermissions` sets
  `needs_reauth`. At `FIRST_COMMENT_MAX_ATTEMPTS` the drain stops, the summary line keeps
  `first_comment_correction_capped=N` and an incident names the hand step. A 404 on a delete is
  resolved; on an edit it unposts the row (text = the edit's `to`) so the drain posts it. A second
  replace rewrites pending edits' `to` (a compare-and-set on the JSON).
- **A relinked comment never links a private video (#517).** The relink rewrites
  `parent_lf_publish_at` with `parent_lf_video_id`, and checks every queue row with the one rule
  (`first_comment.parent_is_public_at(row slot, new_publish_at)`; an unknown or unzoned time never
  links). An unposted row that fails drops its link (text NULL, as enqueue does) with an operator
  item; a pending `edit` correction that fails becomes a `delete` of the live comment (and the row
  text goes, so the delete of the intended text guard lets it run); one that passes keeps
  `parent_at`, and `run_corrections` re-checks it before editing, so a later slot move never links
  a private video. A posted row with no correction stays an operator item (no comment id is stored).
  The signature is documented here because a later unit wires the caller in.
- **Meta replace is delete-then-post, and durable.** Once the DELETE is confirmed, a refused post
  raises `ReplacePostFailedError`; `run_corrections` returns the row to unposted with the NEW text
  and the normal posting path (its attempts and alerts) owns the post, so a row is never left
  posted with the OLD text. A DELETE answered "does not exist" (Graph code 100, subcode 33;
  UNVERIFIED against Meta's docs here) counts as success. A failing correction pass is recorded in
  `errors` and Meta posting continues. A capped correction's incident says "stopped trying", never
  "the drain will".
- **Only a comment positively ours is ever deleted, edited or adopted.** A comment is ours only
  when its author is our channel id (YouTube `authorChannelId`) or Page / IG user id (Graph
  `from.id`). Every other one, another account's or one with no author at all, comes back from
  the scans (`_scan_first_comments`, `_existing_graph_comment`) with a
  `first_comment.ForeignCommentId` id, after ours. It never marks a row posted and is never an
  edit or delete target (`mark_posted`, `record_live_comment`, `record_found_comments` leave it);
  the drain posts ours beside it (`post_beside_foreign`). A no-author copy of our text is logged
  once per scan ("no author"). When Graph or YouTube omit the author is UNVERIFIED here.
- **A queued delete re-reads its comment first.** `run_corrections` reads the one comment
  (YouTube `comments.list(id=...)`, Graph `GET /{id}`, `read_comment` on the clients); one that now
  says an intended text is a stale observation: the delete is dropped. A failed read leaves the
  item pending and visible, never a blind delete (Graph's gone answer for the read is the same
  UNVERIFIED code 100 / subcode 33 as above).
- **A second copy of the current text is deleted.** `deliveries.first_comment_live_id` holds the
  comment the drain recorded as posted. Another of our comments saying the same text queues a
  `delete` marked `extra` and `ours`; the recorded one is never touched. On Meta the drain's
  scan reports our second and later copies of the current text the same way (`report_duplicates`),
  so two own copies end as one. The delete is re-read like any other (`_extra_check`): it
  runs only on an item marked `ours`, not the recorded comment, whose fresh read still says the
  copied text and names our own account as its author (`read_comment(...).author` against the
  client's `own_id()`: Graph `from.id`, YouTube `authorChannelId`). An unmarked item or the
  recorded comment is dropped quietly. A Graph "gone" answer for the read is confirmed by listing
  the post's comments (still listed, or a cut-short listing, keeps the delete pending); a copy
  that now says other text, or whose author is missing or not ours, is dropped with an error line
  in the drain's errors, never silently. A row with no recorded id (older rows) deletes nothing
  and reports the second copy once in `first_comment_error` and the drain's errors.
- **A mismatched own id is reported.** Our own id is `page_id` (Facebook) or `ig_user_id`
  (Instagram). A Meta comment the drain just posted is read back once; when Graph names another
  author, or none, the drain adds an error line and keeps a `first_comment_own_id_mismatch`
  incident open (one per delivery). The comment stays ours and is never deleted. UNVERIFIED:
  whether Graph's `from.id` equals `page_id` / `ig_user_id` for these tokens (no URL was fetched);
  until it is checked, an incident here means the id or the assumption is wrong, and a lost answer
  can post a second copy because our own comment is read as a viewer's.
- **An empty current text never becomes an edit to "".** `record_stale_live_comment` on an
  unposted row whose text a private relink dropped queues a `delete` of the live comment and keeps
  the row's text NULL (`first_comment_posted_at` stays set). When that delete lands the row has no
  comment live, so `run_corrections` marks the row removed (`first_comment_removed_at`, kept
  beside `first_comment_posted_at`), adds an error line and keeps a `first_comment_removed`
  incident open. Restoring the text alone closes nothing: the next pass (`restore_removed`) takes
  the row's text, or the one the plan gives it now (the backfill's `_backfill_text`), and
  unposts the row (`unpost_removed_first_comment`), so the drain reposts it or adopts our own copy
  (a hand re-add) through its scan; a viewer's copy is never adopted. A `first_comment_repost_failed`
  incident then stays open until a new live id is recorded. With no text anywhere the row stays
  removed and a hand re-add is the only way.
- **A Graph "gone" answer is confirmed by listing.** `delete_graph_comment` (and so the Instagram
  replace) trusts code 100 / subcode 33 on a DELETE only after the listing of the post's comments
  (`object_id`, passed by `run_corrections`) no longer shows the id: the same answer on
  `GET /{id}` proves nothing (UNVERIFIED: the pair also covers a comment that cannot be loaded).
  Still listed, a failed or cut-short listing, or no `object_id` raises, the delete stays pending
  and nothing is posted or resolved. An edit answered 100/33 is never a success.
- **A replace records the new comment.** `edit_comment` returns the id of the comment it posted
  (Instagram, or a Facebook edit Graph refused); `resolve_first_comment_correction(new_live_id=)`
  makes it the row's `first_comment_live_id` when the replaced one was the recorded one, so a
  later scan never takes it for a second copy and deletes it.
- **A private relink keeps its comment findable.** An unposted, published row relinked to a
  video that is private at its slot loses its text, so the drain never scans it again: the report
  carries an operator item to check the post by hand for an OLD comment. A posted row's note says
  to re-add the comment by hand once the video is public; an unposted row's note says the drain posts
  it by itself once the plan gives it text.
  `id_map` values must be `(str, str)`; anything else raises `TypeError` before a write.
- **`drop_private_edit` is a compare-and-set** on the correction JSON, retried, like
  `rewrite_first_comment_corrections`.
- **Zero comments live is never silent.** When an Instagram delete lands and the post fails, the
  row is unposted, the failure counts toward `first_comment_attempts`, and a
  `first_comment_repost_failed` incident stays open until the row is posted again (closed by the
  next correction pass). The dispatch-queue CLI prints a drain's errors even when every counter is 0.
- **A second replace relinks pending corrections.** `queue.first_comments_naming` also matches
  pending `first_comment_correction` items; the relink rewrites their `to` text (a compare-and-set
  on the JSON) and reports the row.
  **Listing lag**: Graph's comment list can trail a write, so a comment created whose answer was
  lost may not be listed on the very next pass; that pass can post a second copy. The next
  pass sees both and queues a delete for the replaced one, never the new one. The Graph scan
  reads every bounded page when a prior text exists and, with the new text live beside a
  replaced one, reports the replaced one (`PriorCommentLiveError.duplicates`).
  Public `youtube_comments.post_first_comment` raises `PriorCommentLiveError` for a replaced
  text instead of returning its id.
  Rolling deploy: a drain still
  running the previous code has no text CAS and no prior-text dedup, so a relink while old
  drains run can leave a stale comment unreported; run it after the deploy settles.
- **Lease clock**: `rewrite_unposted_first_comment` judges a lease live or expired by its own
  clock, not the caller's `now` (which only stamps `updated_at`).
- **`related_video_worklist_state.json`** (the dedup record) is never rewritten: the NEW
  `RELATED VIDEO` line and one `SUPERSEDED: <old> replaced by <new>` line are appended to
  `operator_checklist.txt`, and only the new line is added to the state.
- **Publish plan**: only `parent_lf_video_id` and ids in a URL context (`youtu.be/<id>`,
  `watch?v=<id>`, `/shorts/<id>`) change, never a media path. The bytes' sha is rechecked before
  `os.replace` (`SidecarChangedError`) and the new bytes pass `load_publish_plan` first;
  `reviewed_plan_hash` is not recomputed.
- **`pending_journal.json`**: no "sent" flag exists (the flush removes entries), so every entry
  is rewritten, then deduped by `(journey_path, youtube_id)`. Journey files are not read; the
  report asks the operator to check each touched journey for the OLD id.
- **Operator items**: a rewritten plan adds "re-confirm Gate C/D" (`enqueue-plan` refuses a plan
  whose reviewed content changed since approval, `GateNotApprovedError`), and a report-only
  query lists other projects' rows naming an old id (`queue.first_comments_naming_elsewhere`),
  never rewriting them. The plan's compare-and-set has a small window between the sha re-check
  and `os.replace` (the same convention as the other sidecar writers).

The journal site, its API or KV and `/journal-photo/` files are never touched. A rerun reports
zero changes; an empty map, empty id, old == new, or a chain raises `ValueError`. No CLI yet.

## Validate problems gate enqueue and dispatch

A `publishing-status --validate` problem used to be a report nobody had to
read: the drive kept spooling shorts for a project whose last short the
channel never got, and the hourly drain kept publishing them. Now the
problems the validator names (every kind except `stale_lease` and
`manual_publish_overdue`) stop the
publishing path, **per platform and per project** — a problem on
`youtube`/`proj-a` never blocks `instagram`/`proj-a` or `youtube`/`proj-b`:

- **`enqueue-plan --apply`** refuses the whole plan when any platform/project
  pair it would write has a problem, and writes nothing. The drive's automatic
  enqueue (`pipeline/auto_enqueue.py`) calls the same function, so a drive is
  refused the same way. Shadow runs are not gated (they can never publish).
- **`dispatch-queue --apply`** holds the due rows of each affected pair — no
  lease, no transition, no attempt charged, the same contract as the privacy
  hold — and drains every other pair normally. The summary line carries
  `held_validate=N`. The gate is computed after the TikTok/Instagram
  reconcilers, so a row they settle this pass no longer holds its pair.

Each refusal prints one line per offending row:
`delivery=<id> kind=<kind> platform=<platform> project=<project>: <detail>`,
then the command to inspect it: `gomoveshift publishing-status --validate`.

**Live-catalog drift gates too, from a snapshot.** Both commands also read
`<seo.storage_path>/live_catalog.latest.json`, which only
`gomoveshift catalog-fetch --known-ids-from-queue --out <path>` writes (it
stamps `fetched_at`; a fetch without `--known-ids-from-queue` leaves the
snapshot alone, because a pass that skipped a queue id could hold a pair for a
video that still exists). When the snapshot is at most 24 h old its
`published_video_missing` and `published_title_drift` rows hold their pair like
any other problem. The gate never calls YouTube during a drain: a snapshot that
is older, has no `fetched_at`, is absent or does not parse prints
`warning: live_catalog_stale` / `live_catalog_missing` /
`live_catalog_unreadable` with the refresh command, and holds nothing.

The only escape is `--ignore-validate --reason '<why>'` on either command.
Without `--reason` it is refused. With it, the run proceeds and one
`response_log` row per platform is written (`action='ignore_validate'`,
`reason` = JSON with the command, the reason and the overridden rows).

## Platform limits

`publishing/platform_limits.py` is the one table of what each platform accepts of a reel, each
entry with its source page and read date (2026-12-08): Facebook reels 3-90 s; Instagram reels
3 s-15 min, 300 MB, 25 Mbps, 23-60 fps; YouTube Shorts up to 180 s (`MAX_SHORT_SECONDS` in
`day_reels.py` reads it); stories are listed but not enforced (`story_variant` speeds a story up).
A post is never attempted on a platform whose limits the file breaks:

1. **Queue time.** `enqueue-asset` and the day-reel enqueue refuse the file whole, listing every
   violation (`Facebook reels allow 90 s; this is 98.6 s`). `enqueue-asset --apply` pushes the
   refusal once (a `platform_limit` queue alert); a day reel's refusal goes out through its usual
   request-alert push. Dropping that platform lets the file queue (a subset needs the owner's chat
   choice, `--owner-platforms`).
2. **Each queue pass.** A row still `queued` that is over its platform's limit is parked at
   `needs_operator` (the drain never selects it; `error_class` `PlatformLimit`) and one
   `platform_limit` alert names every violation for the item. The next pass finds no `queued` row
   to hold, so nothing is pushed again.
3. **Upload time.** The dispatch path checks the record once more right before the Facebook,
   Instagram or YouTube upload and fails the row permanently rather than try.

Bitrate and frame rate are checked only where a caller measured them; the queue's record holds
duration and size.

## Standalone assets

A route-story film or other Waypost product with no drive run behind it has no
`pipeline_state.json`, so it skips `enqueue-plan` for its own door: `gomoveshift enqueue-asset
<video> --platform ... --at ... --title ... --confirm <hash>` (`cli/handlers/enqueue_asset.py`,
builder in `publishing/asset_plan.py`). `--at` is optional: omitted, the door picks the next
free slot by the brand's shorts schedule (`day_reel_schedule.reel_slot`, the day reels' own
choice), prints it in the dry run and folds it into the review hash. Any refusal it prints is
also pushed once, through the day reels' alert channel (`day_reel_request_alerts.notify_sender`).

**The review hash is this door's Gate C/D equivalent.** `asset_plan.review_hash(title,
description, tags, sha256)` covers the four fields a human reviews. A dry run (no `--apply`)
prints that hash and writes nothing; `--apply --confirm <hash>` proceeds only when the confirm
value matches the hash recomputed from the CURRENT content, else refuses with "content changed
since review" (exit 2).

**A refused plan is an error, not an empty success.** When `enqueue_from_plan_sidecar` refuses the
record (final-text review, or `duplicate_content:` -- another live row already holds the title or
file) and enqueues nothing, the command prints one `refused: <project> short <n>: <reason>` line per
refusal and exits 3. It used to print `enqueued=0 already_present=0` and exit 0.

**Blur disabled by owner 2026-12-05.** No render detects, masks or blurs, so the publish gate
does not hold for privacy: `dispatch.privacy_hold_reason` always returns `None` (a missing,
`inconclusive` or `failed` attestation is not a hold), and `queue_time._privacy_problem` likewise.
Already-queued rows with no attestation file are no longer held. Non-privacy holds are unchanged.
`--receipt <film.receipt.json>` still records the film's own `privacy` block as-is; without it,
every required class (`dispatch.PRIVACY_REQUIRED_CLASSES`) is written `inconclusive`, which no
longer holds the delivery. No `--attest-privacy-verified` flag exists.

**The owner's review of one render** -- `--privacy-owner-reviewed` with `--approved-in-chat
'<the owner's words>'` (required; not with `--receipt`) is for a clip with no detector record
that the owner watched and approved. Each class is written `owner_reviewed` (never `verified`)
with those words and the sha256 of the file just fingerprinted. `privacy_hold_reason` passes it
only with both, and the drain's `PrivacyAttestationLoader` turns it back to `inconclusive` unless
that sha256 is a file in the row's own publish plan (`dispatch.bind_owner_reviews`), so a changed
or different render stays held. Worst-wins ranks it below `verified` and above `inconclusive`.

**A reel to fewer than all three platforms** -- a reel (vertical or square, a Short's length)
goes to Facebook, Instagram and YouTube; `--platform` naming fewer is refused unless
`--owner-platforms 'chat message <id> by owner at <ISO time>: "<words>"'` carries the owner's
own choice (the `--approved-in-chat` form, `day_reel_gate.chat_evidence`; free text is refused
and nothing is written). The reel then goes only to the `--platform` values given, and the dry
run prints the choice with those words. A story follows only a Facebook or Instagram post, so a
YouTube-only reel gets none.

**The bundle is a normal sidecar directory** -- `<project>_publish_plan.json` plus an attestation
file matching `dispatch.PRIVACY_ATTESTATION_GLOB`, written into `--bundle-dir` (default: next to
the video) so the existing drain serves it unchanged. There is no rollback
publisher (Metricool is retired); it is then spooled via
`enqueue_from_plan_sidecar(conn, sidecar_path, shadow=...)`.

The console's Publishing tab has a matching "Enqueue a standalone asset" form
(`POST /publishing/enqueue-asset`), containment-checked like `/publishing/enqueue`.

**A standalone phone reel** (a clip the owner wants out on its own, not as a day's reel) is
rendered with `gomoveshift day-reels render-clip --source <clip> --out <folder> [--place ...]
[--title ... --country ...] [--quote ... --quote-source <url> [--quote-shot <label> --shots <shots.json>]] [--as-shot]` (`day_reels.render_standalone_clip`): the day reel's
own steps (place check on the clip's GPS, stabilise and grade, render (no blur: disabled by owner 2026-12-05) on the GPU or the
CPU while a backlog render holds it, location check, vertical Short) with no Day N card, and
nothing queued. `--title` is its opening title card, with `--country`'s flag over it (a day
reel's card and flag, any words); `--quote` fades in after it, its speaker written into it
(`"..." —Name`). Both are refused before any render when a day reel request would refuse them;
the title is checked on the layout the queue-time burn uses (one line, or two split at the
balancing word), so a 37-character two-line title renders at the size a day reel's card has.
A quote needs `--quote-source <https page>`: `reel_quote.verify` checks its words (without
the `- Name`) on that page word for word, and refuses before any render when the page cannot be
read or lacks them (lyric hosts such as letras.com, genius.com and azlyrics.com count); the
verification (url, sha256, checked_at) goes in the receipt's `quote_verification`.
`--quote-shot <label> --shots <shots.json>` (a list of `{label, start, end}`) centres the quote
in that shot with `reel_sights.quote_start_for`, as the queue does; the receipt records
`quote_shot` and `quote_window`, and the command prints the window.
`--as-shot` skips the stabilise and grade for a clip the owner has already stabilised and enhanced. The owner watches
`short_01.mp4`; on the owner's OK it goes through this door with its receipt:
`enqueue-asset <folder>/short_01.mp4 --platform facebook --platform instagram --platform youtube
--at <slot> --title <YouTube title> --description <YouTube text> --caption <Instagram caption>
--facebook-caption <Facebook text> --receipt <folder>/short_01.receipt.json
--approved-in-chat '<evidence>'`. `--caption`/`--facebook-caption` are covered by the
`--confirm` hash. Once published on Facebook and Instagram it gets its stories from the
recurring story pass, as every `enqueue-asset` reel does.

**Every refusal comes up front, and `--check` lists them.** `day-reels render-clip` and
`enqueue-asset` run every refusal check before any work (`day_reels.standalone_preflight`,
`enqueue_asset.enqueue_asset_preflight`, both returning `refusals.Fault` lists of what is wrong
and the fix), so a run refuses once with all faults, never one per attempt: the text and quote
checks, the quote's source page, the place, each chosen platform's length limit
(`platform_limits`; `render-clip` takes `--reel-platform`, default all three) and, for
`enqueue-asset`, the metadata, the owner's words and platform choice, the receipt, the reel's
render receipt and the `--confirm` hash. `--check` runs the same list, prints `ready` (exit 0)
or each fault (exit 2) and stops: nothing renders, no bundle is written, the queue is never
opened (without `--at` it skips the slot pick). A quote source already verified for this reel
(the receipt in `--out`, or a request file's source record) is reused, never fetched again.
Not covered: queue-time checks that need queue rows (an item's state, approvals), the CPU
render's run time, and the post-write `verify_media`.

**A reel needs a measured county place line and the site text, or it is refused.**
`build_asset_sidecar` (`publishing/asset_reel_place.py`) runs before the bundle is written or
anything is queued, and there is no override: `--privacy-owner-reviewed`/`--approved-in-chat`
cover privacy only, never the place. The proof is a record of the exact file, never a list:

- a drive Short (`<project>/shorts/lf_NN/`): its `<project>_publish_plan.json` (or
  `_publish_preview.json`) entry has a GPS-voted `sampled_regions`, and the drive's
  `shorts_ost_audit_<date>.json` row for its rank and LF has `place_source: clip_gps`, a place
  line and clip `regions`. A Short rendered placeless (`placeless_label`), with a bracket label or
  with an inherited label is refused with "no measured county". It must also run past
  `ffmpeg_filters.WEBSITE_CTA_MIN_SHORT_SECONDS`, the length at which `build_ost_filter` burns
  `WEBSITE_TEXT`;
- a standalone phone reel (`day-reels render-clip`): the `short_01.receipt.json` beside it, bound
  to the file by `output_sha256`, shows a `place_shown` (empty when no county was found);
- any other vertical file has no record and is refused, naming what is missing. A landscape
  film is not a reel and is not gated.

Day reels pass `place_gate=False`: they check their own text (`required_text_problems`).

## Day reels from Drive

`gomoveshift day-reels --apply` (`publishing/day_reels.py`) queues an owner's phone reel for
Facebook, Instagram and YouTube. The hourly dispatch cron runs it just before `dispatch-queue --apply`.
The request is a JSON file in one private Drive folder: `{"schema": "gms.day_reel_request/v1",
"video_file_id": "<Drive id>", "caption": "<verbatim on every platform>", "recording_date":
"YYYY-MM-DD"}`, plus an optional `"at"` with a UTC offset (the earliest it may post; it still
waits for its slot), an optional `"journal_url"` (must end in `#day-N`), an optional
`"title_card"`, an optional `"place"`, an optional `"country"`, an optional `"quote"` and an
optional `"photo_post_at"` (below).
An optional `"platforms"` list (a non-empty list of distinct names from `facebook`, `instagram`,
`youtube`) sends the reel to only those platforms (owner, 2026-12-07: "1 short only", the Day 21
reel to YouTube Shorts alone); absent, it goes to all three. Anything else in it refuses the
request, naming the bad value, and nothing is queued. Unknown fields or bad values refuse it. A request name that more than one file in the
folder answers to (the same name twice, a case variant, or a Drive `name (1).json` copy) is held
unread, every copy of it, with one `day_reel_ambiguous_name` health incident naming them; no
ledger is written, so it goes once the extra copy is removed (`gomoveshift/drive_names.py`).
This hold stays whole for requests: their listing carries no content hash, so identical request copies are not collapsed (the uploader and journal-day photo/GPX reads collapse byte-identical copies by `md5Checksum` plus size).

**When it posts (owner rules R11, R2).** About 3 h after its day's photo post went live, at a
brand calendar slot, never "now" (`publishing/day_reel_schedule.py`). The photo post is published
by the media bridge through its own social queue; `GMS_PHOTO_POST_QUEUE_DB` names that spool
(`<media-bridge state>/framegrade-publication/social_queue.sqlite3`), read read-only: the
Facebook row whose first comment carries the reel's journal day link (`#day-1` never matches
`#day-12`) and has a `published_at`. The slot is the first of every region's `shorts_times` in
`brand.yaml` `seo.cadence` (in that cadence's own `timezone`) at or after the latest of photo
post + 3 h, the request's `"at"` and now, skipping any slot within `day_reel_schedule.REEL_SPACING` (2 h)
of a reel already on the queue (any short: day reel, `enqueue-asset` reel or pipeline Short; two
reels never sit closer than that). Its time is never guessed. Only a cadence with no shorts hour (or an
owner-stated time that is not a time) still holds the reel before any download (`not booked yet
(...)`). Otherwise the reel renders and queues at once and only its slot waits (see "Its slot waits
for the photo post" below).

**Its slot waits for the photo post.** While the day's photo post is not live (or its time can't
be read: the variable is unset, the spool can't be read, Meta can't be read), the reel is queued at
a placeholder slot (the earliest it could take) with slot basis `awaiting_photo_post`, recorded
before its rows. The gate holds it there with a plain reason, it is no missed slot and it holds no
slot other reels must skip. Each `dispatch-queue` pass books it first (`queue_time.book_day_reels`,
`day_reel_gate.book_awaiting`): the photo post's live time from the spool, then from Meta, then the
request's owner-stated `photo_post_at`; every queued row then moves to the usual slot (photo post +
3 h, a calendar slot, never before the request's own `at`). A time that can't be read records a
`photo_post_unknown` alert (pushed at once; the reel keeps waiting, the owner-stated time is not
used in its place); still not live 24 h after it was queued, one `photo_post_waiting` alert (pushed).
A reel the brand has no free slot for (`NoReelSlotError`) records its own `no_reel_slot` alert (pushed at once), not a photo post one. Both go once it is booked. `day-reels pending --json` says `slot_waits_for_photo_post` (and
`slot_at` is null) while it waits.

**The photo post's time from Meta.** With no spool row, `day_reel_live.build_photo_post_lookup`
reads the Page's latest published posts (`FacebookReelsAdapter.list_recent_posts`, read-only, `GET
/{page}/published_posts`) and takes the earliest whose words or own first comment carry the day's
journal link (`#day-1` never matches `#day-12`); `day-reels process` (`meta_photo_post`), the
booking step and a late re-slot (`late_slot_finder(meta_live=...)`) all read it. A failed read is
never "not live": the reel keeps waiting with a `photo_post_unknown` alert, and the owner-stated
time is not used in its place. A read refused for its access token also pauses Facebook
(`queue.pause_for_auth`, as every pass does) and the alert says so (cause `auth_blocked`).

**One Approve covers the day's reel.** The day's own Approve on the day page (or the email's
Approve button, which opens the same signed page) counts for the day's reel too:

```
gomoveshift day-reels record-approval --from-day-approval \
    --sha256 <reel render the page showed> [--sha256 ...] \
    --evidence "day page <slug>-<n>: signed day approve at <time> by <owner> (receipts sha256 <hex>[, <hex>])" [--json]
```

It approves every reel of that journal day still waiting for the owner whose queued render is one
the page showed at the tap, with the day's evidence (`approval_source` `day_page`). A reel whose
render is not one the page showed (re-rendered since, or rendered after the tap) is not approved:
exit 2, and a `rerendered_after_approval` alert (pushed) says it waits for the day page's next
Approve. Asked again, an approved reel reads `already_approved`. `--json` prints `{"schema":
"gms.day_reels_day_approval/v1", "reels": [{project, outcome, detail}]}`, `outcome` one of
`approved`, `already_approved`, `discarded`, `not_shown`, `refused`. The day page must show the
reel (its review copy and words) beside the day's posts before the day's Approve and sign the reel
render shas it showed into the Approve; it then needs no "Approve reel" button.
`day_reel_gate.approve` checks every caller's evidence (`approval_evidence`: the day page's signed
reel entry, or the day's signed Approve); free text is never an approval.

**A re-render after the approval** is said when it renders, not at the slot. Each render records a
digest of its plan inputs (`render_inputs_sha256`: the source video's sha256, the shown
title/place/quote/country, the caption, the recording date, the journal link and the platforms).
Same inputs, new bytes (a re-encode): the approval carries over to the new render
(`day_reel_approval_carries`, both shas), a `rerendered_after_approval` alert (cause
`approval_carried`) says so, and the reel posts at its slot. Any content change: the alert (cause
`approval`, pushed) asks for a new approval; until then the gate holds it as re-rendered.

**A photo post published from a browser (#790).** One posted outside the media bridge (Meta
Business Suite) never reaches the spool, so its reel would wait for ever. The request's
`"photo_post_at"` is the owner's word on when it went live: ISO-8601 with a UTC offset (stored
and compared as UTC; `2026-12-04T09:30:00-05:00` is 14:30 UTC). It is used only when the spool
was read and has no published row for the day: a spool row always wins, and
an unset or unreadable spool keeps the slot waiting. The slot is then found by the same rule, and the outcome line
says the time was owner-stated (`photo post live time ... is owner-stated (photo_post_at)`). A
value with no offset or one that is not a time holds the reel saying why (`photo_post_at can't
be used: ...`); one after now is "not live yet" (the slot waits); the request is not refused, so fixing the file lets the
next run book it.

**The owner approves every reel, and it goes to all three or nowhere** (`publishing/day_reel_gate.py`,
asked by `dispatch.drain_queue` about every due `day-reel-*` row, never injected). A row goes out
only when the reel is queued on Facebook, Instagram and YouTube (none cancelled or failed before any
went out), the owner approved this render (its media sha256), and its journal day is public at that
moment. The approval is the owner's tap on the day page: the media bridge verifies the page's signed
entry and records it with `day-reels record-approval` (evidence names the signed entry; there is no
plain approve command). Or it is the owner's own words in a chat, recorded verbatim as
`chat message <message id> by owner at <ISO time with offset>: "<quoted words>"` and bound to the
exact render like a day-page approval, decided at the message's own time: passed at queue time
(`--approved-in-chat`, `journal-day --reel-approved-in-chat`, the request's `approved_in_chat`) it
is written in the same transaction as the rows, so a reel approved once needs nothing more to post
in its slot (see "Queue-time checks" below). A line in any other form is refused and nothing is
queued. `record-approval` takes either kind. `day-reels discard --project day-reel-<id>` (or Discard on the day page)
cancels all three, refused once any has started. A discarded local video reel
(`day-reel-<trip>-day<n>`) also has its clip frames forgotten in the used-media ledger
(`used_media.reel_use`): it never went out, so another day's reel may use those clips. `day-reels pending [--json]` lists what waits.

**Editing the words (before Approve).** `day-reels pending --json` also carries, per reel, every word it
posts: `facebook_description`, `instagram_caption`, `youtube_title`, `youtube_description`,
`youtube_tags` (a list) and `first_comments` (`facebook`, `instagram`, `youtube`), plus `words_digest`
(sha256 of the canonical JSON of that set; `words` is unchanged). `day-reels edit-words --project
day-reel-<id> --sha256 <media sha> --words-digest <digest shown> --words-file <json>` (the file holds
exactly those keys) rewrites the publish-plan sidecar the poster reads and the unposted first-comment
text on the three rows, keeps `reviewed_plan_hash`, and logs a `day_reel_edit_words` row in
`response_log`. It always prints one JSON object (`gms.day_reel_edit_words/v1`) and exits 0 (written,
or nothing changed: `changed: []`) or 2 (`ok: false`, `refused: <code>`, `reason`, nothing written).
Codes: `media_changed` and `words_changed` (the owner saw another render or other words),
`approved` (edit before the Approve tap: the approval is bound to the render, so an approved or
discarded reel is never edited), `in_flight` (a row is leased, started, posted or has posted its
comment), `invalid` (YouTube title 1-100 characters with no angle brackets, tags 450 characters,
Instagram caption 2200 characters and 5 hashtags across caption + first comment, a blank Facebook
description, a missing or unknown key, a plan that will not load, or YouTube words the poster's
final-text review would refuse: it runs now when the reel has `sampled_regions`; a GPS-less reel has
none), `not_found`. A re-render of an edited reel is refused (the request lives in Drive and is never
written back, so it would replace the edit): discard the reel to start over from the request's words. A
run again with the same inputs reuses the render, keeps the edit and reports `kept`.
Right before each upload the reel is looked for on that platform: a mark from `day-reels
already-posted --project --platform --url`, else the account's latest 50 posts (Instagram media, the
Page's reels and videos, the channel's uploads) whose words carry the reel's caption, from 3 days
before it was queued (`publishing/day_reel_live.py`). A match closes the row `published` with that
link (`platform_reconciled`); a read that fails holds it, and a refused token on that read also
pauses the platform (`queue.pause_for_auth`). Every hold is journaled and pushed to the phone once per reason
(`day_reel_held`); past its slot it raises the usual `delivery_held_past_slot` incident.

**A reel released after its slot is moved, never posted at once** (`day_reel_gate.reslot_late`). At
`record-approval`, and again when the drain reaches it (an approval recorded where the photo post
could not be read), a reel whose approval came after its slot, or that the drain reaches after its
slot plus `queue_time.SLOT_MISSED_GRACE` for any other cause (a drain that did not run, a failure at
the slot, a hold lifted late: see "Late release" below), with no platform started, gets the
next free slot by the same rule as above (photo post + 3 h and now, the brand cadence's own zone,
slots held by other day reels skipped). All three rows' `scheduled_at` moves, so the day page's Reel
slot shows the new time; the move is journaled and pushed once as a hold reason naming the new local
slot. When the spool can be read but shows no photo post for the day, the reel's own booking
(recorded in the queue's `day_reel_slot_basis` when it was queued) stands in by the same rules as
when it was booked: the request's `"photo_post_at"` is used (the move says the time was
owner-stated; no offset, not a time, or after now holds), and with none, a booking made on the
spool's own photo post time is used again, never before the original slot. When the new slot
can't be found (spool unreadable, no recorded booking, no free slot) the reel is held, said why.

**Caption (R15).** The Instagram caption carries `Full story at the link in our bio.` (appended
when missing). Over Instagram's 2200 characters the words before that line are cut, at a word with
an ellipsis; the line and anything after it (the hashtags) are kept whole. Facebook (whose first
comment is the journal day link) and YouTube (whose description links the day) get the same words
without that line, uncut (`without_bio`).

**Two inboxes, same rules.** Requests come from the Drive folder (when signed in) and from a
local inbox, `<gms_data_home>/day_reels/inbox/`, read first. `journal-day --apply --reel-video
<file>` drops a reel there (`day_reels.drop_local_request`: the video is copied first, then the
request written atomically, and a second drop for the same reel is refused), so a reel rendered
on this machine posts without Drive and without hand scheduling. Local request names carry a
`local:` prefix in the ledger and outcome lines.

**Photo reels render from their plan (pre-Approve rule).** `journal-day --reel-stills ... --apply`
drops `<reel id>.photo-reel/` (its `reel-plan.json` and the developed stills it names) and then a
request carrying `"reel_plan_sha256"`. `day-reels` renders such a reel with
`reel_plan.render_from_plan` only: each still's sha256 is checked, each moves exactly as the plan
says, and the output's frame count must be the plan's. Nothing on the publishing side analyses or
plans stills (a test guards it). A plan that is missing (or a request from Drive, which keeps no
plan), changed after journal-day pinned it, quoting other words than the request, or whose stills
do not match is refused with a `day_reel_plan_refused` health incident: never re-planned after the
Approve. A failed render of a good plan is held and retried. The reel then goes through the same
privacy render, title card, quote and queue as any other.

**Title card (R26, R4).** Every day reel opens with a 3 s card: the country's flag and `Day N` (from the
journal link), burned with the site name. It can't be turned off, and a link with no `#day-N`
is refused. `"country"` (one line, at most 60 characters) picks the
flag: `"Ireland"` draws three bands of the Irish flag, any other country draws none and the title
sits alone. A request with no `"country"` (a Drive request) takes its trip's `country` from
`/journal-trips.json`: the trip its journal link names, else the one whose posting window covers
the recording date. When no country is found, including a failed lookup (logged; the render
goes on), the card has no flag, never another country's.
`journal-day --apply --reel-video` writes the journey's country. `"title_card": "Wed 25 Nov
2026 Recap"` changes the words (one line, at most 40 characters); they must name the day by its
date (`Wed 25 Nov 2026`; a `Day N` the owner types is accepted), or the request is refused. With
no `title_card` the card is the date. The link still needs its `#day-N` (the internal key).

**Place line (R6).** The place is burned for the whole reel, one line above the site name and
sharing its edge (it moves with the site off the subject; see below) (one line, at most 40 characters; a long name is drawn smaller to fit),
and recorded in the render evidence. It is checked against the clip's own GPS (its location
tag, read before the blur strips it) by the Shorts' rule (`settlement_trace_problem`, #730/#733):
a named town stands only within 0.5 km of the fix, the clip's own county stands, a bare country
never does. Anything else, or no `"place"` at all, burns the clip's county (reverse geocoded);
with no county found, no line, and no render. A phone clip with no GPS tag takes its fix from the
day's GPX tracks (`photos.gpx_dir`) at the clip's recording time, a point within 120 s
(`GPX_MATCH_MAX_S`); the outcome line says `place found by GPX <s>s from <time>`. With neither the
reel is refused before any render (`PlaceNotFoundError`); the county is never typed in. One pre-render
gate (`required_text_problems`) also refuses a reel with no flag, title card, place line or site text,
naming each, and the real renderer burns with the same check on. A photo reel's stills with no GPS can't check a
town, so a `"place"` stands without a fix only when it names a county or a broader area inside
a country (a state, province or region): the geocoder's own kind for the name before the first
comma decides (`names_county_or_broader`, kinds `forward_geocode.BROAD_AREA_KINDS`), never a
list of places. A town, a townland, a name a town shares, a bare country, or a name the geocoder
can't place is treated as a town: no line. Any change, and a place shown without a GPS check,
is named on the outcome line. A photo reel (rendered from its plan) is checked against its stills' GPS
records in the plan instead (`checked_place_from_stills`): every still's fix is in the trace, so a
town stands within 0.5 km of any of them, the county comes from the first fix, a (0, 0) fix is
none, and the outcome line says how many stills were placed by GPS and how many of those by a
Google Photos map pin; with no still placed by GPS it follows the no-GPS rule above.
`journal-day` hands a photo reel with no `--reel-place` the day's county (the journey's base
county when the notes name no place and no photo has GPS), so it shows that county, or no line
when the geocoder can't show it is one; the reel still posts.

**Which quote** (`publishing/reel_quote.py`, owner Dec 6 2026). A quote needs its
`"quote_source"` record, or the request is refused: its kind (`song_lyric`, `poem`, `prose`),
its tier in the owner's preference order (`own_song`: Dave King's (Flogging Molly) and Christy
Moore's own songs; `performed_original`: the original Irish songwriter of a song they perform;
`irish_songwriter`; `poet_author`), its rights (`public_domain`, `traditional`, `copyrighted`),
its attribution (author and work, the year where known), its cited `source_url` with the
`verified` record (`url`, page `sha256`, `checked_at`) of the word-for-word check against that
page, and what the clip `shows` that the quote `fits`. A copyrighted line is at most 12 words; any
line at most 20 plain words. The reel burns the words, then ` — Author, Work (Year)`; with its
attribution it must still fit the quote's five lines. `python -m gomoveshift.publishing.reel_quote
pick --shows sea,hills --county "County Donegal" [--gazetteer IE.txt] [--candidates FILE.json]
--out QUOTE.json` ranks the public-domain pool
(`reel_quote_pool.py`) and the AI's suggestions (`... brief` prints what it is asked for): fit to
what the clip shows first, then, among fits within 0.2 of the best, the tier, then public domain
or traditional over copyrighted, then the closer fit, then the plainer words; it verifies the
winner on its page and writes the record `journal-day --reel-quote-source` takes. No copyrighted
lyric is kept in the repository: such a line is suggested and verified at run time.
**Sights card.** `"sights": "Assaranca Waterfall and Granny's Pass"` (one line of at most 60
characters; owner, 2026-12-06: the sights "with the Irish flag instead of day 21") is the opening
card's words for its 3 s, over the flag, on one line or split at the balancing word
(`day_reels.sights_card_lines`), placed and checked like any title card. It never says another
time (`coming up`, `next`, `later`...: "it's not coming up, it's right now";
`reel_sights.time_word_problems`) nor names another county (`reel_sights.sights_place_problems`).
The day still leads the YouTube title, `<date>: <sights>, <place>`, and the Facebook, Instagram and
YouTube texts open with the sights on their own line (`day_reels.lead_with_sights`).

**Shots.** `"shots": [{"start": 0, "end": 26.9, "label": "Assaranca Waterfall"}, ...]` (a mixed
reel's stretches, in order, from `mixed_reel_adhoc.py shots`) let day-reels check words against the
footage before any render: the card must name every shot under it, and a reel with shots and a
quote must name the shot the quote goes over (`"quote_shot"`), where it is centred, never across a
cut and never under the card (`reel_sights.quote_start_for`). The pairing of quote and shot is
approved with the quote; the code guarantees it lands there.

**Story version.** Every Facebook and Instagram post and reel gets its stories; a story of a reel
longer than 59 s posts the same reel sped up evenly (`story_variant.story_video`: `setpts` and
`atempo`, pitch kept), made once beside the reel (`<reel>.story.mp4`, `.story.json` with the reel's
sha256) and remade when the reel changes. A reel needing more than 2x is refused before render
(`story_variant.story_length_problems`). A reel that fits in time but not in Meta's story file
spec (`story_variant.story_spec_problems`: over 95 MB, or not 8-bit 4:2:0 H.264/HEVC) gets the
same story version at speed 1.0: H.264 yuv420p, bitrate capped so the file fits
(`story_variant.story_video_bitrate`), AAC 128 kb/s 48 kHz. Instagram stories take "File size:
100MB maximum" (reels 300 MB), so a reel that posts can still be refused as a story: the
Baltimore reel (Dec 7, 37 s, 103.5 MB 10-bit HEVC) died at rupload with ProcessingFailedError.
A story version still over the cap is refused and nothing is kept.


**A quote that names a place** (`publishing/quote_places.py`, owner Dec 6 2026, after a "Cliffs
of Dooneen" quote was offered for a Donegal reel: Dooneen is in Kerry). The record's `"places"`
lists every place its words name (`[]` when none; a record without the list is refused). A quote
whose words or shown title name a specific place is used only on a clip in that place's county.
The places are the AI's list together with a scan of the words and title against the GeoNames
file the place labels use (`photos.gazetteer`, offline): runs of capitalised words, alone or
joined by a short word (`Cliffs of Dooneen`). The country under any of its names and common
words (the sea, the hills) are not places. Every gazetteer entry under a name must lie in the
clip's county (a name shared with a place in another county is refused); a name the gazetteer
can't place in a county is refused. `pick --county` (the county the reel's place line uses)
skips such a candidate, says why (the place and its county), and tries the next; with none left
the reel has no quote and one `reel_quote_none_for_county` health incident is raised per record
path. `day-reels` checks it again before the render against the clip's own county (its first
still's fix, or the clip's GPS, else the day's GPX, reverse geocoded as the place line is) and
refuses the reel when a quote names a place elsewhere, when the county can't be found, or when
no `photos.gazetteer` is set: a quote entered by hand can't slip past.

**Quote.** `"quote": "Solitude is an invitation for the soul to come alive."` (one line of at
most 90 characters) fades in 0.5 s after the title card has gone (at the start with no card),
holds and fades out 5 s later. It is centred, in the same font on a translucent black box that
fades with it, and it sits where the footage has the least detail, never over the subject: before
the encode the render scans the quote's time window (2 frames a second, Sobel edges, a box's detail
is its busiest row so a thin horizon or ridge counts in full, worst frame kept) for every box
position inside the platform safe zone (below the top bars, clear of the place line and the site)
and clear of the subject, and takes the quietest, the higher one on a tie (sky first). If every position is busier than the fixed
limit (`_QUOTE_MAX_DETAIL`, calibrated on the Day 18 beach clip: sky 92, wet sand 118, ridge 204, surf
184, limit 140) the render fails with "quote would cover the scene" rather than cover it. It is never drawn below 0.05 of the frame's short side
(the place line is 0.045): the quote wraps into as many lines as it needs (at most 5), each within
0.68 of the width, clear of the right-hand button column, the top bars and the caption band. A
quote that cannot fit at that size (a word wider than a line, or more than 5 lines) is refused when
the request is read, never shrunk. Outline, shadow and box padding scale with the frame size. The
render then measures the video's brightness (95th percentile of luma) under the quote at that spot
over its time window and uses the weakest box opacity, from 0.45 up to 0.85, that gives the white
text a 4.5:1 WCAG contrast; if even 0.85 cannot, the render fails rather than ship an unreadable
reel. `journal-day --reel-quote "..."` writes it into the request (with
`--reel-video` or `--reel-video-id`) and refuses one this check would refuse;
the request names it. The render evidence records it. Likewise `--reel-place`, `--reel-at`
and `--reel-photo-post-at` write `"place"`, `"at"` and `"photo_post_at"`; a
`--reel-photo-post-at` with no UTC offset is refused there, not an hour later.

**Text never covers the subject (owner, 2026-12-05).** Before any line is placed, the burn
finds every person and animal in the clip with the privacy blur's COCO model (`find_subjects`:
classes person and bird to giraffe, 5 frames a second read 540 px wide, each box grown 1 %); with
no model the render is refused, never guessed. Each line must miss the box round every detection
over the seconds it is on screen plus one sampling step either side (`reel_subject.hull`), so a
moving subject can't slip between samples: the place line and the site the whole reel, the flag
and title their 3 s, the quote its 5 s. The stack is
placed at one position when that clears the whole reel's hull; when none does (a long multi-shot
reel whose subjects together cover the frame, Day 21), it stays on screen the whole reel but moves
between time segments, each placed against its own hull with the same candidates, safe zone and
readable sizes (never smaller, never dropped): at the shot boundaries when the caller has them,
else wherever the subject's samples start and stop. Each segment is a drawtext `enable` window
the gate checks against that window's hull; the title and quote clear the segments on screen with
them; a segment with no clear position still refuses the render. The place-over-site stack is placed first, then the title
card and the quote in the rows it leaves; each tries its usual place, then the other alignments
(left, centre, right), wrapped forms (a title on two lines or beside its flag, a place on two
lines, a quote at 0.5 or 0.4 of the width) and other heights in the platform safe zone, never
smaller than its usual size, and takes one clear of the subject (the quote, of those, the quietest
band as before). With none clear it takes the least overlap, and the gate after the guard
(`_check_subject_clear`) refuses the render: any drawn rectangle, measured by the guard, that
touches the subject's box in its seconds fails it before anything is encoded, the reel is refused
(pushed to the phone like any refusal) and the ledger keeps the layout. The render evidence's
`text_layout` records the subject boxes, each line's box, alignment and line count, and the
subject pixels under it (`bands.stack_segments`: each segment's window, subject and boxes). `python -m gomoveshift.publishing.day_reel_text_check CLIP --title
"Day 19" --country IE --place "County Donegal" --quote "..." --png boxes.png` prints the same for
one real clip (every detection's box, the chosen boxes, the gate's verdict) and draws them on a
frame; it encodes and queues nothing.

**First comment.** On Facebook and YouTube the first comment is `<date> in full: <journal day
link>` (`Wed 25 Nov 2026 in full: ...`, never "Day N") when the link names a day (`#day-N`); a link without a day anchor is posted bare.
Instagram's is `<date> in full: link in our bio.` (links there are not clickable, so it names the bio link; it carries no hashtag, so the 5-hashtag cap on caption + comment is unchanged).

**Blur disabled by owner 2026-12-05.** The reel is never held for privacy classes. It is
downloaded, passed through `_render_private_video` (now an ffmpeg stream copy that strips
metadata; no detection, mask or blur) under the shared GPU lock, checked for location tags, and
only the rendered file is spooled through `asset_plan.build_asset_sidecar(..., caption=...)`. A failed
render or leftover location tag refuses it for good; the original is deleted after the render.
A ledger under `<gms_data_home>/day_reels/requests/` makes each request file run once.
The GPU lock is tried once (a share slot beside our own render included), never waited on.
While a render still holds it, the reel does not wait (R19): its privacy render runs on the CPU
in a child process (`day_reel_cpu`, with `CUDA_VISIBLE_DEVICES=""`, `REDACTCAM_ALLOW_CPU=1`,
`REDACTCAM_DECODE=cv2`), so the backlog render keeps the card and keeps going. The outcome line
says `rendered on the CPU`; the evidence has `render_device: cpu`. A CPU render that ran and failed
refuses the reel as on the GPU; one that could not run or finish in 20 minutes holds it for the
next hour.

**A day reel goes to Facebook, Instagram and YouTube** unless its request's `platforms` names a
subset (owner, 2026-12-07; before that a shorter list was ignored, 2026-11-30). The Approve, the
hold for a missing row and the discard cover the platforms the reel was queued for, never fewer.
Its 3-hour gap after the photo post and 2-hour spacing are the same. A Facebook or Instagram
story follows only a reel's published Facebook or Instagram post, so a YouTube-only reel has
none. The render is saved as `short_01.mp4` (the YouTube filename guard) and queued for each
named platform. A render YouTube would not take as a Short (landscape, or longer than 180 s)
is refused whole (the outcome line says `not queued: ...`), and so is a render over any
chosen platform's own limit (see "Platform limits" below). Any
route that builds a reel's bundle (`build_asset_sidecar`: day-reels and `enqueue-asset`) refuses
a vertical or square video of 180 s or less whose platforms leave out Facebook, Instagram or
YouTube, before anything is written, unless the caller names the subset (only a day reel's
request does). A day reel's Short title (`day_reel_title`) opens with the
day's date (`Wed 25 Nov 2026`) and is never only a place name (owner, 2026-12-06: "County Donegal" is "a horrible
title"): the request's `sights` give `<date>: <sights>, <place>`; otherwise the caption's first line when it names more than a
place, else its first sentence after the place line; a title that would still be only a place
falls back to `<date>, <place>, GoMoveShift` (at most 100 characters). Other Shorts take the
caption's first line without hashtags (at most
100 characters). Its tags are the caption's hashtags, and its description is the caption, then
`Read the full day: <link>`, then `#Shorts`. The link is the request's optional `"journal_url"`
(an `https://gomoveshift.com/` page); without one it is the live journal day the reel was filmed
on, read from the site's public `/journal-trips.json` (day *n* is the trip's `start` + *n* - 1,
as on the journal page: `/journeys/<trip>/#day-<n>`). **The journal day goes up first, then the
post links to it**: a reel with no link (a date in no trip, two trips on one date, a malformed list
or an unreachable site) is `held`, before any download or render and with no ledger record, so the
next hourly run looks again; the outcome line names which of the four it was. Its first held time
is kept under `<gms_data_home>/day_reels/held_for_link/`; held over 24 h it raises one
`day_reel_held_for_link` health incident naming the request, the recording date and the cause,
closed once the reel is queued. `youtube_description` refuses a missing link. A queue refusal (for example an active YouTube
row for the same clip with a different plan) is recorded as `refused` for that request and never
stops the requests after it. It has no clip GPS votes, so no final-text
review applies; the drain's one-Short-per-hour rule may move it to the next free hour.

**Every day reel shows the site and links its journal day, on every route.** `_default_renderer`
burns `gomoveshift.com` (`ffmpeg_filters.WEBSITE_TEXT`) over the blurred render for the whole
reel (`burn_site_text`), at the bottom right of the platforms' safe zone
(`gomoveshift/reel_safe_zone.py`), on a dark backing box. The zone is what the three apps'
own interfaces cover on an organic reel, per platform (`PLATFORM_UI`), and a reel posted to all
three keeps clear of the union: top 13.0 % (250 px of 1920), bottom 22.9 % (440 px, from
YouTube's Subscribe row), 6 % at each side, and the right-hand button column as steps down the
lower right (nothing right of x 936 below y 499, of x 880 below y 1040, of x 850 below y 1130).
At 1080x1920 that is x 65..1015, y 250..1480. Until 2026-12-05 it was the platforms' *ad*
margins (YouTube's vertical-ad sheet and Meta's Reels ads guide: top 15 %, bottom 35 %, a
full-height 17.8 % strip on the right and Meta's icon column 21 % wide up to 40 % from the
bottom; x 65..888, y 288..1248), which keep room for a sponsor label and a call-to-action an
organic reel never shows (owner, 2026-12-05: "the safe area is too small"). No platform
publishes organic numbers; the measurements used, and their sources, are in the module and in
PR #854. Before
the encode, `reel_safe_zone.check_filter_graph` refuses any text or overlay outside that zone,
without a backing box, under 3.5% of the frame's short side, a line measuring under 4% of it
(`LINE_MIN`, 43 px at 1080 wide), or moving. The place line never shrinks under that floor
(`day_reels.fit_place_label`): a long name wraps to two lines at a space, one too long for two
gives way to the clip's county, and a county too long as well means no place line; the swap or
drop is named on the outcome and in the receipt (`place_note`).
No burned line covers what the reel is of: `day_reels.find_subjects` reads every person and
animal (COCO classes 0 and 14-23) with the privacy blur's own COCO model (`drive.person_model_*`)
at 5 fps, each box grown by 1% of the short side, and `plan_text_layout` places each line clear
of them, above, beside or below (see "Text never covers the subject" above). A model that does
not resolve refuses the burn before any encode: text is never placed on a guess. Route Story's
portrait `SHORT_BOTTOM_SAFE_PX` is the same zone's bottom margin (440 of 1920, was 672).
It is a second encode (CRF 18, metadata stripped again), because redactcam's
`apply_blur` takes no extra filter; the receipt's evidence records `site_text`. The same
encode checks and fixes the sound (note 193): a 100 Hz rumble cut and one linear gain toward
-14 LUFS, held under -1.5 dBTP. What it cannot fix without changing the mix (uneven levels,
sound that cuts out, clipping) is named on the outcome line and kept in the evidence's
`audio`; it never holds the reel. A direct enqueue
that renders through `_default_renderer` gets it too. The journal day link is the reel's first
comment on YouTube and Facebook (`JOURNAL_COMMENT_PLATFORMS`; links in Instagram comments are not
clickable, so it gets none): the route passes `build_asset_sidecar(..., first_comment=...)`,
which writes `first_comment_by_platform` on the record, `enqueue_from_plan` and
`backfill_first_comment_text` use it in place of the full-drive link, and the existing comment
drains post it once the reel is live. Nothing is commented by hand.

**Drive access is a one-time read-only sign-in**: `day-reels authorize --folder-id <id>` runs
`rclone authorize` with the `drive.readonly` scope through the pipeline's **own** Google OAuth
client (the `client_id`/`client_secret` inside its Drive token, `GMS_DRIVE_TOKEN_ENC`), not
rclone's built-in client: that one is shared by every rclone user, and its project-wide
"Queries per minute" quota returns `403 rateLimitExceeded` often enough to stall a listing past
the cron's budget. With the token unreadable or missing its client, `authorize` refuses and
saves nothing. It SOPS-encrypts the token, folder id and that client (a token only refreshes
through the client that issued it) to `day_reels_drive.json.enc` beside the pipeline's Drive
token (`GMS_DAY_REELS_DRIVE_ENC` overrides). Token and client secret travel only in rclone's
environment, never printed or put in argv. A sign-in saved before the client was stored keeps
rclone's built-in client until `authorize` is run again. With no sign-in the step prints
`DAY_REELS skipped`. Anyone who can write to the request folder is trusted as the owner.

Listing and reading a request give up fast (`READ_TIMEOUT_S` 60 s, `--low-level-retries 2`,
`--contimeout 15s`); a throttled call prints `DAY_REELS failed: Google is throttling Drive reads
…`, and the next hourly run retries. The clip download keeps its own long timeout.

## Real go-public time, held rows, one Short per hour and one post per pass

- **`platform_live`.** `platform_published_at` holds the scheduled slot only while `published_at_source=platform_scheduled`. `youtube_adapter.confirm_scheduled_live(conn, service)` asks `videos.list(part=status,snippet)` for each such row whose slot has passed; `live_publish_time` accepts an item only when `status.privacyStatus` is `public` and returns `snippet.publishedAt`. `queue.record_live_publish` then rewrites the row to `platform_live` with that time in `platform_published_at`; a video still private stays on the scheduled source, and one still not public an hour (`NOT_PUBLIC_GRACE`) after that time opens one `youtube_not_public_after_slot` health incident, resolved when it is confirmed live. `recorded_publish_time` hands tracking the confirmed time, so `posted_at` stops being the upload moment. Every non-dry-run `dispatch-queue` tick runs the sweep once after dispatch, with the tick's own queue connection and the same YouTube credential path as the first-comment drain (built lazily, only when a row is due), and logs `CONFIRMED_LIVE count=<n>`. A dry run makes no API call; a tick without YouTube routed `first_party` logs `CONFIRMED_LIVE skipped`; an API or auth error logs one `CONFIRMED_LIVE failed` warning, leaves the exit code alone, and is retried on the next tick.
- **Held past its slot.** A due row skipped by the validate hold or the privacy hold has no transition and no attempt, so it looked like an idle queue. The validate hold is per `(platform, project)`, not per row, so one problem row parks every healthy sibling of its project. When a held row is more than `dispatch.HELD_PAST_SLOT_MARGIN` (2 h) past `scheduled_at`, `drain_queue` writes one `delivery_held_past_slot` row under `incidents_dir` (default the health incidents dir): key `delivery_held_past_slot:<id>`, `pushed=False`, a plain `detail` line. An open row is not rewritten.
- **One Short per hour.** `drain_queue` never releases two YouTube Shorts in one clock hour (UTC). The second due row, or one sharing its hour with an uploaded/published Short, moves to the next free hour at the same minute: sidecar `publishAt` (`plan_title_sync.write_plan_slot`) first, then `queue.reschedule_delivery`. `DrainResult.moved_same_hour` counts them.
- **One post per platform per pass.** On every platform, `drain_queue` sends at most one delivery per pass, oldest `scheduled_at` first (a row with none counts as oldest), then lowest id. After an outage every overdue row is due at once; the rest stay queued, with no lease, attempt or new slot, and the next pass takes the next one. A held row (validate or privacy) does not use up its platform's turn. `DrainResult.spaced_one_per_pass` counts the rows left for later.
- **Unreadable slots.** Dispatch reads every `scheduled_at` through `dispatch._slot_time`: a time with no zone (written before `queue.normalise_slot`) is read as UTC, and one that is not a time at all is held, with one `delivery_slot_unreadable` incident (`DrainResult.held_unreadable_slot`), while the rest of the pass goes on.

## Queue-time checks

`publishing/queue_time.py`. The drain holds a row at its slot for reasons that were already true
when it was queued; each one found at the slot is a missed post. `queue_time.check_item` runs the
same checks right after an item's rows are written, in the same transaction, on every route that
writes a delivery row: `enqueue_from_plan_sidecar` writes every record's rows (`queue.enqueue_row`,
no commit) and runs every record's check inside one transaction per plan, so they commit together
or not at all; `queue.recover_terminal_delivery` checks the row it inserts the same way.

- **`queue cancel --id N --reason TEXT`** cancels ONE non-terminal row (status `cancelled`) and
  appends an `operator_cancel` `response_log` row (who/why, the row's prior status). Dry run unless
  `--apply` (alias `--yes`). It refuses, writing nothing, a row that is published, failed,
  `missing_remote` or already cancelled, one under a live worker lease, one with a durable photo
  attempt, an unknown id and a blank reason. `restore-cancelled` is the way back for a YouTube row.

- **Hand routes** (`enqueue-plan`, `enqueue-asset`, `queue add`, `queue recover-terminal`, `queue
  restore-cancelled`, a console one-off calling `enqueue_from_plan_sidecar(..., route="hand")`): a
  problem refuses (`queue_time.QueueCheckRefusedError`, or `RecoveryRefusedError` for a recovery;
  exit 2, or 1 for `enqueue-plan`), the transaction rolls back
  and nothing is queued; the message names the reason and the step that clears it. A day reel with
  no approval is refused unless it is queued with `--approved-in-chat "<evidence>"` (the owner's
  chat approval, recorded with the rows) or `--await-approval` (queued, held until approved,
  one `queued_unapproved` alert). Any other problem (a discarded reel, one approved for another
  render, an unreadable slot, a bare-country place label) refuses even with `--await-approval`.
- **Pipeline routes** (`day-reels process`, the drive pipeline's auto-enqueue, the dispatch pass's
  slot refill): the rows stay and an
  alert is recorded instead: `queued_unapproved` for an approval still to give (a day reel is queued
  ahead of its approval by design), `queue_check_failed` for the rest.
- **Pending problems** never refuse, on any route: a privacy attestation that is not `verified` yet
  (the day's re-run can still write it before the slot). They record a `queue_check_failed` alert
  (cause `pending`) so the slot is not the first anyone hears of it.
- **Notes**, printed with the queue lines, for what only the slot can tell: the operator's hold, a
  paused platform, and for a day reel it not being already live.
- **A day not public.** Every route that queues a day reel (`day-reels process`, `enqueue-plan`,
  `enqueue-asset`, `queue add`) asks whether its journal day is public before the write
  (`enqueue_from_plan_sidecar(day_public=...)`, `queue_time.site_day_public`). A day that is not,
  or a read that fails, records a `day_not_public` alert at once (never a refusal: the day can still
  go public before the slot); it is pushed once the reel is approved, and cleared on the next dispatch pass once the day is
  public (`queue_time.clear_public_day_alerts`), so the Approve is not met by a stale push. A refused platform token on
  that read is re-raised for the pass to pause, never read as "not public".
- **Reel spacing.** A reel whose slot on a platform is within `day_reel_schedule.REEL_SPACING`
  (2 h; owner, 2026-12-05: each reel needs 2 to 3 hours alone before the next) of a different
  reel already queued on that platform is a `reel_spacing` problem
  (`day_reel_schedule.spacing_conflict`): a hand route refuses it, naming the other reel, its
  time and the earliest allowed time; a pipeline route records a `queue_check_failed` alert. The
  same reel on Facebook, Instagram and YouTube at one time is not a conflict; cancelled,
  `failed_permanent` and shadow rows and a day reel still awaiting its photo post hold no slot.
  The queue holds shorts only, so every non-shadow row counts. The day-reel slot finder
  (`next_slot`) skips such slots, so a booked reel never lands inside the gap.
- A shadow row is a rehearsal and is not checked.

For a day reel the check is `day_reel_gate.queue_time_problem`: the part of the drain's
`hold_reason` that can be judged at queue time (on all three platforms, not discarded, approved, this
render, links a journal day). Alerts live in `queue_alerts`, one per kind, item and slot;
`queue_time.alerts` reads them, newest first, and drops one once its item is posted everywhere,
discarded or cancelled, or `ALERT_TTL` (7 days) old.

**No alert can be lost** (`tests/test_no_lost_alerts.py` walks the registries below):

- Every alert kind (`queue_time.ALERT_KINDS`) is either in `PUSH_KINDS` or names the push that
  covers it in `PUSHED_ELSEWHERE` (`queued_unapproved`: the day reel's Approve nudge, first look
  and again two hours before its slot; `day_not_public`: pushed once approved; `reslotted_late`:
  the hold push). `queue_check_failed` is pushed. Each kind has its own phone title
  (`notify._readable`), never "needs a look". `queue_time.alert_kind` maps a problem to its kind.
- `day-reels --apply` pushes a refusal even when the run died after writing it:
  `day_reel_request_alerts.note_ledger` reads the refusals in the request ledgers (the last 14
  days) as well as the run's outcomes. A Drive or inbox read error, and a crash before the push
  step, are pushed too (state `failed`, once per failure; the next clean read forgets it).
- No push address (`notify.UNAVAILABLE`, or a send that answers nothing) is never a delivery: the
  alert stays pending in the outbox and due, is retried every cycle (no attempt is spent, so it is
  never given up), and the run says `DAY_REELS N alert(s) not pushed: <why>` and exits 1.
  `outbox_status` (`/healthz`) counts `unavailable` passes.

`tests/test_queue_time_guard.py` scans the package: a new `INSERT INTO deliveries`, a new caller of
`queue.enqueue` / `queue.enqueue_row`, a call of `enqueue_from_plan_sidecar` that does not pass
`route=`, or a second caller of `day_reel_gate.queue_time_problem` fails it.

**Missed slots, every kind.** Each `dispatch-queue` pass: before the drain,
`queue_time.before_drain` finds every item not out `SLOT_MISSED_GRACE` (5 minutes) after its slot
(slots older than `ALERT_TTL`, 7 days, are left alone; a paused platform's item is alerted too, its
cause the pause) and, for one whose approval is on record (a day reel's `day_page`/`chat` approval, or
`plan_review` for every other item) and whose cause a retry can fix (an ordinary failure waiting out
its `retry_backoff`), clears that backoff once per slot so this very pass sends it through the
ordinary drain, its gates and the already-live look included: nothing unapproved posts and nothing
posts twice. A platform throttle, a parked row and a row another worker holds a live lease on are
never touched; a TikTok draft waiting for its manual post is not a missed slot (a person posts it by
design). After the drain, `after_drain` (`record_and_push_missed_slots`) records one `slot_missed`
alert per item per slot with its cause (`approval`, `content`, `hold`, `error`, `lease`, `waiting`,
`paused`, `not_run`): for an item still not out, for one the drain held at or after its slot (at
once, not five minutes later), and for one that went out only now on the retry ("posted, late").
Each is journaled as a `delivery_slot_missed` incident and pushed to the phone at once as its own
push (`queue_slot_missed`, its own outbox key), never folded into an earlier push of the same hold;
a day reel's hold that its missed-slot push said is not pushed again as `day_reel_held`.

**When a slot is missed.** The drain records each pass (`queue_drain_passes`). An item is late when
the slot plus the grace has passed and a pass ran since the slot without sending it, or when no pass
ran within the drain's own period plus the grace. The first pass at or after a slot is the item's
first chance, so an hourly drain at :05 is on time. The period is read from the recorded passes
(`queue_time.drain_period`: the longest of the recent gaps, `DRAIN_PERIOD` one hour until two passes
exist, a gap over six hours read as a stopped drain), never assumed.

**Late release.** A day reel released after its slot plus `SLOT_MISSED_GRACE` (the missed-slot
alarm's own constant, so the two never disagree), for any cause (approved late, a drain that did
not run, a failure at the slot), is moved to its next valid slot (at least 3 h after the photo post)
by `reslot_late`, with a `reslotted_late` alert naming how late it was and why (the hold the drain
last noted, else the last failure, else that no pass sent it in time); it is never posted late. The
alert reaches the phone as the reel's hold push. Any other late item has no next valid slot of its
own: it is retried by the pass and alerted "posted, late" (above).

**Drain order.** Due day reels (an owner approves them) go first in a pass (`dispatch._pass_order`),
then everything else by slot, so a backlog of overdue Shorts never takes a platform's one turn from
an approved day post. YouTube's one Short per hour never moves a day reel's YouTube row alone (that
posted the reel on Facebook and Instagram without YouTube): the reel keeps its slot on all three and
claims its hour, and a backlog Short in that hour is what moves.

**One push per missed slot.** The console's `notify.check_missed_slots` speaks only for a drain that
stopped (no recorded pass within its period plus the grace, or none since the slot), once per item
(not per platform row), and records its push as the item's `slot_missed` alert
(`queue_time.record_console_missed`), so the drain, once it runs again, does not push the same
slot. While the drain runs, its own pass alone pushes it. A paused platform's row is no longer
skipped there: it is notified with the pause as its cause.

**No push destination is never silent.** With no notify URL (or an ntfy URL with no valid topic),
`gomoveshift doctor` fails `notify_destination`; `queue alerts --json` and `day-reels pending
--json` add `"push": {"configured": false, "problem": "..."}` (in text, a `QUEUE_ALERTS_NOT_PUSHED`
/ `DAY_REEL_ALERTS_NOT_PUSHED` line); every `dispatch-queue` pass with alerts it could not push
says so on its error lines. A late re-slot whose Meta read is refused for its token also pauses
Facebook.

**Feeds.** `gomoveshift queue alerts [--json] [--kind K]` prints `{"schema": "gms.queue_alerts/v1",
"alerts": [{kind, project, short_index, day_link, slot_at, reason, cause, at, platforms,
approval_source}]}`, newest first; `kind` is `queued_unapproved` / `slot_missed` /
`queue_check_failed` / `day_not_public` / `photo_post_unknown` / `no_reel_slot` / `photo_post_waiting` / `reslotted_late` /
`rerendered_after_approval` / `receipt_red` / `instagram_hashtags_trimmed` / `reel_leads_retitled`, `slot_at` and `at` are ISO-8601 UTC, `approval_source` is `day_page` /
`chat` / `plan_review` / null. A `receipt_red` alert (a red proof receipt, one per red platform of an item
that has posted, `cause` naming the failed field) is about a posted item, so it stays its 7 days. An
`instagram_hashtags_trimmed` alert is one pass's summary of the Instagram hashtag repair
(`publishing/instagram_hashtag_repair.py`: queued or planned posts written before Instagram's 5-hashtag
cap, each item with its delivery ids and the tags dropped, then anything it could not repair), filed
under the project `instagram-hashtag-repair` with the summary's digest as `slot_at`; it is pushed once
and stays its 7 days.
`day-reels pending --json` keeps `gms.day_reels_pending/v1` (additive): each
reel adds `slot_at` (ISO-8601 UTC or null), `hold_reason` (the gate's owner reason now, else the
drain's last hold, or null), `slot_missed` (bool) and `approval_source`, and the document adds
`alerts`: the day reels' live alerts as `{kind, project, day_link, slot_at, reason, at}`.

**Proof on the box.** `gomoveshift queue check --dry-run [--json]` opens the real queue database
read-only and runs every queue-time check against every open item, one verdict each: `ok`,
`ok_pending`, `await_approval_only` or `refuse_on_hand_route` (exit 1 when any). It writes nothing
and records no alert. `gomoveshift queue add <sidecar> [--approved-in-chat E | --await-approval] [--apply]` is the hand
route for an already-written plan; without `--apply` it runs on an in-memory copy of the queue and
writes nothing.

## The proof receipt after every post

`publishing/post_receipt.py` (what the queue says), `post_receipt_check.py` (the read-back),
`post_receipt_store.py` (when, where, alerts), `post_receipt_readers.py` (the platform reads and the
overlay check), `cli/handlers/queue_receipt.py` (the drain step and the commands).
Every item that posts gets one receipt, written by the pipeline itself from what each platform's API
says now, so "it posted" is never anyone's word.

**When.** Each `dispatch-queue --apply` pass, after the drain, the first comments and the reel
stories, runs `queue_receipt.run_post_receipts`. It reads `deliveries.status` only, so a row made
`published` by any route is covered: the drain (every adapter), the Instagram, Facebook and manual
reconciles, the day-reel already-live check, a row confirmed in the console, the photo deliveries.
It also reads the photo post's own spool, read-only, when `GMS_PHOTO_POST_QUEUE_DB` names one.
`tests/test_post_receipt_guard.py` fails when a module gains a way to publish a row that is not on its
list, or when a drain pass stops writing receipts after it drains. An item is due once every
Facebook/Instagram/YouTube row has finished, 10 minutes (`MIN_SETTLE`) after its last platform went
live, its first comments are posted (or given up) and its stories marked (or an hour gone); or
6 hours (`MAX_WAIT`) after its first platform went live, whatever is outstanding. Items whose last
post is older than 3 days (`LOOKBACK`) are left to `queue receipt-check`; at most 12 per pass. One
receipt per item, never a second; TikTok is not part of it.

**What, per platform** (a line each, green or red):

- slot and actual post time read back (Instagram `timestamp`; Facebook
  `status.publishing_phase.publish_time` when returned, else `created_time`; YouTube
  `snippet.publishedAt`, only once the video reads public), late beyond `GMS_SLOT_MISSED_MIN`
  (default 30 minutes) or early by as much is red; the receipt names the field it used;
- the live link read back (`permalink_url`, `permalink`; YouTube returns none, so `youtu.be/<id>`
  only once public) and whether the post is live;
- story present on Facebook and Instagram, when the brand's `surfaces:` has one for the kind (day
  reels and photo posts: both): the story recorded for the item, one carrying the feed post, or one
  made right when the feed post went live that no other item claims. On Facebook, Meta's own card
  counts even where the pipeline recorded a story of its own;
- first comment present where one was asked (Facebook, YouTube), read back from the comments;
- caption live against approved: the signed photo-post request, else the publish record (YouTube:
  the Waypost-reviewed description the adapter sends, and the title). Whitespace aside it must match.

A read that fails is retried once 30 seconds later, then red with its error; a refused token is red
at once, said as such, and never pauses a platform (the receipt never blocks or undoes a post).

**Visual proof: an overlay check, not a platform screenshot.** A logged-out screenshot of the live
posts needs a browser (Playwright is only the optional `route-story-3d` extra) and Facebook and
Instagram put logged-out viewers behind a login wall and bot checks, which the pipeline never signs
in to or works around. So the receipt draws one PNG per item: the frame at 3 s of the file each
platform serves for the post (Instagram `media_url`, Facebook `source`, a photo's `full_picture`),
or, where the platform serves none (YouTube; Meta omits a video's `media_url` for licensed audio),
of the uploaded render once its sha256 matches the publish record; with the bottom overlay band
(`REEL_BOTTOM_SAFE`, 0.35; and the text safe box, once `day_reels.safe_zone` is there) drawn on it and the label "overlay check, not a platform screenshot". A
missing frame makes the receipt red.

**Where.** `<seo.storage_path>/post_receipts/<item>.json` (`gms.post_receipt/v1`) and `.txt` (the
summary), the PNG beside them, and the `post_receipts` table. A red receipt records one `receipt_red`
alert per red platform (`post_receipt_alerts`, in the `gms.queue_alerts/v1` field shape) and pushes it
to the phone at once (`post_receipt_red`); the drain summary line adds `receipts_written`, `receipts_red`,
`receipt_errors`.

**Spend line.** Under the day link, the receipt shows what the day's model calls cost, read (never estimated) from the spend ledger `gomoveshift/spend.py` writes: `GMS_SPEND_LEDGER`, else `<seo.storage_path>/ledger/spend.jsonl`, next to the queue database and `post_receipts/` (its line shape and `gomoveshift spend` are in [journal-day](journal-day.md)). The run id is the journal day's own name, `journal:<trip>/day-<N>`, found from the item's day link. The line is `Spend: ` and the ledger's own summary of the run (`spend.summary_line`), which says any call with no price and any step not counted; when the run has no `journal_draft` line it adds `journal_draft not counted (no line)`. A run that made no model call shows 0 tokens. With no ledger file, no day link or no line for the run, it reads `Spend: not counted`. The spend never turns a receipt red. The receipt's JSON carries the same as `spend` (`run_id`, `ledger`, `totals`, `missing_steps`, `line`).

**Commands.** `gomoveshift queue receipt <item|--latest> [--json]` prints a stored receipt (`<item>`
is `<project>#<short index>`, or a project). `gomoveshift queue receipt-check <item> [--json]
[--photo-post]` reads the item back again now, read-only: the queue opened read-only, nothing
stored, no alert, the PNG in a temporary folder; exit 0 green, 1 red.

## A queued row's place label is re-checked before upload

The render-time gates refuse a Short labelled with only a country, but a row queued
before those gates existed keeps its old text. `dispatch_queue` passes
`place_label_gate.row_place_label_check(loader)` to `drain_queue`, which re-reads each
due row's record just before the lease and applies the same rule
(`content_gates.bare_country_problem`) to its title's place, the stamped title's body
place, its `sampled_regions` and its bracket label. A row it names is held: no lease, no
transition, no attempt charged, one `delivery_place_label_hold` incident (key
`delivery_place_label_hold:<id>`), and the pass counts it as `held_place_label`. A check
that raises holds the row too (fail closed). Facebook photo reconcile rows are not
checked. The row publishes once its text is fixed (a re-render, `queue
sync-short-text`) or the operator cancels it.

The same pass holds a reel or Short whose YouTube title, or the first line of its
YouTube description, Facebook description or Instagram caption, names only a place
(`place_label_gate.reel_title_problem`, the shared `reel_title.record_problem`; owner,
2026-12-06, after a cow reel went out titled "County Donegal"). Its places, hashtags,
"GoMoveShift", grammar words, numbers and date stamp are taken out, and something must be
left: the feature the reel shows. Enqueue refuses the same rows first (incident
`reel_title_refused`), and the media bridge's Facebook, Instagram and YouTube consumers
send nothing for such a reel and say why. `tests/test_reel_title_gate.py` holds every reel
title builder and upload client to the check. The drain judges each row on the text its own
platform posts (YouTube: title and description; Facebook: description; Instagram: caption;
any other platform: every text). Another platform's post may already be live and can't be
rewritten, so a hold on its text would never clear: on 2026-12-07 Instagram row 313 missed
its slot for a YouTube title live since Dec 2. Enqueue still judges every text.

A reel queued before that rule is re-titled instead of held past its slot. At the start of
every `dispatch-queue` pass, beside the Instagram hashtag repair and before the drain,
`publishing/lead_repair.py` reads every sidecar a non-terminal delivery points at (recovery
rows and asset reels included; the nightly `sync-short-text` reaches neither) and, for each
text whose platform still has a queued row, replaces the place in a place-only lead with the
generator's own drive lead (`social_generator.DRIVE_TITLE_LEAD`): "Sep 19, 3rd stretch:
County Cork, on a Friday" becomes "Sep 19, 3rd stretch: Driving through County Cork, on a
Friday". It uses only a place the post names (sampled regions, bracket label, route record,
the stamped body's place), never a bare country, and writes only when the new lead passes
the reel-title rule, the YouTube final-text review (for a YouTube title) and
`load_publish_plan` on the exact bytes. The sidecar keeps its format and its
`reviewed_plan_hash`, so a queued row keeps its `plan_hash`; a post already live keeps its
text. Each change prints a `LEAD_REPAIR` line (`(dry run)` without `--apply`, which writes
nothing), and a pass that changed something or left a lead held raises one
`reel_leads_retitled` alert (project `reel-lead-repair`, the summary's digest as `slot_at`,
pushed once, kept 7 days) and one `response_log` row. A lead it can't fix stays held and is
named there. `tests/test_lead_repair.py` covers it.

For a Short (media `short_<rank>`) the gate then reruns the render's full place rule
(`place_label_gate.full_place_problem`) on every place its title names and on the burned
on-screen label. It reads the clip's GPS back from the run's stages
(`gps_points_<date>.json` trimmed to the clip range in `shorts_ost_audit_<date>.json`,
under `paths.gms_intermediate_dir` or beside the plan sidecar) and asks
`gps_enrichment.settlement_trace_problem`, the same function the render uses: a town must
be within 0.5 km of a clip fix with no same-name beach or headland nearby that the clip
does not reach, or be the destination the clip is inside. Anything else (a townland off
the road, the parent drive's destination, a clip with no GPS naming a town) is held. A
county, state or region the record measured, and a valid dated bracket label, pass
without a lookup. A reel queued through `enqueue-asset` from one of a drive's Shorts
(`<project>/shorts/lf_NN/short_*.mp4`) carries the county that drive measured for the same
file (`asset_plan.drive_short_regions`, read from `<project>_publish_plan.json` or
`<project>_publish_preview.json`); a sidecar written before it did is read the same way at
the check. A title's drive lead ("Driving through County Cork") is read as the place after
it. A town whose stages are gone, or whose audit entry does not match the
media length, is held (fail closed). Geocoder answers are kept for the pass and one
Short is judged once for all its platform rows.

`gomoveshift queue check-place-labels [--id N]` lists every queued row this gate would
hold and why. It is read-only: no row changes, no incident, no platform call.

## Reconciliation view (console, read-only)

`/publishing/reconcile` (`gomoveshift/console/reconcile.py`) sorts every non-shadow delivery into queued / uploaded / remotely scheduled (`published_at_source=platform_scheduled`, not yet a publication) / published (platform-confirmed or reconciled) / awaiting manual (e.g. TikTok pack or inbox) / unverified (operator-confirmed, legacy, `awaiting_ig_reconcile`, `missing_remote`). Coverage gaps list, per platform and format, each Eastern-time day inside the horizon (`tiktok_pack.SWEEP_HORIZON_DAYS`) with nothing queued, uploaded, scheduled, published or awaiting a person. Failures split into recovered (a later row names it in `recovers_delivery_id` and is published or remotely scheduled), recovery in flight, and unresolved; an unresolved Instagram failure also reports any earlier published row for the same short. The page never writes, retries or republishes.

The Publishing tab uses the same split for a `published` row: its Status cell reads published, remotely scheduled or unverified (`pubqueue.published_kind`, shared with this view), never plain "published" for a row the platform has not confirmed.

## A live reel titled with only a place (`queue live-lead-worklist`)

`gomoveshift queue live-lead-worklist --out PATH.csv [--notes notes.json]` lists the published
YouTube reels whose live title names only a place and writes the `tools/retitle_apply.py`
worklist for them (drive Shorts: the drive lead; asset and day reels: a feature from `--notes`,
else unfixable). Published Instagram reels with a place-only caption are listed as "instagram:
caption edit not supported". It reads the queue and the sidecars and writes only the CSV; apply
the CSV with `tools/retitle_apply.py` (dry run first). A post already live is the one
`lead_repair.repair_queue` leaves alone. Details: `docs/pipeline/77-back-catalog-retitle-worklist-applier.md`.
