# Rehearsal and drills

`gomoveshift rehearse` runs one day reel end to end on a **copy** of the posting
machine's data, at a simulated clock: the hourly `day-reels --apply`, the queue-time
checks, the owner's approval through `day-reels record-approval`, the hourly
`dispatch-queue --apply` and `health check` up to and past the slot, the stories, the
first comments and one more pass to prove nothing posts twice. Real code runs end to
end; only the last network call is faked. It is a dry run: nothing is posted, nothing
is uploaded (not even a private YouTube video) and nothing is deleted anywhere.

`gomoveshift drill <name>` (or `--all`) runs the same rehearsal with one failure
injected and reports, per drill, the fault, what should happen (recovery, or the
phone told **before** the slot), what did happen and the alert text. A failed drill is
a gap; fix it with a test.

## What it guards

- `--data-root` is refused when it is, holds or links to the live queue, the live
  photo-post spool or a live data home (`LiveRefusedError`).
- Every write outside the copy, every outbound connection and every read of a live
  credential is refused and listed in the report. Credential files are mirrored as
  placeholders (names only, never contents).
- The site is answered from the copy's `site/journal-trips.json`.

## Making the copy (read-only on the live machine)

The rehearsal needs read access only: the queue database, the media bridge's spool,
the local day-reel inbox, the render and the site's trip list. Run on the posting
machine as the user that owns them; nothing below writes to a live path.

```sh
LIVE_QUEUE="<seo.storage_path from config.yaml>/social_queue.sqlite3"
DATA_HOME="${GMS_DATA_HOME:-<the default data home>}"
COPY="$(mktemp -d)/rehearsal"
mkdir -p "$COPY/queue" "$COPY/spool" "$COPY/home/day_reels" "$COPY/site" "$COPY/render"

# The queue and the spool: SQLite's online backup API, a consistent copy while the
# drain may be running (never cp a live WAL database).
sqlite3 "$LIVE_QUEUE" ".backup '$COPY/queue/social_queue.sqlite3'"
sqlite3 "$GMS_PHOTO_POST_QUEUE_DB" ".backup '$COPY/spool/social_queue.sqlite3'"

# The day-reel inbox and state (requests and phone clips).
cp -a "$DATA_HOME/day_reels/inbox" "$COPY/home/day_reels/inbox"

# The render to reuse, with its receipt beside it (day_reel_receipt.json).
cp -a "<the reel's render folder>/." "$COPY/render/"

# The site's trip list, as the site serves it.
curl -fsS -A "gomoveshift-rehearsal" "<site>/journal-trips.json" -o "$COPY/site/journal-trips.json"
```

`config.yaml` and the environment name the live paths; nothing here is a fixed place.
Keep `$COPY` outside the live data home (the rehearsal refuses a root inside it). If the queue's day already has its rows, the rehearsal uses them as they
are (`request: already queued in the copy`).

## Running

```sh
gomoveshift rehearse --day-link "<https://.../journeys/<trip>/#day-<n>>" \
  --data-root "$COPY" --render "$COPY/render/short_01.mp4" --drain-minute <cron minute>
gomoveshift drill --all --day-link "<link>" --data-root "$COPY" --render "$COPY/render/short_01.mp4"
```

- `--drain-minute` is the minute past the hour the drain's cron runs at on that machine
  (5 when omitted, as `social-publishing-dispatch.md` documents).
- `--start` sets the simulated start (ISO-8601 with an offset); now when omitted.
- `--json` prints the report (`gms.rehearsal/v1`, `gms.drills/v1`).
- Without `--data-root` both run on a synthetic day (CI runs them that way).
- Each drill copies the copy again, so no fault leaks into the next.

Exit codes: `rehearse` 0 pass, 1 a step failed, 2 could not run (bad arguments, live
data root). `drill` 1 when a drill failed, 0 otherwise (a drill whose code has not
landed is listed as PENDING), 2 on bad arguments.

## Reading the report

One line per step (PASS/FAIL/SKIP with its evidence), the slot, each platform's post
time, what each platform would have received (media sha256 and words), every alert
that would have reached the phone, and everything simulated or refused. A plain run
fails on any alert that names the reel (`no false alarms`).

## Runbook for the posting computer

Follow these steps in order, on the posting computer, as the user that runs the
cron jobs. Nothing here posts, uploads, signs in or deletes anything.

1. Update the install to the branch under test and check the commands exist:

   ```sh
   gomoveshift rehearse --help
   gomoveshift drill --help
   ```

