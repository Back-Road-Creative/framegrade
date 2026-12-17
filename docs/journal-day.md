# Journal day: `gomoveshift journal-day`

Turns a folder of the day's photos and the owner's notes into everything the
journal and the Meta photo post need, with one small AI call at most. Nothing
in it is tied to one country: the country, region, hashtags, journey and day
all come from the notes, the photos and the site.

```
gomoveshift journal-day "<photos folder>" --notes notes.txt \
    --ai claude-cli --gazetteer <CC>.txt
```

## The notes

`--notes` is a plain notes file, a Samsung Voice Recorder transcript, or a
folder of transcripts; give it more than once to combine them (`--notes
notes.txt --notes "Voice notes"`). A transcript is the phone's speech-to-text
file, e.g. `Voice 261205_093319_original.txt`: the name's `YYMMDD_HHMMSS` is the
recording's local start time, the text is UTF-16 (LE or BE, with or without a
byte-order mark) or UTF-8, and the body is blocks of an `MM:SS` (or `H:MM:SS`)
offset line followed by the words said from then (`journal_day/transcripts.py`).
This shape comes from one real file of 2026-12-05; other versions of the app are
not verified. The day's notes are the plain files in the order given, then the
transcripts in time order, each headed `Voice note HH:MM` (its local start
time) with its words exactly as the phone wrote them; the AI cleanup step
interprets them. A transcript whose name has no recording time, or that is not
offset blocks, is left out with the reason printed; when nothing is left the
run stops. One plain notes file alone is read as before.

## The journey, the day and the facts

- **Journey and day.** `--trip` and `--day` are optional. Left out, they come
  from the site's public `journal-trips.json` (`<origin>/journal-trips.json`,
  read without redirects) and the photos' EXIF capture times: the one journey
  whose posting window covers every date, and day N = capture date − journey
  start + 1, the numbering the journal page uses. The window is `start`
  through `start + days − 1`, where `days` is the site's posting window
  (`journal_days`, else `duration_days`), not the length shown on the page.
  Each capture time becomes a date in the trip's `timezone` (UTC when missing
  or unknown): a time with an EXIF UTC offset is converted, a camera's plain
  local time is taken as the trip's local time. Two journeys covering the dates, none,
  or photos from several dates (a recap) stop the run and say which flag to
  pass. Given flags always win.
- **Facts.** `--facts` names the verified-facts file. Left out, the run uses
  `verified-facts.md` beside the (first) `--notes` path, or inside it when it
  is a folder, when there is one. The file used (or
  none) is printed and recorded as `facts_file` in `run.json`. A question the
  notes ask ("we'll have to figure out what that is") is answered in the entry
  from these facts and the research; with no answer there, the question is left
  out, never written up as unknown.
- **Country and region.** `--country` (`Ireland`, `United States`, ...) and
  `--region` (an Irish county, a US state, a province; `--county` still works)
  set them by hand. Otherwise the country is the gazetteer's for the photos'
  GPS (its country-code column), else the model's reading of the notes; a day
  with no country at all is blocked. The region is the model's when it is a
  real region of that country, else the one most placed photos were taken in.

