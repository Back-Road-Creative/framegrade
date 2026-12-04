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