2. Self-test on the synthetic day (no live data read at all):

   ```sh
   gomoveshift rehearse
   echo "exit $?"
   ```

   Expected: the first line is `REHEARSAL PASS <synthetic day link> (<project>)`, every
   step line starts with `PASS` (or `SKIP` for a step with nothing to do), the three
   lines `posted facebook|instagram|youtube:` give a time at or after the `slot` line,
   no `alert` line names the reel, and `exit 0`. The `would receive:` lines list what
   each platform would have been sent (media sha256 and words); `refused outbound:`
   and `refused write:` lines, if any, are the walls doing their job.

3. Make the copy of the day to rehearse, as in *Making the copy* above.

3a. Give the journey its base county per day. On the posting computer, open the
   journey file under `photos.site_root`:
   `<photos.site_root>/content/journeys/ireland-2026-11.md`. In its front matter,
   under `trip:` (after `country: Ireland`), add exactly this block. Leave
   `trip.base_region` unset. Edit the local file only: do not commit, push or
   sync it.

   ```yaml
     base_regions:
     - {from_day: 1, to_day: 1, region: County Kerry}
     - {from_day: 3, to_day: 5, region: County Kerry}
     - {from_day: 12, to_day: 13, region: County Cork}
     - {from_day: 16, to_day: 19, region: County Donegal}
   ```

   Check it: `journal-day` prints `journey base county: County Donegal
   (trip.base_regions (Days 16-19) in ireland-2026-11.md)` for Day 16-19, and
   `none (...)` for a day no entry covers (Days 2, 6-11, 14, 15 and 20 and later).

4. Rehearse the real day on the copy:

   ```sh
   gomoveshift rehearse --day-link "<day link>" --data-root "$COPY" \
     --render "$COPY/render/<the reel>.mp4" --drain-minute <the drain cron's minute>
   echo "exit $?"
   ```

   Expected: as in step 2 (`REHEARSAL PASS`, `exit 0`). A `FAIL` line names the step
   and its evidence; exit 2 means it could not run (the line says why, for example a
   data root that is or links to live data).