- **Photos from Drive.** `--photos-drive-folder ID --photos-date YYYY-MM-DD`
  copies the day's phone photos into the photos folder (which must hold no
  photo yet) before anything else reads it: full size, with the EXIF Drive
  kept and the phone's own names. A file is the day's when its name starts
  with the date (Samsung's `YYYYMMDD_HHMMSS.jpg`); for one capture time the
  newest edit (`~2`, `~3`) is taken, never the original beside it. The folder
  is read 3 levels down (a trip folder with a folder per day), at most 60
  photos of at most 80 MB each, with the read-only `day-reels authorize`
  sign-in (`journal_day/photos_drive.py`).
  The run prints a warning for what it leaves out: the day's phone videos
  (`.mp4`, `.mov`; the reel from this folder is photos only), photos past the
  first 60, and photos over 80 MB, each with a count. None for the date stops the run.
  A journal-page copy is resized and loses its capture time; these do not.
- **Capture time from the name.** A photo whose EXIF has no capture time (a
  stripped copy) takes the time its phone name gives (`YYYYMMDD_HHMMSS`, the
  camera's local time), recorded as `time_source: "file name"` in `run.json`,
  so the GPX track still places it.

## Placement and GPS, before the Approve

- **Where a photo was: four sources, in this order.** The notes never place a
  photo; times or places dictated in them are not a source.
  1. **The GPX track** (GPSLogger). The photo's capture time (EXIF
     `DateTimeOriginal` with its `OffsetTimeOriginal`, else `--time-zone`,
     else the trip list's `timezone` for the journey; with none of them the
     photo is not matched and the run says to pass `--time-zone`) is matched
     to the nearest track point within `MATCH_MAX_GAP_S` (10 min), and
     interpolated between the two bracketing points when they are at most
     `INTERPOLATE_MAX_SPAN_S` (5 min) apart (`journal_day/track.py`). Further
     than 10 min from every point, the photo has no track. The track comes
     from `--gpx-dir DIR` (every `*.gpx` in it; `photos.gpx_dir` in the config
     when not given) and from `--gpx-drive-folder ID`, the Drive folder
     GPSLogger uploads to, read with the read-only `day-reels authorize`
     sign-in (only the files named for the day or changed that day or the
     next), read 3 levels down, so one trip folder with a folder per day can
     hold both the photos and the tracks. Files are kept by name, so a day
     whose file name more than one Drive file answers to (case ignored, in any
     subfolder) is refused before anything is read. Overlapping files are merged; a point repeated across files keeps
     the first file's (by name), said as a warning. The track wins over a
     voice-note time and over the photo's own EXIF fix.
  2. **A voice note**, only for a photo the track does not cover, and only with
     `--voice-notes PATH`. PATH is either a `gms.voice_notes/v1` file
     (`{"schema": "gms.voice_notes/v1", "notes": [{"recorded_at": "<ISO-8601
     with an offset>", "lat", "lon"}]}`; an entry without an offset or a fix is
     left out), or the phone's own voice notes, one file or a folder of them
     (directly in it): transcripts (`.txt`, as under "The notes"; each segment
     is a note at the name's local time in the day's time zone plus its offset)
     or audio files (`.m4a`, `.mp3`, `.wav`, `.ogg`, `.3gp`, `.aac`; the
     container's `creation_time` read with ffprobe, else, only when the file
     has none, a `YYYYMMDD_HHMMSS` stamp in its name in the day's time zone).
     Neither carries GPS: the coordinates are the GPX track's at that time, by
     the same 10-minute rule as a photo. A file with no time, or a moment with
     no track, places nothing and is named in a warning; without a time zone a
     transcript places nothing, and without ffprobe a folder with audio files
     blocks the day. The note recorded
     nearest the photo, within `VOICE_MAX_GAP_S` (15 min), places it, flagged
     in `gps.json` and on the review page as `voice-note time: the recording
     may lag the photo`. Missing, the path counts as absent.
  3. **Google Photos full originals** (below).
  4. **The day's county**, the floor (`place_source` `county`, `place_label` in
     `run.json`).

  Each photo's `time_utc`, `time_from` (`OffsetTimeOriginal` or `the day's
  time zone`), the track match (`how`: `track point`, `interpolated` or
  `nearest point`, and `gap_s`) or voice note go in `gps.json`, with the GPX
  files used. A placed photo takes the nearest place the notes name within
  4 km, else its county: never more specific than the fix supports. The time
  order (EXIF time, else file mtime, else file-name order; `time_source`,
  `order` in `run.json`) still orders the photos.
- **The county floor.** The day's county is `--region`, else the notes or the
  model, else the photos' GPS, else the journey's base county, read from the
  journey's own file (`<photos.site_root>/content/journeys/<slug>.md`), set per
  journey and never built in. `trip.base_regions` gives it per day or day
  range, a list of `{from_day, to_day, region}` (both days inclusive; `to_day`
  defaults to `from_day`); a day no entry covers falls back to
  `trip.base_region`. Two entries giving one day different regions give none,
  and entries that are not well formed are skipped; both are said. When the notes name no place and no photo has GPS, nothing is
  guessed: the region is `--region` or that base county, the place line is its
  region line (unless `--place` gives one), every photo is labelled with it,
  and the review page and `review.json` open with
  `Places: county only (no GPS, no places in notes)` (or `Places: country
  only (...)` when the journey sets no base county). The day still posts.
- **GPS refines it, only when it is real, and only from Google Photos full
  originals.** EXIF GPS counts only from the files in `--gps-originals DIR`,
  the full-original downloads from Google Photos (it may be the photos folder
  itself): a photo's own when it is one of them (same sha256), else that of the
  original with the same file name and capture time. Coordinates in any other
  copy (an email attachment, whose location Android removes; a Drive or Media
  Bridge upload) are ignored, said as `GPS ignored for ...` and recorded per
  photo in `gps.json`. The fallback is `gps-sidecar.json` in the photos folder
  (or `--gps-sidecar FILE`): `{"schema": "gms.gps_sidecar/v1", "photos":
  [{"file" or "sha256", "lat", "lon", "source": "exif" | "google-photos-pin",
  "read_at": "<ISO-8601 with a UTC offset>"}]}`, written by whatever read the
  fixes. An original's EXIF wins over the sidecar; an entry whose sha256 is
  another file's is not used. A fix of (0, 0), or outside `--gps-bounds
  S,W,N,E` (the day's route, when known), is missing. A photo with a real fix
  takes the nearest place the notes name within 4 km, or no named place (its
  county stands) when none is that near.
- **Said plainly before the Approve.** Picked photos with no GPS give the
  warning `no GPS for N photo(s): time order and county used (...)`; a photo
  with no EXIF GPS and no camera make or model gives `not the original: ...` (a
  re-encoded or stripped copy, so the wrong download is caught). Both are on the
  review page and in `review.json`, which the phone shows before the Approve. A
  photo with no GPS may name no place in its description but its county. Nothing after the Approve reads GPS from anywhere.

## Walks, from the track (no model)

`journal_day/walks.py` finds each walk in the GPX track: steps at
`FOOT_MIN_KMH` to `FOOT_MAX_KMH` (0.5 to 7 km/h), pauses up to `PAUSE_MERGE_S`
(5 min) merged in, a gap of `GAP_BREAK_S` (10 min) with no points ending it,
and kept when it lasts `MIN_WALK_S` (10 min), covers `MIN_WALK_M` (300 m) and
gets `MIN_WALK_REACH_M` (150 m) from its start, so GPS wander while parked is
not a walk. Each walk gets its start place (a place the notes name within 4 km,
else its county), start and end time, duration, haversine distance, the
8-point compass direction from the start to its farthest point, whether it came
back near the start (out and back) or went round (a loop), and the photos taken
during it. One fixed sentence tells it, rounded by named constants (50 m under
1 km, then 0.1 km; 5 minutes): `Walked about 3 km east along Narin, about 40
minutes, out and back.` They go in `walks.json` (`gms.day_walks/v1`),
`run.json` (`walks`) and `review.json` (`walks`), and the same sentences, in the
order walked, are the post text's last paragraph (`post.txt`), shown as added
words in the Approve preview's diff.

## The route reel (trail film)

Runs with `--route-reel`, and by itself whenever `photos.route_reel_profile` is
set and the day has a GPX track (`--no-route-reel` skips it). Run that way, a
refused route reel blocks only itself: the day still saves, the run exits 4 and
says why.

Renders the day's track as a 1080x1920 Route Story film
(`pipeline/route_story/film.py`, preset `social`) into `route-reel/` beside the
other outputs, with the day's photos taken while the track ran (each needs its
own `OffsetTimeOriginal`) and any `--route-reel-clip` videos. A picked photo the
map cannot place (no `OffsetTimeOriginal`, or taken more than 6 h outside the
track) refuses the reel and is named; one taken within 6 h before or after the
track plays as a "Before the trail" / "After the trail" bookend.
`--allow-photo-skip NAME` (once per photo) leaves a photo out on purpose.

- **Every photo.** The film runs `--every-photo`: no look-alike pick, no stills
  share cap, no preset photo limit. Each photo keeps its seconds and the map
  gives way. A day that cannot fit every photo in 90 s (a long clip, say) is
  refused before anything renders, naming what fills the length; nothing is cut
  to fit.
- **Length.** With no `--route-reel-seconds`, as long as the day needs, up to
  90 s (the shortest of the Facebook, Instagram and YouTube Shorts limits); a
  given length is clamped to 15 to 90 s.
- **Place names** (`journal_day/route_labels.py`, from the `--gazetteer`
  GeoNames dump, offline). The map names the towns, villages, peaks and hills,
  beaches, headlands, islands, bays, lakes, cliffs and waterfalls around the
  track (box plus 8 km), each at its own coordinates. Every photo stop is
  captioned with where it was taken (its GPS, else the track at its capture
  time): `Narin, County Donegal` within 0.6 km of a named feature, `Near Narin,
  County Donegal` within 3 km, else the county alone. The gazetteer is
  `--gazetteer` or `photos.gazetteer` in the config (the trip's country file,
  e.g. `IE.txt`). A photo with no position or no region, or no gazetteer,
  refuses the reel, named.
- **Enhanced stills.** Each photo shows its enhanced file (the one the website
  and photo reel use), read as is (`--still-source pregraded --pixels-dir`),
  never graded twice; the original is staged beside it only for its EXIF time.
  A photo with no enhanced file refuses the reel.

The text keeps to the same reel safe zone as the other reels. The stay location
is hidden by road zones, never by trimming the track's ends (a walk that
starts away from home keeps every metre): `photos.route_reel_privacy_roads`
(`FILE` or `FILE,BUFFER_M`, default 1000 m) names local GeoJSON files written once
by `gomoveshift privacy-road`, and every point within the buffer of the whole road,
side roads and driveways included, is cut from the map, the line and the place
names. `photos.route_reel_privacy_zones` (`LAT,LON,RADIUS_M` each) adds circles.
A drive on the track stays on the map and plays fast (`--fast-driving`, a few
seconds per drive). See `docs/pipeline/197-route-story-road-privacy-and-fast-driving.md`. The
rasters, credits and `local-bounds` come from a Route Story launch profile
(`--route-reel-profile` or `photos.route_reel_profile`), or a folder of them, in
which case the day takes the smallest profile whose local bounds cover its
track. With no profile, a raster file that is not on the machine, or no profile
covering the track, the run stops before the build with `missing raster for
<area>: ...`. A dry run renders it; `--apply` hands it to day-reels as its own
reel (`<trip>-dayN-route`), so it goes through the same approval, queue, digest
and receipts.

## What runs, and what it costs

| Step | How | Cost |
| --- | --- | --- |
| Rank photos | Sharpness (Laplacian variance), exposure (mean level and clipping), colourfulness (Hasler and Süsstrunk), on a 1024 px copy | free |
| Skip used photos | The used-media ledger (`docs/pipeline/192-used-media.md`): a photo within 5 pHash bits of one already posted, or a second shot of the same scene (16 bits, within 60 s), is left out, and the day's picks are recorded with their capture time | free |
| Drop look-alikes | 64-bit DCT pHash: within 5 bits, or 16 bits when shot within 60 s (same rule as the photo sort); the better-scoring shot stays | free |
| Places | EXIF GPS matched offline to the places the notes name, within 4 km (a GeoNames country dump such as `US.txt` or `IE.txt`, CC BY 4.0). A photo never gets a place the notes don't name | free |
| Research | Before the draft, one `claude -p --model sonnet` call with `WebSearch,WebFetch` (Max plan, no API key; `--llm research=antigravity` runs it on Antigravity instead, see below) reads the notes and the photos' GPS: it names landmarks the notes only describe ("the waterfall") and tries to identify objects the notes can't. Every fact needs an `https://` source page; what no source identifies reaches the draft as "Do not name or explain X: no source identifies it". Facts are written to `research-facts.md`, added to the draft's facts (never replacing `--facts`), and a place-name fact with coordinates names the photos within 4 km. `--no-research` or `--ai none` skips it; a failure is a warning, never a block. Recorded as `research` in `run.json` | one `claude -p` call (spend step `journal_research`) |
| Region and place line | When the notes give no region or place line (a recap day), the region each placed photo was taken in, from the same dump's admin codes (nearest entry within 15 km). The region most photos share fills it, any others join the hashtags, and the place line names them (`North Carolina`, `County Cork and County Kerry`), or reads just the country when no photo GPS matches. Each fill is a warning on the review page and a `place_notes` entry in `run.json` | free |
| Place-name rule | A place line or area must be named in the notes, the facts file or the places the gazetteer found in the notes, and, where the gazetteer knows the name and the photos have GPS, lie within 4 km of a placed photo. A failing area is dropped; a failing place line is replaced by the region line (`North Carolina`), with the reason in `place_notes` | free |
| Faces | OpenCV frontal-face cascade: a warning on the review page | free |
| Tidy notes, place photos | One model call (below), at most 16 candidate photos | one call or none |
| `--keep-photos` | For photos the owner already chose (the worker's GMS cleanup passes his journal-page day): every photo in file-name order, with no ledger skip, look-alike drop, re-pick or re-sort. Each keeps the paragraph the model gave it where that holds the order, else moves up to the next photo's. Places and time order still come from each photo's own time; the checks (faces, at most 10) still apply | free |
| `--keep-all-photos` | For a day built from all the owner's edited photos (the worker's GMS cleanup passes it with `--photos-drive-folder`): the website day keeps every photo of the folder, at most 10. No look-alike drop and no `candidate-not-placed` drop: the model still places photos under the paragraphs their words describe, and a photo no paragraph takes is numbered after the placed ones, in capture order, and goes on the website after the last paragraph with no `[photo N]` line (the site shows unmarked photos at the end). Past 10, the 10 best-scoring stay, in capture order, and the rest are `over-the-limit` in `picks.json`; `--candidates` does not apply. Still left out: a photo already used on another day (the ledger) and one the model saw a face in (`face` in `picks.json`, and a warning); a placed face still blocks the day. Facebook and Instagram take the first 5 of the website's photos (svc-media-bridge). Not with `--keep-photos` (exit 2) | free |
| `--reel-only` | With `--apply` and `--reel-stills`: hands over only the day's photo reel, for the day an earlier `--apply` saved from the same folder (its `captions.json` and `run.json`). No model call, no website save, no captions. The stills get their GPS as the full run gives it (the GPX track and voice notes over the Google fixes, with the same `--gpx-dir`, `--gpx-drive-folder`, `--voice-notes` and `--time-zone`). A reel already in the local inbox for the day is left as it is (exit 0), so the worker's GMS reel step can re-run without a second reel. A blocked reel plan exits 2. It never makes the route film, so `--reel-only` with `--route-reel` is refused (exit 2) | free |
| Licence plates | Each photo's enhanced file has its licence plates blurred before anything reads it, so every post photo, Instagram crop and reel still is blurred. Plates only, with the video pipeline's YOLO plate model; no face, person or vehicle blur (off since 2026-12-05). Each blurred photo is a warning on the review page. No plate model: the photo is an error, never published unblurred | free (local model) |
| Checks | Refuse added numbers, names or brochure words in the published words (heading, place line, text; not the model's unused `social_text`); both units; photo labels; faces the model saw; caption layout. Warn on every content word the notes and facts don't have | free |

`--ai` picks the one call (default `claude-cli`):

- `none`: no model. The notes go in as written, the missing unit is
  added after each measurement (`2 km` becomes `2 km (about 1.2 miles)`). A
  `[photo N]` line puts the Nth candidate photo (in time order) with the words
  that follow it, and only marked photos are used; with no such lines, the best
  photos are spread through the paragraphs in time order. Use `--place`,
  `--country`, `--region` and `--area` for the captions.
- `claude-cli`: one `claude -p --model sonnet` call on the machine's own Claude
  plan, with the photos as one labelled contact sheet. No API account.
- `api`: one Claude Haiku call through the Anthropic SDK
  (`pip install anthropic`, `ANTHROPIC_API_KEY`, and the model id in
  `GMS_JOURNAL_MODEL`; no id is pinned in code). About 5k input and 1k output
  tokens a day, about a cent at Haiku 4.5's $1 input / $5 output per million
  tokens; `run.json` records the exact usage and cost (a model id with no
  known price records the tokens and no cost).

**Pick the model per step** (`--llm STEP=PROVIDER`, repeatable; or `GMS_LLM`, the same
pairs comma separated, e.g. `GMS_LLM=research=gemini,draft=chatgpt`; the flag wins). Steps:
`research`, `draft`, `captions` (the weekly photo captions read `GMS_LLM` only). Providers:
`claude` (default for every step), `gemini`, `chatgpt`, `antigravity`. Each runs only through that
vendor's own command line, signed in on this PC, never an API key: `claude -p` (Claude
Code), `gemini -p --output-format json` (Gemini CLI) `codex exec --json` (ChatGPT's
Codex CLI) and `agy --print --output-format json` (Google Antigravity, below). Sign in once by running `claude`, `gemini`, `codex` or `agy` by hand. An unknown step
or provider, or a chosen command not on PATH, stops the run before any photo or model work,
naming the step, provider and command. `--ai none` runs no model; `--ai api` drafts
with Claude Haiku through the API client and never calls another vendor, so `--ai api` with
`draft=gemini` or `draft=chatgpt` (flag or `GMS_LLM`) is refused before any work: use
`--ai claude-cli` for that (research always goes through a CLI, so `research=` works with
any `--ai` but `none`). Journal-day writes no photo captions, so it refuses `--llm
captions=...`; the weekly captions take `gomoveshift photos generate --llm captions=PROVIDER`
(over `GMS_LLM`). Every provider's call writes its own ledger line (the model name it reported, input
and output tokens), so `gomoveshift spend --run <id>` sums them; a reply with no token
counts is written "not counted", never estimated. The Gemini and Codex reply shapes are read
strictly: a reply that is not the documented shape (Gemini `--output-format json`'s
`response`, Codex `--json`'s `agent_message`) stops the step with an error naming the
provider, and token counts that are missing or not whole numbers are written "not
counted" (unknown), never 0.

**Antigravity (`agy`) as a writer** (`--llm research=antigravity`, `--llm draft=antigravity`). It
runs on your Antigravity plan. Every call passes `--settings` with `useG1Credits` false (AI
credits off) and shell commands denied, and the child process loses `GEMINI_API_KEY`,
`GOOGLE_API_KEY`, `GOOGLE_GEMINI_BASE_URL`, every `GOOGLE_GENAI_*`, `GOOGLE_CLOUD_*` and
`CLOUDSDK_*` variable, `AGY_ADC_AUTH` and `GOOGLE_APPLICATION_CREDENTIALS`, which would switch
it to a paid billing path. The lock is built into the call, so no caller can leave it out. It
does not read agy's sign-in: a Cloud-project sign-in or `modelProvider: "gemini"` in agy's own
settings can still bill. The check that proves AI credits are off, no cloud project is set and
no model provider is set is `gomoveshift llm-check antigravity` (arriving in a separate change);
run it before a journal-day run that uses Antigravity.
There is no `--mode` (plan mode made it answer with a plan and questions, so the draft came
back empty). Each call sends an answer format with `--json-schema`: the research format, the
draft format, or, for the kept-draft sentence rewrite, a small `{"sentences": [...]}` format.
The model is pinned to `gemini-4-hydrogen-high`; set `GMS_AGY_MODEL` to change it. The ledger
line carries that model and `"plan": "antigravity"`. Research may use agy's web search and
has the same 15-minute limit as the other writers; a source that is a search-redirect link
(`vertexaisearch.cloud.google.com`) is dropped as not a real page. The web cannot be switched
off for the draft: no `permissions` deny rule tried (13 forms, agy 1.5.30) stops its `search_web`
tool, so the settings do not pretend to. After each call the conversation is deleted with
`agy conversations clean -y <id>` (the id of that call only, and only when agy's reply carried
one); a failed cleanup is a warning, never a failed call. A call that times out has no reply,
so no id: it can leave its conversation behind, and nothing is cleaned in its place. Research
that drops facts for a search-redirect source adds the warning `research: N facts dropped
(search-redirect source, not a page)`; the draft's suggested facts reject such links too. `python tools/agy_acceptance.py` runs all three prompts for real and checks
the formats, the sources, the work dir and the cleanup.

**Reruns keep the draft** (`claude-cli` and `api`). The first run saves the model's reply to
`<out>/draft.json` with a hash of the notes and the photo ids. A rerun into the same `--out`
with the same notes and photos does not write the text again: it re-checks the saved draft
against the notes and the current facts. Nothing flagged (add a facts line for a flagged
word and rerun) is zero model calls; flagged sentences alone go to the model for a rewrite
and every other sentence stays byte for byte. Changed notes or photos, or `--fresh-draft`,
write fresh. The preview and `run.json` (`draft_status`) say which happened: `draft: kept
from previous run`, `draft: kept, N sentence(s) rewritten` or `draft: written fresh`.

Every model call (each attempt of either backend, and every photo-caption
call) also adds one line to the spend ledger (`gomoveshift/spend.py`):
`<seo.storage_path>/ledger/spend.jsonl`, next to the queue database
(`GMS_SPEND_LEDGER` overrides it). The proof receipt reads the same file. Each
line has a `run_id` (the journal day's own name, `journal:<trip>/day-<N>`, for
journal-day; `GMS_RUN_ID` elsewhere), the step (`journal_draft`,
`photo_captions`), the model, input tokens (cache reads and writes included),
output tokens and the cost the call reported. `--ai none` writes a measured zero
for `journal_draft`, so the receipt shows 0 rather than "not counted"; it is not
a model call, so `calls` stays 0. Every journal day gets the language cleanup, so
the email kick-off runs `--ai claude-cli` and refuses the preview while the day's
run shows `calls: 0` (`gomoveshift spend --run journal:<trip>/day-<N> --json`). A step that
can't be measured is written as "not counted", never estimated.
`gomoveshift spend --run <run_id>` (or `--day YYYY-MM-DD`, `--month YYYY-MM`,
`--json`) prints the totals. On a Max plan the cost is a usage gauge, not a bill.
A failed ledger write is logged and never stops a post.
`tests/test_spend_ledger.py` fails any `claude -p` call site that doesn't record.

The model is told the owner's rules: his words, first person, plain; it only
fixes spelling, grammar, filler, order and flow; it adds no fact unless the
facts file has it; both units; place names only from the notes or the facts
file; no face photos. Its reply must fit a fixed shape (both backends check it
in code, including the limits the API's structured output can't express). A
reply that doesn't fit is sent back once with the reasons; a second miss stops
the run and writes nothing. Whatever it returns is only a proposal: the checks
above run on it and a failed check writes nothing for publishing.

The reply also carries:

- **Suggested facts**: at most 3, each a fact and the `https://` page it came
  from, that would enrich the day. They are never put in the text; the review
  page lists them so the owner can add the ones he trusts to the facts file.
- **Photo labels**: one plain label (at most 6 words, no commas) per placed
  photo, for the journal's alt text: where it was taken, or one plain subject
  ("Granny's Pass", "Sheep on the road"). It never lists what the photo shows.
  Each is held to the text's rules (no added numbers, names or brochure words,
  and the place-name rule); a failing one is replaced with the photo's place
  label, or dropped when the photo has no place, with a warning.

**Pictures he says he took.** A voice note saying "I got a picture of it" (got,
took, grabbed or snapped a picture, photo, pic, shot or snap) names the photo taken
nearest before that note starts (up to 15 minutes before, or 2 minutes into it).
The brief lists those photos and the model must place each one; a reply that
leaves one out (and saw no recognisable face in it) is sent back once with the
labels, and one still left out is a warning. A face means one close enough to
recognise: a small, distant figure, such as a farmer down the road, is not one.

**Sent back once.** Beside dictated sentences and a said picture left out, a
draft is sent back once (and the second kept, with the usual warnings) when:

- a sentence has 3 or more words his notes and facts never use (Day 21's "so the
  car waited while they passed", "the valley opening out under low grey cloud"):
  the note quotes each sentence and its new words, and asks the model to take out
  what he did not say;
- a place his notes name short ("The Pass") has a full name in the facts
  ("Granny's Pass") the text never uses. The brief lists these under FULL NAMES.

The brief also lists the sentences his notes ask something in ("we'll have to
figure out what that is", or any question mark) under QUESTIONS HE ASKS, to be
answered from the facts or left out.

A photo label that is a word his notes use in lower case ("Sheep", when the notes
say "moving his sheep") is not held to the place-distance rule: Day 21's matched a
place named Sheep 277 km away and was dropped.

## What it writes (`--out`, default `journal-day-N` beside the photos)

- `<YYYY-MM-DD> post picks/` (the day's date: `--recording-date`, else the first
  photo's date; `Day N post picks/` only for a day with no date): `01.jpg`... (2048 px, no EXIF, so no GPS leaves) and
  `post.txt` (`# Heading`, then each paragraph with its `[photo N]` lines before
  the words that describe them), and `review.json` (`journal-review/1`: the
  word diff of the notes against the final text as `[op, words]` runs, the
  warnings, the suggested facts, each photo's description by file name and the
  day's `place`). This is the folder the phone journal's "Load from Drive"
  reads: it shows the changes, warnings and suggested facts before a save and
  fills in the descriptions and the place, so a phone save keeps them.
- `instagram/`: the same photos with portrait ones cropped to 4:3, because a
  carousel takes one shape.
- `captions.json`: the Facebook and Instagram captions and first comments, the
  `place` object and the photo descriptions (`alts`, by file name). They follow the
  caption spec shared with the phone app (svc-media-bridge `docs/caption-spec.md`;
  its golden cases are copied to `tests/fixtures/caption_spec.json` and run by
  `tests/test_journal_caption_spec.py`):
  - first line: the place line, else the heading;
  - then the day's own first one or two sentences of the website text (`[photo N]`
    lines out; sentence 2 only when sentence 1 is under 120 characters and both
    together at most 300; never cut, except a first sentence over 300 characters,
    cut at a word with `…`). The model's `social_text` is still written to the draft,
    but no caption uses it and no check blocks a run over it;
  - Facebook: `Full story: gomoveshift.com (Journeys)` (no link: Facebook limits
    link posts), then up to 8 hashtags;
  - Instagram: the first five hashtags, then `Full story at the link in our bio.`
    last, at most 2200 characters (a longer one blocks the run);
  - first comment, both networks: the photos' place labels in photo order, repeats
    left out, joined by ` · ` (`Kilcrohane · Sheep's Head`); with fewer than two,
    `<date> in full on gomoveshift.com (Journeys)` on Facebook and
    `<date> in full: link in our bio.` on Instagram. Neither carries a link.

  The hashtags are `#<Country>`, then `#<Area>`, then one tag per region in order
  (`#Ireland #SheepsHead #CountyCork`, `#UnitedStates #BlueRidge #NorthCarolina`), the
  same order as `place.hashtags`, so Instagram's first five are the country and the
  most specific places. How a country names its regions lives in one table
  (`journal_day/regions.py`): Ireland and Northern Ireland say `County X`; every
  other country uses the region's own name.
- `review.html`: every photo with its scores and what happened to it, the
  checks, a word-level diff of the notes against the final text (added words
  marked, dropped words struck; a word whose spelling, capital or punctuation
  changed shows as both), the words that are in neither the notes nor
  the facts, the suggested facts, and the post text. Read it before publishing.
  A run that stops (no readable photos, a failed check) still writes it, headed
  `Blocked` with the reason; the command prints its path only when the page
  exists, and a page from an earlier run is removed first.
- `research-facts.md`: the researched facts, one bullet each with its source (not written with `--no-research`, `--ai none` or when research failed).
- `preview.html`: the journal entry and the photo posts as they will look, in one
  self-contained file: a "Preview only, nothing published" banner, the heading
  and each paragraph with its photos (embedded JPEGs, long edge 1000 px, with their
  descriptions as captions), a mock Facebook and Instagram post (first photo, the
  exact caption, the Facebook first comment), the facts used with their sources,
  and the warnings and errors. It has no `file://` link, so it opens from a phone
  or can be sent as it is. Every run writes it, a blocked one too (its path is
  printed as `preview:` beside `review:`, and recorded in `run.json`).
  With `--reel-video` it also shows the day's reel as the FINISHED render, the reel
  that will post: the preview step renders it the way `day-reels` does (stabilise and
  grade, then the title card with the flag, the place line, `gomoveshift.com` and the
  quote) into `reel-preview/short_01.mp4`, links it with a video player (send the file
  beside the page) and lists the words burned. What it was rendered from (title, place,
  flag, quote and its start, the source's sha256) is in `reel-preview.json`. A reel it
  could not render, or one given as `--reel-video-id` (a Drive file), is shown as "not
  the finished version: not approvable", never as the raw mix. `--apply` refuses to hand
  a `--reel-video` to `day-reels` unless `reel-preview.json` says `finished`, matches the
  video and words being handed over, and the previewed file is unchanged; the request
  then carries `preview_inputs_sha256`, and `day-reels` refuses a reel whose inputs
  differ from the preview's, before any render. A `--reel-video-id` reel is marked in the
  preview but not gated (its file is on Drive).
- `run.json`: the same as data, plus the model's draft and usage, `facts_file`, `research`,
  `place_notes` and `inserted_words`; each photo row also has its `sha256`,
  `gps_source`, `camera`, `place_source` and `pick_rule`.
- `picks.json` (`gms.day_picks/v1`): every photo by file name and sha256,
  whether it was picked, and why: `used-elsewhere`, `look-alike`,
  `not-a-candidate` (its score rank past the candidate limit), `placed` (the
  candidate rule, the paragraph, and what placed it: the model's draft or the
  notes' `[photo N]` lines) or `candidate-not-placed`. With `--keep-all-photos`
  there is no `look-alike` or `candidate-not-placed`: a photo past the website's 10 is
  `over-the-limit`, a picked photo no paragraph took is `kept-after-text`, and one the
  model saw a face in is `face`. Fixed before the Approve,
  so the originals can be deleted after the run.
- `gps.json` (`gms.day_gps/v1`): every photo's GPS and its source (`exif`,
  `google-photos-pin` or `none`), `read_at` for a sidecar fix, and
  `"original": false` for a copy that is not the camera's original.
- `day-reel-request.json`, only with `--reel-video-id`: a
  `gms.day_reel_request/v1` request for every platform (Facebook, Instagram,
  YouTube Shorts) with the day link.
  `--reel-quote-source QUOTE.json` adds the reel's Irish quote, shown after its
  title card with its attribution (also with `--reel-video`): the record
  `python -m gomoveshift.publishing.reel_quote pick` wrote (see
  social-publishing-queue.md, "Which quote"). `--reel-quote "..."`, if given, must be
  its words; without the record it stops the run. A quote `day-reels` would
  refuse is an error here and no request is written.
  `--reel-quote` without `--reel-quote-source` (and `--reel-stills` with `--reel-video`)
  is refused first thing, exit 2, before the notes are read, the model runs or the
  day is saved; the hand-over checks again.
  `--retitle "New heading"` changes only the heading of the run already made in
  `--out` (give `--out`, or `--day`): `post.txt`'s first line, `draft.heading` in
  `run.json` and the heading in `review.json`'s changes, with no model call. It
  prints one line and exits 0; with `--apply` (and `--replace` for a day already on
  the site) it then saves the kept draft. It needs `run.json`'s draft and one
  `<date> post picks` folder (or an older `Day N post picks`), else exit 2.
  `--reel-sights "Assaranca Waterfall and Granny's Pass"` puts the day's sights
  on the opening card over the flag in place of the date and leads the reel's
  title and descriptions with them; one that says another time ("coming up"),
  names another county or cannot be read is refused. `--reel-shots shots.json`
  (a mixed reel's shots, `[{start, end, label}]`) makes the card name the shot
  under it, and `--reel-quote-shot "<label>"` puts the quote centred over that
  shot, never across a cut; all checked before anything is sent.
  `--reel-place "County Donegal"` sets the reel's place line (checked against
  the clip's GPS, else the day's GPX at the clip's time (120 s), else the reel is refused; a
  photo reel's stills with no GPS show it only when it is a county or broader area). `--reel-at` sets the earliest
  post time and `--reel-photo-post-at` the time the day's photo post went live
  when it was published outside the media bridge (from a browser); both are
  ISO-8601 with a UTC offset, and `day-reels` uses the photo post time only
  while the media bridge has no published row for the day. All three also
  work with `--reel-video`.
  `--reel-platform youtube` (repeatable; `facebook`, `instagram`, `youtube`) sends the
  reel only to the named platforms (request `platforms`); without it the reel goes to
  all three. The 3-hour gap after the photo post and the 2-hour spacing still apply.
  `--reel-approved-in-chat 'chat message <id> by owner at <ISO time>: "<words>"'`
  carries the owner's approval given in a chat into the request
  (`approved_in_chat`): it is recorded verbatim with the reel's queued rows,
  bound to the render queued, so the reel posts in its slot with no further
  approval. A line in any other form is an error here and no request is written.

A day with photos but no video gets its reel from the photos, planned once
before the Approve: `--reel-stills IMG_1.jpg IMG_4.jpg ...` (photos of the day's
folder) makes journal-day analyse them and plan one move per still from what is
in it (drift, push, rise or a closing pull-back, as `photos reel`), in
capture-time order (`--reel-keep-order` keeps the order given;
`--reel-focus N=X,Y` then moves still N's subject; `--reel-seconds` sets the base
seconds). A still `photos reel` would refuse (soft, too small) blocks the day.
It writes `reel-plan.json` (`gms.reel_plan/v1`: per still its order, the kept
file and its sha256, the original's name and sha256, the focus point and where
it came from, the move with its start and end windows, its seconds and its GPS
record; the fps, the frame size, the order rule and the quote) beside
`reel-stills/NN.png`, the exact developed pixels each move uses, so the
originals can be deleted after the run. With `--apply`, the plan and those
stills go to the day-reels inbox, the request pinning the plan by sha256, and
`day-reels` renders that plan and nothing else (see
`docs/social-publishing-queue.md`). `--reel-stills` and `--reel-video` are one
reel too many. `gomoveshift photos reel <stills...> --out reel.mp4` still renders
a local preview.

## Publishing

Without `--apply` nothing is published. The usual route from there:

1. Put the `<YYYY-MM-DD> post picks` folder in Drive.
2. In the phone journal, **Load from Drive**, read what the AI changed, **Save**.
3. The media bridge then starts the same posts as for a day saved by `--apply`
   (below): a Facebook and an Instagram draft with all the day's photos, each
   waiting for its phone approval.

`--apply` instead saves the day straight to the website through the journal
API, signed as the phone app signs it. The signing key is the phone journal's
`JOURNAL_SECRET`: `GMS_JOURNAL_SECRET` if set, else the `journal_secret` entry
of the SOPS file `journal_secret.json.enc` beside the Drive token
(`GMS_JOURNAL_SECRET_ENC` overrides the path). Store it once with
`gomoveshift journal-secret` (asks without echo, encrypts for the Drive token's
age keys, never prints it); `journal-secret --check` says whether it is there.
The key's readable copy is the Apps Script project **Media Bridge Approval**
(the phone journal, `?journal=1`; the old Approval App was removed on 2026-12-02) →
Project Settings → Script Properties → `JOURNAL_SECRET` (the Cloudflare Pages secret
of the same name cannot be read back). From another Windows account, save that value
in Notepad as `C:\Users\Public\journal-key.txt` and run
`gomoveshift journal-secret --from-file /mnt/c/Users/Public/journal-key.txt`: it
stores the key and deletes the file.
It reads the day first, refuses to overwrite one already there unless
`--replace` is given, and reads it back after saving. With `--site-digest SHA256`
(the day's digest as the caller read it before the run: sha256 of the day's sorted
JSON without `draft`, the same digest svc-media-bridge's cleanup keeps), a day that
reads differently at save time was edited meanwhile, by hand or otherwise, and is
refused with nothing uploaded or replaced. The save carries each
photo's description as `photos[].alt` (at most 200 characters) and a `place`
object (`line`, `country`, `region`, `area`, up to 8 `hashtags` in the caption
spec's order: country, area, regions), each field only when it has something in it.
Every `--apply` save is a draft by default: it adds `"draft": true`, and the site
stores the day but keeps it off the public page until the day's one Approve on the
phone, which makes the website day public and then posts the photos to Facebook and
Instagram (the media bridge's day approval). The output says "saved as draft, not
public yet", but only when the signed read-back shows the day still a draft. An
edit of a day already public stays public (a note says so). Whether the site has
drafts is the site's own answer, never a host name: a site that knows drafts answers
the save with a `draft` field; one that does not drops the flag and shows the day at
once, and the output says so in one `WARNING:` line (exit 0, so a day is never stuck
waiting for a site that can't hold it). `--public` saves the day public at once.

The output after a draft save says the photo post waits for the day's Approve, and a
reel handed over with `--reel-video` waits too: `day-reels` holds a reel whose day is
not public on the site yet (see below), so its `#day-N` link never goes out first.

The used-photo ledger records the day's picks only after a successful
`--apply` save, so a dry run never marks photos as used. Building the same day
again replaces that day's rows rather than adding to them.

One command then does the rest, with nothing posted by hand:

1. **Photo post, Facebook and Instagram.** The media bridge watches the site
   (`journal-trips.json` and each trip's days) and starts the same posts for a
   day saved by `--apply` as for a day saved on the phone: a Facebook draft and an
   Instagram draft whose caption ends `Full story at the link in our bio.`. The
   inbox file below carries both networks' first comments (the photos' route, else the
   date "in full", no link); which of them the bridge sends is the bridge's
   (svc-media-bridge `media_bridge/journal_captions.py`). Every journal day gets both, always
   (owner rule, 2026-11-30); each waits for its phone approval. The photos'
   descriptions go with them as alt text (Instagram `alt_text`, Facebook
   `alt_text_custom`) when the bridge sends them. Their words are this run's
   `captions.json`: once the site has saved the day, `--apply` leaves the
   Facebook caption and first comment and the Instagram caption and first comment in
   `$GMS_DATA_HOME/journal_captions/inbox/<trip>-day<N>.json` (written atomically;
   saving the day again replaces it), and the bridge reads them each cycle with
   `gomoveshift journal-captions pending --json` (schema
   `gms.journal_captions_pending/v1`, read-only) and puts exactly those words on
   both drafts before the one Approve. A day saved on the phone has no such file,
   and its posts carry words built from the website entry.
2. **Reel, Facebook, Instagram and YouTube Shorts.** With
   `--reel-video <file>`, `--apply` leaves the reel in the day-reels local inbox
   (`$GMS_DATA_HOME/day_reels/inbox`). The next hourly `day-reels --apply` burns the
   site name (it blurs nothing in the video, since 2026-12-05; plates in journal
   photos are blurred by journal-day itself) and a 3 s title card of the day's date
   (`Wed 25 Nov 2026`; `--reel-title "Wed 25 Nov 2026 Recap"` changes the words, which must name the day;
   the card can't be turned off), and queues it for all three with the day link
   as the Facebook and YouTube first comment. A request that names no platforms
   goes to all three; `--reel-platform` (repeatable) names a subset, and only
   those platforms are queued. It is booked about 3 h after the day's photo post went live,
   at the first brand shorts hour after that (never "now"), and waits until that
   post is live. Its day must be public on the site before it posts: when it is
   queued, `day-reels` reads the trip's public days (an unsigned
   `GET /api/journal/<trip>`, which never shows a draft); a day not among them, or a
   failed read, still queues the reel (so the day's Approve can cover it) with a
   `day_not_public` alert recorded at once, and the drain's gate holds it until the
   day is public, so a reel never links to a draft day.
3. **Clips used once.** The reel's frames (one every 2 s) go into the
   used-photo ledger as `reel:<trip>/day-N`; a later reel made mostly of the same
   clips is refused.

   The title card's flag follows the journey's country: the Irish flag for
   Ireland, none for any other country. A request with no country (from Drive,
   or written before the field existed) takes its trip's `country` from the
   site's trip list (the trip its journal link names, else the one whose window
   covers the recording date); when no country can be found, including a failed
   lookup, the card has no flag (never another country's).