5. Run every drill on the same copy:

   ```sh
   gomoveshift drill --all --day-link "<day link>" --data-root "$COPY" \
     --render "$COPY/render/<the reel>.mp4" --drain-minute <minute>
   echo "exit $?"
   ```

   Each drill prints `PASS`, `FAIL` or `PENDING`, then its fault, what should happen,
   what did happen and the alert text that would have reached the phone. Compare with
   the table below: on this build the two drills marked *open gap* print `FAIL`, so
   `drill --all` ends with `DRILLS FAIL (20/25 passed, 3 pending)` and `exit 1`. Any other
   `FAIL` is new: keep the output (`--json` for the machine-readable form, `--keep`
   to keep the drill's copy) and report it. One drill at a time:
   `gomoveshift drill <name> …same flags…`; a passing one prints
   `DRILLS PASS (1/1 passed)` then `  PASS <name> [rehearsal]` and exits 0. The same
   `gomoveshift drill --all` with no `--data-root` runs every drill on the synthetic
   day (about 30 to 60 seconds a rehearsal drill) and gives the same verdicts.

6. Remove the copy when done (it holds a copy of the queue): `rm -rf "$COPY"`.
   `drill` removes its own per-drill copies unless `--keep` was given.

## The drills

Rehearsal drills run the whole day on a fresh copy with one fault injected. "Warned"
means an alert that names the reel reached the (fake) phone **before the slot** the
control run booked. Unit drills check one piece of code directly.

| Drill | Fault | PASS proves | Verdict on this build |
|---|---|---|---|
| `control` | none | the day queues, is approved, posts on all three platforms at its slot with stories and first comments, never twice, no alarm | PASS |
| `approval_missing` | the owner never approves | nothing posts without the approval, and the phone is asked for it before the slot (#793 nudge) | PASS |
| `approval_old_format` | approval carries the old free-text evidence | `record-approval` refuses evidence that is not the day page or chat; nothing posts; asked again | PASS |
| `approval_other_render` | approval names another render's sha256 | an approval covers only the render it names | PASS |
| `receipt_red` | the render's privacy receipt has a failed class | a red receipt never queues (held as unverified privacy) and the hold reaches the phone after 2 h, before the slot | PASS |
| `text_refused_at_render` | a quote word too long for the minimum text size (#794) | the burn refuses rather than shrinking; the refusal reaches the phone | PASS |
| `photo_post_missing` | the day's photo post never goes live | the reel waits for its photo post and the hold reaches the phone after 2 h | PASS |
| `day_not_public_then_public` | the journal day is private at queue time, public 2 h later | the reel waits, then queues and posts at its slot | PASS |
| `day_never_public` | the journal day never goes public | nothing posts from a private day; the hold reaches the phone | PASS |
| `journal_link_403` | the site answers 403 to every read | nothing posts unproven; the hold reaches the phone | PASS |
| `worker_down` | the drain's cron stops 3 h before the slot, back 1 h after | `dispatch_stalled` reaches the phone before the slot; posts once the drain is back | PASS |
| `stale_install` | the installed version is behind the pinned one | `install_deferred` reaches the phone before the slot | PASS |
| `meta_rate_limit` | Facebook code 4 twice, Instagram 429 once, at the slot | retried on later passes and posted, and the late slot is reported | PASS |
| `youtube_upload_error` | YouTube's upload answers 500 once | a 500 is retried on the next pass and the Short posts | PASS |
| `instagram_retry_loop` | Instagram's upload connection breaks on four passes | a fresh container each pass (never a dead one polled for a day); the missed slot and `delivery_retry_stuck` reach the phone; it posts once the upload holds | PASS |
| `first_comment_failing` | every first comment fails | the reels still post; health rule 24 tells the phone the comment is still failing 2 h after the post | PASS |
| `story_share_off` | Meta's own Facebook reel story never appears | the pipeline posts the Facebook story once itself (#795), or the phone is told | PASS |
| `youtube_split_slot` | another Short already holds the slot hour on YouTube | health rule 25 tells the phone before the slot that YouTube will post an hour after Facebook and Instagram | PASS |
| `cached_day_master_blur` (unit) | a cached day master blurred under other blur settings | the master is re-encoded, never reused | PASS |
| `text_too_small_or_unbacked` (unit) | a quote word too long; the place label's backing | refused before encoding; place text sits on a backing box | PASS |
| `place_label_minimum_size` (unit) | a place label far too long for its line | refused before encoding, never burned unreadably small | FAIL (open gap: the place line shrinks with no floor) |
| `story_missing_on_photo_post` (unit) | the day's photo post gets no story | a photo post's stories are posted or checked, or the phone is told | FAIL (open gap: no story path for photo posts in framegrade) |
| `hand_edit_then_reply_fix` (unit) | the owner edits the day by hand, then replies asking for a fix | the fix is refused, his order and text are untouched, a new preview is sent | PENDING (needs the adapter below) |
| `photo_notes_no_places_photos_down` (unit) | notes name no place; the Google Photos pull times out | capture-time order; every label is the journey base's county from the journey config; preview flagged "county only"; no stall, no wrong place | PENDING (needs the adapter below) |
| `photo_foreign_gps_ignored` (unit) | photo files carry GPS that came from a mail or Drive | that GPS is ignored: labelled as a photo with no GPS | PENDING (needs the adapter below) |

### What the pending drills need

- `hand_edit_then_reply_fix`: the email approval flow lives in workspaces
  (`feat/email-approval`). The drill drives an `EmailApprovalFlow`
  (`gomoveshift/publishing/rehearsal/drills.py`) with four methods: `preview()` (the
  last preview sent: `order`, `text`, `sent_at`), `hand_edit(order, text)` (the
  owner's own edit), `reply(text)` (a reply asking for a fix; returns `refused` and
  `reason`) and `previews()` (every preview sent, in order). An adapter over the real
  flow, registered where `_pending_email_flow` is, turns it on; the judgement
  (`check_hand_edit_then_fix`) is in place and tested.
- `photo_notes_no_places_photos_down`, `photo_foreign_gps_ignored`: the placement code
  is on `fix/pre-approve-artifacts` (with #797's no-GPS county place). The drill needs
  a call that places a day's photos given the notes, the photo files and a Google
  Photos client that times out, and returns each photo's `captured_at`, `label`,
  `gps` and `gps_source`, plus the preview's flags. The judgement
  (`check_photo_placement`) is in place and tested: it fails a label that names a
  place not in the notes with no camera GPS behind it, GPS whose source is not the
  camera, photos out of capture-time order, a missing "county only" flag, a stall or a
  wrong place posted. The county comes from the journey config, never from the drill.
