# Changelog

All notable changes to this project are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

## [0.3.282] - 2026-12-13

### Security

- The console container now drops every Linux capability, sets `no-new-privileges`, and runs on a read-only root filesystem, with tmpfs only for `/tmp` and the console user's `~/.cache` and `~/.local`. The base image in `console.Dockerfile` is pinned by digest, so a rebuild no longer picks up whatever `python:3.12-slim` points at that day.

## [0.3.281] - 2026-12-13

### Fixed

- A GPU-lock test hard-coded a waiting render posting at 2 PM on 2026-12-13 to stand for "later than today", so it failed every CI run after that moment. The render now posts three days from the test's own clock.

## [0.3.280] - 2026-12-13

### Changed

- Released main at db7ed0717d75, merged with no changelog fragment: main's head db7ed0717d75 is past v0.3.279 (16c6a15cf25a).

## [0.3.279] - 2026-12-12

### Fixed

- When an AI writer's command fails (for example an Antigravity print timeout), the spend ledger now says `call failed (exit N)` instead of `reply shape not recognised`, which looked like a parser bug.

## [0.3.278] - 2026-12-12

### Fixed

- Antigravity research in `journal-day` gets the same 15-minute limit as the other writers. Its 5-minute limit cut a live run off mid-answer (2026-12-12), so the day was drafted with no researched facts.

## [0.3.277] - 2026-12-12

### Fixed

- An Antigravity reply that repeats its JSON answer on a second line (agy 1.5.30) is read as the last answer, so `journal-day` research and the draft no longer fail with "Extra data". Any other reply is unchanged.

## [0.3.276] - 2026-12-12

### Fixed

- `photos generate` and `photos batch` run the Antigravity `llm-check` before any photo is selected when captions are set to Antigravity, and exit 76 with its JSON line when the check fails (AI credits on, a Google Cloud project or model provider set, or quota used up), as `journal-day` does.

## [0.3.275] - 2026-12-12

### Added

- `gomoveshift llm-check <writer> --json` proves, with the free Antigravity commands only, that a run cannot be charged (credits off, no cloud project or model provider, pinned model present) and that quota is left (every 5-hour and weekly bucket at or above `GMS_AGY_QUOTA_FLOOR`, default 10%). It prints one JSON line and exits 76 when not ready.
- `journal-day` runs the same check before any model call when research or draft uses Antigravity, and exits 76 with that line on stderr when it fails, so a caller can wait for `retry_at`.
- The check fails closed on every shape: every quota group must hold buckets, an empty version, reset time or window is not ready, a writer name is normalised (and an unknown one is not ready), and `llm-check` takes only the known providers.
- A passed `llm-check` prices the run's Antigravity calls at $0 in the spend ledger, and the summary says "at no charge (Antigravity plan quota)" when no Claude call ran. If the credits balance changes during the run, its Antigravity lines are marked not counted and the run reports an error.
- `journal-day` re-reads `/credits` even when the run raises, and a changed balance voids only that invocation's Antigravity ledger lines (each is stamped with a per-run check id), not earlier checked runs of the same day. The void runs under the ledger's lock, so a line appended meanwhile is kept.

### Fixed

- Antigravity (`agy`) as the journal-day writer now answers: it no longer runs in plan mode (which returned an empty draft), sends the research, draft or sentence-rewrite answer format, pins the model (`GMS_AGY_MODEL`, default `gemini-4-hydrogen-high`), locks out paid credits and shell commands, drops the API-key and Google Cloud variables from its process, deletes each call's conversation (only when agy returned its id), keeps its own time limit under the call's, and ignores search-redirect sources (research warns how many it dropped).
- A journal-day draft that ran past its time limit crashed the command with a traceback. It now ends as a draft error, the same as any other draft failure.

## [0.3.274] - 2026-12-11

### Fixed

- A journal day's paragraph now comes before the photos it describes, not after them.

## [0.3.273] - 2026-12-11

### Added

- `antigravity` is a writer choice for every model step (`--llm STEP=antigravity` or
  `GMS_LLM`). It runs Google Antigravity's own signed-in `agy` command in read-only
  plan mode, reads the photo sheet, and records its token counts in the spend ledger.
  An error reply is refused, never read as empty text.

## [0.3.272] - 2026-12-09

### Added

- `day-reels pending --json` shows every word a day reel posts (Facebook description, Instagram caption,
  YouTube title, description and tags, and the three first comments) with a `words_digest`, and
  `day-reels edit-words` writes the owner's version into the publish plan and the unposted first comments,
  so what he edits is exactly what posts. It refuses once the reel is approved, started or leased, when
  the render or words are not the ones he saw, or when a platform limit is broken, or when the poster's final-text review would refuse the YouTube words. A re-render of an
  edited reel is refused instead of replacing the edit; a run again with the same inputs keeps it.

### Changed

- A day reel's Instagram first comment is now `<date> in full: link in our bio.` (links in Instagram
  comments do not open, so it points at the bio link; no link, no hashtag). Before, Instagram got none.

### Fixed

- The journal day no longer picks hand-held look-alike photos (the same scene a few steps or a slight turn apart, 18-30 pHash bits apart). `mark_duplicates` now also compares shots taken within 15 minutes of each other by structure (ORB match verified by RANSAC, or edge and colour layout) and keeps the best-scoring one. The used-media ledger match is unchanged.

## [0.3.271] - 2026-12-09

### Fixed

- A day run again after a rejected preview no longer redoes finished work. Handing over the same photo reel plan again keeps the existing hand-over untouched; a changed plan replaces it while day-reels has not taken the reel, and is refused once it has. A photo reel already rendered from the same plan and words is used as it is instead of being rendered again; any changed input, or a missing or damaged record beside the render, renders it again as before.

## [0.3.270] - 2026-12-09

### Fixed

- A photo reel waiting in the local inbox was never rendered by the hourly drain: copying its folder also copied the folder's setgid bit, which the drain's sandbox (`RestrictSUIDSGID=yes`) refuses. The folder's files are now copied without permission bits.

## [0.3.269] - 2026-12-09

### Added

- `journal-day --apply --site-digest SHA256`: a day that changed on the site since the
  caller read it (a hand edit made while the model wrote) is refused before any upload,
  so a cleanup never writes over it.

### Fixed

- `day-reels discard` now frees a discarded local video reel's clips in the used-media ledger. The reel never went out, so another day's reel made from the same clips is no longer refused as "already went out".

## [0.3.268] - 2026-12-09

### Added

- `day-reels render-clip` and `enqueue-asset` run every refusal check (quote source, place, render receipt, each platform's limits, the owner's words) before any work and refuse once, listing every fault with its fix. `--check` on both prints `ready` or the faults and stops (exit 0 or 2) without rendering, writing a bundle or opening the queue. A quote source already verified for the reel is reused from its receipt or request file, never fetched again. `render-clip` takes `--reel-platform` (default all three) for the limit check.
- `enqueue-asset` stores the publish plan's absolute path. A relative `--bundle-dir` was stored as given; the drain runs from the service directory, could not read the plan, and held the post at its slot (Day 21 Facebook reel, 2026-12-08).
- The hourly queue drain now pushes a warning a week before the Meta user token, Instagram data access or TikTok refresh token expires (once per token per expiry date, read once a day), and once when an expiry cannot be read, so posting does not stop on an expired token.

### Fixed

- Every refusal and hold now reaches the owner's phone. `queue_check_failed` alerts are pushed;
  `day-reels --apply` pushes a refusal it wrote even if the run then died, and pushes a Drive or
  inbox read error or a crash; a missing push address is retried every cycle, reported on the run
  (`DAY_REELS N alert(s) not pushed`, exit 1) and counted by `/healthz`, and a send that answers
  nothing is no longer recorded as delivered. One test walks every alert kind and request state.

## [0.3.267] - 2026-12-09

### Added

- One table of each platform's reel limits (`publishing/platform_limits.py`, every entry with its source). `enqueue-asset` and the day-reel enqueue refuse a file over any chosen platform's limit, listing each violation, and push the refusal once. Each queue pass parks a still-queued row that is over (`needs_operator`, one push), and the dispatch path checks again right before the Facebook, Instagram or YouTube upload.
- `sync-site --journeys` now stamps YouTube's own `snippet.publishedAt` as `published` on every site video entry (`days[].videos[]` on journey pages incl. the archive, and `scenic_drive` on scenic-drive pages) that lacks one, for public videos only, so the site's `VideoObject` carries `uploadDate`. An existing `published` is never overwritten, non-public or unknown ids are counted and left alone, and the edit is one inserted line per entry, leaving the rest of each page byte-identical.

### Changed

- `queue enqueue-asset` now pushes its refusals to the phone (one push per refused run, the
  day reels' channel), and `--at` is optional: omitted, it picks the next free brand shorts
  slot, prints it in the dry run and covers it in the review hash.
- `journal-day` names the picks folder by the day's date (`2026-12-08 post picks`), the name the phone's **Load from Drive** looks for first, instead of `Day N post picks`. The date is `--recording-date`, else the first photo's date; a day with no date at all keeps the old name and says so. `--retitle` finds either name.
- A heading that opens with a day number (`Day 12: Kilcrohane`, `Days 4-5: The Burren`) loses it, so no "Day N" reaches the post. Notes headed only `Day N` get the day's date (`Sat 20 Sep 2025`) as their heading.
- The 180 s Short ceiling now reads from that table; YouTube behaviour is unchanged.

## [0.3.266] - 2026-12-08

### Changed

- A day is now named by its date (`Wed 25 Nov 2026`), never "Day N", in text people read: the day reel's opening card, YouTube title and first comment, the journal-day Facebook first comment, and the review preview's heading line. The day number stays the internal key (`--day N`, `#day-N` links, `Day N post picks` folder names).
- A custom `--reel-title` / `title_card` may name the day by its date (a "Day N" the owner types is still accepted).

## [0.3.265] - 2026-12-08

### Fixed

- A day reel now books from whichever of the day's photo posts (Facebook or Instagram) is confirmed live first, so an Instagram-only day no longer leaves the reel waiting. When neither is confirmed and one is stuck with no known outcome, the owner is alerted at once with a plain reason instead of after a day; a reel held for an unusable `photo_post_at` or schedule raises its health incident on the first run.
- `journal-day --photos-drive-folder` now warns how many of the day's phone videos it left out (the reel from that folder is photos only), and names how many photos the 60-photo and 80 MB limits leave out.
- `journal-day --reel-only --route-reel` is refused with a clear message instead of quietly dropping the route film.
- A day reel with no free brand slot raises a `no_reel_slot` alert instead of being called "photo post time can't be read".
- The `day_not_public` alert is cleared on the next dispatch pass once the day is public, so it is no longer pushed after the Approve.
- `docs/journal-day.md` no longer says no route can queue a reel to fewer than three platforms (`--reel-platform` can); the day-reel rules (R11, R2 and the rest) are written down in `docs/day-reel-rules.md`.

## [0.3.264] - 2026-12-08

### Added

- `gomoveshift narrate SCRIPT --out VOICE.wav --reference REF.wav` turns a short script into a voice-over in the owner's cloned voice (VoxCPM2, CPU only, optional `voice` extra), with per-sentence caching, a receipt, say-as respellings and an optional `--video/--mux` that ducks the video's own sound under the voice.

### Changed

- `queue enqueue-asset` now pushes its refusals to the phone (one push per refused run, the
  day reels' channel), and `--at` is optional: omitted, it picks the next free brand shorts
  slot, prints it in the dry run and covers it in the review hash.

## [0.3.263] - 2026-12-08

### Fixed

- `queue live-lead-worklist`: a drive-lead retitle past YouTube's 100-character title limit
  drops closing hashtags (left to right, keeping each that still fits) instead of being refused;
  words alone past the limit are listed unfixable with that reason.
- `tools/retitle_apply.py` checks a title's hashtags against the row's new `plan_description`
  (the plan's YouTube description) instead of the live one-line description, which never has
  hashtags; the 2026-12-08 live run refused all 36 approved rows for that reason.

## [0.3.262] - 2026-12-08

### Added

- `gomoveshift queue live-lead-worklist --out PATH.csv`: a `tools/retitle_apply.py` worklist
  for published YouTube reels whose live title names only a place. Drive Shorts get the drive
  lead; asset reels get a feature from owner notes or are listed unfixable; unreadable sidecars
  and published Instagram captions (no edit client) are named.
- `tools/retitle_apply.py` refuses a `place-only-lead` row whose suggested title still names
  only a place.

## [0.3.261] - 2026-12-08

### Added

- `gomoveshift queue cancel --id N --reason TEXT [--apply|--yes]`: the audited way to cancel one delivery row (dry run by default; refuses published, failed, already-cancelled or live-leased rows; records an `operator_cancel` audit row).

### Fixed

- The story step and the drive-cadence sidecar lookup now find a publish plan whose recorded path went stale (the run's output moved) under the queue dir or the output dir, instead of failing every pass.
- A published post whose publish plan is unreadable everywhere is reported once as a story alert instead of printing the same skip on every hourly pass.

## [0.3.260] - 2026-12-08

### Added

- Each model step of a journal day (`research`, `draft`, and the weekly photo `captions`) can run on Claude (default), Gemini or ChatGPT through that vendor's own signed-in command line (`claude`, `gemini`, `codex`): `journal-day --llm STEP=PROVIDER`, or `GMS_LLM` for the worker. An unknown provider or a missing command refuses before any work, and every provider's call lands in the spend ledger with the model it reported.
- `day-reels render-clip --quote-shot LABEL --shots shots.json` times the quote inside a named shot
  the way the queue-time reel does; the receipt and output record the quote window.
- `day-reels render-clip --quote-source URL` verifies the quote word for word on that page before
  anything renders and records the verification in the receipt; a quote with no source, or one the
  page does not carry, is refused.

### Fixed

- The "META AUTO-SHARE: Crossposted copy detected" alert no longer fires on the pipeline's own
  posts. A Facebook reel shows twice on a Page: under its video id and as a Page feed post that
  attaches the video. The check counted the feed entry as a second copy, so every reel since 12-04
  raised the alert. The feed read now gets each post's attached video, and a post is the pipeline's
  own when its id, or the video it attaches, is a feed post that any content in the pass recorded.
  Two posts that share a caption no longer flag each other. A real extra copy is still reported.
- The journal-day preview now shows the finished reel, not the raw mix. With
  `--reel-video`, the preview step renders the reel the way the queue does (stabilise and
  grade, then the title card with flag, place line, `gomoveshift.com` and quote) into
  `<out>/reel-preview/`, links it from `preview.html`, and records what it was rendered
  from in `reel-preview.json`. A reel that could not be rendered is shown as "not the
  finished version, not approvable". The hand-over to `day-reels` is refused unless the
  preview rendered it finished from the same video, title, place, flag and quote, and the
  request carries `preview_inputs_sha256`; `day-reels` refuses a reel whose inputs differ.
- `journal-day --ai api` with `draft=gemini` or `draft=chatgpt` (flag or `GMS_LLM`) is now refused before any work instead of silently drafting on Claude; the API path never calls another vendor. `journal-day --llm captions=...` is refused too, since journal-day writes no photo captions.
- The weekly photo captions take `gomoveshift photos generate --llm captions=PROVIDER` (over `GMS_LLM`).
- Gemini and ChatGPT (Codex) replies are parsed strictly: an unrecognised output shape stops the step with an error naming the provider, and missing token counts show as "not counted", not 0.
- `day-reels render-clip` checks the title card on the same one-or-two-line layout the real burn
  uses, so a title such as "Assaranca Waterfall and Granny's Pass" is no longer refused as too long.

## [0.3.259] - 2026-12-07

### Added

- `enqueue-asset --owner-platforms '<chat evidence>'`: a reel the owner sent to fewer than all three platforms in a chat (owner, 2026-12-07: "1 short only") queues to only the `--platform` values given, and the dry run prints that choice with the owner's words. Without it a reel to fewer than all three is still refused; free text in its place is refused and nothing is written. A finished render the owner watched can now go out as a YouTube Short alone without re-rendering it through `day-reels`.

### Fixed

- `queue enqueue-asset` now refuses a reel that does not carry a measured county place line and
  the site text, before anything is written or queued. A drive Short must have a GPS-voted
  county in its drive record and a `clip_gps` place line in the drive's shorts audit (a placeless,
  bracket or inherited label is refused); a standalone phone reel must have its render receipt
  showing a place; any other vertical file with no record is refused. No county, no reel, and
  the owner-approval flags do not override it.
- A resume no longer reuses a cached day master that an earlier run blurred once blur is off.
  The master still carried its `.blurred` marker, so the reuse check passed and every long-form
  and reel cut from it stayed blurred. With blur off, a marked master is now re-encoded without
  blur, and the encode drops the marker.
- Byte-identical copies of a Drive file with one name (same `md5Checksum` and size, the usual re-upload) now count as one file. The upload gate, the existing-copy lookup, and the journal-day photo and GPX reads use the oldest copy (then the smallest id) and log the extra copies' names and ids at WARNING, so a run no longer waits for the owner to delete them by hand. Copies whose contents differ, or that have no `md5Checksum` (a Google-native file), are still refused and named. Day-reel request names are unchanged: their listing carries no hash.
- Drive Short text now clears every platform's interface and has a dark backing box. Shorts are
  posted again as Facebook, Instagram and YouTube reels, but their place line, YouTube line and
  `gomoveshift.com` were burned with no box. A long place line wrapped at a fixed 40 px margin and
  ran under the right-hand button column. Each line now sits on a box, the place line wraps inside
  the safe zone, and every Short's text is checked against the safe zone before ffmpeg runs; a Short
  that fails the check is refused and not encoded. Shorts burned before this change re-render on
  resume.
- The hourly story pass no longer reads the publish plan of every reel ever posted. A post
  whose story window closed (`meta_surfaces.STORY_LIFETIME`) is left out before its plan is
  read, so a Sep 10 reel with a missing plan stops being reported as a story error every hour.
  `queue share-story` still finds any live post. The docs now give the story window as
  24 hours, matching `STORY_POST_WINDOW`.

## [0.3.258] - 2026-12-07

### Fixed

- A reel's Facebook and Instagram stories no longer post the reel file as it is when it breaks
  Meta's story file spec. A reel over 95 MB, or not 8-bit 4:2:0 H.264/HEVC, now gets a story
  version at full speed (H.264 yuv420p, bitrate capped so it fits). Instagram stories take 100 MB
  at most, against 300 MB for reels. The Baltimore reel (37 s, 103.5 MB 10-bit HEVC) posted as a
  reel but failed as a story with ProcessingFailedError.

## [0.3.257] - 2026-12-07

### Added

- A day reel's request can name the platforms it goes to: `"platforms"` is a non-empty list of distinct names from `facebook`, `instagram`, `youtube`, and the reel is queued, approved and posted to only those (absent means all three, as before). Anything else refuses the request naming the bad value and queues nothing. `journal-day --reel-platform {facebook,instagram,youtube}` (repeatable) writes it into the request. The photo-post gap and reel spacing are unchanged, and a Facebook or Instagram story follows only a reel's own post there, so a YouTube-only reel has none (owner, 2026-12-07: "1 short only").

### Fixed

- A reel queued from one of a drive's Shorts keeps the county the drive measured, and the
  upload check reads "Driving through County Cork" as County Cork. Both held the re-rendered
  Baltimore reel (2026-12-07) for a place its own drive had measured.

## [0.3.256] - 2026-12-07

### Fixed

- The drain's reel-title hold judges each queued row only on the text its own platform posts. An Instagram or Facebook reel is no longer held for a YouTube title that is already live and can't be rewritten (Instagram row 313 missed its 2026-12-07 slot that way). Enqueue still judges every text.

## [0.3.255] - 2026-12-07

### Changed

- The clip stabiliser now evens out an uneven pan, not only shake: a second, roughly 2 s smoothing of the camera path settles speed surges toward a constant pace. Each correction is clamped to the zoom margin (4 %, raised in steps to at most 8 % only when the corrections do not fit), so no edge shows. The judge measures pace unevenness next to the shake residual and treats a clip as needing work when either is over its bar; a steady clip is still left as shot. The stabilise record gains `input_pace`, `output_pace`, `trigger` and `zoom`.

### Fixed

- A queued reel whose title or caption first line names only a place ("Sep 19, 3rd stretch: County Cork") is now re-titled with the generator's drive lead ("Sep 19, 3rd stretch: Driving through County Cork") at the start of each dispatch pass, instead of being held until its slot passes. It covers restored (recovery) rows and asset reels, which the nightly text re-write skipped. It writes only when the new lead passes the reel-title rule, the YouTube review and every plan gate, never touches a post already live, and sends one summary alert per pass naming each change and anything still held. `dispatch-queue` without `--apply` prints the changes and writes nothing.

## [0.3.254] - 2026-12-07

### Fixed

- A long multi-shot day reel no longer refuses because the place and site lines had nowhere to sit clear of every shot's subject together. The stack stays on screen the whole reel but moves between time segments, each placed clear of its own segment's subject; the title and quote keep clear of the segments on screen with them, and the receipt's `text_layout` records each segment.

## [0.3.253] - 2026-12-07

### Added

- `journal-day --retitle "New heading"` changes only the heading of a run kept in `--out` (`post.txt` first line, `run.json` `draft.heading`, `review.json`) with no model call; with `--apply` it saves the kept draft.

### Fixed

- The long-form drive Short cap (Instagram 1 a day, YouTube 1 every other day, Facebook none) now applies to Shorts queued under their base project name. It only matched `_lfNN` project names, which the queue never holds, so nothing was capped. A row now counts as a drive Short when its publish-plan sidecar record has an `lf_index` or `parent_lf_video_id`; a row whose sidecar cannot be read is logged and posts as before. Long-form Shorts queued for Facebook are no longer given a row there.
- A reel's Facebook and Instagram stories are now made from its Instagram copy (at most 1080x1920, 30 fps, 24 Mbps) instead of the full-size master. A 4K, 60 fps master was refused by Instagram's story upload on every try, so the coast reel's story never posted. If the copy can't be made, the reel gets no story and the log says why.
- `journal-day --reel-quote` without `--reel-quote-source` (and `--reel-stills` with `--reel-video`) is refused first thing, before the notes are read, the model runs or the day is saved on the site.
- A `journal-day` rerun into the same `--out` folder keeps the last draft (`draft.json`) while the notes and photos are unchanged. A facts line you add clears a flagged sentence with no model call; sentences still flagged are rewritten alone and every other sentence stays as it was, so a rerun no longer brings a new batch of invented words. `--fresh-draft` writes the text from scratch. The preview says "draft: kept from previous run", "draft: kept, N sentences rewritten" or "draft: written fresh".

## [0.3.252] - 2026-12-07

### Added

- Sights card (owner, 2026-12-06): a day reel request's `sights` (`journal-day --reel-sights "Assaranca Waterfall and Granny's Pass"`) is the opening card's words over the flag in place of `Day N`, on one line or two, never shrunk under the readable floor. The card may not point to another time ("coming up", "next", "later": `reel_sights.time_word_problems`) nor name another county. The sights lead the YouTube title (`Day N: <sights>, <place>`) and the Facebook, Instagram and YouTube texts.
- Shots (`journal-day --reel-shots shots.json`, a mixed reel's `[{start, end, label}]`): the card must name the shot under it (`reel_sights.card_shot_problems`), and a reel with shots and a quote names the shot the quote goes over (`--reel-quote-shot`): the quote is centred there, never across a cut and never under the card (`reel_sights.quote_start_for`). All refused before any render.
- Story version (`publishing/story_variant.py`): the feeds and YouTube keep the full reel; a Facebook or Instagram story of a reel past 59 s posts the same reel sped up evenly (pitch kept), made once beside the reel and remade when the reel changes. A reel that would need more than 2x is refused before render.
- `tools/adhoc/mixed_reel_adhoc.py`: the Day 21 one-off (clips whole, best photo per spot between them, the named clip slowed); its `shots` step writes the shots file from the approved plan.
- Day reel quotes now come from Irish musicians and songwriters as well as poets and authors (owner, 2026-12-06). `publishing/reel_quote.py` ranks candidates by fit to what the clip shows, then the owner's order: Dave King's (Flogging Molly) and Christy Moore's own songs, the original Irish songwriters of songs they perform, other Irish songwriters, then poets and authors; a public-domain or traditional line beats a copyrighted one, and plainer words break ties. `python -m gomoveshift.publishing.reel_quote pick` verifies the winner word for word on its cited page and writes the record `journal-day --reel-quote-source` takes; `... brief` prints what the AI is asked to suggest. The curated pool holds public-domain lines only.

### Changed

- A day reel's YouTube title is never only a place name (owner, 2026-12-06): it opens with `Day N`, then the sights, else the caption's first line or first sentence after the place line (`day_reels.day_reel_title`); a title that would still be only a place falls back to `Day N, <place>, GoMoveShift`.
- Instagram captions carry at most 5 hashtags (Instagram, 18 Dec 2025: "Instagram will gradually update the number of hashtags that you can include in a caption for a reel or post to five"; the Graph API reference's 30 is stale). One constant, `gomoveshift/instagram_hashtags.py` `INSTAGRAM_MAX_HASHTAGS = 5`, and one trim (`trim_instagram_caption` / `cap_instagram_hashtags`) that keeps the most specific tags (place, county, country, terrain) before general ones. Every Instagram caption builder uses it: Shorts captions, the Metricool CSVs (Shorts and photos), photo captions and their LLM prompt (was "5-8 hashtags"), journal-day captions, day reels, asset sidecars and the publish plan. Facebook and YouTube are unchanged.
- The Instagram first comment no longer carries overflow hashtags: caption plus first comment total at most 5. The Shorts first comment was up to 15 hashtags and is now empty (interactive shorts keep their 📍 location line); the photo first comment keeps its journey link without hashtags; a CSV first comment is trimmed to the room the caption leaves.
- A day-reel request's `quote` needs its `quote_source` record or it is refused: kind (song lyric, poem, prose), tier, rights, attribution, cited source page with its verification, and fit to the clip. A copyrighted line is at most 12 words. The reel shows the attribution (artist or author, work, year where known) after the words. `journal-day --reel-quote` without `--reel-quote-source` stops the run.

### Fixed

- The last step before Instagram text leaves refuses more than 5 hashtags instead of trimming: the Metricool CSV write, `validate_payloads`, `enqueue-from-plan`, the reels and photo Graph clients (container, carousel, first comment and its edit), and the reel and photo deliveries. A post queued or planned earlier with more than 5 Instagram hashtags is repaired first (below), so it still posts; only what the repair can't fix is refused. `tests/test_instagram_hashtag_cap_source_gate.py` fails CI when an Instagram caption path skips the shared cap, a publish gate stops refusing, or an Instagram hashtag limit or prompt goes above 5.
- Posts queued or planned before the cap are repaired, not refused (`gomoveshift/publishing/instagram_hashtag_repair.py`). At the start of every `dispatch-queue` pass (before the first-comment backfill, the refusal rerun, the drive cadence and the loader; the dry run prints what it would do) and before `enqueue-from-plan` reads a sidecar, each Instagram caption over 5 hashtags is cut to the 5 most specific (the Short's own place and region tags first), and each Instagram first comment (in the plan and the queued, unposted `first_comment_text`) to the room the caption leaves. Only the dropped hashtags change: the rest of the text, the plan's other fields, its `reviewed_plan_hash` and its JSON format stay as they were; Facebook, YouTube and TikTok are untouched; a second run changes nothing. The sidecar is replaced atomically, only once the repaired copy loads. Each pass records one `instagram_hashtags_trimmed` queue alert naming every item, its delivery ids and the tags dropped, plus anything it could not repair, pushed once through the notify outbox (and one `response_log` row). The publish gates are unchanged, so a plan the repair cannot read or fix is still refused.
- Playlist titles for a journey already named "... Road Trip" no longer read "Road Trip Road Trip" (Ireland, Rockies).
- A journey still being written (`live_journal: true`, not finished, no `end_date`) now gets its trip playlist: it runs for its `journal_days`. The current Ireland trip was skipped.
- A reel or Short is never titled, or opened, with a place alone (owner, 2026-12-06: the cow reel went out on YouTube as "County Donegal"). Root cause: the journal day's caption opens with its place line, and a day whose notes named no place got the county alone as that line; the reel's YouTube title and its Facebook and Instagram first line were that line. A drive Short could likewise be titled with its measured place and nothing else, and an Instagram and a Facebook opener were the place alone. One shared check, `gomoveshift/reel_title.py`, refuses a title or first line that, with its places, hashtags, "GoMoveShift", grammar words, numbers and date stamp taken out, has nothing left. It runs at plan time (the journal day before the Approve, the day reel hand-over, the drive Short title builder, enqueue with a `reel_title_refused` incident) and again at upload (the queue drain's hold on YouTube, Facebook and Instagram, and the media bridge's Facebook, Instagram and YouTube consumers, which send nothing and say why). A place line that is only a place now leads with what the day shows, from `--feature` or the notes (the model's new `feature` field, kept only when its words are in the notes), else a named feature within 0.5 km of a photo's GPS (the shared place resolver, once installed), else the model's photo description; a reel day with none is blocked before the Approve. A drive Short's title leads with what it shows before its measured place: its classified terrain ("Coastal roads, County Cork"), else the drive itself ("Driving through Tryon"; its stamped fallback keeps the lead), and the final-text review backs exactly those generator words; a queued Short whose title is still the place alone is held until `queue sync-short-text` rewrites it. `tests/test_reel_title_gate.py` fails CI when a reel title builder or upload client skips the check.

## [0.3.251] - 2026-12-07

### Added

- `gomoveshift journal-day` writes `<out>/preview.html` on every run, a blocked one included: the journal entry with its photos in place, a mock Facebook and Instagram post, the facts used and the warnings, in one self-contained file (photos embedded, no `file://` links) that opens from a phone. The summary prints `preview: <path>` beside `review:`, and `run.json` records it.

## [0.3.250] - 2026-12-06

### Changed

- A journal draft is sent back once when a sentence adds words the notes and facts never use, or when it names a place short that the facts name in full ("Granny's Pass"); the brief lists the questions the notes ask, to be answered from the facts.
- A photo label that is a common word in the notes ("Sheep") is no longer dropped as a far-away place.

## [0.3.249] - 2026-12-06

### Added

- A photo the voice notes say he took ("I got a picture of it") is always placed in the post; a small, distant figure no longer counts as a face.
- Every journal photo has its licence plates blurred (plates only, the video pipeline's plate model) before it is posted or used in a reel; no plate model means no photo.

## [0.3.248] - 2026-12-06

### Added

- A journal-day draft that still reads as dictation (a long run copied from the notes, "I'm out here", "now I'm headed", "I got a picture of it", filler) is sent back once with the sentences named. If it comes back the same it is kept, with a warning on the review page listing the sentences.

- Journal photo descriptions are now short labels (at most 6 words, no commas): the place a photo was taken, or one plain subject. A description that lists what the photo shows is replaced with the photo's place label, with a warning.
- A question the notes ask ("we'll have to figure out what that is") is answered in the entry from the facts, never left as "nobody knew".

### Changed

- The journal-day draft now defaults to the `sonnet` model on the `claude-cli` backend (it was `haiku`, which kept returning near-verbatim dictation). The rules ask for past-tense, written-desk prose and a `social_text` that covers the whole day in order.

## [0.3.247] - 2026-12-06

### Added

- `gomoveshift journal-day` researches the day before it drafts: one `claude -p` call with web search finds the proper name of each landmark the notes only describe ("the waterfall", "the pass") from the photos' GPS, and tries to identify objects the notes say they do not know. Every fact carries an https source; what no source identifies is told to the draft as "Do not name or explain X". The facts are written to `research-facts.md`, added to the draft's FACTS beside `--facts`, listed under `research` in `run.json`, and a researched place with coordinates names the photos within 4 km. `--no-research` or `--ai none` skips it; a research failure is a warning and the run goes on.

## [0.3.246] - 2026-12-06

### Added

- Sights card (owner, 2026-12-06): a day reel request's `sights` (`journal-day --reel-sights "Assaranca Waterfall and Granny's Pass"`) is the opening card's words over the flag in place of `Day N`, on one line or two, never shrunk under the readable floor. The card may not point to another time ("coming up", "next", "later": `reel_sights.time_word_problems`) nor name another county. The sights lead the YouTube title (`Day N: <sights>, <place>`) and the Facebook, Instagram and YouTube texts.
- Shots (`journal-day --reel-shots shots.json`, a mixed reel's `[{start, end, label}]`): the card must name the shot under it (`reel_sights.card_shot_problems`), and a reel with shots and a quote names the shot the quote goes over (`--reel-quote-shot`): the quote is centred there, never across a cut and never under the card (`reel_sights.quote_start_for`). All refused before any render.
- Story version (`publishing/story_variant.py`): the feeds and YouTube keep the full reel; a Facebook or Instagram story of a reel past 59 s posts the same reel sped up evenly (pitch kept), made once beside the reel and remade when the reel changes. A reel that would need more than 2x is refused before render.
- `tools/adhoc/mixed_reel_adhoc.py`: the Day 21 one-off (clips whole, best photo per spot between them, the named clip slowed); its `shots` step writes the shots file from the approved plan.
- A drive's title is checked before Phase A: a `--per-lf-location` / `--placeless-label` label or a checkpointed bracket route that is only a country ("Ireland"), or that duplicates a live channel title, stops the run as a `title` pre-flight blocker (naming the clashing video) instead of after the scoring pass. A stale country-level bracket record earns no label.

### Changed

- A day reel's YouTube title is never only a place name (owner, 2026-12-06): it opens with `Day N`, then the sights, else the caption's first line or first sentence after the place line (`day_reels.day_reel_title`); a title that would still be only a place falls back to `Day N, <place>, GoMoveShift`.

### Fixed

- `gomoveshift enqueue-asset --apply` no longer prints `enqueued=0 already_present=0` and exits 0 when the plan was refused (for example `duplicate_content:youtube title matches delivery 427`). It prints each refusal reason and exits 3 when nothing was enqueued because of a refusal.

## [0.3.245] - 2026-12-06

### Added

- A photo posted to the Facebook feed alone (a media-bridge Picker photo) now gets its Instagram story too. `photo_story_step(..., instagram_client=...)` (Facebook photo posts only) records and posts it after the Facebook story: it is authorized by the confirmed Facebook post and needs no Instagram feed post. Instagram's image story container takes only a public `image_url`, so right before the container the Facebook story client reads the confirmed photo's largest stored copy (`GET /{photo}?fields=images`, `FacebookStoryClient.photo_image_url`) and accepts it only as an https address on `fbcdn.net` (`meta_surfaces.facebook_cdn_image`); anything else is refused for good with one alert. A failed read or container is not asked again in the same pass; a publish with no answer is settled by reading the account (see the story retries entry). The recurring story pass knows these stories from `meta_story_copies`.
- Exactly one story per platform per approved photo: a photo story with the approved photo's sha256 claims `(sha256, surface)` in `meta_story_assets` (primary key) in the same transaction as its reservation, before any request. Another content holding that claim (pending, unknown or live) refuses the story (`duplicate`, one `META STORY CHECK` alert). After posting, the read-back must show exactly one story of the post, else one alert; nothing is deleted. A story refused for good, or released with nothing made, frees its claim. `tests/test_story_one_per_asset.py` fails on a missing story or two stories of one photo on either platform (reruns, a second pass, a crash after the claim, a lost answer, the same photo as two jobs).
- `gomoveshift.places`: one shared, deterministic place resolver. `resolve_place(lat, lon)` / `place_label(lat, lon)` name a GPS point at county level or finer (a town or village within 3 km when the gazetteer has one), from the official county polygons already pinned for the boundary proof (Census TIGER 2026 counties, Tailte Éireann 2026 counties) and a GeoNames gazetteer read from `GMS_GAZETTEER_DIR` (default `<cache home>/geonames`). The run's cached Nominatim client is only the last source. Answers are cached on disk (`GMS_PLACES_CACHE_DIR`) by rounded coordinates and data version. A point with no county (open water, or no data) raises `PlaceUnknown` with the reason; a country alone is never answered. `route_label(points)` gives "County Kerry to County Cork" in travel order, and `nearby_features(points)` lists peaks, passes, beaches, headlands, lakes, islands, bays, waterfalls and valleys near a route with distance and compass bearing. Nothing is downloaded: with no data on disk the resolver says so in its reason.
- Reels are kept at least 2 hours apart on each platform
  (`day_reel_schedule.REEL_SPACING`): the day-reel slot finder skips any slot that
  close to a queued reel (now any short, not only day reels), and queue-time
  refuses a reel booked inside the gap on a hand route (an alert on a pipeline
  route), naming the other reel and the earliest allowed time.
- `gomoveshift day-reels render-clip --source <clip> --out <folder> [--place ...] [--title ... --country ...] [--quote ...] [--as-shot]` makes one phone clip into a standalone reel (no journal day, no Day N card) the way a day reel's clip is made: place checked on the clip's GPS (the county by default), stabilised and graded, rendered with the site and sound fix burned in (no blur: disabled by owner 2026-12-05), location metadata checked gone, vertical within a Short's length. `--title` opens it with a title card under `--country`'s flag; `--quote` fades in after, its speaker written into it. It writes `short_01.mp4` and `short_01.receipt.json`; nothing is queued. The receipt's `privacy` block is what `enqueue-asset --receipt` reads.
- `gomoveshift enqueue-asset --caption/--facebook-caption` give Instagram and Facebook their whole post text (Instagram's with the bio line, Facebook's without). Both are covered by the `--confirm` hash, so a caption changed after review is refused; without them the hash is unchanged.

### Changed

- The bracket route (`--bracket-gpx`, and `queue attest-bracket-place`) names each bracket fix through the resolver, so an official county polygon wins over a Nominatim answer that held only the country. A fix the resolver cannot place falls back to the live answer as before.
- Phase D re-measures a Short's route record that has no `bins` (measured before the zero-tolerance place gate) from the day's `gps_points_<date>.json` before it composes the Short's text, and writes it back to the day sidecar. A row with no GPS fix in its clip, no geocoder or a failed measurement is left as it was, and the place gate still refuses it.

### Fixed

- A GPS-less drive whose bracket fixes sit in two different counties of one country (Kerry-to-Cork, 41.6 h apart) is no longer refused as the bare country "Ireland": it earns the county leg "County Kerry to County Cork" (level `counties`, before-county then after-county), the counterpart of the two-state leg. It is claimed under the country gap cap (48 h), backs only its own title, and Shorts keep the whole label without placing a clip in one county. An unresolved county on either end still earns no label, and a resumed drive re-labels from its stored fixes.
- On a portrait trail film the "Made with gomoveshift.com" mark no longer covers the photo's place label. Both were laid out on the same row, so every photo card had the mark drawn across the place name (Day 20, 2026-12-06). The place label now sits one row above the mark, sized from the same text sizes the mark and label are drawn with, and a test renders both at 720, 1080 and 2160 wide and fails if they touch. Landscape is unchanged.
- A drive that fails because no county-or-finer place exists (`PlaceUnknown`, or bracket fixes that agree only on the country) is a new heal class, `place_unknown`. Its fingerprint is the resolver and its data on disk instead of the package versions, so heal tries it once, then refuses it with the reason and sends one alert, and tries again only when the place data, the resolver, the manifest row or the config changes. Before, every release relaunched it hourly (the Kerry fix-up job, 2026-12-05).
- A render no longer starts on a Framegrade install that lacks merges already on `main`
  (2026-12-06: #887 and #888 merged after v0.3.238 and renders kept running v0.3.238).
  Every render path (long forms, photo reels and stills, day reels, journal days, Route
  Story films, and the `python -m` render modules) refuses with exit 75 until the
  installed commit is `main`'s head, read in the same cached `git ls-remote` as the
  release tags; an unknown head or install commit refuses too. One phone alert per stuck
  install. Every CLI command and `__main__` module must be classified in
  `release_guard`, or the tests fail.
- A Facebook or Instagram story is no longer dropped by a failure before its publish call. 2026-12-06, the Irish cows reel: Instagram's rate limit (#4) at the container status read, before `media_publish`, was filed as "sent, answer lost", never asked again, and the window closed. Now a story client makes exactly one publish call (`photo_stories`, a video story's `finish`, `media_publish`) through `meta_surfaces.publish_call`; every request before it fails as `StoryNotSentError` (nothing public) and is asked again, a rate limit after a backoff (5 min doubling to 1 h, or Meta's own `Retry-After` / `estimated_time_to_regain_access` when longer), with the Instagram container kept and the platform left alone for the rest of the pass. After 6 tries one alert says so (no other route posts a story) and asking goes on every hour inside the window.
- No story is posted twice. Only a failure of the publish call itself is `unconfirmed` (`StoryPublishUnknownError`, written in one place, `_lost`). It is never re-posted blindly: after 30 min the account is read (Instagram: the container's own status; else any story made since the attempt that is no other content's) and the story is posted again only when the account shows none from that attempt. A reservation left by a pass that died is settled the same way. `queue share-story --apply` settles a lost answer the same way before posting.
- Meta's throttle codes are one set, `meta_graph.META_THROTTLE_CODES` (4, 17, 32, 613, 80001 Pages, 80002 Instagram), shared by the Facebook, Instagram and photo clients; 80001 and 80002 were read as permanent refusals.
- The story window is Meta's 24 h (`STORY_POST_WINDOW`, the one constant, also `post_receipt.STORY_READABLE_FOR`) for the story pass and `queue share-story --apply` alike; a story recorded missed under the old 12 h window is asked again inside 24 h. The window closing on a story not confirmed is said once.
- A post-check (`meta_surfaces.story_gaps`, run by every story pass) says once per post and surface when a live feed post has no confirmed Facebook or Instagram story an hour after it went live and no other alert covers it.
- A lost publish answer confirmed from the account read now runs the same exactly-one check as a posted story: a second story made since the request is said once (nothing deleted, nothing posted).
- An Instagram container whose status says `PUBLISHED` (`StoryContainerPublishedError`, never published again, with or without an id in the status) is matched on the account, as the story made since the container that is no other content's, and recorded with the story's own id; the container's id from the status read is no longer taken for the story's, so a live story no longer gets a false "does not read back" alert. Only a story that never reads back is said, once.
- A copied photo story's Facebook read refused for volume is backed off like any rate limit (throttled, Meta's wait kept, Facebook left alone for the rest of the pass) instead of a plain "not sent".

## [0.3.244] - 2026-12-06

### Fixed

- A Drive file is never picked by name when more than one file answers to that name. The Drive uploader took the first match when a folder held two same-named files (or folders); it now refuses the whole batch before any upload, case ignored, naming every clash. A failed lookup no longer falls back to creating a second copy. Day reel requests and GPSLogger GPX files that two Drive files answer to (the same name, a case variant, or for requests a Drive `name (1)` copy) are held unread, with one `day_reel_ambiguous_name` health incident that closes when the copy is gone. The journal day's Drive photos and GPX, read from a trip folder tree, refuse the day when one photo or track name is in two folders (case ignored), instead of keeping the first by path or the newest copy. A test fails if a new Drive lookup skips the gate.

## [0.3.243] - 2026-12-06

### Added

- Trip and county YouTube playlists (`pipeline/playlist_registry.py`): one playlist per journey, titled from its dates (`"Ireland Road Trip – Nov–Dec 2026"`), and one per Irish county once it has `playlist_reconciler.county_min_long_forms` public long-forms. Filed at upload and by the nightly `reconcile-playlists --apply`; `reconcile-playlists --registry` is the dry run (per-video CSV report). Off until `playlist_reconciler.registry_enabled` is true. Every upload path refuses a video whose recording date falls in two trips, or in a trip in another country, before the insert.

### Fixed

- Instagram captions and first comments carry at most five hashtags (`text_format.INSTAGRAM_MAX_HASHTAGS`), Instagram's limit since December 2025: shorts, day reels, journal day posts and photo posts.

## [0.3.242] - 2026-12-06

### Changed

- Long-form drive Shorts (`<project>_lfNN`) now follow one total cap across every long-form (owner, 2026-12-06, from the Nov 14 to Dec 5 analytics): Instagram at most 1 a day, YouTube at most 1 every other day, Facebook none. Trip posts (day reels, assets, photo posts) are never held. `publishing/drive_cadence.py` rolls each extra drive Short forward to the first day it fits before every drain (`DRIVE_CADENCE` lines; plan and row move together) and gates `dispatch._select_due` so no publish path can post one over the cap. Queued Facebook drive rows are cancelled and `enqueue-plan` no longer writes them. Spacing from trip posts and a busy-day skip are parameters, off: the data showed no effect.

## [0.3.241] - 2026-12-06

### Added

- Road privacy zones: `photos.route_reel_privacy_roads` (`FILE` or `FILE,BUFFER_M`, default 1000 m) hides every point within the buffer of a whole road, side roads and driveways included, from the map, the line and the place names. A photo pinned inside a zone refuses the reel, named.
- `gomoveshift privacy-road`: fetches a road's lines from OpenStreetMap once and writes a local, name-free GeoJSON file for the setting above.
- `photos.gazetteer`: the default GeoNames country file for the journal day (the production intake passes no `--gazetteer`), so the route reel's place names work unattended. With no gazetteer the route reel is refused, named.

### Changed

- A brand's `surfaces:` that lists a Facebook or Instagram feed without that platform's story is now refused, and a test fails if any post or reel type lacks either story. Every post gets both stories, every time.
- The journal day's trail film no longer trims 500 m off both ends of the track. A walk started away from home, or a GPS switched on late, keeps every metre (owner, 2026-12-06).
- Drives on the track stay on the trail film's map and play fast (about 3 s each, `--fast-driving`); the walk keeps its pace.
- The journal day's route reel (trail film) now hides the stay without an address: it always trims 500 m off both ends of the track, so the map never shows where the day started or ended. `photos.route_reel_privacy_zones` is now optional and only adds interior zones (owner, 2026-12-06: no hand flags).
- `--every-photo` also keeps photos shot before the recording (or in its trimmed-off start) as "Before the trail" bookends instead of leaving them out.
- `photos.route_reel_profile` / `--route-reel-profile` may name a folder of launch profiles; the day takes the smallest one whose local raster covers its track, and none covering it refuses the reel, named.

## [0.3.240] - 2026-12-06

### Added

- Route reel place names from the day's GeoNames gazetteer (`journal_day/route_labels.py`, offline): the map names nearby towns, villages, peaks, beaches, headlands, islands, bays, lakes, cliffs and waterfalls, and every photo stop is captioned with where it was taken (`Narin, County Donegal`, `Near Narin, County Donegal`, or the county). A photo with no place name refuses the reel. Film flag `--photo-captions-json`; new label kinds beach, headland, island, bay and gap.
- Route reel stills come from each photo's enhanced file (`--still-source pregraded --pixels-dir`), graded once; a photo with no enhanced file refuses the reel.

### Changed

- The journal day's route reel (trail film) shows every photo of the day (owner, 2026-12-05: Day 20's showed 6 of 16). The film's new `--every-photo` keeps every placed photo (no look-alike pick, no stills cap, no preset photo limit) and shrinks the map instead; a day that cannot fit every photo in 90 s is refused before any render, never cut. With no `--route-reel-seconds` the reel is as long as the day needs, up to 90 s.
- The route reel now runs by itself whenever `photos.route_reel_profile` is set and the day has a GPX track (`--no-route-reel` skips it); a refused route reel then blocks only itself and the run exits 4.

## [0.3.239] - 2026-12-06

### Added

- `youtube_short_delivery.YouTubeShortDelivery`: the media bridge's approved reel uploaded to the channel as a YouTube Short, beside its Facebook and Instagram reels (owner, 2026-12-05: every reel goes to Facebook, Instagram and YouTube Shorts). It goes through the existing uploader (`YouTubeUploader.upload_video`: its resumable insert, API limits, publication gate and operator hold) with the day reels' text and privacy: the title from the caption's first line, the caption with `#Shorts` as the description (a Picker reel has no journal day to link: `day_reels.youtube_short_description`), the caption's hashtags as tags, category 2, public once its slot has come and private with `publishAt` before it. Only a Short is sent (vertical or square, at most 180 seconds; `day_reels.short_problem`, shared with day reels); the token must be the approved channel's; a title already among the channel's newest uploads is never sent again; `videos.insert` is checkpointed, sent once and never again, and an insert with no answer is only read back (found once, or settled `unconfirmed` after two hours). A ledger (`youtube_short_attempts`) holds the proof and the receipt. `YouTubeUploader` takes an already-decrypted token (`credentials=`), held in memory, for the bridge's own configured token. The bridge picks it up once its Framegrade pin carries it.
- `journal-day --photos-drive-folder ID --photos-date YYYY-MM-DD` copies the day's phone photos from a Drive folder (read-only, 3 levels down, with the day-reels sign-in) into an empty photos folder before the run: full size, EXIF kept, the phone's own `YYYYMMDD_HHMMSS` names, the newest `~N` edit of each capture time. `RcloneDrive.list_tree` lists a folder tree read-only.
- A photo with no EXIF capture time is timed by its phone name (`YYYYMMDD_HHMMSS`, `time_source: "file name"`), so the GPX track places it.

### Changed

- `--gpx-drive-folder` reads the folder 3 levels down (copied by Drive id; of two files with one name the first by path is kept), so the trip folder that holds the day's photos can hold its tracks too.

### Fixed

- A rerun that rebuilds the day master (for example blur on to blur off) now re-burns every long-form and superlong part cut from it. Before, the "final is fresh" check compared only the burned text and segment windows, so the old finals were kept byte for byte (Galley Head, 2026-12-06: the blur-off rerun shipped both blurred long-forms). Each final's stored fingerprint now includes the master's size and modified time. The first run after this change re-burns existing finals once.
- A day master or final encoded without blur now drops the `.blurred` marker an earlier blurred encode left beside it. Before, a later blur-required run could trust the unblurred file as blurred (Galley 2026-12-06).

## [0.3.238] - 2026-12-06

### Added

- `instagram_reel_delivery.InstagramReelDelivery`: the media bridge's approved reel posted to Instagram as a reel, as `facebook_reel_delivery` posts it to Facebook (owner, 2026-12-05: every reel goes to Facebook, Instagram and YouTube Shorts, and every post and reel reaches the stories). It uses the existing Instagram reels client (resumable upload, no public address), a fresh trusted authorization before any write and again right before `media_publish`, a ledger (`instagram_reel_attempts`) holding the proof and the receipt, and the reel's Instagram story step once the reel is confirmed. A caption already on the account's newest media is never posted again; a failed upload or a refused container starts over on a fresh private container; `media_publish` is sent once and never again, and a publish with no answer is only read back (found once, or settled `unconfirmed` after two hours). The bridge picks it up once its Framegrade pin carries it.
- A photo post with no public photo address (a media-bridge Picker photo) now gets its Facebook Page story: the story client uploads the approved photo's own bytes as a multipart `source` to `/{page}/photos` with `published=false`, then posts `/{page}/photo_stories` with that photo's id. The bytes must still match the approved sha256, be a JPEG and be at most 10 MB, or the story is refused with one alert and nothing sent. `photo_story_step(image_file=...)` names the photo's file; the photo story ledger (`meta_story_photos`) keeps the file and sha256 (two new columns, added to an existing ledger), so the recurring story pass can ask again. A photo with a public address keeps the `url` upload. An Instagram photo story still needs the public address.

### Changed

- A Facebook photo story's byte upload that failed or answered with no photo id is not asked again in the same pass; the next story pass reads the surface before it asks (one alert, as before). An unpublished upload answered without a photo id is now "not sent" rather than a lost story answer.

## [0.3.237] - 2026-12-05

### Removed

- Auto-blur is off for every still photo (blur disabled by owner 2026-12-05). The still-photo resizer, route-story gate and night private export/video pass pixels through; only EXIF/GPS is stripped.

### Fixed

- The publish gate no longer holds a delivery for a missing, inconclusive or failed privacy attestation, including rows already queued with no attestation file. `dispatch.privacy_hold_reason` and `queue_time._privacy_problem` return no hold. Non-privacy holds are unchanged.

## [0.3.236] - 2026-12-05

### Added

- The Route Story film always prints its resolved plan before the render starts (photos in and out with reasons, clips and their seconds, terrain source, preset caps, planned and target seconds) and saves it as `<output>-plan.json` beside the film (and as `plan.json` in the review pack when one is written). It no longer needs `--preflight-frames`, `--preflight-only` or `--receipt`.
- `tests/test_route_story_single_path.py` fails when a module other than the route reel, the drive's trail film and the route-story CLI handler imports the film renderer, or when a second map-tile or trail-finder renderer appears.

### Removed

- Auto-blur is off for every video (blur disabled by owner 2026-12-05). `blur_gate.blur_required` is always false, so the day master, single-pass encode, inserts, preflight and calibration detect, mask and blur nothing, `BlurDetectionStage` never runs, and no gate waits for a mask. The detection and proof code stays, unarmed, to check a drive rendered while blur still ran. The `cached_day_master_blur` rehearsal drill is removed with the behaviour it tested.

### Fixed

- `journal-day --route-reel` now refuses to render when a picked photo cannot be placed on the map (no `OffsetTimeOriginal`, or taken outside the track), and names each one. Pass `--allow-photo-skip NAME` (once per photo) to leave a photo out on purpose. Before, such photos were dropped with only a warning.

## [0.3.235] - 2026-12-05

### Removed

- Auto-blur is off for every still photo (blur disabled by owner 2026-12-05). The still-photo resizer, route-story gate and night private export/video pass pixels through; only EXIF/GPS is stripped.

### Fixed

- The publish gate no longer holds a delivery for a missing, inconclusive or failed privacy attestation, including rows already queued with no attestation file. `dispatch.privacy_hold_reason` and `queue_time._privacy_problem` return no hold. Non-privacy holds are unchanged.

## [0.3.234] - 2026-12-05

### Added

- The Route Story film plays every phone clip of the day, not just one. `--source-video` can be
  repeated (`--source-video a.mp4 --source-video b.mp4`); each clip plays at the point on the
  route where it was shot, in route order. The receipt lists them under `source_videos`
  (`source_video` is still written when there is exactly one clip). One clip behaves exactly as
  before.

### Fixed

- `route-story-prepare` no longer fails for a track outside the United States. A bbox outside 3DEP/NAIP coverage now uses Copernicus GLO-30 for terrain and EOX Sentinel-2 cloudless 2016 (CC BY 4.0) for imagery; United States tracks are unchanged.

## [0.3.233] - 2026-12-05

### Fixed

- Every published Facebook and Instagram video post now gets its stories from the recurring story pass, and `queue share-story` finds it, whatever the project is called: day reels, `queue enqueue-asset` reels (`asset:<sha8>`) and long-form Shorts (`nctopa-*`, `ireland-*`). The pass selects by delivery state, not project name; photo deliveries stay with the photo ledger. A post whose publish plan cannot be read is reported and skipped; it no longer stops the pass for the others.
- A day reel made from a phone clip with no GPS tag no longer burns no county line.
  Its place now comes from the clip's GPS, else the day's GPX track (`photos.gpx_dir`)
  at the clip's recording time (a point within 120 s), else the reel is refused before
  any render, with the reason. The outcome line and receipt say how the place was found
  (`GPX 0s from <time>`). The county is never typed in or taken from the trip's region.
- Every day reel passes one pre-render gate: a reel with no flag, title card, place line
  or site text is refused before the privacy pass and the encode, naming each missing
  item. Text on the subject or inside the platforms' interface was already refused by
  the burn; the real renderer now always runs it with the complete-text check on.

## [0.3.232] - 2026-12-05

### Added

- A reel that goes `failed_permanent` on Instagram now gets one replacement row on its own.
  Each `dispatch-queue --apply` pass runs `queue recover-terminal`'s Instagram gates (old
  container gone, no duplicate on the account, media deliverable, privacy) on every non-shadow
  Instagram failure from the last 7 days that has no recovery row, and queues one new row in
  the next free Instagram slot (`IG_REPLACE` line). A replacement that fails too is not
  replaced again: one automatic replacement per original, then it is a person's
  (`QUEUE_SLOT_SKIPPED` names it). A refused gate prints `IG_REPLACE_REFUSED` and is tried again next
  pass until the failure leaves the 7-day window.

### Fixed

- `queue recover-terminal` (and the automatic Instagram replacement) no longer refuse a row
  with "remote scan of 50 media does not reach back to the row's creation". The duplicate scan
  now follows Graph's paging cursor until it reaches the row's creation, the account runs out,
  or 500 media are read; only a scan stopped by that cap still refuses.

## [0.3.231] - 2026-12-05

### Added

- A reel the media bridge delivers (`FacebookReelDelivery`) now reaches its
  story too: its new `story=` step (`meta_surfaces.reel_story_step`) runs once,
  when the reel is first confirmed published, and records it
  (`meta_story_reels`) for the recurring story pass (`meta_surfaces.reel_contents`).
  The brand's `surfaces: reel:` decide as for a day reel: Facebook's story is
  Meta's own card, checked, and posted from the reel's own file only when none
  came; posted once, never twice, one alert on failure.
- A video story is posted only from a file that is there and, when the approved
  reel's sha256 is known, still matches it; otherwise it is refused before any
  request, with one alert.

## [0.3.230] - 2026-12-05

### Added

- `python -m gomoveshift.publishing.day_reel_text_check CLIP [--title] [--country] [--place]
  [--quote] [--png]` prints a real clip's subject boxes, where each line would go and whether the
  gate passes, without rendering.

### Fixed

- Day reels and standalone phone reels no longer burn text over the clip's subject. The title
  card and the place line sat at fixed heights (26 % down, and just above the caption band), so
  the sheep reel had both over the sheep. The burn now boxes every person and animal the COCO
  detector finds (5 frames a second, with one sample either side of each line's seconds) and
  places each line where it misses them for the seconds it is shown and stays inside the
  platforms' safe zone, moving, aligning or wrapping it at its readable size as needed. Text that
  still touches the subject refuses the render, so it is never posted, and the receipt records the
  subject boxes and each line's box.

- Burned reel text may use what the platforms' interfaces leave free on an organic reel, not
  their ad margins: the safe zone grows from 15-65 % of the height and 6-82.2 % of the width to
  13-77.1 % and 6-94 %, with the right-hand button column kept clear only where it is (its steps
  from 26 % down) instead of as a full-height strip. Each platform's own numbers are in
  `reel_safe_zone.PLATFORM_UI`; a reel posted to all three keeps clear of the union.

## [0.3.229] - 2026-12-05

### Fixed

- A YouTube Short refused at enqueue as near-identical to a live post (`near_duplicate_text_refused`) sat unqueued with nothing running it again. Enqueue and the drain sweep now first give it the generator's stamped title, built from its own day, its place in that day and its measured length, and queue it when the final-text review and the unchanged near-identical rule both pass it; no model is called.
- A Short refused at enqueue (final-text review, duplicate content, near-identical text) or held as near-identical now records the release that judged it, and the next `dispatch-queue --apply` pass on a new release runs it once more through its normal path: queued if it passes, kept with its one alert if refused again. The owner's Reject, a closed incident and other operator holds are never re-run. The three refusal incidents push as `health_short_not_queued`.

## [0.3.228] - 2026-12-05

### Added

- A journal day's photos are developed (measured denoise, exposure, contrast, white balance, colour, sharpening) before they are scored and picked; the website and Instagram picks, the drafting model and the photo reel all use that one developed file, cached under `<out>/enhanced/`. A photo that cannot be developed blocks the day, naming it.
- Phone clips in day reels are stabilised (OpenCV feature tracking and a smoothed camera path inside a 4% zoom, no libvidstab needed; kept only when it measurably steadied the clip) and given the measured grade in its video mode before the privacy render; the text is burned after. What both did is in the reel evidence's `picture`. Both fail open: when a step cannot run or fails, the reel is still rendered and queued with the clip as it was, the reason on its outcome line and in its receipt, and `gomoveshift doctor` warns `day_reel_picture`.

### Fixed

- Renders (`drive`, `pipeline`, `process`, `batch`, `day-reels`, `journal-day`,
  `route-story-film`) and posts (`dispatch-queue`, `publish-journal`, `upload`)
  refuse with exit 75 when the installed release is older than the newest
  release tag and a newer release has been out for over 2 hours. An unknown
  newest release refuses a render and lets a post go ahead. `health check`
  raises a `release_behind` incident for the same gap.

## [0.3.227] - 2026-12-05

### Added

- `journal-day --notes` takes Samsung Voice Recorder transcripts (UTF-16 or
  UTF-8 `Voice YYMMDD_HHMMSS....txt`), one or a folder, and can be given more
  than once: the day's notes are the plain notes, then the transcripts in time
  order, each headed by its local time, words as the phone wrote them.
- `journal-day --voice-notes` takes the same transcripts (each segment at the
  file name's time plus its offset) and the phone's audio memos (`creation_time`
  from ffprobe, else a `YYYYMMDD_HHMMSS` name), one or a folder, placed by the
  day's GPX track at that time; one with no time or no track places nothing and
  is named in a warning.

### Fixed

- `journal-day` printed a `review.html` path it had not written when the run
  stopped early (no readable photos). The stopped run now writes the page,
  headed `Blocked` with the reason; the path is printed only when the page
  exists, and an earlier run's page is removed first.

## [0.3.226] - 2026-12-05

### Added

- `journal-day` places photos from a GPSLogger GPX track first (`--gpx-dir`, or
  the Drive folder with `--gpx-drive-folder`), then a flagged voice-note time
  (`--voice-notes`), then Google Photos GPS, then the day's county. Time zones
  come from `OffsetTimeOriginal`, else `--time-zone` or the trip's zone.
  `--reel-only` places its stills the same way.
- `journal-day` finds walks in the track and tells each in one fixed sentence
  (`walks.json`), with the photos taken during it; the sentences are the post
  text's last paragraph.
- `journal-day --route-reel`: an opt-in 9:16 Route Story map reel of the day,
  with the stay location hidden, handed to day-reels on `--apply`.

### Changed

- `journal-day` no longer places photos under the places the notes name in
  time order; notes name places, never where a photo is.

## [0.3.225] - 2026-12-05

### Changed

- Renders waiting for the shared GPU now go in order of when their video is scheduled to post: the soonest post gets the card (or the share slot) next, a render with no known post date goes last, a day reel ranks as posting now (it posts today), and a render already running is never stopped. `drive --post-at` carries the time (backlog and heal launches pass the slot; it falls back to `--lf-publish-date`), and `health gpu-queue` prints who holds, shares and waits.

## [0.3.224] - 2026-12-05

### Fixed

- `health backlog` no longer refuses a fresh run whose stage disk is short while another disk has room: it stages on the first stage fallback parent with room (`--stages-fallback-root`, `GMS_STAGES_FALLBACK_ROOTS`, default the pipeline's cache home), linked from `<stages root>/<project>`. A prior run's stage root is never moved; a dry run creates nothing.
- A render queued behind another one never shared the GPU when started by cron, the health
  tick or a service: their PATH lacks WSL's `/usr/lib/wsl/lib`, so the free-VRAM check could
  not run `nvidia-smi` and read "unknown". The check, and the host worker's GPU check, now
  fall back to WSL's `nvidia-smi` when it is not on PATH.

## [0.3.223] - 2026-12-05

### Fixed

- The rehearsal's `worker_down` drill no longer depends on the hour it runs at. The rehearsal copy now starts with the drain's recent hourly passes on record, as the live queue has, so a reel released after the outage is judged against a known drain rhythm instead of the default hour.

## [0.3.222] - 2026-12-05

### Added

- A day reel the owner approved in a chat is recorded once, verbatim (`chat message <id> by owner at <ISO time>: "<words>"`) and bound to its render, in the same write as its queued rows: `queue add --approved-in-chat`, `journal-day --reel-approved-in-chat`, the request's `approved_in_chat`, or `day-reels record-approval --evidence`. It then posts in its slot without asking again; a line in any other form is refused and nothing is queued. Alerts and feeds name `chat` as its approval source.
- `day-reels record-approval --from-day-approval --sha256 <render> [--sha256 ...] --evidence "<the day's signed Approve>"`: the day's one Approve covers its reel. It approves every reel of that day whose queued render the day page showed; a render it did not show is not approved and raises a pushed `rerendered_after_approval` alert. `day_reel_gate.approve` accepts the day page's signed reel entry or the day's signed Approve, and nothing else.
- With no media bridge spool row, a day reel's photo post time is read from Meta (the Page's own published post that links the day; read-only `published_posts`), when the reel is processed, booked or re-slotted late. A failed read is a `photo_post_unknown` alert, never "not live"; a refused token also pauses Facebook.
- A re-render after the approval is said at render time. Each render records a digest of its plan inputs (the source video's sha256 among them). The same inputs (a re-encode) carry the approval over with both shas recorded; a content change asks for a new approval. Both record a `rerendered_after_approval` alert.
- A day-reel request can carry `photo_post_at`, the owner's word (ISO-8601 with a UTC offset, kept as UTC) on when the day's photo post went live, for a photo post published from a browser that never reaches the media bridge's spool. It is used only while the spool can be read and has no published row for the day (a spool row always wins), and the outcome line says the time was owner-stated. A time with no offset, one that is not a time, or one after now holds the reel saying why. Until now such a reel was held for ever (`day_reel_held_for_photo_post`). A reel approved after its slot is moved on the same basis: what each queued reel was booked on is recorded (`day_reel_slot_basis`), and when the spool shows no photo post the late move uses the request's `photo_post_at` (said as owner-stated) or, without one, the booking's own spool time, never before the original slot; an unreadable spool, a bad or future stated time, or a reel with no recorded booking still holds.
- `journal-day --reel-place`, `--reel-at` and `--reel-photo-post-at` write the request's `place`, `at` and `photo_post_at` (with `--reel-video` or `--reel-video-id`); `day_reels.drop_local_request` takes the same three.
- Each `dispatch-queue --apply` pass writes `dispatch_heartbeat.json` next to the queue (`gms.dispatch_heartbeat/v1`: start, end, exit code, version), and `gomoveshift queue heartbeat [--json]` shows it with its age (exit 1 when stale). Other watchers, such as the workspaces side, read the same file.
- `health check` rule 23 raises `dispatch_stalled` when the heartbeat is older than 90 minutes, or was never written, while a post is due within six hours: a stopped drain cron is now seen before the slot it would miss.
- A due delivery still failing after three passes raises a `delivery_retry_stuck` incident, resolved once it posts.
- `health check` rule 24 raises `first_comment_failing` for a public post whose first comment has failed and is still not posted two hours after the post went public. Before, a comment that kept failing only printed a count in the cron log.
- `health check` rule 25 raises `day_reel_hour_split` before the slot when a queued day reel's YouTube Short has its hour held by another Short already uploaded or published there, so the drain would post it an hour or more after the Facebook and Instagram reels.
- journal-day orders a day's photos by EXIF capture time with its UTC offset, falling back to the file's time and then the folder order, and records which was used for each photo.
- A day whose notes name no place and whose photos have no GPS still posts: every photo is labelled with the journey's base county for that day (`trip.base_regions`, a list of `{from_day, to_day, region}` in the journey's own file, falling back to `trip.base_region`), and the preview opens with "Places: county only (no GPS, no places in notes)".
- journal-day places every photo with no GPS at all (capture-time order under the places the notes name, plus the county), and refines that only with real GPS: the originals' own EXIF first, else a `gps-sidecar.json` of Google Photos map pins; (0, 0) and fixes outside `--gps-bounds` are missing. Each photo's GPS and its source go in `gps.json`.
- journal-day says before the Approve, on the review page and the phone's `review.json`, "no GPS for N photo(s): time order and county used" and "not the original" for a copy with no EXIF GPS and no camera make or model.
- journal-day records every photo by sha256 in `picks.json`, picked or not, with the rule behind it, so the originals can be deleted after the run.
- `journal-day --reel-stills` plans the photo reel before the Approve and writes `reel-plan.json` (stills by sha256, order, focus, the move chosen per photo, seconds, quote) beside the developed stills it keeps; `day-reels` renders that plan and nothing else.
- Missed-slot alerts for every kind of queued item: each `dispatch-queue` pass records one `slot_missed` alert per item per slot that is not out 5 minutes after its slot (or that the drain held at it), with its cause, journals it as a `delivery_slot_missed` incident and pushes it to the phone at once as its own push. An approved item late for a cause a retry fixes (an ordinary failure in backoff) is retried in the same pass and alerted "posted, late"; a throttle, a parked row and a live lease are never cut short. When a slot counts as missed is read from the drain's own recorded passes, never an assumed hour. `day-reels pending --json` adds each reel's `slot_at`, `hold_reason`, `slot_missed` and `approval_source`, and the day reels' live alerts.
- Photo posts get their story too: the Instagram photo and carousel delivery, the Facebook photo delivery and the Facebook photo set delivery take a `story=` step (`meta_surfaces.photo_story_step`). It runs once the feed post is confirmed live, and it posts the story through the same ledger as reels, once, never twice. A story failure never changes the delivery. The post is recorded for the recurring story pass in `dispatch-queue` (its summary line is now `stories:`), which handles photo posts' stories for 24 hours the same way it handles reels: it reads them back, asks again after a failure, and alerts.
- `gomoveshift queue share-story --project P --platform facebook|instagram`: the pipeline shares one live post or reel to its story. It reads the story surface first and never doubles a story. Dry run unless `--apply`, and it honours the operator's publish hold.
- `photos.reel_plan` writes a photo reel's plan (`reel-plan.json`: the developed stills it keeps, by sha256, their order, focus, the move chosen per photo from its content, seconds and quote) and renders a reel from that plan alone, frame for frame what `photos reel` makes from the originals, so the originals can go once it is planned.
- A plan whose stills are missing or changed, or that breaks its schema, is refused naming the still, never planned again.
- `publishing/post_receipt_check.py`: the proof receipt's read-back. Each platform's post is read back through a reader and checked: live link, post time against the slot (late or early beyond `GMS_SLOT_MISSED_MIN`, default 30 minutes, is red), caption and YouTube title against what was approved, first comment where one was asked, and the Facebook and Instagram story where the brand's surfaces ask for one (Meta's own Facebook card counts). A failed read is retried once after 30 seconds, then red with its error; a refused token is red at once and said as such. `render_summary` gives one GREEN/RED line per platform.
- `publishing/post_receipt.py`, the first part of the post-publish proof receipt: what the queue says about a posted item. Which row counts per platform, the id each platform knows the post by (YouTube's video id, an Instagram photo's media id), what was approved (the signed photo-post request, else the publish record; for YouTube the Waypost-reviewed description the adapter actually sends) and the journal day the item links. Local reads only; nothing calls a platform yet.
- `publishing/post_receipt_readers.py`: the proof receipt's read-only platform readers (Facebook and Instagram Graph, YouTube Data API) and its visual proof, an overlay check, not a platform screenshot: the frame at 3 s of the file the platform serves for the post, or of the uploaded render once its sha256 matches the publish record (YouTube serves no file; Meta omits a video's file for licensed audio), with the bottom overlay band and, once `day_reels.safe_zone` is there, the text safe box drawn on it.
- The proof receipt shows the day's spend on one line, read from the spend ledger `gomoveshift/spend.py` writes, by run id (`journal:<trip>/day-<N>`, from the item's day link): `Spend: ` and the ledger's own run summary, plus `journal_draft not counted (no line)` when the run has no draft line. With no ledger file, no day link or no line for the run it reads `Spend: not counted`. Nothing is estimated, and the spend never turns a receipt red.
- `publishing/post_receipt_store.py`: when an item's proof receipt is due (every Facebook/Instagram/YouTube row finished, 10 minutes settled, first comments and story marks done, or 6 hours whatever is outstanding; route-agnostic, by `deliveries.status` alone), where it goes (`<storage>/post_receipts/<item>.json` and `.txt`, the `post_receipts` table; one per item, never a second) and its alerts (`post_receipt_alerts`, one `receipt_red` per red platform in the `gms.queue_alerts/v1` field shape, pushed through the caller's `send`). It never changes a delivery row.
- Every `dispatch-queue --apply` pass now writes the proof receipt of each item that has finished posting, on every route (the drain, the reconciles, the already-live check, a console confirmation, the photo deliveries, and the photo post's own spool when `GMS_PHOTO_POST_QUEUE_DB` names it), and pushes each red one to the phone at once (`post_receipt_red`). The summary line adds `receipts_written`, `receipts_red` and `receipt_errors`. The step never fails the drain and never changes a delivery row. A guard test fails when a new route can publish a row the receipt does not know about.
- `gomoveshift queue receipt <item|--latest> [--json]` and `gomoveshift queue receipt-check <item> [--json] [--photo-post]` (a read-only re-check of an already-posted item; exit 1 when red).
- `gomoveshift queue alerts [--json] [--kind receipt_red]` also lists every red proof receipt of an item that has posted, in the same `gms.queue_alerts/v1` field shape, newest first with the other kinds, for 7 days. Until the proof receipt (`publishing/post_receipt_store.py`) is in the tree the kind lists nothing.
- Queue-time checks for every item the delivery queue holds (`publishing/queue_time.py`): the holds the drain would find at the slot that are already true when an item is queued (a day reel not approved, approved for another render, discarded or not on all three platforms; an unreadable slot; a bare-country place label; privacy not yet attested) are checked in the transaction that writes the rows. A hand route (`enqueue-plan`, `enqueue-asset`) refuses and queues nothing, unless `--await-approval` queues a reel still waiting for its approval; a pipeline route (`day-reels process`, the drive pipeline's auto-enqueue) queues and records a `queued_unapproved` or `queue_check_failed` alert. `enqueue_from_plan_sidecar` now writes one plan's rows and checks in one transaction.
- `gomoveshift queue add <sidecar> [--await-approval] [--apply]` queues an already-written publish plan by hand, through the queue-time check (dry run unless `--apply`); `queue alerts [--json] [--kind K]` lists the live queue alerts (`gms.queue_alerts/v1`); `queue check --dry-run [--json]` runs every queue-time check against every open item in the real queue, read-only (`gms.queue_check/v1`).
- The drills (`publishing/rehearsal/drills.py`): 18 faults injected into a rehearsal (approval missing or wrong, a red receipt, text refused, the photo post or the public day missing, the site down, the drain stopped, a stale install, Meta and YouTube errors, an Instagram upload loop, failing first comments, a missing story, YouTube's slot hour taken) and 7 unit drills, each judged recovered or told before the slot. The photo-placement and email-approval drills are pending their code.
- The rehearsal's platform fakes (`publishing/rehearsal/fakes.py`): recording stand-ins for the Graph API (Facebook and Instagram reels, stories and comments), YouTube and the site, answered at the last network call, each able to inject a fault a drill names. Nothing calls them outside a rehearsal.
- The rehearsal itself (`publishing/rehearsal/run.py`): one day reel through the hourly day-reels, drain and health passes at a simulated clock, the approval, the slot, the stories and first comments, and one more pass to prove nothing posts twice, with a report of each step, what each platform would have received and every alert.
- The rehearsal's sandbox (`publishing/rehearsal/sandbox.py`) and synthetic day (`fixture.py`): a data root that is, holds or links to the live queue, spool or data home is refused; inside, every write outside the copy, every outbound connection and every live credential read is refused and listed, and the clock is simulated.
- `gomoveshift rehearse` runs one day reel end to end on a copy of the posting machine's data at a simulated clock, with only the last network call faked: nothing is posted, uploaded or deleted. It refuses the live queue and reports each step, what each platform would have received and every alert.
- `gomoveshift drill <name>|--all` runs the drills on the same copy, each on its own copy, and reports the fault, the expected and actual result and the alert text; drills whose code has not landed are listed as pending. `docs/rehearsal.md` is the runbook for the posting computer.
- Spend ledger: every model call (journal-day's text draft on either backend, each retry included, and every photo-caption call) writes its run ID, step, model, input and output tokens and reported cost to `<seo.storage_path>/ledger/spend.jsonl`, the file the proof receipt reads. Journal-day's run ID is the journal day's own name (`journal:<trip>/day-<N>`), and a day built with `--ai none` records a measured zero that is not a model call, so its `calls` total stays 0 and a gate can tell a cleaned day from one built without the model. `gomoveshift spend --run/--day/--month` prints the totals; a step that can't be measured shows as "not counted", never a guess.

### Changed

- A day reel whose journal day is not public (or can't be read) is now queued, not held before render, with a `day_not_public` alert recorded at once on every queue route (`day-reels process`, `enqueue-plan`, `enqueue-asset`, `queue add`); it is pushed once the reel is approved. The drain still holds it until the day is public. A refused platform token on that read is re-raised for the pass to pause, never read as "not public".
- No push destination is never silent: `gomoveshift doctor` fails `notify_destination`, `queue alerts` and `day-reels pending` add `push` (`configured`, `problem`) and a `..._NOT_PUSHED` text line, and a `dispatch-queue` pass with alerts it could not push says so on its error lines. A late re-slot whose Meta read is refused for its token pauses Facebook.
- A day reel renders and queues as soon as its inputs exist, before its day's photo post is live; only its slot waits (slot basis `awaiting_photo_post`, a placeholder time the gate holds, no missed-slot alarm, no slot other reels must skip). Each `dispatch-queue` pass books it once the photo post's time is known: from the media bridge spool, then the owner-stated `photo_post_at`, never before the request's own `at`. A time that can't be read is never guessed: a `photo_post_unknown` alert, pushed at once; still not live a day on, a `photo_post_waiting` alert, pushed. `day-reels pending --json` adds `slot_waits_for_photo_post`.
- A photo reel's place line is checked against its stills' GPS from the plan (a town within 0.5 km of any still, else the county of the first fix), and the outcome line says how many fixes were Google Photos map pins.
- journal-day hands a photo reel given no `--reel-place` the day's county as its place line, the journey's base county when the notes name no place and no photo has GPS.
- `journal-day --keep-photos` uses every photo in the folder in file-name order, with no re-pick, re-sort or look-alike drop; each photo's place still comes from its own time. Without the flag nothing changes.
- `journal-day --reel-only --reel-stills … --apply` hands over only the day's photo reel, for the day an earlier `--apply` saved from that folder: no model call, no website save, no captions. A reel already handed over for the day is left as it is.
- A day reel whose clip has no GPS fix (a `photos reel` render) now shows a requested place when the geocoder has it as a county or a broader area inside a country (state, province, region), said on the outcome line. A town, townland, bare country, or a name the geocoder can't place still needs a fix and shows nothing.
- journal-day takes GPS only from Google Photos full-original downloads (`--gps-originals`); coordinates in an email attachment or a Drive or Media Bridge upload are ignored and said so.
- A day reel released after its slot plus the 5-minute grace, for any cause (approved late, a drain that did not run, a failure at the slot), is moved to its next valid slot with a `reslotted_late` alert naming how late it was and why, never posted late; the grace is the missed-slot alarm's own constant. Due day reels take their platform's turn before any backlog Short in a pass, and YouTube's one-Short-an-hour rule no longer moves a day reel's YouTube row alone. The console's missed-slot check now speaks only for a stopped drain, once per item, records its push so the drain does not push the same slot again, and no longer skips a paused platform's row (the pause is its cause). `queue alerts --kind` takes `reslotted_late`.
- A story the pipeline posted is read back on the surface. One that is not there 30 minutes later is one `META STORY FAILED` alert.
- A story request that made nothing is asked once more right away. If it fails again, or is refused for good (for example, a Facebook video story over 60 s), that is one `META STORY FAILED` alert. One that may pass is asked again on the next story pass.
- A story step that raises is asked again on the next story pass, and a second failure in a row is one `META STORY FAILED` alert. One alert each also goes out for an Instagram story container that never finishes, and for a lost request answer whose story never reads back. Neither is sent again.
- `queue recover-terminal`, `queue restore-cancelled` and the dispatch pass's slot refill run the queue-time check on the row they insert, in the same transaction: a hand recovery of an unapproved day reel is refused; the refill records an alert. `tests/test_queue_time_guard.py` fails on any new route that writes a delivery row around the check.
- Every request to the GoMoveShift site goes through `gomoveshift/site_http.py`, which names the agent the site accepts (it answers HTTP 403 to Python's default agents): day reels, `journal-day`'s journal API and trip list, and the photo URL checks. A test fails when product code opens a URL with urllib anywhere else, outside a short allowlist of modules that never touch the site.
- Photo captions: `claude -p` now runs with `--output-format json` so the call's token usage can be recorded; the caption text is read from the reply's `result`.

### Fixed

- A cached day master is reused only when it was blurred under the same blur inputs: the `.blurred` marker now records a fingerprint of every `drive.blur_*` setting, the detector models and the mask renderer, and a master marked under other inputs (or by an older marker) is re-encoded.
- A day reel that `day-reels --apply` refuses (a failed privacy render, text that cannot be burned, location metadata left in) is now pushed to the phone on that run, and one held before queueing (no journal link, the day not public, the photo post not live, privacy models unverified) once the hold has lasted two hours. Before, a refusal only printed a cron-log line and a hold raised an incident after 24 hours, so a reel could miss its slot with no one told. Each is pushed once, retried until delivered.
- The first hourly drain pass after a slot (cron at `:05`) no longer reports the reel it posts as a missed slot; a pass after the slot that did not take it, or a first pass hours late, still does.
- `health check` rule 17 no longer raises `queued_short_stages_gone` for a queued YouTube row the final-text review passes, such as every day reel, which `dispatch-queue` never re-measures.
- An Instagram container whose resumable upload broke off is dropped and the row goes back to the queue for a fresh container on the next pass, instead of being polled until it expired a day later. Each container is recorded when created and marked when its upload completes; only one recorded as never uploaded is dropped, so a container still processing (or created before the record existed) is polled as before and never uploaded twice.
- A photo reel whose plan is missing, changed, or does not match its stills is refused with a health incident instead of being planned again after the Approve.
- Reels: the place line has a readable floor and never shrinks under it. Every burned line must measure at least 4% of the frame's short side (43 px on a 1080x1920 reel, `LINE_MIN` in `gomoveshift/reel_safe_zone.py`), checked by the filter-graph guard as well as the font-size floor. A place too long for one line is wrapped to two at a space; one too long for two lines gives way to the clip's county; a county too long as well means no place line. Each swap or drop is named on the outcome line and in the render receipt. A name is never cut. Fitted text is now measured at the whole-pixel size it is drawn at, so a wrapped line no longer comes out a pixel past the safe zone on smaller frames.
- Reels: one text rule for every burned element (opening card, flag, quote, place, site). The safe zone is one constant set in `gomoveshift/reel_safe_zone.py`, the stricter of YouTube's and Meta's published margins (x 65..888, y 288..1248 at 1080x1920) plus Meta's bottom-right icon column (21% wide, up to 40% from the bottom), so the place line and the website URL now end at x 853. Every line sits on a dark backing box and is at least 3.5% of the frame's short side; a long place name goes on two lines instead of shrinking, and one too long to read is refused when the request is read. Before any encode, the whole filter graph is checked: a drawtext or overlay outside the zone, without a backing box, too small, or with a moving position refuses the burn.
- Route Story: the portrait HUD's bottom safe margin is the same zone's (672 px of 1920, was 220).

## [0.3.221] - 2026-12-04

### Fixed

- journal-day: a failed `claude -p` cleanup call now says why (the reason is in its JSON reply, not stderr) and still records the tokens it used, or a not-counted line when there is no reply.

## [0.3.220] - 2026-12-04

### Added

- Spend ledger: every model call (journal-day's text draft on either backend, each retry included, and every photo-caption call) writes its run ID, step, model, input and output tokens and reported cost to `<seo.storage_path>/ledger/spend.jsonl`, the file the proof receipt reads. Journal-day's run ID is the journal day's own name (`journal:<trip>/day-<N>`), and a day built with `--ai none` records a measured zero that is not a model call, so its `calls` total stays 0 and a gate can tell a cleaned day from one built without the model. `gomoveshift spend --run/--day/--month` prints the totals; a step that can't be measured shows as "not counted", never a guess.
- A reel closed as already-posted or live-elsewhere now gets its Instagram story and Facebook story check, found from the live post in the account's feed. A reel closed more than the story window ago is skipped.

### Changed

- Photo captions: `claude -p` now runs with `--output-format json` so the call's token usage can be recorded; the caption text is read from the reply's `result`.
- When Meta's own Facebook story card does not appear within the grace period, the pipeline posts the Facebook story once; an existing card is never doubled.

## [0.3.219] - 2026-12-04

### Fixed

- `day_reel_gate.approve()` now checks the signed day-page receipt itself (`page_evidence`), so a caller other than `day-reels record-approval` can no longer approve a reel with free-text evidence.
- A queued day reel with no Approve now pushes "needs your Approve on the day page" with its journal day link on the first drain that sees it, and once more when its slot is two hours or less away. It uses the existing `day_reel_held` push and is marked only when delivered.
- Day reels: the place line and the website URL now sit on the bottom edge of the app safe zone (x 65..888, y 288..1248 at 1080x1920), stacked place over site, each on the same dark backing box as the quote, and the site text is as large as the place line. The title and quote were narrowed and the quote starts no higher than 15% so every burned element stays inside the zone; a box that would cross it refuses the burn before any encode.

## [0.3.218] - 2026-12-04

### Fixed

- day-reels held every reel as "no journal day link": gomoveshift.com answers HTTP 403 to urllib's default `Python-urllib/3.x` agent on both `/journal-trips.json` and `/api/journal/<trip>`. Both reads now send `User-Agent: gomoveshift-day-reels`.

## [0.3.217] - 2026-12-04

### Added

- `journal-day --apply` now hands the saved day's reviewed captions (the Facebook caption and first comment, the Instagram caption) to the media bridge: one file per day under `$GMS_DATA_HOME/journal_captions/inbox/` (`<trip>-day<N>.json`, written atomically; a later save of the same day replaces it). `gomoveshift journal-captions pending --json` prints them (schema `gms.journal_captions_pending/v1`), read-only, for the bridge to put those exact words on the day's posts before the one Approve. Until now the posts carried words built from the website entry instead.

## [0.3.216] - 2026-12-04

### Removed

- `$GMS_EMOJI_FONT`: no font is used for the flag.

### Fixed

- Day reels: the title card flag is drawn from flag pictures stored with the code (`gomoveshift/publishing/flags/`), so a host with no colour emoji font or no raqm still draws it. Since 0.3.212 the flag needed the Noto Color Emoji font on the host, and a posting machine without it held the reel. A test now fails if the flag ever reaches for a font again.

## [0.3.215] - 2026-12-04

### Added

- `photos reel` refuses a soft or undersized photo, naming it (`--allow-low-quality` renders it anyway), and prints the move, length, subject and sharpness it chose for each photo.

### Changed

- journal-day: the cleanup prompt treats the notes as free-flow dictation and rewrites them as a polished first-person entry, instead of keeping his phrasing sentence by sentence.
- `photos reel`: each photo now gets a move chosen from what is in it (a drift that lands on the subject, a push toward it, a rise from foreground to horizon, or a closing pull-back), never the same move twice running, with durations set by the move and half-second dissolves between photos. Frames are resampled at sub-pixel precision, so slow moves glide. `--focus N=X,Y` sets a photo's subject by hand. The default base length per photo is 3.5 s.

## [0.3.214] - 2026-12-04

### Fixed

- Burned text with an apostrophe, a backslash or a `%` now shows exactly as written. The
  drawtext escaper escaped one level where FFmpeg reads the text three times, so a day
  reel quote like "There's hope with the sea." broke the filter and burned the filter's
  own options across the top of the frame, and `100%` or `A\B` burned wrongly. This
  covers day reel title cards and quotes, Shorts location text and long-form on-screen
  text, which share the one escaper.

## [0.3.213] - 2026-12-04

### Added

- `journal-day --reel-quote`: the reel's one-line quote goes into the day-reel
  request (with `--reel-video` or `--reel-video-id`) instead of being added by
  hand, and a quote `day-reels` would refuse is an error before anything is queued.

## [0.3.212] - 2026-12-04

### Added

- `journal-day --apply` saves the day as a draft by default, so the day's one Approve on the phone makes it public and then posts the photos; the output says the photo post and any reel wait for that Approve. Whether the site has drafts is its own answer (a `draft` field on the save), never a host name: a site without drafts saves the day public and the output says so in one `WARNING:` line (exit 0). `--public` saves it public at once.

- `health check` rule 21 (`brand_time_zone_missing`) and rule 22 (`reel_flag_cannot_render`): a brand with no readable time zone, or a host that cannot draw a day reel's flag (it names what is missing), is an incident pushed the first tick it is seen, instead of posts silently stopping. Rule 22 runs its probe in the interpreter that draws reels (the code root's `.venv`) and records which one it checked.
- `publishing/meta_surfaces.py`: each photo post and reel lands exactly once on each Meta surface. Per content type, `brand.yaml` `surfaces:` says which the pipeline posts (`pipeline`) and which Meta makes itself (`auto`). Default: a photo post's four by the pipeline; a reel's Facebook story is Facebook's own card, never posted, checked through `/{page}/stories`: one is `auto_verified`; none or several after 15 minutes is a `META STORY CHECK` push; no read in 12 hours is `auto, unverified`. A pipeline story goes out only after its feed post is live, after the recorded mark and the surface itself are checked at reserve and at claim; a lost answer is never resent. A "Crossposted" feed copy or an auto-shared story is one `META AUTO-SHARE` push; nothing is deleted. Wired to the drain in a follow-up.
- `dispatch-queue --apply` now runs each published day reel through `meta_surfaces` after the first comments: the Instagram story is posted once (`publishing/meta_story_clients.py`, the Graph story clients), and Facebook's own reel story card is checked to appear exactly once. The operator hold stops it; a failure is said in the drain output and never fails the drain. A `META AUTO-SHARE` or `META STORY CHECK` line is also a phone push.

### Changed

- A day reel posts only after the owner approves that render on the day page: Approve sends it to Facebook, Instagram and YouTube together; Discard cancels all three. Until then every due row is held, said in the journal and pushed to the phone once per reason.
- A day reel is never posted to fewer than all three platforms: a reel missing a platform's row, or with one cancelled or failed before any went out, is held.
- A day reel already live on a platform (posted by hand or another route) is found before the upload, each platform on its own, and closed with that post's link instead of posted again; a read that fails holds it, and a refused token on that read also pauses the platform. `day-reels already-posted` records one by hand.
- A day reel's journal day is checked public again at the moment it goes out.
- A Meta rate limit (codes 4, 17, 32, 613, and Instagram's publishing limit) is a throttle: no attempt charged, 15 minutes' wait, and Facebook and Instagram both stop for the rest of the pass.
- A day reel approved after its slot is not posted at once: at approval, or when the drain reaches it, it moves to the next free brand slot at least 3 h after its day's photo post, in the brand calendar's zone. The new slot shows on the day page and is journaled and pushed once; if no slot can be found it is held.
- Two day reels never share a slot: queuing and moving both skip a slot another day reel holds.
- The place burned on a day reel is checked against the clip's GPS with the Shorts' rule; a place not at the clip, a bare country or no place at all shows the clip's county.
- Every day reel opens with its Day N card: `title_card: false` and a journal link without `#day-N` are refused, and custom card words must name the day.
- A day reel with no country gets no flag, never the Irish one.
- A day reel's Instagram caption carries "Full story at the link in our bio."; over 2200 characters the body is cut, never that line or the hashtags. Facebook and YouTube get the same words without that line.
- A day reel request no longer needs `platforms` (ignored if present): every reel goes to Facebook, Instagram and YouTube.
- A day reel is booked about 3 hours after its day's photo post went live, at the first brand shorts hour after that (`seo.cadence`, its own time zone), never "now"; it waits, held with a reason and a health incident after a day, while that post is not live or its time can't be read (`GMS_PHOTO_POST_QUEUE_DB`). A Drive request's `at` is only the earliest time.
- A day reel no longer waits behind a backlog render's GPU lock: its privacy render runs on the CPU in a child process, and the render keeps the card.
- The trusted cleanliness workflow no longer runs when a PR is marked ready or its title or body is edited; only a new or changed head (or a reopen) runs it.

### Fixed

- Every schedule, report and page uses the brand's configured time zone (`seo: cadence: timezone:` in `brand.yaml`): the slot store mirror, the Facebook plays series, the evidence export, the console's queue days, Schedule and Status pages, the phone push and the publish plan no longer carry a fixed New York zone. A guard test fails on any fixed zone in package or tool code. `schedule_constants.EST`/`BRAND_TZ` read that zone at each use, so a running process follows a `brand.yaml` edit without a restart.
- A day reel waits while its journal day is not public on the site (a draft day waiting for its Approve, or one the site can't be read for), so its `#day-N` link never goes out before the page.
- The operator hold also stops the `publishAt` writes on private scheduled long-forms (Phase D's read-back, health rule 18 and a replace's advance): a held one is left as it is and reported held.
- `health publish`, and the hourly tick's publish retry, now refuse a drive under an operator `no-auto-resume` hold, as `health heal` already does. Galley Head's two long-forms landed on YouTube with no receipt (#752), and the retry would have uploaded them again as soon as its re-audit passed. The hold now keeps it where it is until the receipts are recorded.
- A day reel's flag comes from its country (any country with a two-letter code), drawn from the colour emoji font; no country still means no flag, and a flag that can't be drawn holds the reel with the reason instead of burning a wrong one.
- A brand with no `seo: cadence: timezone:` is refused when shorts slots are seeded or read, instead of silently using New York.
- An Instagram caption over 2200 characters keeps its trailing hashtags and the bio line; only the body is cut.
- Facebook photo and Instagram errors carry Meta's HTTP status and error code (and subcode) in the raised error and the delivery's recorded error.
- The operator hold also stops changes to posts already live: first comments and their stale-comment corrections, Facebook caption edits, YouTube title syncs (`tools/retitle_apply.py`) and library hygiene. A guard test fails when a new live-edit call skips it.
- A website commit kept local by the hold is pushed by the next `publish-journal --auto-push` run once the hold clears, even a run with nothing new to write.
- A hold met inside the YouTube adapter is counted as a hold: the row stays queued, with no attempt or failure charged.
- An operator hold now stops every publish path, not only `health heal` and `health backlog`: the social queue drain (every platform), every YouTube insert, Phase D's long-form upload, the website push and day reels all ask one check (`gomoveshift/operator_hold.py`). `no-auto-resume` beside a drive's recipe holds that drive; `publish-hold` in the GMS config home holds everything. A guard test fails when a new publish path skips it.
- `health check` raises a hung job at once: a job jobwatch marks `stalled` is a `job_stalled` incident, pushed the tick it is seen (it was shown only on the digest and board).
- `health check` raises an operator hold left on for over 12 hours (`operator_hold_stale`); a held drive was a note only.
- Rule 14 (`install_deferred`) also reads the `.venv` the services actually run (launches still use the published `.venvs/current`), and alarms 30 minutes after the pin landed instead of 6 hours after a check first saw it.

## [0.3.211] - 2026-12-03

### Fixed

- The day reel quote is readable on any background: drawn no smaller than 0.05 of the frame's short
  side (a quote that cannot fit is refused, never shrunk), wrapped within 0.68 of the width, on a
  translucent black box whose opacity (0.45 to 0.85) is chosen from the measured brightness of the
  video under the quote so white text reaches a 4.5:1 contrast, with outline and shadow scaled to
  the frame. If the cap cannot reach 4.5:1 the render fails.
- The day reel quote is placed from the footage, not at a fixed height: the render scans the quote's
  window for scene detail (Sobel edges, busiest row of each candidate box, worst frame) over every
  position inside the platform safe zone and takes the quietest, the higher on a tie. It never
  covers the mountains, horizon or surf; if no position is quiet enough the render fails with
  "quote would cover the scene". Contrast and scrim opacity are then measured at the chosen spot.

## [0.3.210] - 2026-12-03

### Added

- A day reel request can name a `"quote"`: a short line faded in after the title card, centred where
  the card's flag was, small and clear of every platform's buttons, top bars and captions.

## [0.3.209] - 2026-12-03

### Added

- Journal day: `Day N post picks/review.json` carries the word diff, warnings, suggested facts, photo descriptions and the day's place for the phone journal's Load from Drive.
- `health check` rule 18 (`lf_slot_not_scheduled`): every booked long-form slot in the next 28 days is checked on YouTube each hour with the same test. A missing or wrong `publishAt` is set in place; a video that cannot go out at its slot, one YouTube is still processing 72 h before its slot, one still not public an hour after its slot, or a claim with no upload within 72 h of its slot files one incident and pushes once.

### Fixed

- Journal day: "4 foot pedals" (and other "foot" compounds such as foot path or foot bridge) no longer counts as a length, so it no longer blocks a day for lacking metres.
- Journal day: the word diff now marks a word whose spelling, capital or punctuation changed, so every edit to the notes shows.
- A long-form upload counts as done only once YouTube shows it private and scheduled for its slot. Phase D reads every long-form upload back (regular LFs and superlong parts) before booking it: a missing or wrong `publishAt` is set and read again, a slot the upload overran moves to the next free one, and a video that is gone, rejected, failed processing or already public stops the run with `LF_SCHEDULE_UNVERIFIED` and is not booked. A pending LF with no slot in the drive schedule is refused before `videos.insert` (`LF_NO_SLOT`).
- A YouTube upload whose last chunk will not stop is no longer given up while YouTube holds the whole file. The uploader asks the upload session for its result on a fresh connection for up to 15 minutes and keeps the video when YouTube answers with it; a session missing bytes still fails as before (#764).

## [0.3.208] - 2026-12-03

### Fixed

- A large 4K reel's Facebook upload no longer times out on slow sends and starts again from byte 0. Each 16 KB block now gets a minute to go out instead of the 10 s connect bound ("The write operation timed out": one reel took 109 hourly drains, and the Day 17 reel failed three on 2026-12-02). When a send still breaks off, the upload reads how many bytes Facebook holds and carries on from there, up to five times, as long as each try gains bytes. An unreadable or impossible byte count fails the upload as before. (#758)
- A Facebook reel that still reads "processing" right after finish is read again, up to six times 20 s apart, before it is left to the next hourly drain. Seven reels between 2026-11-27 and 2026-12-02 read "processing" once and so waited an hour to be marked published, with their first comment held back as long. A failed or missing reel is not read again.
- `health heal --recipe <resume.json>` now resumes from the recipe it names. A drive first registered from another stage root kept that old path, so Galley Head's resume ran the `~/.cache` recipe without the `--shorts-target 7` the C: recipe carried (2026-12-02). The row keeps its attempt history.
- A drive no longer deletes a day's master (`day_<date>_master.mp4`) when the day finishes. The master is the only source for re-cut Shorts (a new Shorts count, a corrected place label) until every output is published; Galley Head's 74 GB master was deleted right after its day finished, so its 14-Short re-run needed a multi-hour re-encode. The master now goes only when the whole stage folder is released after the upload receipt and the social queue show everything published. `--keep-masters` is still accepted for saved recipes and changes nothing. A test fails if any code deletes a day master again.

## [0.3.207] - 2026-12-02

### Added

- A day-reel request can name the place its reel shows (`"place"`, one line of at most 40 characters). It is burned for the whole reel one line above the site line, sharing its right edge (a long name is drawn smaller to fit), and recorded in the render evidence. No place line unless the request names one.

### Changed

- A day reel's first comment on Facebook and YouTube now reads "Day N in full: <journal day link>" when the link names a day; a link without a day anchor stays bare.

### Fixed

- A long-form title dated to tell it from another drive's video of the same place no longer fails its own final-text review on the month word. The reviewed title is the assembled one, where the date sits before " in 4K" (and before any "(Part k of K)"), so the 0.3.203 check for a title that ends in the date never matched: Old Head Courtmacsherry, "County Cork, Ireland (Sep 19, 2025) in 4K", still refused `name_unbacked:title:sep` on 0.3.206. Another day's month still refuses.
- A resume with a new `--shorts-target` kept the Shorts a day had already planned: the
  flag only acts while the day plans its Shorts, and a resumed drive skips that step.
  Galley Head planned 2 Shorts under the one-per-drive cap and a resume with
  `--shorts-target 7` ended with 2 again. A finished day now records the flag it planned
  under, and a resume whose flag differs plans that day's Shorts again
  (`SHORTS-TARGET-CHANGED`), reusing the day master and the long-forms.

## [0.3.206] - 2026-12-02

### Fixed

- A day sent back to the burn on resume now burns the same Short clips again, with the same ranks, and changes only their text. Before, the Shorts step planned the day afresh under the current settings and deleted every staged Short first: Galley Head 2025-09-20, re-burned for one `--short-county` change, went from its 14 approved Shorts to 2 under the one-Short-per-drive brand cap added after it burned. The resume copies each re-burn day's windows from its Shorts audit sidecar into the drive state, so a crash during the re-burn keeps them. A day sent back because `--shorts-target` changed, or run with an explicit `--shorts-target` other than a long-form's burned count, still plans anew. (The 0.3.204 note said unchanged Shorts were reused; they were planned again.)

## [0.3.205] - 2026-12-02

### Fixed

- `queue attest-bracket-place --apply` refused with `[Errno 1] Operation not permitted` on
  the output drive and wrote nothing. That drive is a drvfs mount where every file shows the
  pipeline user as owner, and the `.pre-attest` backup used `copy2`, which also copies the
  file's mode and times, which only the owner may do. The backup now copies the contents only.

## [0.3.204] - 2026-12-02

### Fixed

- A resume that adds a Short to `--short-county` (or takes one off) now burns that day's Shorts again. Before, a checkpointed Phase B+C never reached the Shorts render, so the resume re-ran only the metadata step and the Short kept its old burned place name (Galley Head Short 6, "Owenahincha"). The Shorts audit sidecar records `county_only` per Short, and the resume marks only the changed day for a re-burn; its long-forms and unchanged Shorts are reused by their burned-text fingerprints.

## [0.3.203] - 2026-12-02

### Fixed

- `queue attest-bracket-place` refused the very drive it was written for. The Clonakilty
  LF sidecar already held the "Ireland" bracket a `--bracket-gpx` render wrote over the same
  two fixes, and any different valid bracket refused. The person's word now replaces that
  unattested country record when its two fixes match by place and time (the day tracks were
  renamed since). A bracket over other fixes, another country, or any other level still
  refuses, and the old file is kept as `.pre-attest`.
- A drive titled with the date `_cross_drive_dated` adds, such as "County Cork, Ireland
  (Sep 19, 2025) in 4K", was refused by its own final-text review as
  `name_unbacked:title:sep`: the month word counted as a place nothing backs. The month is
  now accepted when the title ends in exactly the suffix the LF's own recording date makes,
  at review and again at upload. Another day's month, a full month name, or any other
  unbacked word still refuses, and Shorts keep their own stamp check.

## [0.3.202] - 2026-12-01

### Added

- `gomoveshift queue attest-bracket-place --sidecar PLAN --before-gpx A --after-gpx B --authorized-by TEXT --statement TEXT [--lf N] [--apply]` records a person's word for a GPS-less drive's bracket gap. The bracket is still computed from the two GPX files by the geocoder; the word only lets a county or state stand when the gap is past its 36 h cap, up to 72 h. It writes the record into the plan and its LF sidecars (each original kept as `<name>.pre-attest`); `queue sync-bracket-short-text` then rebuilds the Shorts' text.
- `gomoveshift queue restore-cancelled --id N --authorized-by TEXT [--sidecar-dir DIR] [--apply]` puts one cancelled, never-uploaded YouTube Short back at its own slot. It refuses unless the slot is at least an hour away, no other YouTube row holds that hour, and the Short now passes the pre-upload place check.

### Changed

- A county bracket with no state (such as "County Cork, Ireland") now titles a Short "County Cork"; the full label stays in the description.

## [0.3.201] - 2026-12-01

### Added

- `gomoveshift drive --bracket-dated-country` (only beside `--bracket-gpx`) titles a GPS-less drive whose bracket fixes agree only on the country with the country and the recording date, such as "Ireland (Sep 16, 2025) in 4K", instead of refusing it. It needs exactly one footage date; without the flag a bare-country agreement is still refused. A resume keeps it (`gomoveshift drive --from-recipe <project> --bracket-dated-country`), and a `drive_backlog.yaml` row can set `bracket_dated_country: true`.
- `gomoveshift catalog-retire-title --video-id ID --authorized-by TEXT [--apply]` retires the titles of a video YouTube proves gone (the id was checked by id and is not returned), so its title no longer blocks reuse. A dry run prints what it would record; `--apply` appends one `video_gone` event to the published-titles ledger. A still-live or unchecked id is refused.
- `gomoveshift queue check-place-labels` lists the queued posts that check would hold, and why, without changing anything.

### Fixed

- A queued Short whose title or on-screen label names a town the clip never reaches (a townland off the road, a same-name beach, the parent drive's destination) is now held right before upload. The gate reruns the render's 0.5 km place rule from the clip's own GPS; a Short with no GPS must carry its county or a dated label.

## [0.3.200] - 2026-12-01

### Fixed

- Shorts queued before the place-name gates still carried their old labels, such as
  "Sep 19, 1st stretch: 38 seconds, Ireland", and nothing re-read them before upload.
  The queue drain now re-checks every due row's title, place labels and bracket label
  just before it uploads, on every platform, and holds a row that names only a country:
  no upload, no attempt charged, one `delivery_place_label_hold` incident. The row posts
  once its text is fixed or it is cancelled.

## [0.3.199] - 2026-12-01

### Fixed

- `journal-day` no longer stops on a recap day whose notes name no place. With a gazetteer it takes the county from where the day's photos were taken, adds one `#County` tag per county, and uses those counties as the place line (`Ireland` when no photo GPS matches). The review page says where each came from.
- A Short's on-screen place now names only a town the clip is actually at (within 0.5 km of its own GPS, down from 2 km). A townland, locality or farm name never counts, and a town that shares its name with a nearby beach, head, bay or island is used only when the clip is at that landmark. Otherwise the Short shows its county. Galley Head Short #6 showed "Owenahincha", a townland that viewers read as the beach, on a clip of an inland road.
- A title or on-screen place is never just a country such as "Ireland". A day labelled from the GPS fixes before and after it (`--bracket-gpx`) is now refused, not named after the country, when those fixes agree only on the country. Every location gate also refuses a bare country, including on days with no GPS, so the render stops before encoding or uploading.
- A YouTube row left `uploaded` (its video id recorded, the playlist step still owed) is now included in the dispatcher's daily published-video recheck. Before, only `published` rows were looked at again, and a resumed `uploaded` row skipped the lookup, so a video removed from YouTube while its row waited stayed `uploaded` and nothing reported it. Now a video missing on two lookups moves the row to `missing_remote` and opens a `youtube_video_missing` incident. It is never re-uploaded. A row whose lease is still live is skipped.
- `publishing-status --validate` now says when each `missing_remote` row was found missing. The time comes from its audit log entry, or from the row's last update when there is no log entry.
- `gomoveshift queue accept-missing --id N --authorized-by '<who, when>' --apply` records that a `missing_remote` YouTube row stays gone, so `publishing-status --validate` stops failing on a video deliberately left off the channel. It writes one audit row, never calls YouTube, and a later `recover-terminal` stays possible.

## [0.3.198] - 2026-12-01

### Added

- `gomoveshift drive --short-county DATE:RANK` makes one Short show its clip's own county instead of a town or landmark name, for a real place name viewers would misread (for example a hamlet named like a nearby beach). Resumed runs keep the choice, and only that Short is rendered again.

## [0.3.197] - 2026-12-01

### Fixed

- A drive resumed from finished files no longer fails, or publishes a duplicate Short, because an older run left a short file behind. Short files that the day's last render did not record are now skipped, and the log names each one.

## [0.3.196] - 2026-11-30

### Added

- Day reels have their sound checked and fixed: the render cuts wind rumble under 100 Hz
  and brings the reel to -14 LUFS with one gain, and names what it can't fix (uneven
  levels, sound that cuts out, clipping) on the outcome line. `gomoveshift reel-audio`
  scores clips' sound for a reel pick, best first.

### Fixed

- `docs/journal-day.md` names the right Apps Script project for the journal key's
  readable copy: **Approval App** (the live Trip journal), not Media Bridge Approval.

## [0.3.195] - 2026-11-30

### Fixed

- An Instagram reel whose upload got rupload's `ProcessingFailedError` (Meta's ~33 s processing limit) had its container thrown away, though Meta usually finishes that same container seconds later; reel 404 failed six passes running this way. The adapter now keeps the container, checks its status for up to a minute, sends the same bytes into it once more if it is still processing, and publishes it once it reads FINISHED. Only if it never finishes does the try start over on a fresh container, as before.
- A resumed drive whose finished days were recovered from disk got no disk credit for them, so the staging check demanded space for the whole trip again (Galley Head: 362 GB for 120.7 GB of footage, with the only day already done) and refused to start. The recovery marker now records the bytes of the day's staged episodes, and the check subtracts them like any other finished day.

## [0.3.194] - 2026-11-30

### Added

- Day reels open with a 3 s title card, `Day N` beside the Irish flag, on by default; a request's `title_card` (or `journal-day --reel-title`) changes the words, `false` turns it off.
- `journal-day --apply --reel-video <file>` hands a reel made on this machine to day-reels through a local inbox, so it posts to Facebook, Instagram and YouTube with the day link as the first comment, with no hand scheduling.
- `journal-secret` stores the journal API signing key once in SOPS (from the terminal or `--from-file`, which deletes the file after); `journal-day --apply` reads it from there when `GMS_JOURNAL_SECRET` is unset.
- The used-photo ledger remembers each handed-over reel's frames, and a reel made mostly of clips already posted is refused.

### Changed

- The enforcement maintenance approval is asked once per change. Marking a PR ready, editing its title or reopening it no longer asks again when a reviewer already approved that exact head; a new push still asks.
- No route can queue a reel to fewer than Facebook, Instagram and YouTube: building any reel's bundle (day-reels, `enqueue-asset`) refuses a vertical or square video of 180 s or less whose platforms leave one out, and a day reel YouTube would not take as a Short is refused instead of being queued without YouTube.

### Fixed

- A YouTube or Drive upload chunk that runs past its timeout is now stopped before the upload retries. Before, the timed-out chunk was left sending in the background, and the retry sent the same chunk again beside it on the same connection. If the chunk cannot be stopped, the upload fails instead of retrying beside it.
- YouTube and Drive uploads now send 8 MB chunks, down from 256 MB. The 60 s socket timeout bounds a chunk's whole send, so a 256 MB chunk needed about 36 Mbit/s of uplink or it timed out on every retry. An 8 MB chunk needs about 1.1 Mbit/s.
- The backlog's publish gate wrote its blur-mask rows under the code checkout (the staging mirror), not the tick's `--data-root`, so the backlog never saw them and never re-rendered Kerry-to-Cork or Old Head to Courtmacsherry. `health publish` and the backlog republish now write them into the tick's own incidents dir, where the re-render reads them.
- 200-megapixel phone photos open again. Pillow's default size guard refused them, so journal-day photo picks and the used-photo ledger skipped those originals. The package now allows up to 210 MP without a warning; anything past 420 MP is still refused.
- A passed audit whose checkpoint went stale under new code (Old Head to Courtmacsherry after 0.3.185) was refused by `health publish` on every hourly tick with "re-audit it (health heal)", but heal only re-audits drives that have a `drive_failed` row and this one had none, so nothing ever re-audited it. The refusal now files that row itself (`drive_failed:<drive>:recipe`), and the next hourly heal re-audits the drive.

## [0.3.193] - 2026-11-30

### Changed

- Every day reel is queued for Facebook, Instagram and YouTube, whatever its request lists; a request naming fewer platforms no longer narrows it (YouTube still drops out only for a render that is not a Short).

## [0.3.192] - 2026-11-30

### Changed

- The used-media ledger now also counts a second shot of an already-posted scene as used (within 16 pHash bits and 60 s of capture time, the day's own look-alike rule); `used-media add --originals` gives posted copies their camera time for backfills.

## [0.3.191] - 2026-11-30

### Changed

- The outbound-host inventory now ships in the package as `gomoveshift.egress_inventory`, so the staging service reads the same table framegrade checks instead of a hand-kept copy that fell behind and failed the 0.3.189 repin.
- A job that finds another render holding the GPU lock now runs beside it instead of waiting for
  the whole card: it takes a share slot (`gpu.lock.share-N`, `GMS_GPU_SHARE_SLOTS`, default 1)
  when nvidia-smi reports at least `GMS_GPU_SHARE_MIN_FREE_MIB` (default 3072) MiB free. The
  render keeps its lock and gets the whole card back when the sharer finishes. A foreign holder
  (local inference) is never shared, and with no slot or too little VRAM the job queues as
  before. `status` lists the sharers under `machine.gpu.sharing`.

### Fixed

- Instagram: when every upload try in a pass fails with Meta's `ProcessingFailedError` (Meta's own processing timing out at ~33 s, not a fault in the file), the delivery is retried on a later pass on fresh containers instead of failing for good. The row lets go of its abandoned container first, so the next pass never resumes one stuck `IN_PROGRESS`. The upload error no longer claims the container "has no bytes".

## [0.3.190] - 2026-11-30

### Added

- Used-photo ledger: `gomoveshift journal-day` now leaves out any photo already used in another post and records the day's picks, matched by pHash so a posted 2048 px copy still matches its camera original. `gomoveshift used-media add|check|forget|list` backfills posted folders, checks a folder before a recap, and drops a use that never went out.

## [0.3.189] - 2026-11-30

### Fixed

- The hourly backlog now publishes, heals and holds a drive from its newest `resume.json` under the stages root or the cache home. Before, a re-run staged inside WSL with `GMS_INTERMEDIATE_DIR` because C: was short was invisible to it, and the publish retry refused the old `/mnt/c` copy as stale (issue 697). A refusal now names every root it searched.
- The cleanliness check's maintenance test now compares a PR against its merge base, so a PR that is only behind a `tools/` or `ci/` change on main no longer waits on an enforcement approval it never asked for.
- A run that uploads nothing to YouTube (for example an audit-only re-measure with `--skip-upload --no-youtube-upload`) is no longer stopped in Phase B/C or Phase D because its long-form title exactly matches the same drive's own live video. No duplicate can reach the channel, so the title is kept. A run that does upload, an unknown owner, or another drive's video is handled as before.

## [0.3.188] - 2026-11-30

### Added

- `FacebookPhotoSetDelivery`: one Facebook Page post with 2 to 10 approved photos (a journal day's gallery). Photos upload unpublished, then one `{page}/feed` write attaches them; every write is checkpointed first and a lost answer holds the delivery instead of posting again. New client calls `create_feed_post` and `read_feed_post`. Unwired: the media bridge injects it. See `docs/facebook-page-photo-set-delivery.md`.
- `gomoveshift journal-day`: builds a journal day from a photos folder and the owner's notes. Free steps rank the photos (sharpness, exposure, colour), drop look-alikes and match GPS to the places the notes name; one Claude Haiku call (`--ai claude-cli`, the default, on the machine's Claude plan; `--ai api`; or `--ai none`) tidies the notes and places the photos; deterministic checks refuse added numbers or names, a missing unit or a face photo. Writes the "Day N post picks" folder, captions, a review page and an optional day-reel request for Facebook, Instagram and YouTube. Dry run by default; `--apply` saves the day to the website through the signed journal API. See `docs/journal-day.md`.

### Fixed

- A project's stages are kept while a queued YouTube Short of it may still need a route re-measure (its route record has no `bins`, or its sidecar cannot be read): the expired owner-record release listing skips that root, and `gomoveshift cleanup` keeps its `gps_points_<date>.json` / `shorts_ost_audit_<date>.json` and never removes it as abandoned. An unreadable queue releases nothing. Before, Early Clonakilty's queued Shorts lost those files on 2026-11-22 and were refused at every tick with no alert.
- `health check` rule 17 files one `queued_short_stages_gone` incident per project whose queued Short needs a re-measure while those files are already gone, saying to re-render the footage audit-only into a separate stage root, since a supersede refuses once uploads exist.
- Waypost is pinned to waypost#120's merge (48e116f). A final text naming a coastal Irish county and its country ("County Cork, Ireland") now passes when the county's boundary proof holds, instead of being refused as `boundary_proof_invalid`. This was holding Galley Head's publish.
- The Windows release build no longer refuses `gomoveshift/tracking/data/facebook_caption_edits.json`, the public reel id list the app reads, which had failed every release since at least v0.3.157. A test now audits the real shipped tree, and any other file in a private-looking folder is still refused.

## [0.3.187] - 2026-11-30

### Fixed

- A Facebook or Instagram reel upload that keeps making progress is no longer cut off with "The write operation timed out". The whole video went out in one write that had to finish within the 10 s connect bound, so a reel on a slower uplink failed with the error deliveries 384 (2026-11-22) and 374 (2026-11-27) recorded. The bytes now go out in 16 KB blocks, and each block gets the full bound.
- An Instagram upload that fails on every fresh container now records every try's error, not only the last one.
- `health backlog --supersede` relaunching a drive's own `failed` or `auditing` row is no longer refused "in the content ledger" when the drive's ledger entries hold no video id (Shorts placeholders a failed publish left behind). An entry with a video id still refuses, every other ledger row is still skipped, and the automatic failed-row relaunch still never takes a ledger row.
- A resumed Phase D whose long-form title exactly matches another drive's live video now gets the recording date in its title, as a fresh run does, instead of refusing every retry. The resumed run reloads the long-form recording dates with text keys, and the lookup by the long-form's number found none.

## [0.3.186] - 2026-11-27

### Fixed

- `--fresh` no longer deletes the prior run's plan, checkpoint and OST confirmations before pre-flight has accepted the run. A run that pre-flight refuses (for example for staging disk space) now leaves them in place; a run that passes still clears them before any phase reads them.

## [0.3.185] - 2026-11-27

### Fixed

- A drive resumed after a boundary-proof fix kept the route record its first run
  built, so Galley Head (2025-09-20) kept a record with no County Cork proof and its
  part 1 upload was refused nine times (`region_gaps`, `place_dropped`). Phase B+C's
  code version is now 5, so a resume rebuilds the route record and the coastal
  county proof from 0.3.182 applies. A test now refuses a boundary-proof version
  change that doesn't also bump the phase B+C version.

## [0.3.184] - 2026-11-27

### Added

- Every day reel shows `gomoveshift.com` small at the bottom right for the whole reel, clear of the Instagram and YouTube button column. It is burned in by the day reel renderer, so the Drive requests and any direct enqueue both get it. The Day 12 reels went out without it.
- Every day reel gets its journal day link as the first comment on YouTube and Facebook. The route writes it on the sidecar record (`first_comment_by_platform`), and the queue's existing comment step posts it. Instagram gets no comment, because links there are not clickable. Before, a day reel had no full drive to link, so it got no first comment at all.

### Fixed

- The privacy blur no longer blurs signs, logos and lettering that the plate
  model boxes at plate shape and size (a SPAR logo on a fuel sign, a yield sign).
  A plate now blurs only once its center sits inside a vehicle box, from the
  vehicle model at `blur_plate_vehicle_conf` (0.6) or a tracked vehicle. Set it
  to 0 to blur every plate box as before. redactcam is pinned to the commit
  that adds `plate_vehicle_conf`. Renders and cached masks made before this keep
  the old blur until they are re-rendered.

## [0.3.183] - 2026-11-27

### Fixed

- The Instagram rendition is capped at 1080x1920 and 30 fps, a master over that frame is transcoded whatever its bitrate, and a cached rendition over it is rebuilt. A 2160x3840 60 fps day reel kept its frame in the rendition (tagged H.264 level 4.1, over Meta's 1920 px width), and on 2026-11-26 and 2026-11-27 both of its Instagram posts failed: a container stuck `IN_PROGRESS`, then `ProcessingFailedError`.
- `health backlog` now re-renders a drive whose blur mask was built on another frame count than its source (`mask_frame_count_mismatch`), once per drive-day per renderer version, recorded as `rerender_requested` on the gate's incident row. A count that cannot be read (`mask_frame_count_unknown`) is still never re-rendered, and a re-render the supersede refuses leaves the tick as it was. Before, a mismatched day stood refused every tick until a person superseded it (Kerry-to-Cork, 2026-11-27, #662).

## [0.3.182] - 2026-11-27

### Fixed

- An Irish county's boundary proof measures the route's reach against every other county on the Tailte map instead of the county's own edge, which ends at the shore, so a coastal drive such as Galley Head is no longer refused as a "possible boundary crossing" into the sea. Counties on the Northern Ireland border keep the full-boundary test, because the map has no Northern Ireland polygon. A refused proof's reason is now kept in the route record's `boundary_notes`. Waypost (`seo-manager`) is pinned to 7a6f21f (waypost#119) for proof version `tiger2026-tailte2026-bounded-v3`.

## [0.3.181] - 2026-11-27

### Fixed

- `gomoveshift metrics backfill-ids` skips a published row whose project has no tracking record and goes on with the rest. On 2026-11-27 one such row (an old split drive) raised `FileNotFoundError` and ended the run, so no row after it got its id.
- A day the blur-mask gate cannot count because its master runs at another frame rate now says so. The `mask_frame_count_unknown` reason names the master's rate and the mask's (Galley Head: 29.970 fps against 59.939 fps), instead of only `container frames None`, which read the same as a master that could not be probed.
- A row parked at `needs_operator` can now be marked published from the console when a person finds the post live or posts it by hand; before, mark-published took TikTok manual rows only, so such a row could only be cancelled or retried.
- A row parked at `needs_operator` off a dead worker's lease is now counted in the drain summary's `needs_operator=<n>`; before, the interrupted-lease reconcile parked it without counting it.
- `health backlog --supersede` now re-renders a drive whose own passed audit cannot publish: a `failed` row whose publish retry is refused, or an `auditing` drive whose publish (asked as a dry run) is refused, is set aside and relaunched. A passed audit that could publish is still refused. On 2026-11-27 the blur-mask gate asked for Kerry-to-Cork and Old Head to Courtmacsherry to be re-rendered, and the supersede refused both.

## [0.3.180] - 2026-11-27

### Fixed

- The health loop (heal resume, `health publish`, `health backlog`, retry fingerprints and the install-pending check) now uses the published venv, `.venvs/current`, else `.venv`. The staging sync leaves `.venv` on the old venv while any process runs through it, so on 2026-11-27 every launch was refused as `install pending: checkout pins 0.3.177, venv has 0.3.174` although 0.3.177 was installed and published.

## [0.3.179] - 2026-11-27

### Fixed

- `health backlog --supersede <project>` is no longer refused because a different drive's passed audit has its publish refused (for example by the blur-mask frame gate). That refusal is listed under `publish_refusals` and the supersede goes on. The tick still exits 2 while the refusal stands. Without `--supersede`, such a refusal still holds the region.
- `health backlog`: a passed audit whose publish is refused no longer stops a later passed audit from being offered for publish. If none publishes, the first refusal still holds the region.

## [0.3.178] - 2026-11-27

### Fixed

- A refused Facebook Page token now pauses Facebook when the Page photo upload or its first comment, the Reel delivery's upload or reconcile read, or the read-back of a just-posted first comment meets it. Before, each held the post as an unknown outcome, or logged the refusal and went on. Held attempts stay held, and no write is repeated.
- The publish gate's blur-mask frame check can count a finished day again. The encode deletes the raw concat and the master-drop deletes the master, so a day refused every publish as `mask_frame_count_unknown` (rec0060, Kerry-to-Cork). The day's recorded episode files now stand in for the raw, summed, but only when their fingerprints match the colour cache's record.
- A master encoded at a different frame rate from the mask no longer reads as a mismatch. Old Head's half-rate master (184,421 frames) was compared with its 368,837-frame mask. Such a master is now not used as the source count, and the gate stays fail-closed.
- No two YouTube posts on one channel carry near-identical titles or descriptions. Enqueue refuses a Short whose title or sent description is near-identical to a queued or recently published row (a `near_duplicate_text_refused` incident), the YouTube adapter re-checks right before each insert, and each drain pass holds the later of two colliding queued rows at `needs_operator` with the reason. A stamped Short's reviewed description now carries its stamp, so the Shorts of one drive that name one place no longer all send "Drive through <place>", and a Short title is never one a published title says in other words.

## [0.3.177] - 2026-11-27

### Fixed

- `metrics growth-review` matches `creatorContentType` values whatever their case or underscores (`VIDEO_ON_DEMAND`, `videoOnDemand`), so long-form watch hours and Shorts views are counted. An Analytics answer with rows but no known content type now logs `PARTNER_PROGRESS_UNMAPPED` and reports the counts as unmeasured instead of 0.
- A refused token met after an upload went through now pauses the platform too: YouTube's post-upload check and playlist assign no longer log it and publish the Short unchecked, and a Facebook reel's read-back after finish pauses Facebook at once instead of a pass later. The row keeps its upload id and is reconciled, never uploaded again, once the platform is resumed.
- A host worker restart, deploy or unit change no longer kills a running render. Each job runs in its own transient unit (`gms-job-<id>`), or in its own session where systemd refuses one, under `gomoveshift.hostworker.launch`. A stopping worker signals no job, and the next worker re-adopts each running job and only watches it, never relaunching it. The worker writes `capabilities.json` so host-reconcile knows it may restart it at once.
- The worker runs two claim loops (`GMS_HOST_WORKER_LANES`, default 2): drive requests in their own lane and everything else in the other, so a short job no longer waits behind a render. The launcher now takes the GPU lock for non-drive jobs, and a busy lock still sends the request back to pending as `queued` (note 191).

## [0.3.176] - 2026-11-27

### Fixed

- The final-text review sent a region claim's `contains` as its required places only, so a region whose places were all retained under the required floor went to Waypost empty and was refused as `region_claim_malformed` (Galley Head LF 2). A region claim now lists every route place inside it, required ones first. Gaps, coverage and outside samples are unchanged, so an unproven gap still refuses.

## [0.3.175] - 2026-11-27

### Fixed

- Resuming a platform that was paused for a refused access token now sends the post that hit the refusal on the next pass, instead of 6 hours later.
- A refused Facebook, Instagram or TikTok token met while reconciling parked posts or posting first comments now pauses that platform too, instead of failing each row in turn.
- An expired TikTok refresh token no longer stops the whole `dispatch-queue` pass: TikTok pauses (and `health check` names it) while YouTube, Instagram and Facebook still drain. Any other TikTok refresh failure skips only TikTok for that pass.
- A revoked YouTube login now pauses YouTube instead of failing each queued short in turn, and so does a refused token met by the YouTube first-comment drain, YouTube's live check, the published-video recheck, the stale-comment corrections, the Facebook reel read-back, the Facebook Page photo read-back or an Instagram carousel's first item.

## [0.3.174] - 2026-11-26

### Changed

- The brand line burned into reels, Shorts and long-forms now reads "gomoveshift.com" instead of "GoMoveShift", so viewers see where to find the website, and the route-story film's mark reads "Made with gomoveshift.com". Videos already rendered keep the old text.

### Fixed

- A YouTube Short drained at or after its slot was uploaded private with a `publishAt` already in the past; it now goes up public at once (a future slot is still scheduled), and a Short still not public an hour after its go-public time opens a `youtube_not_public_after_slot` health incident.
- A YouTube retry more than two hours after a lost-response upload no longer re-uploads the Short: the channel scan looks back to the row's first submit (`first_submitted_at`, a new queue column), and never adopts a video another queue row already owns.
- YouTube quota refusals, and the channel's daily upload limit (`uploadLimitExceeded`, now recognised), no longer fail a Short after eight tries: they wait as throttled deliveries, and so does a quota refusal on the adapter's `videos.list` checks. The daily upload budget now counts by upload time on YouTube's Pacific-midnight quota day.

## [0.3.173] - 2026-11-26

### Fixed

- Moving a slot from the console now moves it in the publish plan too, so YouTube and Facebook publish at the new time. The time is stored as UTC, and a time with no zone is refused with a message saying so.
- A delivery whose slot has no zone no longer stops the whole drain pass when it is held.
- Within a platform, the drain now sends the delivery with the oldest slot first, not the one enqueued first, so a backlog after an outage goes out in slot order.
- After the queue had been down, the next drain posted every overdue Facebook and Instagram row at once. A drain pass now sends at most one delivery per platform, on every platform; the rest wait for the next pass.
- One delivery whose slot was written with no time zone, or is not a time at all, could end a whole drain pass. A zoneless slot is now read as UTC, and an unreadable one is held with an incident while the other deliveries go out.

## [0.3.172] - 2026-11-26

### Fixed

- Two YouTube Shorts next to each other by publish slot can no longer name the same place, whatever long-form or drive each came from, and the very same title twice in a row, or one title body on three Shorts in a row, is refused; enqueue and the nightly text sync both check this.
- The nightly text sync no longer refuses a Short every night for repeating a hand-titled neighbour it cannot vary, takes the next Short's place off its choices, keeps one title ledger across a plan's long-forms, and refuses a Short with no measured clip length instead of titling it "1 seconds".
- An expired or revoked Facebook, Instagram or TikTok login no longer fails every queued post one by one: the platform pauses, its posts stay queued, and `health check` raises one `platform_auth_blocked` incident naming it.
- A TikTok chunk upload that fails no longer fails the post: when TikTok provably never got the whole file, the row goes back to queued and the next try starts a fresh upload.
- A Facebook reel is no longer recorded published just because the finish call returned: it is read back first, and a reel not found, failed in processing or not yet live stays an unknown outcome for the reconcile reads.

## [0.3.171] - 2026-11-26

### Fixed

- A released fix no longer sits pinned but uninstalled while renders run back to back: `health backlog` (a new drive or a confirmed OST resume) and `health publish` now refuse, as `health heal` already did, while the service venv lacks the version the code root pins, so the staging sync's deferred install lands between renders.
- `health check` raises one `install_deferred` incident when that pinned version has still not been installed after 6 hours.
- The same footage can no longer be queued twice under two names. A day reel and the drive Short of the same clip (or two reels of two Drive files) used to both publish, because the queue only compared project, Short number and platform. Each queued row now records its video's fingerprint and, on YouTube, its title, and enqueue refuses a Short whose video or title is already queued or published, with a health incident.
- The nightly queue text sync no longer rewrites a Short title someone edited by hand in the plan. The plan now records the exact title the generator wrote, and only a title still equal to it is regenerated, whatever the edited title looks like.
- A Short queued with a title-body experiment arm the generator no longer renders is now left as stored, instead of being refused, with an incident filed, every night.
- A YouTube Short whose video later disappears from the channel no longer stays "published" unnoticed. Every dispatch run now checks a batch of published videos (each at most once a day) and moves one the channel no longer returns, after a second look, to missing with a health alert. A lost-upload recovery no longer adopts a video another queued Short already owns.

## [0.3.170] - 2026-11-26

### Fixed

- The anti-spam shared-prefix check no longer refuses a Short for sharing its opening with its own stored copy: a Short is now told apart by project and Short number, not by its place in the list, and a refusal names the other Short. Two different Shorts with the same opening are still refused.
- The nightly title sync no longer feeds a sidecar's other Shorts (ones queued under another spelling of the same file path) into the gates when that sidecar cannot be planned or written, so a Short is never checked against its own old text.
- A delivery whose retries never counted against the 8-try limit (an unknown Facebook outcome, an Instagram container still processing, unreadable media, a platform throttle) no longer retries silently for good: after 24 h it parks at `needs_operator` with its upload ids kept and raises a `delivery_needs_operator` incident.
- An upload that starts over (an expired Instagram container, a Facebook reel whose finish never ran) now gets a fresh attempt count, and an Instagram container still processing is polled again instead of spending the row's ordinary tries (delivery #391 failed for good this way).
- `health check` now raises one `social_queue_gap` incident per platform naming the first day within the next 42 days with nothing scheduled in the social queue, so a thin stretch weeks ahead alarms while there is still time to render and enqueue Shorts for it, instead of days before.
- Every replay of a drive's saved `resume.json` (`health heal`, a confirmed `health backlog` resume, `health publish`, `drive --from-recipe`) now re-resolves its input files first: a gone `--day-gpx` / `--bracket-gpx` takes the `drive_backlog.yaml` row's file and is written back into the recipe, and a gone input with no replacement (GPX, source directory, `--map-inset-bundle`, `--trail-profile`) is refused with the file named instead of launching a drive that dies in pre-flight. Before, `health publish` and `drive --from-recipe` replayed a renamed GPX as written.

## [0.3.169] - 2026-11-26

### Fixed

- A day reel whose journal day link cannot be found is no longer queued without it: it is held (no download, no render, no ledger record) until the journal day is live, and the outcome says whether the site's trip list failed to load, was malformed, has no trip on that date or has two.
- A day reel held over 24 hours for its link raises one `day_reel_held_for_link` health incident naming the request, the recording date and the cause.

## [0.3.168] - 2026-11-26

### Fixed

- A Short's place title no longer shares its first three words with a published title. The
  nightly sync gave the Virginia to Pennsylvania 20th Short the bare title "Virginia to
  Pennsylvania", the opener of the published long-forms, while its neighbours kept their
  stamped "Mar 5, Nth stretch" titles; such a Short now takes its stamped title.

## [0.3.167] - 2026-11-26

### Fixed

- Tracking: a day reel that was queued before day reels got a tracking record is no longer
  dropped from metrics. Its publish, or `metrics backfill-ids`, now writes the missing record
  instead of skipping the platform id, so it is measured and counted by the growth review.

## [0.3.166] - 2026-11-26

### Fixed

- `health backlog`: resuming a drive whose OST audit was confirmed now takes the backlog row's
  `--day-gpx` / `--bracket-gpx` file when the recipe's no longer exists, as `health heal` already
  does. A GPX rename left three Ireland drives' recipes naming gone files.
- Facebook and Instagram: a byte upload that breaks off (a write timeout) now starts over on a
  fresh upload. Facebook kept the unfinished video's id and re-read its status every hour for good;
  a retained id whose live status shows the upload never finished and publishing never began now
  starts a fresh upload too. Instagram raised the timeout raw, skipped its fresh-container retry and
  spent its attempts polling a container that never got its bytes. The Day 10 reel hit both.

## [0.3.165] - 2026-11-26

### Added

- The weekly growth review scores `source:day-reel` against `source:drive`, so day reels
  and Shorts cut from recorded drives can be compared on the same day-7 views.

### Fixed

- A day reel now gets a tracking record when it is queued, so its platform ids are stored
  when it publishes and `metrics collect` can measure it. Before, the route enqueued
  straight from its sidecar and the publish step's id registration failed for every reel.

## [0.3.164] - 2026-11-26

### Fixed

- `health backlog`: a refused publish retry of a failed drive no longer ends the tick. It is listed
  under `publish_refusals` and the tick goes on to the region's passed audits, still exiting 2.
  Kerry-to-Cork's blur-mask frame-gate refusal had kept Old Head to Courtmacsherry from publishing.
- `health heal`: a resume whose recipe names a `--day-gpx` or `--bracket-gpx` file that no longer
  exists takes the drive's backlog row's file instead, when that file exists. A GPX rename left
  Galley Head's resume pointing at a gone file, and the drive refused it with exit 2.
- A Short's YouTube title takes only the description hashtags its final-text review can back.
  Old Head Short #7 took `#Ireland` when its clip only voted `County Cork`, and the review
  refused it with `name_unbacked:short_title:ireland`.

## [0.3.163] - 2026-11-26

### Fixed

- Phase D no longer fails `shorts_per_lf SPLIT-BRAIN` on a `short_NN.mp4` that the day's render record does not list (a leftover from an earlier shorts plan that an audit-only resume never re-renders away). It is logged and ignored; a recorded short left unattributed still fails.

## [0.3.162] - 2026-11-26

### Fixed

- `gomoveshift day-reels authorize` signs in through the pipeline's own Google OAuth client (from its Drive token) instead of rclone's built-in client, whose shared quota returned `403 rateLimitExceeded` and stalled the hourly listing. The client is stored with the token and passed to rclone only through its environment.
- Day-reels listing and reading give up within a minute (`--low-level-retries 2`, `--contimeout 15s`) and report `Google is throttling Drive reads` instead of a bare timeout.

## [0.3.161] - 2026-11-25

### Fixed

- A day whose shorts are re-rendered now removes the earlier plan's `short_NN.mp4` files first. A rank the new plan dropped (or a short whose render failed) was left on disk, counted by phase_d as an unattributed short, and failed the drive with `shorts_per_lf SPLIT-BRAIN` on every retry.

## [0.3.160] - 2026-11-25

### Added

- Day reels: a YouTube Short whose request has no `journal_url` now links its live journal day (`Read the full day: https://gomoveshift.com/journeys/<trip>/#day-<n>`), looked up from the site's public trip list by the reel's recording date. A queue refusal for one request is recorded and no longer stops the requests after it.

## [0.3.159] - 2026-11-25

### Added

- `gomoveshift day-reels`: every day reel is also queued as a YouTube Short (title from the
  caption's first line, hashtags as tags, caption plus an optional `journal_url` and `#Shorts` as
  the description); a landscape reel or one over 180 s stays off YouTube. The shared render is
  now `short_01.mp4`, the name the YouTube upload guard admits.
- A 50/50 licensed-music test on Facebook and Instagram Shorts (`policy.shorts_music`): half the Shorts get a ledger-licensed track added at upload, the master stays muted, a Short with its own audio is refused, and the weekly growth review compares `music:on` and `music:off`. See docs/pipeline/188-shorts-music-test.md.

### Changed

- GoMoveShift's seed brand no longer declares `policy.shorts_music`: the owner adds music in the Meta apps from their own library, which the publishing APIs cannot attach. See docs/pipeline/188-shorts-music-test.md.

## [0.3.158] - 2026-11-25

### Added

- Owner lines: an optional `social/owner_lines.yaml` beside `titles.yaml` holds one sentence in the owner's own voice per Short (opens its Facebook and Instagram captions) and per long-form (opens its YouTube description, inside Waypost's review). See docs/pipeline/187-owner-lines.md.

### Changed

- Facebook and Instagram Short captions now end on "The long version is on our YouTube channel." once the parent long-form is public, so each Short reads as a trailer for its drive. TikTok, the YouTube description and the CSV path are unchanged. See docs/social-publishing-plan-builder.md.
- Brand policy key `shorts_per_drive` caps the Shorts planned per drive (the planner keeps its best-ranked clips) without feeding the enqueue batch gate, so several drives in one region still enqueue together. The GoMoveShift brand now plans one Short per drive. See docs/pipeline/136-brand-policy.md.

## [0.3.157] - 2026-11-25

### Added

- `gomoveshift metrics growth-review [--offline]`: a weekly, read-only review that prints how far the channel is from each YouTube Partner tier (approximate, with the 2027-02-01 threshold change), which clip lengths and places fall well below their platform's median day-7 views, and which posts failed, are stuck past their slot or went out twice on any platform. See docs/pipeline/186-growth-review.md.

### Fixed

- `gomoveshift day-reels authorize` reads the token rclone v1.60 actually prints: base64-wrapped `{"token": ...}`, not raw JSON. It sends the scope blob URL-safe and unpadded, as rclone requires.

## [0.3.156] - 2026-11-25

### Added

- `gomoveshift day-reels`: an owner's phone reel named by a request file in a private Drive
  folder is privacy-blurred with the night export's detectors and queued for Facebook and
  Instagram with its exact caption; nothing is queued unless every privacy class verified and
  the render passed. `day-reels authorize` is the one-time read-only Drive sign-in.
- `asset_plan.build_asset_sidecar(caption=...)`: one caption used verbatim as the whole
  Instagram caption and Facebook description.

## [0.3.155] - 2026-11-25

### Fixed

- A long-form whose montage held a re-encoded clip no longer fails its OST burn on A/V drift. The montage and prepend joins kept only the first piece's HEVC parameter sets, so every frame after the first re-encoded piece was undecodable while the file still reported its full length (Galley Head failed seven heals on 2026-11-25). Pieces with different parameter sets are now joined losslessly through Annex B, so every frame decodes.

## [0.3.154] - 2026-11-25

### Added

- `FacebookPagePhotoClient.post_comment` adds one approved first comment to the Page's own photo post. It reads the post's comments first and returns the Page's existing copy, so a lost answer is never posted twice.

## [0.3.153] - 2026-11-25

### Fixed

- A drive parked at the OST gate is resumed once per new installed version when its recipe asks for the system review, so a code fix can clear a parked day without a person; the `DRIVE WAITING:` line now records the version that stopped.

## [0.3.152] - 2026-11-25

### Fixed

- A day whose on-screen text changed after it passed the OST gate (including Shorts re-picked onto new moments) is now gated like a new day: a fresh `--ost-system-review` record that agrees on the exact new text, refusing nothing, passes it. Before, the stale pass blocked even a fully agreeing review, so an unattended heal parked at the gate for good. Without the opt-in, or with any refused or disagreeing claim, the day still waits for a person, and nothing from the earlier pass carries over. Applies to the per-day, front-load and Shorts gates; superlong is unchanged.

## [0.3.151] - 2026-11-24

### Fixed

- A long-form re-burn whose work-space gate is short now first removes that LF's own leftover work files (concat, montage copy, map inset, work dir) from a burn that died after its montage, which the new burn rebuilds anyway, and prices again; the old final is dropped only if that is still not enough (Courtmacsherry 2025-09-19 stopped 15.2 GB short beside 103.5 GB of them).

## [0.3.150] - 2026-11-24

### Fixed

- `validate_video` retried nothing: one 30 s ffprobe timeout on a freshly written file called it corrupt, so a finished 92-minute OST burn was discarded and re-encoded from scratch. A timeout is now retried with the same backoff as the other ffprobe calls; a non-zero ffprobe exit still fails at once, and a file whose probe times out on every attempt is still invalid.

## [0.3.149] - 2026-11-24

### Fixed

- `--replace-scheduled` review fixes: a blocked preflight or failed launcher after the renames
  puts the drive back so a retry can still plan; only a `complete` store row is replaced; the
  replacement goes up under the new render's gated title (old and new titles recorded in
  `replace_plan.json`); `--dry-run` asks Waypost and reports its refusal; the real reopen reads a
  fresh clock; a failed lookup of the old video is a distinct reason. Every replace refusal or
  partial failure, including a publish claim closed on kept receipts while a replaced LF is
  unfinished, opens a `replace_scheduled_partial` incident in `gomoveshift status --json`.
- `--replace-scheduled` second review: a failed or errored recheck of the old video never deletes
  the new one (only a provably public or too-close old abandons; an error defers, a gone old
  continues, a 404 on its delete is success); a slot that passes mid-replace leaves the new video
  private with an incident instead of sending a past `publishAt`; Phase D plan runs skip the
  Drive-manifests rule, thumbnail only scheduled or done new videos, and fail with an incident while
  a plan LF is unfinished; the new id is saved the moment it is inserted; the quota projection counts
  only plan LFs still to insert; the fallback playlist filing is idempotent.

## [0.3.148] - 2026-11-24

### Added

- `rebuild_replaced_sidecar`: a replace re-render rebuilds the shorts plan onto the new media (fresh
  fingerprint, recomputed plan hash moved on queued rows) behind the identity, privacy and mask-frame
  checks, or holds the Short with a `replace_rebuild_refused` incident in `status --json`. Not wired
  into `replace_scheduled` yet; rebuild, then relink.
- A delivery stuck on `TransientMediaError` past the backoff ceiling opens a
  `delivery_media_stalled` incident; it keeps retrying and the incident closes after it uploads.

## [0.3.147] - 2026-11-24

### Fixed

- A queued second-copy delete is never dropped silently: a Graph "gone" answer on its re-read is
  confirmed by listing the post (still listed keeps it pending); a copy that now says other text,
  or whose author is missing or not our account, is dropped with an error line.
- The comment a Meta drain just posted is read back; an author other than our own id raises a
  `first_comment_own_id_mismatch` incident and an error line, and the comment is never deleted.
  Whether Graph's `from.id` equals `page_id` / `ig_user_id` is unverified.
- `read_comment` returns the author too (`.author`), and the extra delete requires it to equal our
  own account id (`own_id()` on all three clients).

## [0.3.146] - 2026-11-24

### Fixed

- A private relink during a post queues a delete of the live comment, never an edit to empty text.
- A Graph 100/33 "gone" answer for a comment that is still there is not trusted, so an Instagram
  replace never posts beside a live dead link.
- A private relink of a published row reports a possibly live OLD comment; a posted row's note says
  to re-add the comment by hand. `id_map` rejects a non-str id or time.
- `drop_private_edit` is a compare-and-set with a retry; a failing Meta/YouTube correction pass is
  printed by `dispatch-queue`; an Instagram delete-then-post failure counts toward the attempt cap
  and keeps a `first_comment_repost_failed` incident open.
- A private-relink delete marks the row removed and leaves a `first_comment_removed` incident and
  an error line open until a new live id is recorded: once the row has text (its own, or the
  plan's) the drain unposts it and reposts, or adopts our own copy; text alone closes nothing.
- A Graph 100/33 "gone" answer is confirmed by listing the post's comments, not by `GET /{id}`;
  still listed, a failed listing or no post to list leaves the delete pending.
- A replace (Instagram, or a refused Facebook edit) records the new comment as the row's live id,
  so a later scan never deletes it as a second copy.

## [0.3.145] - 2026-11-24

### Fixed

- A viewer's comment that says our first-comment text is never marked as our posted comment and
  never edited or deleted (YouTube and Meta): the scans flag it (`ForeignCommentId`), prefer our
  own match, and the drain posts ours beside it.
- A queued delete of a stale first comment re-reads that one comment first: one that now says an
  intended text is kept, and a failed read leaves the delete pending.
- A second copy of the current text found live beside the recorded comment gets a delete (new
  column `deliveries.first_comment_live_id`); the recorded comment is never deleted.
- Only a comment positively ours (author = our channel, Page or IG user id) is ever deleted,
  edited or adopted; a comment with no author is a viewer's for every purpose (logged once).
- A queued second-copy delete re-reads its comment and runs only on one marked ours that is not the
  recorded comment; two own copies on Facebook / Instagram end as one; an old row with no
  recorded comment id reports a second copy instead of ignoring it.

## [0.3.144] - 2026-11-24

### Fixed

- `relink_replaced_lf` takes `{old: (new, new_publish_at)}` and never links a private video: an
  unposted row drops the link, a pending edit becomes a delete, and the drain re-checks the gate
  before editing or posting.
- A Meta replace never ends at zero comments: after a confirmed delete a refused post returns the
  row to unposted with the new text; a delete answered "does not exist" counts as success; a
  failing correction pass no longer stops Meta posting; a capped incident never says the drain
  will edit.

## [0.3.143] - 2026-11-24

### Added

- `relink_replaced_lf` rewrites a replaced long-form upload's old id in unposted queue first
  comments, the publish plan, the pending journal and the operator checklist.

### Fixed

- A resume now re-runs a day that was recorded complete with fewer long-forms than planned, even when Phase B/C was checkpointed: the orchestrator drops the checkpoint when a planned long-form index has no non-empty final, or when `drive_plan.json` is present but unloadable (phase_bc then rebuilds it). A Galley Head style job therefore heals on retry instead of failing Phase D with `shorts_per_lf SPLIT-BRAIN` every time. The "Phase BC incomplete" error names each failed day and its cause. A full_drive day with no supplied plan now builds a montage instead of dropping its long-form.
- A repeated identical ffmpeg stats line (frozen time and size) now counts as a stall, not progress. The montage prepend concat passes `-nostdin` and no ceiling of its own (the runner's 24 h default stands): a size-based ceiling killed a concat that was still advancing on a volume slower than the 20 MB/s floor. The silent `+faststart` moov rewrite is timed by ffmpeg's own progress: growth of its `/proc/<pid>/io` `rchar + wchar` resets the stall clock, and a rewrite whose counters stop is killed after 30 minutes; where the counters cannot be read the window is the larger of the size window and twice the run's elapsed time. The old fixed 20 MB/s floor killed a healthy rewrite of Galley LF1 (38.8 GB) on any volume under 20 MB/s, on every retry. ffmpeg 7 writing to a file prints `frame=    0 ... size=       0KiB time=N/A` before the first packet, judged by `size=`; the `frame=` fallback serves pipe and other non-seekable outputs (`size=N/A time=N/A`).
- A plan with no `plan_code_version` stamp (written before the stamp existed) now re-enters phase_bc and phase_d on resume, like any plan from other code: it cannot be shown to match the current planner or to confirm every planned long-form. The rebuild costs no encode and stamps the plan. A `drive_plan.json` that cannot be written now stops phase_bc before any encode with the cause, instead of a warning followed by re-dropping the phases on every resume. A day with no score bounds now records its cause in the "Phase BC incomplete" error.
- A healthy `+faststart` rewrite no longer ends with a false "I/O counters became unreadable" WARNING: an exited ffmpeg's unreadable counters are an exit, not a fallback, so the run logs one WARNING naming the mode; an ffmpeg whose exit waits seconds on flushing a large output (its `/proc/<pid>/stat` shows it exiting) no longer counts either, and only 3 unreadable reads in a row from a child that is not exiting take the fallback. A child that keeps reading or writing during the rewrite is bounded only by `max_timeout`.
- A second stale duplicate is queued for delete, adopting a comment never deletes it, and a relink
  during an in-flight edit stays pending for the next pass instead of being lost.
- A 404 edit still runs the row's pending deletes; `forbidden` is a re-auth when posting again (a
  refusal only for corrections); a `channels.list` scope gap is a re-auth.
- A stale first-comment correction never deletes the intended comment and touches only our own
  comments (fails closed with no own id); a current-text comment counts whoever wrote it.
- Corrections have their own counter and cap (a 403 `forbidden` counts), a 404 delete resolves, a
  404 edit reposts, and a capped one stays on the summary line (`first_comment_correction_capped=N`).
- A second replace rewrites a pending correction's text.
- A replaced first comment found live on Facebook is edited in place (`POST /{comment-id}`
  `message=`, else deleted and reposted); on Instagram, which has no comment edit, it is deleted
  and the intended text posted only once the delete is confirmed, never two comments and never a
  post before the delete. Both run at the start of the next Meta drain.
- The Graph scan reads every bounded page when a replaced text exists, prefers the new comment
  and reports a replaced one live beside it for deletion, never the new one.
- `relink_replaced_lf`: the lease pre-check uses the process clock, and a failing other-project
  report is recorded, not raised. Public `post_first_comment` raises for a replaced text.
- A first comment found live with a replaced text is counted (`stale`, `first_comment_stale=N`
  on the summary line), filed as a `first_comment_stale` health incident (`gomoveshift status
  --json`) and, on YouTube, corrected in place on the next pass (edit, or delete a duplicate);
  the incident clears itself. Meta drains count and file it too (their correction: see
  `relink-meta-correct.md`).
- The YouTube scan reads every bounded page and reports a replaced text live beside the new one,
  and a concurrent drain's comment is reported. Relink lists rewritten published rows for the
  drain to verify.
- First-comment drains re-read the text before posting and mark it posted only if unchanged.

- A first comment found live with a replaced text (a relink rewrote the row mid-post, or the
  response was lost) is recorded as posted with that text, `first_comment_error` set and the
  drain's `errors` filled, never marked done silently; Meta drains no longer post a new text
  beside a live old one. Relink reports a rewritten plan (re-confirm Gate C/D) and other
  projects' rows naming an old id.

## [0.3.142] - 2026-11-24

### Fixed

- `--replace-scheduled` can no longer leave two scheduled uploads in one slot or delete a public
  video: durable per-LF state, a private insert, a live recheck before the delete (else the new
  video goes), and a resume of unfinished LFs on every Phase D entry. A plan run emits no shorts.

## [0.3.141] - 2026-11-24

### Added

- `relink_replaced_lf` rewrites a replaced long-form upload's old id in unposted queue first
  comments, the publish plan, the pending journal and the operator checklist.

### Fixed

- A planned long-form that fails (no segments, concat returns nothing, or the montage prepend fails) now stops the day with an error naming the day, the LF and the cause, before any short is rendered. It used to log "skipping" and carry on, so a day spent about an hour on shorts and then died in Phase D with `shorts_per_lf SPLIT-BRAIN`. A resume re-runs a day that was recorded complete with fewer long-forms than planned.
- The montage prepend concat no longer has a fixed 30-minute limit: it runs under the progress-based ffmpeg runner, so a 38 GB `-c copy +faststart` concat that keeps writing is not killed, and a stalled one still is (partial output removed).
- A montage clip whose start has no usable keyframe is cut with an accurate seek instead of `-c copy`, which replayed up to one GOP and pushed a 15.0 s montage to 16.7 s. The 10% duration check is unchanged.
- First-comment drains re-read the text before posting and mark it posted only if unchanged.

## [0.3.140] - 2026-11-24

### Added

- `health backlog --supersede <project> --reason <text> --replace-scheduled` re-renders a drive
  whose long-form uploads are still scheduled: every upload record must be public (kept) or
  scheduled at least 6 h ahead and live-confirmed private. Phase D then uploads each replacement
  with the same publish time and title and deletes the old video only after the new one is up.
  `superseded.json` is now `backlog-supersede/2` (`/1` still reads).

### Fixed

- `health backlog --replace-scheduled` can now replace the scheduled uploads of a drive whose
  schedule-store row is `complete`: Waypost's `reopen_for_replace` is asked first (dry run, before
  any rename) and then called for real in place of `register`; a `claimed` row, or a `complete`
  row with no replace plan, is still refused.
- `health publish` refuses a replace whose re-render split into a different number of long-forms
  than the replace plan covers, leaving the store's long-form count unchanged.
- The launch anchor gate accepts the past `--lf-publish-date` of a replace run, but only when its
  `replace_plan.json` keeps an LF1 published on that date.

## [0.3.139] - 2026-11-22

### Changed

- For a Short that goes out before its drive, a rebuilt plan's YouTube description drops the trailing link, so that Short's plan text and hash change. Rows already queued keep the first comment they were enqueued with.

### Fixed

- A Short links its full drive only when that drive is public by the time the Short is. The first comment (at enqueue and at backfill, judged at each platform's own slot) and the plan's YouTube description no longer link a drive that is still scheduled, nor one whose publish time is missing or has no timezone. The reviewed description link uses the same rule, `first_comment.parent_is_public_at`.

## [0.3.138] - 2026-11-22

### Added

- A reviewed Short's description now ends with `Full drive: https://youtu.be/<id>`, a link to its parent drive that goes through Waypost's final-text review. No link when the record has no valid parent id or the Short is scheduled before its parent, or either time has no timezone.

### Changed

- Pin Waypost (`seo-manager`) to fe920eb in `pyproject.toml` and `ci/siblings.txt`. Its drive templates moved to version 5, so a final-text review stored under version 4 reads as stale. A queued Short is re-reviewed at publish, so it is unaffected. Each LF's `*_youtube.json` carries the review's text policy, so re-running Phase D on a drive whose Gate C/D was already confirmed changes the gate hash and asks for confirmation again.

## [0.3.137] - 2026-11-22

### Changed

- Shorts windows that sit inside one measured landmark or destination polygon rank higher, and the bonus never lowers the rendered Short count or trades more than 25% of the score of a landmark window only it picks (checked after the per-LF cap and refill). The bonus is soft: it never admits a window below the day's bar or with a weak opening, and with no GPS, no polygon or a failing POI source nothing changes. Each Short records `landmark` in the shorts audit sidecar, outside its hash.

## [0.3.136] - 2026-11-22

### Fixed

- A Short's YouTube description now states measured facts only. It opens with the same measured place its title names ("Tryon \u2014 POV drive."), with no "Pt.N" stamp, instead of a camera, vehicle or body lead ("Dashcam POV", "Hands on the wheel", "Windshield view"). A Short with no measured title place, and an interactive Short, open with a lead true of every drive ("POV", "First-person") and keep the part number inside the first six words so the anti-spam opener key still varies.

## [0.3.135] - 2026-11-22

### Changed

- Shorts are ranked by their opening seconds: a window needs its first 4 seconds and its whole length above the day's bar, and each clip's end is trimmed back to the last second above the bar (never under the minimum). The per-Short window mean, opening mean and bar are recorded in the shorts audit sidecar, outside its hash.

### Fixed

- A failed Instagram delivery now names the Graph request that failed
  (`op=create_container` and the like) and, when Graph returns no error
  object, keeps a short redacted excerpt of the response body instead of
  "unknown Graph API error". Retry and terminal handling are unchanged.
- `deliveries.error_detail` keeps up to 2000 characters (was 500), so a
  final-text refusal keeps every reason code.
- The `fb_hashtags` caption experiment now measures what it assigns. A Short whose arm would ship
  no hashtags like arm A (no location tag to carry, or an interactive Short) is no longer tagged
  into arm B and keeps the normal hashtags. `queue edit-facebook-caption` keeps the Short's arm:
  arm A adds no hashtags, B and C reproduce their own set.

## [0.3.134] - 2026-11-22

### Fixed

- Comments, a config warning and docstrings still called the per-LF Shorts count a floor. It is a maximum (a drive may ship zero Shorts); the consistency warning now states only that the planner caps at the target. No values changed.

## [0.3.133] - 2026-11-21

### Changed

- Drive Short captions state measured facts and no filler. The generic openers ("Rolling
  through ...", "Wheel time in ...") and the "Mostly roads" / "Just roads" tail are gone: a
  caption is the place, a terrain clause only when the terrain is classified (coastal, mountain
  or winding), and "Filmed <Month YYYY>." An interactive Short keeps a guess prompt and withholds
  the place. Hashtags and experiment arms are unchanged. Each platform has three sentence
  shapes, so a batch at one place repeats a shape after three Shorts; the shapes are stable
  `caption_template_id`s, and the old ids no longer appear.
- Caption shapes no longer claim a camera, vehicle or weather: "Dashcam footage from ...",
  "from the driver's seat", "by car" and the Instagram weather emoji are gone. Each
  platform's three shapes state the place in the channel's voice ("Driving X — POV.").

## [0.3.132] - 2026-11-21

### Changed

- Drive Short titles name the most specific place the clip measured, such as `Tryon` or
  `Polk County`, instead of a "Sep 14, 3rd stretch: 41 seconds on a Monday" stamp. The final-text
  review is unchanged, so no road appears in a title. A title already published or used in the
  batch takes the next measured place, never the previous Short's; only a Short with none
  left keeps its stamped title.
  The `yt_title_body` arm is no longer assigned to a fact title.
- Queue and bracket sync now re-derive fact titles: the ordinal comes from the day sidecar
  (then a verified stamp, then plan position), not from the old title, so a plan the
  generator wrote syncs to no change. Discarded siblings take no measured place, and Phase D
  shares one title ledger across a drive's LFs so a place titles one Short of the drive.

## [0.3.131] - 2026-11-21

### Changed

- The shorts planner no longer fills the count. A candidate window qualifies only if its mean per-second composite is strictly above the mean of the day's eligible (non-stopped) timeline, and the gap and stride are never relaxed to reach the target. `target_count` is now a maximum, so a day can plan fewer shorts than the target, or none. Each plan logs `SHORTS-PLAN: <n> of target <t> clear the quality bar (...)` and one line per chosen short with its mean score.
- The per-LF refill uses the day's bar, so an LF with no window above it stays under capacity.
- The SHORTS-CONTRACT planned-stage gate is removed. The planned count is the contract for the rest of the day: a planned short that fails to render still hard-fails, and a resumed day is checked against the count it planned (or a lowered `--shorts-target`). `--allow-short-count` still works.

## [0.3.130] - 2026-11-21

### Changed

- `drive` (`full_drive`): a day whose kept footage is under the full-drive floor
  (`full_drive_part_min_sec`, or `full_drive_short_day_min_sec` when lower) is now planned as a
  shorter `best_moments` long-form from the same scores and stop mask, within that day, instead of
  failing the drive with `InsufficientFootageError`. It is logged
  `day <d>: kept <n>s under <floor_name>=<floor>s -> best_moments long-form` and recorded as
  `lf_mode`/`lf_mode_reason` on that day's LF entry in `drive_plan.json`. The Phase A GPS-gap gate
  and the pre-ingest day check now refuse only a day under the 480 s minimum long-form, and
  `InsufficientFootageError` is raised only when best_moments cannot reach 480 s either. A failed
  drive blocked on this error relaunches from source once this version installs (its failure
  fingerprint changes with the installed version).
- `health heal`/`health backlog`: the new "under `min_lf_duration`" refusal is classed
  deterministic (a retry of the same footage never helps), like the floor refusal it replaces.

## [0.3.129] - 2026-11-21

### Fixed

- `health heal`: a resume killed by a host restart (its job record stays "running" with a dead
  nanny) is now outcome `interrupted`, pushed once, and does not use the retry budget or the
  backoff, so the drive is relaunched on the same fingerprint instead of being refused as
  "1 of 1 attempts used". Interrupted relaunches are capped at
  `retry_policy.HEAL_INTERRUPTED_RETRIES` (3) per fingerprint; past that they count like a failure.

## [0.3.128] - 2026-11-21

### Added

- `gomoveshift metrics collect` now records the Shorts arm decisions in `<seo storage>/shorts_arm_decisions.json` (`schema`, `decided_at`, one entry per arm) once every factor is decided; a run that fails part-way leaves the old `decided_at`. The `ARM_DECISION` lines are unchanged.
- `gomoveshift health check` rule 13, `seo_feedback_stale`, files an incident when the decisions file is missing, unreadable or over 36 h old (`seo_feedback_stale:decisions`), one grouped incident when settled YouTube Shorts posted in the last 28 days have null views or average view percentage (`seo_feedback_stale:metrics`). An open row's detail and count are refreshed without a second push. Each resolves when it clears; an unreadable input is a note and keeps its open incident live. See `docs/seo-feedback-stale.md`.
- `gomoveshift health sync-short-text` now writes a run record on every run, a crash included (`<incidents dir>.short_text_sync_run.json`: `schema`, `ran_at`, `changed`, `refused`, `crashed`), atomically; a write failure never changes the exit code. `gomoveshift health check` rule 13 gains `seo_feedback_stale:sync`, which opens when that record is missing, unreadable, dated over an hour ahead, or over 36 h old and resolves on a fresh one, so a nightly sync that stops running is noticed. A crashed run is still reported by `short_text_sync_crash` alone. See `docs/seo-feedback-stale.md`.
- `gomoveshift health sync-short-text` runs the Short text sync (`queue sync-short-text --apply`) unattended and files a `short_text_sync_refused:<project>` or `short_text_sync_crash` health incident for a refusal or a crash, resolves it when a run is clean, and pushes it once. Schedule it after the nightly `metrics collect`.

### Changed

- redactcam is pinned to 143b3be. The blur mask is now rendered only inside the box regions, and frames with no box are skipped (redactcam #21). The output is byte-identical to the previous full-frame render, so the privacy result does not change; the blur stage does less work per frame.
- The box-region crop is kept out of OpenCV's small-image threading race (redactcam #22), so the faster render is deterministic under multiple threads.

### Fixed

- `queue sync-short-text` is idempotent across sidecars: sidecars are planned in earliest-slot order (ties by path), each seeing one pre-run read of the queue's text (published Shorts of a project with a queued Short included) plus the final text of the sidecars before it, and an earlier sidecar's new text is checked against later sidecars' final text, so two queued projects that share a place no longer flip description leads on every apply. The title ledger and nightly title snapshot are read once per run, and a refusal re-checks the neighbour-place and batch rules on the final text. After a failed write the remaining sidecars are refused for that run. The nightly entry point files an incident for every refusal except the few flagged transient where they are made (lead time, live lease, a write race or busy database, the cascade after a failed write; never matched by their words), so an unflagged reason fails closed; an unplannable sidecar's stored text still reaches the other sidecars' gates, the per-location cap is counted within one sidecar's whole plan (an approximation of enqueue's batch count), the entry point never raises and takes a lock around its incident write.
- The nightly Short text sync refines what clears on its own: a sidecar skipped after another's failed write is clash-checked against what was written (a clash is actionable), only a busy database (not SQLite LOCKED) is transient, a sibling slot already past on a still-queued row is actionable unless the dispatcher's retry backoff (`next_attempt_at`) is still ahead, a sanctioned repeat in the one-at-a-time fallback is kept where the predecessor keeps its place, and a Short refused on three consecutive runs (an actionable night counts toward the streak) whose latest refusal is transient is filed as an incident naming the run count; a crash run or a run that finds the store lock held neither counts nor resets it.

## [0.3.127] - 2026-11-20

### Fixed

- The day master's paired picture gate no longer reads a tone grade as softness. Each reference frame's sharpness is put at the delivered frame's contrast (luma variance ratio, measured on a coarse downscale so a blur cannot hide itself) before the medians are compared, and the reference ringing moves by the square root of the same ratio. The ratio is floored at 0.55, the strongest legitimate grade on normally exposed frames being about 0.60, so a master crushed toward flat grey or black still fails and the message says `reference held at the contrast floor on N pairs`. A grade that raises contrast makes the gate stricter. Long-forms and Shorts are not graded and are judged exactly as before.

## [0.3.126] - 2026-11-20

### Fixed

- `gomoveshift health check` rule 11 keeps listing the folders named by an invalid exclusion entry (the entry still excludes nothing), so its open `backlog_unlisted_footage` incidents no longer close and re-notify when the entry is fixed; an unreadable `drive_backlog_excluded.yaml` keeps open per-entry `backlog_exclusion_invalid` incidents instead of closing them.
- Several new unlisted camera files in one tick send one grouped push (count plus up to 10 names) instead of one per file; each file keeps its own incident row.
- `backlog_unlisted_footage` incident files carry a short hash of the key, so two paths that flatten to the same safe name (`/a_b/x.mp4`, `/a/b_x.mp4`) no longer share one file.
- `queue sync-short-text` refuses a queued Short whose known stored Shorts arm (`yt_title_body`, `yt_hashtag_set`) the regenerated text no longer carries, and leaves it unchanged, instead of writing text that mislabels the experiment. An arm id outside `SHORTS_ARMS` is never rendered and never causes a refusal.

## [0.3.125] - 2026-11-20

### Added

- `gomoveshift health check` rules 10 and 11 make the backlog manifest, the schedule store and the footage on disk account for each other. `backlog_store_orphan` flags a `ready_drives` project that is in no `drive_backlog.yaml` row and no exclusion's `project`; `backlog_unlisted_footage` flags each camera file (`.mp4`, `.insv`, `.mov`, listed never opened) in a manifest or exclusion folder that no row or exclusion names, one incident per file keyed by its path. Footage left out on purpose is recorded with its measured reason in the new `drive_backlog_excluded.yaml` beside the manifest (`paths.drive_backlog_excluded_path()`), a separate file the backlog loader never reads, so an exclusion cannot launch; an entry that breaks its contract opens a `backlog_exclusion_invalid` incident keyed by its first source (an unreadable file opens `backlog_exclusion_invalid:file` and suspends rules 10 and 11 that tick).
- A folder that cannot be listed (D: offline, unmounted `/mnt/<letter>`, or past a 20 s listing deadline) is a note, and its open footage incidents stay open instead of closing and re-notifying when the drive returns. Paths compare normalised, case-folded on a Windows drive; Windows `D:\` paths are refused in the exclusions file. See `docs/pipeline/156-health-check.md`.
- The Shorts experiment arms now change the text. Phase D gives each new Short a `yt_title_body` arm (`place_led` or `clip_led`) and a `yt_hashtag_set` arm (`pov` or `road`) through `assign_stratified_arm`, `SocialGenerator` renders them, and the plan stores them in `experiment_arms`, so the `ARM_DECISION` lines get real outcomes once analytics arrive. The same inputs give the same arms. A Short with no arm, an unknown arm, or one already queued keeps its text byte for byte. One arm history spans the whole drive and the stratum is the base project alone and only arms a Short kept are counted, so each factor splits within one across the drive. An arm is stored only when its text is whole: a title body that is published or would be cut mid-word drops the arm, and the arm's hashtags are pinned in the description.

### Fixed

- A cabin repair now swaps the privacy mask and its regions sidecar as a journaled pair. A pending marker beside the sidecar is fsynced before the first replace and removed after the second (and after a directory fsync); an interrupted swap leaves it. The repair, the repair loop (which refuses the pair after each repair), a pairing re-check just before the day-master encode, and the mask cache (which re-detects and clears the marker) all refuse the mismatched pair. Previously a crash between the two replaces left a new mask beside the old sidecar.
- When the gates report an interrupted swap, `encode_day_master` rebuilds the mask in place once (the marker forces a re-detect) and re-runs the gates on the fresh pair; if that is still refused it raises, and `health heal` retries it automatically while the remaining error is still the swap error (`BLUR GATE (repair swap)` is classified transient; a plain `BLUR GATE` stays deterministic), or a transient cause per the last entry.
- A repair round in which no vehicle detector could be built is no longer counted as a spent round or recorded as an exhausted repair. The gate still fails closed, with `detector unavailable` in the error. A missing model file is an install fault: the next run reports it directly from the mask build, and `BLUR GATE (cabin)` stays deterministic.
- `queue sync-bracket-short-text` regenerates a Short under its stored Shorts arms instead of rewriting it as legacy text, and refuses a Short whose stored arm can no longer be rendered.
- `queue sync-short-text` regenerates each queued Short under its stored Shorts arms too (it shares `plan_bracket_sync._generate_lf`).

## [0.3.124] - 2026-11-20

### Added

- `gomoveshift queue sync-short-text [--apply]`, the command for the `queue_short_text.sync_short_text` library: a dry run unless `--apply` (a dry run writes no file); it exits 1 when any Short is refused or any sidecar is unusable. See `docs/pipeline/183-queue-sync-short-text.md`.

### Fixed

- `gomoveshift queue sync-short-text` commits the audit row and queue hash move before it replaces the sidecar, so a failure or crash never leaves them silently apart and the next run converges; a queued row left on a stale hash is moved to the sidecar's (`reconciled`, with an audit row), and a row with an unknown hash refuses the Short. It re-runs the enqueue gates on the new text (`validate_payloads` and the anti-spam batch check with the queue's recent text and the brand's per-location cap), skips hand-titled Shorts, and refuses a sidecar edited during the run. It snapshots the queue's recent text per sidecar (other projects' text is seen) and runs one anti-spam check across the run's rewritten Shorts, refuses a Short whose place repeats its neighbour's final place or whose new hash a row already holds (also on reconcile), retries a failing LF Short by Short, and rolls a sidecar back when a row was leased during the write. See `docs/pipeline/183-queue-sync-short-text.md`.

## [0.3.123] - 2026-11-20

### Changed

- The cabin gate's second pass after a repair now re-measures the first pass's recorded sightings against the repaired mask (decoding only the mask, never the source or a detector) instead of re-decoding and re-detecting the whole source. A full pass records every sighting beside the mask (`*_cabin_sightings.json`) under the cabin signature minus the mask fingerprint; any missing, partial, unreadable or mismatching record (signature or build, decoded mask length) falls back to a full pass and logs why. The verdict and leak report are the same a full pass would give.
- The re-measure decodes the whole repaired mask and requires its decoded length to match the record (a truncated mask with an intact header runs the full pass), and the record is bound to the redactcam commit, onnxruntime and cv2 versions and ORT providers too.
- The sightings record is written only by a full pass that found a leak, and takes its frame count from the mask, so a passing drive pays no extra decode. The re-measure reads every sampled frame like the verifier, and the build identity now always includes the imported redactcam source hash, the providers a session would use and the CPU-allowed setting; an unidentifiable build never matches.
- The re-measure also runs in full when a recorded box lies outside the recorded frame, the sampling step reads the source fps before the first grab, and numpy joins the build identity.

## [0.3.122] - 2026-11-20

### Added

- `queue_short_text.sync_short_text` (library only; the `queue sync-short-text` command arrives with the next change) re-writes the title, description and tags of every queued YouTube Short more than 24 hours from its slot with the current generator (no repeated place, seeded from the stored text of its neighbours). `experiment_arms` are kept as stored. A Short is refused whole when any of its delivery rows is in flight, leased, unslotted or inside the lead time, or when the Short review refuses the new text. See `docs/pipeline/183-queue-sync-short-text.md`.

## [0.3.121] - 2026-11-20

### Changed

- redactcam pinned to `b0861b2`: the decode emits exactly the container's frames and raises when the count differs.

### Fixed

- A cabin-leak repair now always adds a mask box covering the gate's own leaked box for every leaked frame, so a repair given a leak can no longer add nothing and waste the retry.
- The single repair attempt is now up to `drive.blur_cabin_repair_rounds` rounds (default 2), each followed by a full gate pass. The encode runs only on a pass; after the last failed round the gate error is raised as before.
- A failed repair is recorded in the cabin verdict cache under the same signature. A heal retry on identical inputs raises the recorded failure at once instead of repeating the repair; a changed mask, model, config or renderer repairs again.
- The failed-repair record is keyed on the repair version and settings too: raising `drive.blur_cabin_repair_rounds` or shipping a repair change retries instead of refusing.
- The privacy mask was paired with the picture by timestamp, so a source with timestamp gaps took each frame's blur from the wrong frame. The blur encode now retimes mask and picture to frame-index time, so mask frame `j` is picture frame `j`.
- A blur run now stops, naming all three numbers, unless the source frame count, the mask frame count and the detection sidecar's `source_frame_count` agree. This runs before the cabin gate and before the encode.
- A detection sidecar or mask built on a different frame count is rebuilt instead of reused, so a day detected before this fix does not fail the gate on every retry.
- The cabin verdict and the day-mask reuse evidence now include the redactcam version and decode mode (`REDACTCAM_DECODE`).

## [0.3.120] - 2026-11-20

### Fixed

- The hourly `health backlog` tick logs `RETIRED_CONFIG_KEY` once per process per key instead of on every config load, and reads the framegrade release list (`git ls-remote --tags`) at most once a day: the answer is cached in `<data root>/release-latest.json` for 24 h, reused if the network read fails (up to 7 days old), and with no cache a failure still refuses the launch as before.

## [0.3.119] - 2026-11-20

### Added

- Stage roots with no backlog row get an owner record with an expiry (`gomoveshift/health/stage_owners.json`; `mizen-remeasure` held for framegrade#398). `health backlog` appends an expired root to the host-cleanup release list, whose file name is now one constant (`stage_owners.STAGES_RELEASE_LIST_NAME`, pinned by a test), and prints roots that have neither a row nor a record.
- A backlog launch refused for lack of staging or output space opens a `backlog_storage_refused` health incident (pushed once); a later tick that launches or finds the space resolves it.

### Fixed

- A Short the final-text review would refuse at dispatch is now refused at enqueue: it is left
  out of the queue (all platforms), raises one `short_review_refused` health incident naming
  the reason, and the plan's other Shorts still enqueue. `enqueue-plan` lists the refusals on a
  dry run and on `--apply`. Before, it sat queued, burnt its attempts and lost its slot.
- The plan builder drops a Short's unreviewable YouTube tags (`reviewable_short_tags`, the
  `sync-plan-tags` filter) before the plan hash is taken, so a Short whose only fault was a tag
  now passes.

## [0.3.118] - 2026-11-20

### Added

- Each `dispatch-queue --apply` tick now confirms scheduled YouTube Shorts that went public: it runs `confirm_scheduled_live` after dispatch, recording `platform_live` and the real go-public time, and logs `CONFIRMED_LIVE count=<n>`. A failure there only logs a warning and is retried next tick.

### Changed

- `tests/test_changelog.py` refuses a `changelog.d` fragment whose name starts with `deploy`, `publish` or `upload`. The merge robot holds those paths for a human, so such a fragment stopped release 0.3.116's PR.

### Fixed

- `health check` rule 6 (`failure_unattended`) now alarms on failures, not only time: a drive whose last 3 launches in a row failed, or whose retry budget (the heal policy's own count) is spent, stays alarmed however recent its last launch. Before, every relaunch reset the 26 h clock, so a drive that kept failing never stayed alarmed.
- `health check` no longer re-files a `drive_failed` row that `health heal` closed with a `resolution_reason`.

## [0.3.117] - 2026-11-20

### Added

- `gomoveshift health check` rule 9, a fast guard for a bad Shorts run. When the newest 3 settled YouTube Shorts each fall under a quarter of the channel's trailing median day-7 views, it raises one `short_bad_run` incident listing each Short with the causes recorded data shows: delivery status, duplicate place text (marked `c5_fixable`), late or bunched publish, place text against the sidecar's measured county, and missing metrics. It changes nothing itself.
- The drive orchestrator now records wall time per phase (start, end, seconds, work units and frames/s when known) in `phase_timings.json` beside the checkpoint, and preflight's wall-clock estimate uses the median of those recorded rates when any exist, falling back to the built-in constants otherwise. A new `Phase rates:` line in the plan says which source the estimate used.
- `metrics collect` prints an `ARM_DECISION` line per arm of the YouTube Shorts title-body (`yt_title_body`) and hashtag-set (`yt_hashtag_set`) factors: `hold`, `demote`, `pause` or `INSUFFICIENT_EVIDENCE`, from each Short's 72 h views and average view percentage on within-project medians. It acts only on a clear, repeated gap (default: 36 settled Shorts per arm, a 3x median gap; `policy.arm_thresholds` overrides) and a paused arm is re-tested every 28 days. `experiments.assign_stratified_arm` balances arms within a project and slot. The record changes no text sent to YouTube. The 72 h window is timed from YouTube's own publish time (delivery queue), not the last platform's; `arm_thresholds` is parsed only by the report, never by `load_brand_policy`.

### Changed

- redactcam pinned to `b0861b2`: the decode emits exactly the container's frames and raises when the count differs.
- Recorded the long-form opening-segment-only title burn as dropped (`docs/pipeline/182-lf-title-burn-segment-dropped.md`): the `regular_lf` burn also draws the full-length URL watermark and re-attenuates the whole audio track, so a stream-copied body would change the published LF. No code changed.
- A Short's title and description now name a different measured place than the previous Short's when its clip has one (a town held for every retained second or a county for the title; also the clip's road for the description). With no other measured place the text is unchanged and the Short records `no_alternative` in `place_variety`. `social_generator.choose_place_body` is the pure chooser.

### Fixed

- `health backlog` relaunches a failed drive from source once its failure fingerprint changes. A `failed` store row (or an `auditing` one with a failed or missing audit) with no readable `resume.json`, which `health heal` could never reach (rec0060-0061), has its stale stage and output dirs moved to `_superseded/`, is re-registered `auditing` and launches on that tick, by the same class and fingerprint rules as heal. A legacy unstamped row gets one launch; an unchanged fingerprint gets none and one deduped `refused` record. Published, booked and receipt-holding rows are never touched.
- The privacy mask was paired with the picture by timestamp, so a source with timestamp gaps took each frame's blur from the wrong frame. The blur encode now retimes mask and picture to frame-index time, so mask frame `j` is picture frame `j`.
- A blur run now stops, naming all three numbers, unless the source frame count, the mask frame count and the detection sidecar's `source_frame_count` agree. This runs before the cabin gate and before the encode.
- A detection sidecar or mask built on a different frame count is rebuilt instead of reused, so a day detected before this fix does not fail the gate on every retry.
- The cabin verdict and the day-mask reuse evidence now include the redactcam version and decode mode (`REDACTCAM_DECODE`).
- `health heal` no longer relaunches a failed drive because the mirror gained an unrelated commit. Each attempt records a failure fingerprint (installed `gomoveshift-video`, `seo_manager` and `redactcam` versions, the drive's manifest row, the drive config, the failed phase) and a class (`deterministic`, `transient`, `publish_only`, `unknown`). Deterministic failures wait for the fingerprint to change, transient ones retry up to 3 times, unknown ones once, and publish-only ones are refused with a recorded reason. `health check` stamps the fingerprint when it files the row; a row filed before fingerprints gets one launch under the current one instead of being refused forever.
- Publishing now blocks a day whose blur mask frame count differs from its source's. A drive rendered before the redactcam frame-count fix carries a mask a few frames longer than the picture, so the blur lags it. `health publish`, the backlog republish and Phase D's upload run refuse such a day, naming it and both counts, and record one `mask_index_mismatch` incident per drive-day. A missing sidecar, a missing count or an unprobeable source also refuses (`mask_frame_count_unknown`). There is no override; a re-render that rewrites the sidecar clears it.
- A scheduled YouTube Short now records the time YouTube confirmed it public (new source `platform_live`) and tracking `posted_at` follows it, instead of the upload moment or the slot. A row held past its slot by more than 2 hours raises a `delivery_held_past_slot` incident, and dispatch moves a second Short due in the same clock hour to the next free slot.
- `retire_uploaded` also retires an `auditing` drive that holds an upload receipt (ace-basin: published, still `auditing`); never without a receipt.
- The backlog publish retry treats a publish job that ended `cancelled`, `stalled` or `killed` with no exit code as failed, so a failed row with a passed audit and no receipt is published again (Kerry-to-Cork). It retries the publish, never the render.
- `health heal` closes a recipe-less incident whose job is a publish or heal job, with a recorded `resolution_reason`, instead of refusing it every tick. A heal of a heal reuses the base drive name instead of nesting `gms-heal-` names.

## [0.3.116] - 2026-11-20

### Fixed

- A queued YouTube Short the review still refuses inside 48 h of its slot no longer burns the slot: `dispatch-queue` hands the slot to the next ready Short (printing `QUEUE_SLOT <id> <old> -> <new> <reason>`) and moves the refused row after the last queued slot on the daily grid. It also requeues a `failed_permanent` review refusal that now passes, never JP's kept rows (98, 102, 106, 110, 114).
- The health check gains the `delivery_failed_permanent` rule: a new `failed_permanent` YouTube delivery raises an incident.
- A Short's `videos.insert` now carries `recordingDetails.recordingDate`, the measured filmed-on date on its publish record (a blank date sends nothing), as long-form and superlong uploads already did.
- Every upload sends `snippet.defaultAudioLanguage`, from the same config value as `defaultLanguage` (`drive.youtube_default_language`).

## [0.3.115] - 2026-11-20

### Fixed

- `health heal` no longer relaunches a failed drive because the mirror gained an unrelated commit. Each attempt records a failure fingerprint (installed `gomoveshift-video`, `seo_manager` and `redactcam` versions, the drive's manifest row, the drive config, the failed phase) and a class (`deterministic`, `transient`, `publish_only`, `unknown`). Deterministic failures wait for the fingerprint to change, transient ones retry up to 3 times, unknown ones once, and publish-only ones are refused with a recorded reason. `health check` stamps the fingerprint when it files the row; a row filed before fingerprints gets one launch under the current one instead of being refused forever.

## [0.3.114] - 2026-11-20

### Added

- Short observations now carry per-video Analytics `engagedViews`, watch time, average view duration and `averageViewPercentage`, an `age_bucket` (24h/72h/7d) and, when Analytics fails, an `analytics_unavailable` reason. A later pass never nulls stored values.

### Fixed

- A queued YouTube Short the final-text review would refuse (a pre-filter tag, a route record with no `bins`) used to fail at its slot and never be refilled. `dispatch-queue` now repairs it first with the existing tag filter and route re-measure, writing the sidecar only when the review then passes, and prints `QUEUE_REPAIR <id> <project> repaired|still_refused:<reason>|ok`.
- The health check gains the `queued_short_refused` rule: a queued Short still refused within 48 h of its slot raises an incident.

## [0.3.113] - 2026-11-19

### Fixed

- `health backlog` publishes a drive again when its audit passed and its publish job failed. Before, the store row stayed `failed` and every tick skipped it, so the audited drive never aired.
- The launch-time LF metadata gate now uses each LF's launch-time label, the one Phase D will read. A resumed county-fallback drive (empty drive-wide label, no labels in state yet) used to fail every retry with `LongFormMetadataGenerator.generate: location is empty`.

## [0.3.112] - 2026-11-19

### Fixed

- A cross-drive dated county label (`County Cork, Ireland (Sep 19, 2025)`) keeps its region facts at the pre-render title gate instead of refusing the encode with `facts_unavailable`; the gate removes exactly the date suffix the uniqueness backstop appends before matching the county award.

## [0.3.111] - 2026-11-18

### Added

- `full_drive_short_day_min_sec` (drive config, optional, `0 < value <= full_drive_part_min_sec`, inert unless both part bounds are set): a day whose kept footage is in `[short_day_min, part_min)` ships as one long-form instead of being refused. The sample `config.yaml` sets 2700, so a 45-59 min day ships as one part. The planner, the Phase-A GPS-gap pre-gate and the preflight/backlog refusal all use the same lower floor; a day under it is still refused, and footage is never padded, repeated or joined to another day.

## [0.3.110] - 2026-11-18

### Fixed

- A road-only LF label ("L6099, County Cork") now broadens to the measured towns with the most retained time ("Courtmacsherry & Timoleague, County Cork", level `places`) before falling back to the county, so Cork drives stop colliding on the generic county title. A cross-drive exact title clash gets the drive date (" (Sep 19, 2025)") instead of a permanent refusal; a same-project or undated clash still refuses.

## [0.3.109] - 2026-11-17

### Fixed

- Overpass requests now wait up to 90 s for an answer instead of 25 s. The 25 s figure is the server's own query budget; a busy mirror queues a request before that budget starts, so the client hung up on mirrors that were slow but answering, and a drive's place lookup failed on every endpoint.

## [0.3.108] - 2026-11-17

### Added

- `health check` files a `failure_unattended` incident, pushed once, for any open failed drive that `health heal` is not retrying: no launched attempt for 26 h, or its newest attempt was refused. It resolves when a newer launch lands or the drive does. A drive under an operator hold (`no-auto-resume`) is reported as a note, not an incident. A drive and its heal resumes raise one alarm, named for the drive. A hand-typed launch that the tracked-launcher gate refused is not a failed drive: it never started one.

## [0.3.107] - 2026-11-17

### Changed

- `health backlog` no longer stops a whole region at one failed audit. The tick walks the
  region's `auditing` rows, lists each failed one under `failed_audits` (printed as `failed audit
  <project>: ...`) and launches the next eligible row, exiting 0. The failed row stays `auditing`
  for `health heal` to resume, and is published once its audit succeeds. An in-progress, gated or
  passed audit behind it is handled as before.

### Fixed

- A failed destination place lookup (every Overpass mirror down) no longer drops the LF title to the bare county, which duplicated a live video. The render now raises `PlaceLookupUnavailableError`, a transient failure `health heal` retries; a lookup that answered with no place keeps the fallback, and `--label-dry-run` reports the LF as `place lookup unavailable (transient)`.

## [0.3.106] - 2026-11-17

### Changed

- `health heal` never abandons an open failed drive. The once-per-mirror-SHA rule is now a retry backoff: after n launched attempts of a recipe on the same code, the next waits 1 h, 2 h, 4 h ... up to 24 h from the newest attempt (skip reason `retry backoff: next attempt at <time>`), counted across every row sharing the recipe; a new SHA or installed version still retries at once. After 8 pre-flight failures on one code it retries every 24 h instead of waiting for a new SHA, and a metadata-gate failure on unchanged generators retries every 24 h instead of never. A passed or unknown publish slot no longer skips the resume (an audit-only drive checks only the weekday); the slot is still recorded. An operator hold and an unreadable recipe still stop it. An Ireland drive that failed twice on Overpass timeouts is the case this fixes.

## [0.3.105] - 2026-11-17

### Fixed

- A failed drive stayed an open incident after a heal resume of it succeeded, when the resume ran
  under a moved scratch root and shared no log or stages dir with it. Every new mirror SHA then
  launched another multi-hour audit-only resume, which held the region's backlog ("one heavy drive
  at a time"). `health check` now resolves a failed job once a later heal resume named after it
  (`gms-heal-<job name>-<sha7>`, at any nesting) succeeds.

## [0.3.104] - 2026-11-17

### Fixed

- `health backlog` ignored a `health heal --recipe` resume when finding a drive's newest audit job: a recipe-registered row names the drive by its stages dir, so the job is `gms-heal-<project>-<sha7>`, not `gms-heal-gms-backlog-<project>-<sha7>`. A recipe resume that succeeded still left every tick refusing `audit failed` on the older failed job. It now counts as the audit; a bare `<project>` name, never wrapped by a heal, still does not.

## [0.3.103] - 2026-11-17

### Fixed

- `health heal` allowed one resume per failed drive per git SHA, so a resume launched while the staging sync had advanced the checkout but deferred the venv install ran the old code, failed, and was never retried once the install landed. The once-per guard now keys on the SHA plus the installed `gomoveshift-video` version (recorded as `installed_version` on each attempt), and heal skips with `install pending: checkout pins <v>, venv has <v'>` while the pin and the venv differ.
- A long-form drive whose location string or footer config trips the description redundancy gate now fails at launch, before the encode, with the same error prefixed `LF-METADATA-PREFLIGHT`. It used to fail in Phase D after a multi-hour render.

## [0.3.102] - 2026-11-16

### Fixed

- A GPS-less drive labelled by its region alone ("Ireland") no longer fails Phase D after its encode with `description redundancy gate failed … location 'Ireland' appears 4×` (ireland-2025-09-19-early-clonakilty, 12 h lost). The location budget (2×: hook + `📍 Location:`) now counts only the text above the description template's divider; below it the config footer (`▶ Full Ireland playlist`, the cadence line) and the `#Ireland` hashtag name the region by construction. A restatement above the divider still fails.

## [0.3.101] - 2026-11-16

### Added

- `gomoveshift queue sync-bracket-short-text --sidecar <publish plan> [--apply]` regenerates the text of a queued GPS-less bracket-route Short planned before the label fix (titled "Pennsylvania" for "Virginia to Pennsylvania", refused by the Short review as `description_no_clip_place`): YouTube title, description and tags come from `SocialGenerator(bracket_route=...)` over the parent LF sidecar's bracket record, other platforms' text only where it names the collapsed destination, and the record is stored on the Short. A Short with a route record, an invalid or missing record, a region other than the label, or one the review still refuses is left untouched and reported. Dry run unless `--apply`; local files only.

### Fixed

- A Short of a GPS-less bracket-route drive is titled with the backed label itself ("Mar 5, 3rd stretch: Virginia to Pennsylvania"), not the label's destination alone ("Pennsylvania", an endpoint the record never measured), which the Short review refused as `description_no_clip_place` (nctopa-2026-03-05-rec0063, 21 Shorts). `SocialGenerator` takes `state.bracket_route`: only text that is exactly a valid record's label keeps its "A to B" shape (and is exempt from the direction-framing ban); every other arc still collapses and every other "to X" is still refused. The Short's publish record carries that bracket record, and the Short review judges the label against it instead of a route record such a Short has none of. The label carries no location hashtag (no `#VirginiatoPennsylvania`, no `#Pennsylvania`).

## [0.3.100] - 2026-11-16

### Fixed

- Instagram Reels uploads no longer fail `ProcessingFailedError` on Shorts that break Meta's Reels spec (HEVC Main 10, an `elst` edit list, 27-30 Mbps). The Instagram adapter now derives its own H.264 High 8-bit file (closed GOP, VBR capped at 20 Mbps, `+faststart`, no edit list, AAC 48 kHz), gates it with ffprobe and a box walk before any container is created, and uploads those bytes on every retry. An out-of-spec result is `failed_permanent` naming the broken rule. The YouTube file is untouched (#399).

## [0.3.99] - 2026-11-16

### Fixed

- A Short whose title named a town its own route record measured for every retained second ("Feb 24, 6th stretch: Quebec") was refused on every dispatch with `description_no_clip_place`, because the review took clip places only from the county votes. Such a town is now a clip place under the route record's evidence id, and the Short's text must name only that town. A town held for part of the clip is still refused, and county-titled Shorts are reviewed as before (docs/w9c2-final-text-bind.md).

## [0.3.98] - 2026-11-16

### Fixed

- The picture gate compared a delivered file's frames with source frames from other scenes, so a faithful day master could fail (Mizen: 335.8 against 405.8 on the same frames, failed against 597.5 on other frames). Each sampled frame is now paired with the frame it was made from: the day master with the same second of the day's episodes, a long-form with its pre-text input, and a Short with the master through the Short's crop. Long-forms and Shorts are checked when they render and write a `<file>.picture_gate.json` record. Phase D and the Shorts validator read that record and no longer re-measure the source, and a final with no current record fails and is re-rendered (docs/pipeline/180-picture-gate.md).

## [0.3.97] - 2026-11-15

### Added

- Long-form YouTube titles explore 1 upload in 4 (JP 2026-11-15; Waypost `title-policy-3`,
  pinned to #115's merge 12b57c5). The pre-render approval hands Waypost the baseline title as
  a stable `explore_key`; on the uploads Waypost picks, its least-measured renderable
  alternative ships with reason `exploration`, so alternatives finally earn impressions of their
  own. The explored title passes the same retained-route gate before the OST burn, and Phase D
  reuses that decision. Shorts never explore.

### Fixed

- The final-text review approved only the baseline title, so any other chosen long-form title
  (an explored one, or a future measured winner) was refused as `title_changed_after_approval`.
  It now approves the pre-render decision's chosen title.
- The title endpoint parser read `"Ash County Drive: Alder to Dogwood in 4K"` as
  `"Ash County Drive: Alder"` to `"Dogwood in 4K"`, refusing it as `TITLE-EVIDENCE E`. It now
  skips the `"{region} Drive: "` head and the `" in 4K"` tail.

## [0.3.96] - 2026-11-15

### Added

- YouTube titles now read YouTube performance. The nightly `metrics collect` joins each
  shipped title's chosen template to its video id (`social_posts.json` for a Short,
  `youtube_uploads.json` for a long-form), asks Waypost's `title_evidence` for each template's
  thumbnail click-through from the collected reach rows, and writes `title_evidence.json`
  beside the queue. Every shipped-title decision (Shorts, long-forms, the pre-render
  long-form title, superlong) now passes that file to Waypost's `select_title` instead of an
  empty snapshot. No reach store yet, or no file, keeps today's behaviour: the baseline ships
  as `insufficient_evidence`. A title moves only once the baseline and a non-baseline template
  each have 400 impressions of their own; today only the baseline ships, so no alternative can
  earn evidence until exploration exists (a separate decision). Pins Waypost to #114's branch
  head.

## [0.3.95] - 2026-11-15

### Added

- Facebook and Instagram caption openers now learn from Meta performance. The nightly
  `metrics collect` writes each opener's day-7 Facebook initial plays and Instagram reach to
  `caption_evidence.json`, and the caption generator tries openers that clearly beat the pool
  first and those that clearly trail it last, through Waypost's `rank_captions`. Nothing changes
  until two openers each have 10 settled posts, and the anti-spam rule against repeating a recent
  opener still wins. Each post records the ranking it was built from (`caption_rankings`).

## [0.3.94] - 2026-11-14

### Fixed

- The `fb_hashtags` caption experiment now compares arms on Facebook Reel initial plays instead
  of reach. Graph answers no per-Reel reach for the live Page, so every arm had reported `n=0`
  since the experiment started. The nightly line now reads `median_plays=` (#385).

## [0.3.93] - 2026-11-14

### Added

- Every Short's publish plan now records which caption opener template each platform's caption
  was built from (`caption_templates`, `{platform: id}`), the key that lets Meta reach and plays
  be credited to a caption wording. Captions themselves are unchanged.

## [0.3.92] - 2026-11-14

### Changed

- `health backlog` now renders for any free long-form slot inside the cadence's `lead_hours`, not only the next 7 days, and the packaged GoMoveShift cadence raises `lead_hours` from 72 h to 1680 h (70 days). A finished drive claims the next free slot weeks ahead and frees its scratch, so the backlog renders drive after drive instead of one a week. Health-check rule 2b keeps its 7-day page.

## [0.3.91] - 2026-11-14

### Fixed

- TikTok inbox mode no longer refuses every upload after a switch from pack mode. The 3-draft pending cap now counts only `awaiting_manual_publish` rows with a `platform_upload_id` (real inbox drafts). Pack-parked rows, which never reached TikTok, no longer fill it.

## [0.3.90] - 2026-11-14

### Fixed

- An Instagram video upload that `rupload.facebook.com` refused was stored as "unknown Graph API error", and its row went `failed_permanent` on the first try (15 of 19 rows from 2026-10-31 to 11-14). The error now names rupload's `debug_info` type and message, and a failed upload starts over on a fresh container, up to 3 tries.

## [0.3.89] - 2026-11-14

### Fixed

- `health heal` no longer waits for a new mirror SHA after a resume that died in drive pre-flight (for example, too little staging disk) before any encode. The attempt is recorded as `preflight_failed` with the first blocker line, the outcome notice says "failed pre-flight: <blocker>", and the next tick relaunches at the same SHA, at most 8 times per recipe per SHA (#373).
- The publishing gate named a YouTube short "missing from the live catalog" when the short was published after the catalog snapshot was taken. The nightly snapshot runs at 02:50 ET, before the 03:05 drain, so every short that drain published held the rest of its project's YouTube shorts until the next night, and that night's drain repeated it. A short whose recorded `published_at` is later than the snapshot's `fetched_at` is now skipped by the missing-video check; a short with no recorded publish time is still judged against the snapshot.

## [0.3.88] - 2026-11-14

### Fixed

- The YouTube analytics sync saved each channel video's event one at a time (every save rewrote the whole event store and rebuilt its indexes) and ran again for every long-form. It now collects the events and saves them in one batch (falling back to one save per event when the store has no batch method), and runs once per Phase D run. A 1126-video channel took about 23 minutes in one sync before any upload.

## [0.3.87] - 2026-11-13

### Added

- The console `/jobs` page now also lists the host job-runner records (cron jobs, heal runs, CLI drives), read-only and marked by origin, with a detail page at `/jobs/host/<id>` showing the last 100 log lines. An unreadable jobs directory shows "unavailable" instead of an empty list.
- Console: a read-only Waypost page at `/status` (first tab) and `/status.json`, drawn from the same snapshot as `gomoveshift status`. It lists what needs attention, what is rendering, the runway, publishing by platform, the backlog and the machine, refreshes in place every 30 s with a Pause updates button, and says `unavailable: <reason>` for any store it cannot read (docs/pipeline/179-status.md).
- `gomoveshift status [--json]`: one read-only snapshot of running and recent jobs, open incidents, the publishing queue by platform, the schedule runway, the drive backlog, free disk space, the GPU lock and the cron logs. Each section says where and when it read; a store it cannot read says `unavailable` with the reason instead of looking empty. New settings: `GMS_JOBS_DIR`, `GMS_CRON_LOGS_DIR`, `GMS_STATUS_VOLUMES`, `GMS_STATUS_GPU_LOCK_PATH` (docs/pipeline/179-status.md).

### Fixed

- A long-form re-burn that is short of work space only because its own old final is still on the cache volume now removes that final (the burn replaces it) and checks again, instead of stopping the day. Found on `nctopa-2026-03-05-rec0063`: 14.5 GB short beside a 44 GB final of the old label.

## [0.3.86] - 2026-11-13

### Fixed

- A label changed on resume (bracket relabel or a corrected `--placeless-label`) now re-burns the day's long-forms and Shorts. The relabel cleared the day's completion record, but the recovery hook re-added it from the files on disk seconds later, so the day was skipped and every final kept the old burned text (rec0063: 3 long-forms and 21 Shorts still read "United States"). Such days are now recorded in `state.reburn_days` until they complete again, and the Shorts audit confirmation of the old text is cleared too.

## [0.3.85] - 2026-11-13

### Fixed

- Phase D no longer refuses a GPS-less long-form titled with its bracket leg ("Virginia to Pennsylvania in 4K"): the title-evidence gate read the two-state label as town endpoints and found no location-evidence record. A valid `states`-level bracket record now backs exactly its own leg label; any other "A to B" title with no record is still refused (nctopa-2026-03-05-rec0063).

## [0.3.84] - 2026-11-13

### Added

- `gomoveshift queue remeasure-short-route --rendered-shorts DIR`: with stages from a re-render, the published Short is matched to the re-rendered clip by its frames (exactly one match, else refused) instead of by rank, so a re-planned day cannot give a Short another clip's route record.

### Changed

- A bracket route whose two fixes sit in different states of one country now labels the leg in travel order (`Virginia to Pennsylvania`, level `states`, 36 h cap) instead of only the country (nctopa-2026-03-05-rec0063 was labelled `United States`). Past the state cap, or where a fix has no state, the label is still the country.
- A resumed drive whose stored bracket record now earns a different label (a two-state leg staged as its country) is re-labelled and re-burned: the label is recomputed from the record's own fixes, and the old text's renders and OST confirmations are dropped.

### Fixed

- A resumed drive re-stamps its staged shorts sidecar: a GPS-less Short recorded as `lf_label` whose exact text the drive's bracket record (or claim-free placeless label) proves takes `bracket_route` / `placeless_label`, so `places_verified` no longer refuses a drive staged before that source was recorded (nctopa-2026-03-05-rec0063, 21 Shorts). The gate is unchanged.

## [0.3.83] - 2026-11-13

### Added

- `gomoveshift queue edit-facebook-caption --id N [--text "..."] [--apply]` rewrites the description of a published Facebook Reel (`FacebookReelsAdapter.update_description`), reads it back, and records it in the publish-plan sidecar. The caption is built from the Short's own measured county (`sampled_regions`) and recording month; typed `--text` is refused for such a Short, and for a Short with no measured county it must claim nothing (`placeless_label_claims_nothing`). Dry run by default; never changes the queue row or deletes the post.

### Fixed

- `--placeless-label` no longer overwrites the measured label of a long-form that has GPS; it labels only the GPS-less ones, and one warning names the long-forms where it was withheld.
- The unattended backlog launcher skips every row carrying `placeless_label` (claim-free or not) and tells the operator to give `bracket_gpx` instead; `gomoveshift health check` rule 5 reports each such row. A placeless label stays a hand-run last resort.

## [0.3.82] - 2026-11-13

### Added

- `gomoveshift queue remeasure-short-route --id N --stages-dir <run>/_stages` re-derives the
  route `bins` a Short planned before the place gate lacks, from the day's `gps_points_<date>.json`
  and the clip range in `shorts_ost_audit_<date>.json`, and writes it to the sidecar's
  `route_record`. Dry run unless `--apply`; refuses (writing nothing) when a source is gone, the
  clip does not match the Short's media, or the clip holds no GPS fix. It never writes to YouTube
  and never touches the place gate; `recover-terminal`'s gates then decide.

### Changed

- The place gate's "route record has no 'bins'" refusal now names `queue remeasure-short-route`.

### Fixed

- The per-day master drop's shorts integrity check compared against a contiguous `short_01..short_N` range, so a day whose shorts were dropped and refilled (gapped file numbers) reported "missing 5 short(s) (expected 21, found 21)" and kept a ~59 GB master. It now checks the day's own planned short file names; a genuinely absent planned short still fails closed.
- A GPS-less drive's shorts no longer fail the `places_verified` gate (check 20) and the drive-text review no longer refuses a bracket label. A short records `place_source` `bracket_route` only when its text is exactly the label of a `--bracket-gpx` record within its gap cap, and `placeless_label` only when the text is a claim-free placeless label. The gate re-checks that evidence instead of trusting the string; `lf_label` and a short with clip regions stay unverified, and any other unbacked name is still refused.
- `gomoveshift queue sync-plan-tags` now also rewrites the sidecar tags of a `failed_permanent` YouTube row the final-text review refused before any upload (no upload id), so `queue recover-terminal` can re-queue it. Dry run stays the default, nothing is sent to YouTube, and the Short tag rule is unchanged.

## [0.3.81] - 2026-11-12

### Added

- `gomoveshift queue reslot-overdue-youtube` moves a `queued` YouTube Short whose slot has
  passed to the region's next free Waypost shorts slot (the allocator `reslot-overdue-manual`
  uses), in the queue row and in the sidecar's `publishAt`, never to a time already past and
  never onto a slot another YouTube row holds. Dry run unless `--apply`.

### Fixed

- A YouTube Short no longer fails the pre-upload final-text review on its own
  generated title. The stamp ("Feb 24, 2nd stretch"), a weekday, "seconds" and
  the closing hashtags are now backed by the record (`recording_date`, the
  generator's tag lists, the clip's own region votes); any other word is still
  refused. The plan builder fills `reviewed_plan_hash` with the content hash of
  what the Short sends, and the review uses the same hash for plans written
  without one (`missing_field:approval_hash`).
- `gomoveshift queue recover-terminal` re-queues a YouTube `failed_permanent` row
  the final-text review refused (it never uploaded), once the review agrees with
  the Short as the sidecar would send it now, behind the same duplicate-scan,
  slot and privacy gates.
- `gomoveshift queue recover-terminal` no longer refuses a final-text-review `failed_permanent`
  YouTube row for a passed slot: it assigns the next free Waypost slot through the same
  allocator. Every other gate, and gate (f) for every other row kind, is unchanged.

## [0.3.80] - 2026-11-12

### Fixed

- `gomoveshift cleanup <project> --abandoned` now reclaims a run that `health backlog` gave up. Its `no-auto-resume` hold was read as an operator's "waiting" hold, and the age gate refused it too, so the 57 GB of a given-up drive stayed on the stage volume while the next drive failed the work-space gate 27.6 GB short. An operator's own hold still refuses.
- The LF work-space gate's "free space" hint now names the stage root it reports (`GMS_INTERMEDIATE_DIR=<root> gomoveshift cleanup …`) and the `--abandoned` form for a killed or given-up run. The bare `gomoveshift cleanup <project>` it printed searched the default stage cache, so a drive staged by `health backlog` under another root answered `Project not found`.

## [0.3.79] - 2026-11-12

### Fixed

- Every Facebook/Instagram Graph request now carries a `(10, 120)` s timeout unless its caller sets one; a dead connection hung `dispatch-queue --apply` for 21 h.

## [0.3.78] - 2026-11-12

### Fixed

- A GPS-less drive whose bracket route only proves the country no longer fails
  at the long-form burn. The OST-burn contract check refused any per-LF label
  equal to the drive-wide `--location`, so a bracket label of "United States"
  on a `--region usa` drive stopped the day after its master encode. The check
  now lets through an LF whose `per_lf_tier_evidence` records the label as the
  ladder's own award (bracket route or placeless operator label), and still
  refuses every other LF.

## [0.3.77] - 2026-11-11

### Changed

- redactcam pinned to `1937312`: each sampled frame now letterboxes its detection
  tiles once for the face and plate models, and runs the COCO model once for the
  vehicle and person detectors (both specs resolve to the same model, sha
  `5ad2aa77f7f6`). Detected boxes are byte-identical. Measured on a 20 s 4K clip
  under load: 4.82/3.64 fps before, 4.94/3.95 fps after.

## [0.3.76] - 2026-11-11

### Fixed

- Confirming an approved Page photo no longer opens or updates driving-short
  tracking records. Its platform identity remains in the publication queue.

## [0.3.75] - 2026-11-11

### Added

- Add an unwired single-Page-photo delivery consumer with a required trusted
  authorization port, atomic write-ahead attempts and retained-ID reconciliation.
  Uncertain writes remain held across crashes, retry exhaustion and ordinary
  cancellation/recovery; exact captions, bytes and Page identity stay bound to
  the approved item. Production publishing remains disabled pending the real
  approval consumer and explicit route activation.
- Add an explicitly injected general-content Reel consumer with exact approved
  bytes/caption/account binding, fresh authorization before finish, durable
  attempts and read-only recovery after uncertain writes. Production wiring
  remains separate.

## [0.3.74] - 2026-11-10

### Added

- Add an unwired Facebook Page-photo byte client with explicit publication intent,
  immutable JPEG hash binding and exact Photo/story/Page readback. Unknown writes
  are reported without retrying; readback failures retain known IDs. Public
  requests are tested offline only; production approval and durable queue wiring
  remain separate prerequisites.

### Fixed

- Checkpoint Facebook Reels finish before sending it, require literal confirmed
  success, and keep ambiguous results for read-only status reconciliation of the
  retained video ID. Queue recovery preserves unknown outcomes with backoff beyond
  normal retry limits instead of falsely declaring publication or permanent failure.
- Bind new uploads to their original Facebook Page before sending them. Legacy
  unknown accounts and changed credentials remain held without rewriting provenance.
- Facebook queued publishing now refuses unsupported drafts and incompatible
  state/time requests before acquiring an upload lease or contacting Meta.
  Future slots within the minimum scheduling lead wait until due instead of
  publishing early; at/after-slot drains keep their existing behavior.

## [0.3.73] - 2026-11-10

### Fixed

- `cleanup <project> --abandoned` now reclaims a run that `health backlog` superseded even when it is younger than `--min-age`. The supersede record (`superseded.json`) already says that run is dead, so the 7-day gate only held its space while the live run waited. The lock, hold and running-drive checks still apply.
- Facebook photo and carousel queue entries no longer use the Instagram media
  client or fall through to the Facebook Reels uploader. Unsupported Facebook
  photo delivery fails before reading media or calling an upload adapter;
  Instagram photo and Facebook video routes remain available.
- `photos sort` groups an intervalometer run outside the night sky, such as a dawn sequence, as one `sequence-<n>` with its own time-lapse. Before, look-alike bursts split it into several groups and loose shots. A run needs 24 or more frames of one category, at most 60 s apart, at a steady cadence.
- The upfront staging estimate (preflight and the hourly backlog) sized a drive at 1.5x its
  source while the day-master encode asks for the raw concat plus the master on top of the
  episode concats it keeps, 3x in all. A drive could launch, spend hours on scoring, then stop
  at the encode for lack of space. Both now read one `PEAK_CACHE_FACTOR` (3.0), so a drive that
  cannot fit is refused before it starts.

## [0.3.72] - 2026-11-10

### Fixed

- `photos sort` no longer files a dusk sky run as landscape. Without a solar track, "daylight" came from the clock alone (05:00-20:59), so 111 frames shot at 20:26-20:59 at 15 s / ISO 3200 / f/3.8 (EV100 -5.1, the night frames' own exposure) were far-focus "landscape". Subject recognition now reads the exposure: EV100 at or below -2 is night evidence, and daylight needs EV100 5 or more.
- `photos sort` no longer ranks lens-cap darks as night-sky shots. The night frames go through the stack's light/dark triage once; the darks move to a `lens-cap-darks/` folder, join no group, and show on the page as a count only. Darks shot within 15 minutes of a night session still calibrate its star trail and time-lapse.

## [0.3.71] - 2026-11-10

### Added

- `health backlog` publishes its region's audited drive: when the `auditing` drive's newest audit succeeded, the hourly tick runs `health publish` for it. A slot still outside Waypost's lead window is a noop ("audit passed: ... waits for its Waypost slot"), retried next tick; any other publish refusal is a refusal. Before, an audited drive held its region's slot ("audit in progress") until a person ran `health publish` inside the window.
- `photos sort` now makes one star-trail picture for every night session of 24 or more usable frames, into `trails/`, shown on the session's card between the stacks and the time-lapse. The session's frames are sorted into lights and lens-cap darks once for both outputs, and a resumed run builds only the trails that are missing.

### Fixed

- `gomoveshift cleanup` finds a drive `health backlog` staged (`<stages root>/<project>/<project>/_stages`), named or discovered. Before, only `<base>/<project>/_stages` was looked up, so cleaning a published backlog drive with `GMS_INTERMEDIATE_DIR=<stages root>` skipped it ("pipeline not complete") and freed nothing.

## [0.3.70] - 2026-11-10

### Added

- `photos sort` now makes a time-lapse video (with a poster picture) for every night session and for every burst of 24 or more look-alike shots, into `timelapse/`. Before, a night with hundreds of frames gave one stack per 19 frames and no video. Lens-cap dark frames are never used as lights, and a resumed run builds only the time-lapses that are missing.

### Changed

- The `photos sort` index page now shows one card per sequence (a night session, a long burst) instead of one thumbnail per frame. The card holds the stack or time-lapse, the frame count, the time span and the best frame, with the individual frames folded away. Each section shows its top 6 single shots, the page has a summary strip, and it uses a dark layout.

### Fixed

- `health backlog` reads a `health heal` resume of a backlog drive (`gms-heal-gms-backlog-<project>-<sha7>`) as that drive's newest audit run. Before, only the original `gms-backlog-<project>` job counted, so a drive that heal resumed to success still refused its region every tick ("audit failed", exit 2), naming the old failed run.
- `photos sort` filed daylight shots focused far away (15 m or more) in `other` when they were shot wide open or with a long lens. They now go in `landscape`, as a weak guess from the camera data alone.

## [0.3.69] - 2026-11-10

### Changed

- Waypost is pinned to its 0.6.0 release commit. The previous pin (the `bracket_gpx` commit) still carried version 0.5.0, so an existing install kept the old 0.5.0 code and the backlog refused `bracket_gpx` rows.

## [0.3.68] - 2026-11-10

### Fixed

- The final-text review backs a stateless county's country ("County Cork, Ireland") with the same measured region claim, so an Irish long-form title is no longer refused as `name_unbacked:title:ireland`.

## [0.3.67] - 2026-11-10

### Fixed

- Night stacks now tell real dark-sky frames from lens-cap-on darks. On the 2026-11-09 card the cap-on test had it backwards: every real frame of seven night groups was refused as "lens cap on" ("0 usable of 19"), while the end-of-run darks shot in the same sequences passed as usable. A frame at the sensor's black floor is now judged by how many star-sized bright spots survive an erosion that removes hot pixels: 20-383 on the card's real frames, 0-5 on its darks.
- Night stacks on sparse star fields now keep frames the old fit threw away. On the 2026-11-09 card, night groups with about 90 stars a frame stacked only 3-4 of their 15-19 good frames: the old 4-number fit (shift, turn, scale) could not follow the lens bending stars near the corners as the sky drifted, so the outer-corner check refused it. Those frames are now fitted with the lens-aware model chunk combining already uses, against the same checks, which are not loosened.

## [0.3.66] - 2026-11-10

### Fixed

- `photos sort` panoramas no longer fail on RAW cards with "could not be read as an image":
  the stitcher is now handed the developed JPEGs the run wrote instead of the camera RAWs,
  which `cv2.imread` cannot open.
- A Short whose last bin holds no fix of its own (the next fix lands just past
  the cut, inside `GAP_S`) no longer refuses its county label: a county-less
  bin with no county-bearing bin on one side takes the nearest source fix
  outside the cut on that side, the same stand-in a head or tail gap already
  uses, and only for a stateless county in one country. Short windows now
  carry those outside fixes (`short_route_window`).

## [0.3.65] - 2026-11-10

### Fixed

- A route-claim reverse lookup that fails (a timeout, a dropped connection) is retried after
  5, 15 and 45 s before its sample counts as unresolved. One timed-out lookup during a network
  blip had refused a Short label the GPS supports and failed the whole day after its encode.
  A lookup that keeps failing is still unresolved, and a lookup that answers with nothing is
  not retried.

## [0.3.64] - 2026-11-09

### Fixed

- `photos sort` no longer hangs with nothing developed: its develop workers are now spawned
  instead of forked, so they do not inherit the OpenMP lock state rawpy left in the parent
  while measuring corrections.

## [0.3.63] - 2026-11-09

### Added

- `gomoveshift.pipeline.photos.aesthetic`: a local, CPU-by-default aesthetic scorer for judging the most
  striking photos. CLIP ViT-L/14 (int8 ONNX) plus the LAION aesthetic head, both pinned by size and sha256 and
  downloaded only by an explicit `fetch_models()`; the head is read without torch through a restricted
  unpickler. `AestheticScorer.score` returns the raw ~1-10 value, `score_unit` a 0-1 clamp.
- Photo subject recognition gains `close_up`: a frame focused within 3 m (about 10 ft), or shot on a macro lens or at 0.25x or more implied magnification, reads as a close-up (0.65, 0.75 with a macro signal). It ranks after the astro rules and before wildlife, so a long lens focused near is a close-up, not wildlife. `CaptureOptics` carries `focus_distance_m` and `lens_model`, and `recognise_photos` accepts an `optics` mapping to supply them. Operator subject sidecars accept `close_up`; look routing is unchanged.
- `gomoveshift/pipeline/photos/quality_order.py`: a per-category quality score for
  ordering shots inside a category (never for excluding one). It scores the developed
  image: sharpness and clipping, star count, star sharpness and trailing for a night
  sky, and a category signal (landscape colour and sky, night-sky darkness and
  foreground separation, close-up subject isolation). An optional aesthetic score
  blends in at weight 0.5. The result carries every named component for `ranked.csv`.
- `gomoveshift photos sort <folder>`: dedupe, classify and develop a whole folder of photos into the fixed `photos.sort_root` (default `/mnt/d/camPics_output`). Renamed or re-offloaded copies and shots seen in an earlier run are listed in `duplicates.csv` instead of being processed again (`--reprocess` overrides); each remaining photo is developed into a category folder (`night-sky`, `landscape`, `close-up`, `wildlife`, `portrait`, `long-exposure`, `hdr-source`, `other`) in capture order, with `run.json`, `ranked.csv`, `skipped.csv` and a static `index.html`. `--dry-run` prints counts and a time estimate and writes nothing; `--index-only` seeds the ledger from folders already sorted by hand. Refuses (exit 2, nothing decoded) when the folder is missing, the output drive is not mounted, or the two paths nest. Takes the shared media admission fence and runs at low priority.
- Photo duplicate detection building blocks (not yet wired to a command): an exiftool capture reader (body serial, shutter count, focus distance, lens; Pillow fallback with a warning when exiftool is missing) and a dedupe module that collapses renamed or cross-folder copies of one shot by capture identity (RAW kept over JPEG), hashes only frames without an identity, and remembers processed shots in a sqlite ledger across runs.
- `photos sort` tags scene groups in `ranked.csv` (`group_id`, `group_best_rank`): night
  sessions, exposure brackets, panorama runs (new detector: same settings, at most 8 s
  apart, three or more frames) and look-alike bursts inside a category. It then builds
  `hdr/`, `pano/` and `stacks/` outputs one at a time, best night session first, rewrites
  `index.html` as each lands, and skips night stacks with `--no-stacks`. A failed group is a
  `skipped.csv` row. `run_sort(resume=...)` finishes only the unfinished groups.
- `photos sort --resume <run folder>` finishes an earlier run's unfinished stacks, HDR
  fuses and panoramas without re-developing or re-scoring.
- `gomoveshift photos sort` now scores every developed shot and orders each category by quality: technical
  sharpness and clipping (plus stars for a night sky), a per-category signal, and the local aesthetic model.
  Files are renamed `NNN-<stem>.jpg` with NNN the quality rank (1 = best); `ranked.csv` carries every
  component, and `index.html` shows each section in rank order with the total under each thumbnail. The
  aesthetic pass runs once per run on the CPU (2 threads), caches by source sha256 in the ledger, and
  never takes the shared GPU lock, so it cannot hold up a GoMoveShift render.
- `gomoveshift photos fetch-models`: the explicit, hash-checked download of the aesthetic weights.

### Changed

- The bracket route (`--bracket-gpx`) caps the gap between its two fixes per level (`BRACKET_MAX_GAP_H_BY_LEVEL`): a county or state still needs fixes at most 36 h apart, a country at most 48 h. A gap past a level's cap drops the label to the next broader level both fixes agree on, so two day tracks a day apart (≈ 44 h) inside one county name the country instead of being refused. Over 48 h is still refused.
- Pinned Waypost (`seo-manager`) to `d74f50a` (Back-Road-Creative/waypost#109). A drive backlog row may carry `bracket_gpx: [before, after]`, which the backlog launcher hands to `--bracket-gpx` (#269); before this pin the loader refused the key.
- `photos sort` drops to the lowest CPU priority (`nice 19`, was 10) so it never slows a
  GoMoveShift render running on the same machine.
- `photos sort` no longer has a `--gpu` flag: the aesthetic pass always runs on the CPU and the
  sort never takes the shared GPU lock, which the GoMoveShift drives hold.

## [0.3.62] - 2026-11-09

### Added

- `--bracket-gpx BEFORE AFTER`: the specificity ladder's bracket-route tier, fed for
  the first time. A GPS-less drive's on-screen label is COMPUTED from the last fix
  recorded before the footage and the first fix after it (each a `.gpx` or a GoPro
  recording): the narrowest region both fixes reverse-geocode to (same county →
  "County, State" / "County, Country"; else the state; else the country), burned on
  every LF, awarded tier 3 (county) or 4 (state/country) with the whole basis (both
  fixes, their gap, both geocodes) on `state.bracket_route`, in the ladder evidence
  and in the provenance sidecar. Refused when the fixes are out of order, more than
  `BRACKET_MAX_GAP_H` (36 h) apart, a footage date lies outside them, a geocode
  misses or they share no region; refused beside `--location`, `--per-lf-location`,
  `--day-gpx` or `--placeless-label`. `check_specificity_ladder` passes only the
  computed text; the OST system review agrees with it, so the drive does not wait
  on a person. Backlog rows carry the pair as `bracket_gpx` (the launcher skips a
  row whose files are missing or that also types a label). Until now a drive with
  no fix at all could carry only a claim-free placeless label even when the yaml
  notes recorded where the surrounding GPS put it.

## [0.3.61] - 2026-11-09

### Changed

- redactcam pinned to `ce6a1c2`: stage-1 detection decodes the day master through
  ffmpeg NVDEC (`-hwaccel cuda`, `hevc_cuvid`/`h264_cuvid`/`av1_cuvid`) piped as
  bgr24, falling back to `cv2.VideoCapture` when ffmpeg, the cuda hwaccel or the
  cuvid decoder is missing, the probe fails, the clip is rotated, or the run resumes
  from a checkpoint (`start_frame > 0`). Measured on a 4K60 HEVC master: 18.1 fps
  cv2 vs 31.8 fps NVDEC. `REDACTCAM_DECODE=cv2|nvdec|auto` overrides.
  `tests/test_redactcam_parity.py` pins the new `decode="auto"` default.

## [0.3.60] - 2026-11-09

### Fixed

- A placeless label may say nothing the footage cannot prove, so `--placeless-label` now refuses any word outside `PLACELESS_NO_CLAIM_WORDS` (scenery, weather, time of day, road kind) at argparse, naming the claiming words, instead of burning it into the OST for a person to catch at the audit gate. A `drive_backlog.yaml` row carrying such a label was skipped silently; `gomoveshift health check` now opens a `placeless_label_unverifiable` incident (row, label, claiming words) for it, open while the yaml carries the label and closed once it does not. The other rows still launch.
- A corrected `--placeless-label` now replaces the old text on resume. The new label was applied to `state.placeless_label` only, while the checkpoint brought back each LF's old label in `per_lf_locations`, `per_lf_ost_text` and `per_lf_titles` and a Phase-D-only resume reused finals already burned with it (a claiming label such as "Through The Valleys And Ridges" survived its correction to "Somewhere On The Road"). A resume whose label differs from the text any LF carries now rewrites every LF's label, drops `phase_bc_day_first` and `phase_d` so the LFs re-burn and the thumbnails and titles re-render, clears `per_day_completed` and the OST audit confirmations (state pass and hash, system-review records, `ost_audit_<date>.json` and `*.confirmed`), so a confirmation of the old text cannot carry over. An unchanged label is untouched.

## [0.3.59] - 2026-11-09

### Added

- `health backlog` reads a row's `per_lf_locations` (1-based LF index to label) and `location` (Waypost 0.5.x `BacklogRow`) and hands them to the drive as `--per-lf-location <i>=<label>` / `--location <label>`, so a GPS-less recording with no day track (`nctopa-2026-03-05-rec0063`) launches from the backlog with the operator's labels typed once into the row instead of a hand launch. The row is checked against the drive's own label rules before any render (`location_labels_skip_reason`): a label the parser would refuse skips the row at the backlog with the parser's reason, and the row behind it still launches. The drive still waits for a person at the OST audit gate.

## [0.3.58] - 2026-11-09

### Fixed

- A stateless-county long-form label with its country tail ("County Cork, Ireland", the label the pipeline itself builds) now gets region facts at the pre-render title gate instead of refusing the encode with `facts_unavailable`; `region_label` appends the country for a single Irish county as it already did for a pair.

## [0.3.57] - 2026-11-09

### Added

- `gomoveshift cleanup <project> --abandoned` reclaims a killed or superseded run's
  whole `_stages/` dir, which the plain `cleanup` could only skip as "Pipeline not
  complete". The dir qualifies only when every rule holds — not a symlink, no
  `no-auto-resume` hold, no run lock held by a live pid, no `gomoveshift drive`
  running anywhere, old enough for `--min-age` — and the first failing rule is the
  `SKIP` reason. Dry run by default; `--confirm` re-checks and removes that one dir.
  A project name is required. Without the flag the incomplete-project `SKIP` line
  now names `--abandoned`.
- `gomoveshift drive --from-recipe <path-or-project>` relaunches a drive from its own
  `<stages>/resume.json`: the recipe's argv and `GMS_INTERMEDIATE_DIR` replace the command
  line before parsing, so the relaunch reaches the stage dir the run used instead of a fresh
  one. A bare project name resolves to the one live recipe under the stages root (none or
  several refuse). Only `--phase`, `--publish`, `--lf-day`, `--lf-publish-date`,
  `--skip-upload`, `--no-youtube-upload`, `--force` and `--no-tmux` may be added; `--fresh`, a
  directory, any other flag, a conflicting `GMS_INTERMEDIATE_DIR` in the environment or an
  unreadable recipe refuses with exit 2.
- Guide/destination signs ("EXIT 283 Woodstock 1 MILE") are now an advisory `destination` sign claim with the stated distance. The verifier forward-geocodes the place (with an N/W initial variant for OCR misreads) within `sign_verify_destination_max_km` (default 80) of where it was read and may corroborate; it never conflicts and never feeds a label.
- `--label-dry-run` suggests a sign-derived label for an LF with no GPS county vote: beneath `<no GPS — --per-lf-location override required>` it prints the county label `sign_label.explain_sign_label` allows from the LF's own road signs, with a copyable `--per-lf-location 'INDEX=LABEL'` form, or every rule that refused one (`none (N sign hit(s))`; `unavailable (<error>)` when bucketing failed). Suggest only: nothing is written into the override map or the state, and a GPS-bearing LF keeps its `sign evidence` verifier block instead.
- The Phase A sign pass logs progress every 50 sampled seconds per day (done/total, hits, elapsed, ETA) and counts the stage each sample reached (sampled / grabbed / region / ocr_text / claims); the counters ride on the day summary and the A6 line and persist as `state.sign_pass_stats`, so a day's `0 hit(s)` can be read as "0 frames decoded" or "0 sign regions" without re-reading the footage.

## [0.3.56] - 2026-11-08

### Added

- `--day-gpx` now covers GoPro footage. A GoPro whose GPMF never locked (`nctopa-2026-03-05-rec0063`: 13 chapters, zero fixes) had no GPS at all and could only be labeled by hand; the day-GPX slicer now cuts a phone track into one sidecar per `GXccNNNN.MP4` chapter, starting a recording at its chapter 01 `creation_time` (UTC, so `--camera-utc-offset-hours` is refused) and each later chapter after the earlier chapters' durations. GoPro ingest reads those sidecars for an episode whose own GPMF does not cover every chapter, merged into one track and tagged `external` so Phase A runs the GPX-video correspondence gate; an episode with GPMF on every chapter keeps its GPMF. Sidecars beside only some chapters, a missing chapter 01 or `creation_time`, and a directory mixing GoPro and `VID_` names are refused.

### Fixed

- A day-GPX-sliced track is judged at a 30 s fix gap (`route_claims.DAY_TRACK_GAP_S`, one evidence bin), not the 5 s GPMF rule. The slicer's sidecar is a phone logger's track with holes of a few seconds while the phone sleeps; judged at 5 s, `ireland-2025-09-17-baltimore-clonakilty` lost 1085 s to the GPS-gap cut and fell under the 3600 s part floor on footage with GPS throughout (longest hole in the day track: 20 s). The tolerance follows the GPX `creator` (`GPSData.creator`, kept by the parser and the checkpoint; the GoPro sidecar merge now writes the slicer's marker too) and is applied on both sides of the contract: the planner mask and the Phase-A floor check (`day_fix_gap_s`: the stricter value when a day mixes GPMF and day-track episodes), and the route-claim gate (`RouteWindow.gap_s`; `gap_threshold_s` records every value used). GPMF tracks and tracks of unknown origin keep 5 s; Shorts and superlong parts keep 5 s.

## [0.3.55] - 2026-11-08

### Fixed

- The resumed-Phase-A sign back-fill now reads the footage. The checkpointed ingest plan is a shallow rehydrate whose `episodes` are the serialized dicts, so `group_episodes_by_day` dropped every one and the pass logged "0 hit(s) across 0 day(s)" in under a second without decoding a frame (seen on `nctopa-2026-03-05-rec0063`). The back-fill resolves the plan the way the day phase does, from the parallel state arrays, before the pass samples it. A pass that groups zero days is no longer recorded as evidence, and a checkpoint already holding `{}` is read again on its next resume.

## [0.3.54] - 2026-11-08

### Fixed

- A resume with Phase A checkpointed now reads a GPS-less drive's road signs. `PhaseA.run` is never re-entered once `phase_a` is in `phases_completed`, so the A6 sign pass (on by default for a GPS-less drive since the previous release) never ran for a drive parked past Phase A, and `--label-dry-run` and the pre-encode sign gate saw no evidence. The orchestrator's resumed-phase branch now calls the same pass body (`sign_pass.run_sign_pass`) from the checkpointed ingest plan, episode paths and rebuilt GPS traces, saves the evidence, and only then prints the dry-run. Footage already read is never decoded again; `--no-sign-verify` still wins.

## [0.3.53] - 2026-11-08

### Added

- `analysis.sign_label.derive_sign_label`: a county-level label ("Colleton County, SC") derived from an LF's road signs, for an LF the camera never located. It is produced only when at least `sign_verify_min_corroborating_hits` (default 2) sign hits from distinct seconds name one county, no other county is named, exactly one state is named, and the LF has zero GPS fixes; otherwise it refuses with a reason naming the rule. The label carries its evidence (hit count, seconds, sign texts) for tier evidence and the OST system review. This release only derives; a later change writes it into the per-LF labels and shows it in `--list-lfs`.

### Changed

- `ocr.parse_sign_claims`: a full state name is a state claim only beside a place claim ("Colleton County South Carolina") or a boundary cue ("Welcome to", "State Line", "Entering", "Leaving", "Welcomes You"). A destination on an interstate guide or distance sign ("Winchester / West Virginia / Exit 310") is no longer a claim about where the camera is, so it can neither mislabel a GPS-less LF nor raise a false state conflict.
- A drive with a GPS-less episode now reads its road signs by default. The sign OCR pass was opt-in (`--sign-verify`), so a drive the camera never located (`nctopa-2026-03-05-rec0063`: 13 chapters, zero locked fixes) rendered with no evidence of where it was. The operator's decision still wins: `--no-sign-verify` turns it off, `--sign-verify` turns it on for any drive. A GPS-less day is sampled every `sign_verify_gpsless_sample_period_s` (default 10 s) instead of the flat 120 per day, and EasyOCR runs on the GPU when torch sees one.

### Fixed

- `health backlog` launches a GPS-less row only when its `placeless_label` claims nothing (every word in `PLACELESS_NO_CLAIM_WORDS`, e.g. "Somewhere On The Road"). A descriptive label ("Through The Valleys And Ridges") is skipped at the backlog, before any render, with the words it claims named in the skip reason, and the row behind it still launches. `nctopa-2026-03-05-rec0063` had rendered that label over a drive that is mostly divided interstate and farmland; the label was operator-typed and nothing measured it. A label outside the placeless vocabulary is now also refused at the backlog instead of failing the launch job at argparse.
- `health backlog` now retires and holds a rowless dead drive even while a drive is running. Before this, heal's resume of that same dead drive started just before each hourly backlog run, so the backlog stopped at "a drive is running" every hour. The hold was never written, and the next mirror SHA brought the same resume again, so neither region's backlog ever launched. The text output now also prints the `retired` and `held` lines, so the cron log shows them.
- CI caches the pinned ffmpeg tarball under a key built from its checksum, and retries the download. On 11-08 the release host answered 504 and every test shard went red at "Install ffmpeg". A cached tarball is still checked against the pinned checksum.
- `health check` and `health backlog` no longer treat a drive stopped at the OST audit gate (exit 5, `DRIVE WAITING:`) as failed. No `drive_failed` row is filed, so `health heal` stops re-resuming it onto the same gate on every mirror SHA. The backlog names the sidecar to review and the `.confirmed` marker to create, then resumes the drive from its stages on the next run once the marker exists.
- `--ost-system-review` now passes a GPS-less drive run with a claim-free `--placeless-label`. Before, route claims had nothing to measure, so the long-form, Shorts and superlong gates always waited for a person to create `.confirmed`, even though backlog drives already pass the flag. An unmeasured LF, Short or superlong part (no lower-thirds) whose exact text is the drive's placeless label gets an `agree` review only when every word of that label is in `content_gates.PLACELESS_NO_CLAIM_WORDS` (no scenery, weather, season or time of day, e.g. "Somewhere On The Road"). A descriptive placeless label ("Through The Quiet Hills") and any other unmeasured text still wait for a person.

## [0.3.52] - 2026-11-08

### Fixed

- Phase A now refuses a full_drive day that the GPS-gap cut alone leaves under `full_drive_part_min_sec`, before the GPU scoring pass. The planner refuses that day anyway, since the stop mask can only cut more, but it used to do so only after scoring had run. On the 03-04 drive the new check gives the planner's own 2889 s against the 3600 s floor. A GPS-less day is never refused by this check.

## [0.3.51] - 2026-11-08

### Fixed

- When phase_bc can't build a drive plan, its error now gives `build_drive_plan`'s own reason. One example: "kept (stop-masked) footage 2889s is under full_drive_part_min_sec=3600s". The old message said "despite complete inputs ... Re-run with --fresh", but a fresh run hits the same refusal. The real cause appeared only in an earlier WARNING line. The old wording stays only for a failed build that recorded no reason.

## [0.3.50] - 2026-11-08

### Fixed

- A drive that `health backlog` retires is no longer re-resumed by `health heal` on every new mirror SHA. Before this, the dead 03-04 audit was resumed three times (jobs ba3a9dbf, 15c1c9b0, 1affffde), and each run held the heavy slot for about 35 minutes while the backlog waited. Retiring now writes the `no-auto-resume` hold beside each of the drive's resume recipes, and heal already refuses a held recipe. A drive already `failed` in the store with no backlog row gets the same hold on the next run, and the result lists each held stage dir under `held`.

## [0.3.49] - 2026-11-07

### Fixed

- `health backlog` no longer stalls a region on a failed audit whose row was dropped from `drive_backlog.yaml`. That drive could not be relaunched or superseded: `--supersede` refused because the row was not in the backlog. So every call refused until someone ran `set-status failed` by hand. Now the store row is set `failed`, the result lists it under `retired`, and the next row launches. A dry run only lists the retirement.

## [0.3.48] - 2026-11-07

### Fixed

- `health` no longer reports "a drive is running" because of its own arguments. With no live job record, the process check matched any `gomoveshift` command line containing " drive ", so `health backlog --supersede ... --reason "queue next Ireland drive"` blocked itself. Now it matches only when `drive` is the subcommand.

## [0.3.47] - 2026-11-07

### Fixed

- Shorts YouTube descriptions no longer open "Through the windshield …": the plan grammar gate refused a lead starting with a bare preposition and failed the whole publish plan. The lead is now "Over the hood", and a test checks every lead against the gate.

## [0.3.46] - 2026-11-07

### Fixed

- The `🗺️ Through:` line drops the LF's own label when it is the trailing qualifier of a region name, so an LF whose location was broadened to a state lists `Polk County, Henderson County` instead of repeating `North Carolina` per county and failing the description redundancy gate (US-64, 2026-11-07).

## [0.3.45] - 2026-11-07

### Fixed

- A Phase-D-only resume of a checkpoint whose burn label the route-claim check broadened now gives that LF the broadened text as its location, read from the sealed review in state. Before, the saved county reached Phase D and failed the location invariant after the encode (US-64, 2026-11-07).

## [0.3.44] - 2026-11-07

### Fixed

- `health heal` resumes a drive at most once per recipe per mirror SHA. Before, `health check` filed each failed heal job as a new incident row and heal resumed that row again on the same code, so one deterministic failure re-ran every hour and its live job kept deferring the staging sync that carried the fix. A heal of a heal no longer repeats `--skip-upload --no-youtube-upload`.

## [0.3.43] - 2026-11-06

### Fixed

- When the route-claim check broadens a long-form's burned label (for example to the state), the LF's location label now broadens with it. Phase D used to keep the narrower county on the `📍 Location:` line, so the location invariant failed after the full encode (US-64 LF 1: burn "North Carolina", location "Transylvania County, North Carolina", Henderson County 37% of the footage).

## [0.3.42] - 2026-11-06

### Fixed

- `health publish` books a Waypost slot for every long-form a drive rendered. It refused any drive the store did not list with exactly one long-form, and `health backlog` lists every drive with one, so a two-long-form drive would have got one booked slot while Phase D dated its second long-form a week later with nothing booked. The count now comes from the audit's `drive_plan.json` (`regular_lfs`); a count that differs from the store is written back before the claim, and a drive with no readable plan is refused before any write.

## [0.3.41] - 2026-11-06

### Fixed

- A second drive at the same place no longer has its shorts refused by `enqueue-plan`'s `cross-batch-repeat` rule. The YouTube description led every short with the fixed "POV driving through {place} Pt.N", whose first six words are the same for every drive there, and the caption openers could repeat one another project had already spooled. Caption openers now skip any opener whose first six words match text spooled in the last 60 days, read-only from the queue, and the description lead rotates through 14 phrases in the same way.

## [0.3.40] - 2026-11-05

### Fixed

- The day-GPX slicer no longer refuses a drive whose recording ends in a short chapter. Its 15 s + 120 s padding was over the span gate's 120 s floor for any clip under 540 s, so a fully covered 198 s last chapter failed as "GPX likely belongs to a different drive". The tail now shrinks (down to 105 s) to fit the unchanged gate.
- A YouTube long-form upload now gets its 5 retries for each 256 MB chunk. Before, every chunk that uploaded used up one of the 5, so an LF over 1.25 GB failed on its first network timeout with no retry. Kenmare (about 8 GB) failed this way twice.

## [0.3.39] - 2026-11-05

### Fixed

- `health heal --recipe` on a drive whose recipe row `health check` had already resolved did
  nothing and said nothing. Registering the recipe now reopens that row (stamped `reopened_at`,
  attempt history kept), so the heal runs.
- An open `drive_failed` row filed before `health check` read a job's own `output.log` kept a null
  `resume_recipe` forever, so `health heal` refused it ("no readable resume.json") on every pass.
  `health check` now fills a missing `resume_recipe` or `log_path` from the current detection.
- `health publish` approved and claimed a drive whose checkpoint the current code re-runs (Kenmare: `phase_bc_day_first` 3 → 4 after its audit), so Phase D refused its prerequisite after the slot was booked. It now refuses before any write, naming the stale phases, so the drive gets re-audited first.
- A drive whose `health publish` job ended without uploading was left `failed` in the schedule
  store, and `health publish` refused anything not `auditing`, so nothing could publish it again.
  `health publish` now reopens a `failed` drive with no upload receipt to `auditing` and claims a
  slot again; every other check still applies.
- A `ready` drive already uploaded outside a claim (Beaufort: its receipt under the run dir, its booking under `src`) sat first in Waypost's claim line, so `health publish` refused every newer drive in the region. `health publish` and the hourly `health check` reconcile now retire such a drive from its receipts through Waypost's `retire_published` (booking adopted, drive `complete`); a receipt Waypost cannot book leaves it `ready`.

## [0.3.38] - 2026-11-05

### Fixed

- The backlog launcher now passes a row's `placeless_label` to `drive` as `--placeless-label`. It used to drop the field, so a no-GPS row launched with no label and the place gates refused it.

## [0.3.37] - 2026-11-05

### Fixed

- `publish-journal --allow-day-create` left `trip.end_date` and `trip.duration_days` behind when it added a day after the trip's end, so the site's `journey-integrity` check failed with `day-count-mismatch`. It now moves `end_date` to the new day and recomputes `duration_days` (end - start + 1), the same rule `extend_adjacent_journey` uses (now one shared `set_trip_end`). A day created before `trip.start_date` is refused, since moving the start would renumber published days. Re-running the same `--apply` repairs a trip block already out of range with its days, even when every LF is already present; a dry run reports the repair without writing.
- `health heal` no longer relaunches a failed drive with `--phase <letter>` (the drive CLI's single-phase mode). A drive that failed in phase A or B/C used to pass that one phase and then fail the DoD gate (`lf_count 0 < 1`) because the later phases never ran. Heal now runs the plain audit-only resume, which runs every phase the checkpoint does not hold, and no longer refuses a failure whose phase it cannot map.
- A backlog drive job's `drive_failed` incident now gets its resume recipe, phase, gate and error line. The drive check reads the job's own `output.log` beside its `job.json` as well as the `expect` list, which for a backlog job is an artifact glob rather than a log, so heal no longer refuses "no readable resume.json for this incident".

## [0.3.36] - 2026-11-04

### Fixed

- `gomoveshift health heal` re-audits a drive whose checkpoint was stamped by an older phase code version (for example after `PHASE_BC_CODE_VERSION` moved to 4) as a full audit-only resume instead of `--phase D`, which stopped at the prerequisite check. Renders are reused by fingerprint; the attempt records `stale_phases`.

## [0.3.35] - 2026-11-04

### Added

- An Irish county claim ("County Cork") on a route with GPS gaps is proven on Tailte Éireann's pinned 2026 statutory county map (CC BY 4.0, © Tailte Éireann) instead of refused for want of a US Census boundary. The map is downloaded only over https from the three ArcGIS hosts in `docs/pipeline/84-network-allowlist-credential-stores.md`, checked against its SHA-256 and cached. Every fix must sit at least 250 m inside the county beyond the speed and error bound, which covers a recording made before the 2026 map. `BOUNDARY_REVIEW_VERSION` is `tiger2026-tailte2026-bounded-v2` and `PHASE_BC_CODE_VERSION` is 4, so a resumed drive rebuilds its route record with the proof.

### Changed

- Pinned Waypost (`seo-manager`) to v0.5.0 (`2ce9f47`, Back-Road-Creative/waypost#106, #107), whose final-text review accepts the Tailte Éireann proof.

## [0.3.34] - 2026-11-03

### Fixed

- `health backlog --supersede --dry-run` now prints `would supersede <from> -> <to>`. It used to print `superseded`, though a dry run moves nothing.
- The pre-encode location invariant now accepts a state label, such as `North Carolina`, when that one state holds every material county. That label is the route gate's own fallback when no county can be proven. The invariant used to refuse it as "omits Henderson County", so two gates contradicted each other and the drive stopped before encode.

## [0.3.33] - 2026-11-03

### Fixed

- A region-only long-form title for a country with no states (an Irish county,
  "County Cork in 4K") now carries Waypost title facts. Before, only a US
  "County, ST" label could match, so every Irish region title was refused before
  the OST burn as `facts_unavailable`. The county must still pass the route gate,
  and its retained footage must resolve to exactly one known country.

## [0.3.32] - 2026-11-03

### Added

- `drive --placeless-label TEXT` ships a drive with no GPS fix at all under an on-screen label that names no place (for example "Somewhere Between"). The label is held to a fixed vocabulary at parse time (letters, spaces and apostrophes, 1-40 chars, no place names, digits or "to"), is refused beside `--location`, `--per-lf-location` and `--day-gpx`, and every LF is awarded the ladder's tier 5 with the recorded reason `placeless_operator_label`. The specificity-ladder gate re-checks the vocabulary, so a place word fails even when the placeless flag is set; every label that does name a place is still checked against the trace.

### Fixed

- `health backlog` skips a row the render gate refuses (a `full_drive` day too short to fill a
  part) and launches the next eligible row, instead of refusing the region on every tick. The
  skip is listed with its `render gate:` reason; with no eligible row behind it the region is
  still `refused`.
- Locked-GPS coverage no longer scores a variable-rate phone or enhanced GPX as
  sparse. A gap of up to 10 s between two consecutive fixes now counts as
  covered; longer gaps still count as dead, and a 1 Hz GoPro trace scores as
  before. The fully tracked Ireland day 11 drive went from 41% (below the 60%
  tier-1 bar, so its place-name title was refused) to 88%.

## [0.3.31] - 2026-11-03

### Added

- `health publish <project> --region R --stages-root S`: the single operator command that approves
  an audited drive in Waypost, claims its long-form slot and launches the Phase D upload with that
  slot's date. The hourly `health check` closes the claim when the job ends: complete when an upload
  receipt exists, failed (booking released) otherwise. Refuses while an older ready drive sits ahead,
  since Waypost claims a region's oldest ready drive. (#179)

## [0.3.30] - 2026-11-02

### Fixed

- `health backlog` no longer refuses to relaunch a `day_gpx` row whose earlier drive got as far as
  slicing the day GPX: the slicer's own `<stem>.gpx` sidecars beside the chapters in
  `<sources root>/<project>` match the row. Any other extra file, or a `.gpx` the slicer did not
  write, is still a mismatch.

## [0.3.29] - 2026-11-02

### Fixed

- `health backlog` asks the drive's raw-duration gate before it supersedes, launches or books
  anything: a `full_drive` row whose day of raw footage is under `full_drive_part_min_sec` is
  `refused` (`render gate: …`), in a dry run too. Before, the launch went through (and a
  `--supersede` moved the old run aside) and the drive refused the day only after it started,
  leaving an `auditing` store row for a render that could never happen.
- `health backlog --supersede <project>` also replaces that row's failed audit (store row
  `auditing`, newest job not succeeded): the run is set aside and the row relaunches as the
  manifest now reads it. Before, a failed audit could only be resumed with its old arguments.

## [0.3.28] - 2026-11-02

### Fixed

- `health backlog` no longer counts a drive that is already uploaded (a `youtube_uploads.json`
  with a video id at its output root or one level down) as holding or covering a long-form slot,
  so a published drive whose Waypost store row went stale no longer blocks the next launch. The
  result lists such drives under `published`. (#177)
- `health backlog --supersede` also sets aside a dead sibling run: an earlier run of the same
  footage under another project name. It still refuses a sibling with an operator hold, with upload
  records, or in the schedule store or content ledger. Every move is recorded in each
  `superseded.json`. (#178)

## [0.3.27] - 2026-11-02

### Added

- `health backlog --supersede <project> --reason <text>`: a row whose own earlier run is stale
  (for example rendered on an older release) moves that run's stage root and output dir to
  `_superseded/` with a `superseded.json` record and launches fresh, instead of being skipped as
  already staged. Refused for a published or booked project, an output with upload records, or
  any row but the region's next.

## [0.3.26] - 2026-11-02

### Added

- `gomoveshift clip-claims backfill OUTPUT_ROOT... [--apply]` rebuilds the clip-claims registry from past outputs: every project folder with an `lf_provenance.json` whose long-form has a `video_id` in `youtube_uploads.json` gets its source clips claimed, so the Phase A reuse gate also sees footage published before the registry shipped. Dry-run by default, idempotent, and a folder without `lf_provenance.json` is reported skipped, never guessed.
- The pre-render review gate now refuses a bare county/region title (for example "County Cork in 4K") when the channel already has a title naming that county/region; a title naming a town or a from-to route is still allowed.

### Changed

- `clip-claims backfill` now also covers outputs written before `lf_provenance.json` named source clips: with no per-LF clips (or no provenance file) it claims the camera files named in the folder's `drive.log` for every uploaded long-form, tagged `basis: drive_log_project`. The reuse gate matches clip names by case-folded stem (a `GX010064` claim catches `GX010064.MP4`) and its refusal marks a whole-project claim as coarse.
- `--day-gpx` no longer needs `--camera-utc-offset-hours`: the slicer measures the offset from each recording's first-chapter ffprobe `creation_time` (filename local time minus UTC). It refuses, naming the clips and values, when a clip has no `creation_time`, recordings disagree, the value is not a whole multiple of 15 min (within 60 s) or lies outside -12..+14 h, or the slice fails the Phase-A gate. A given offset that disagrees with `creation_time` is now refused instead of warned about. `health backlog` passes the flag only when the manifest row sets it.

### Fixed

- `drive` now refuses a real render unless `health backlog` started it (`GMS_LAUNCHED_BY=health-backlog`); `--dry-run`, `--list-lfs`, `--label-dry-run` and `--preview` are exempt, and `GMS_ALLOW_MANUAL_DRIVE=1` is the logged operator override. `health backlog` also refuses to launch when the render interpreter's framegrade is older than the newest `vX.Y.Z` release tag (`GMS_RELEASE_REMOTE` overrides the remote), or when either version cannot be read.
- The same gate accepts every tracked launcher, not only the backlog: `GMS_LAUNCHED_BY` may be `health-backlog`, `health-heal` (a heal resume), `console` (the console job store) or `hostworker` (set by the worker itself on spooled drives, never taken from the request). An unknown value is refused and named.
- A long-form whose Waypost title decision is `facts_unavailable`, or whose locked-GPS fix density is under the 60% tier-1 floor, now stops before the OST burn instead of falling back and burning an unproven place name. `GMS_ALLOW_UNPROVEN_TITLE=1` overrides.

## [0.3.25] - 2026-11-01

### Added

- Phase A now refuses a drive whose camera files another project already published, before the concat/encode. Claims are recorded in `clip_claims.jsonl` beside the SEO events ledger when a long-form gets its YouTube id; `GMS_ALLOW_CLIP_REUSE=1` overrides with a warning.
- `lf_provenance.json` now names the camera recordings each long-form was cut from: `source.clips` per LF (name, path, size, episode, offset, duration) and a top-level sorted `source_clips` list, so footage reuse across projects can be checked.

### Fixed

- The duplicate-title gate (review gate's exact-duplicate check, Phase D title dedupe and the title kit) now reads the live-catalog snapshot as well as the analytics ledger, so a title only the catalog knows no longer slips through.

## [0.3.24] - 2026-11-01

### Added

- The shipped GoMoveShift brand runs the `fb_hashtags` Facebook caption experiment from 2026-11-02 for 45 days: arm A composed caption with no generic hashtags, B adds 2 location hashtags, C the June-style set. Each arm reports a median reach once it has 20 settled, measured shorts.

## [0.3.23] - 2026-10-31

### Fixed

- A GPS gap that runs to the first or last retained second of a cut is bridged to the county of the nearest source fix just outside the cut when the bin on its other side agrees, so a best-moments cut that ends inside a logger pause no longer refuses a county label it otherwise proves; the bridge is recorded in boundary_notes.

## [0.3.22] - 2026-10-31

### Added

- A brand policy can declare caption experiments (`policy.experiments`): arms with a `hashtag_mode` (`none`, `location`, `june`) are assigned by a stable hash, stop `stop_after_days` after `start`, and are tagged in the publish-plan sidecar (`experiment_arms`). `metrics collect` prints `EXPERIMENT <name> platform=facebook arm=<id> n=<settled> median_reach=<value|unknown>` per arm; the median waits until every arm has `min_n` settled, measured shorts.
- `metrics collect` builds a one-time ledger of Page Reels posted before first-party publishing (2026-09-10) at `<brand>/tracking/facebook_history.json`, tagged `source=metricool` with lifetime metrics, and prints `FB_HISTORY listed=<n|unavailable> stored=<n>`. Reels whose captions were hand-edited on 2026-10-02 carry `caption_edited_on`, and `in_matched_cohort` excludes them.

### Changed

- The Facebook suppression detector now leaves `SUPPRESSED`: a 7-day median back to 0.5x the baseline frozen at the flip is `RECOVERING`, 7 straight days at 0.7x is `HEALTHY`, and a fall under 0.3x relapses to `SUPPRESSED`. Same function signature and return shape.

## [0.3.21] - 2026-10-31

### Fixed

- The before-ingest raw-footage floor (`full_drive_part_min_sec`) now applies only when the resolved long-form mode is `full_drive`. An operator-chosen `--lf-mode best_moments` shadows the part bounds, so a short day in that mode is no longer refused for a planner that never runs.

## [0.3.20] - 2026-10-31

### Changed

- The Facebook suppression detector reads the Page daily series from `channel_daily` once one has more than 28 days, trying `page_total_media_view_unique`, `page_media_view`, `page_video_views`, `page_impressions_unique` in that order; otherwise it keeps the reel-plays series. The cron line gains a trailing `source=<metric name|reel_plays>`.

### Fixed

- A route through two counties that carry no state (such as Irish counties) now labels itself "County A & County B, <country>" from the GPS already retained, instead of being refused before encode.
- On such stateless-county routes, a GPS gap or an unresolved bin with the same county on both sides is counted inside that county. A gap or bin next to an unresolved neighbour, or between two different counties, still refuses.

## [0.3.19] - 2026-10-31

### Added

- `metrics collect` pulls Facebook Page daily insights (`page_media_view`, `page_total_media_view_unique`, `page_video_views`, `page_impressions_unique`) into `channel_daily` under `facebook:<metric>`, labelled by the Pacific day, backfilling from 2026-06-01 on the first run. A metric Graph refuses is reported unavailable, never stored as zero; the run prints `FB_PAGE_DAILY <metric>=<rows|unavailable> ...`.
- Facebook Reel observations record `reach` and the metric that answered (`reach_metric`); reach stays unknown when no candidate answers.

### Fixed

- `sync-site` no longer dies on one transient network failure. The four read-only YouTube Data API listing calls behind the channel manifest (`channels.list`, `playlistItems.list`, `videos.list`) now retry up to 4 times with exponential backoff on a read timeout, connection reset, SSL error or HTTP 5xx, then raise the last error. A 4xx still fails at once. The 2026-10-31 daily run was lost to a single `TimeoutError: The read operation timed out`.

## [0.3.18] - 2026-10-30

### Fixed

- The label-quality backstop no longer warns "county-only" on a settlement-led label such as "Goleen, County Cork"; road-led labels ("R591, County Cork", "NC Highway 28, Macon County, NC", "M50 Motorway, County Dublin", or any road the resolver recorded) still warn. The check stays warn-only.
- The shorts CSV grammar gate now checks each YouTube tag on its own, so a tag that starts with a bare preposition is caught anywhere in the cell, not only when it is first.
- Shorts tags strip a leading title word ("To", "Through") from each location component, so "To Goleen, County Cork" no longer yields a "To Goleen" tag.
- A `--per-lf-location` correction on a Phase-D-only resume now reaches shorts whose burned label was inherited from their parent long-form. Phase D read every short's label from the day's shorts OST audit sidecar, which a resume never re-derives, so the corrected text stayed in those shorts' metadata. A short whose own clip GPS named the place is unchanged.

## [0.3.17] - 2026-10-30

### Added

- `metrics collect` now builds a daily Facebook reel-plays series from the nightly observation log (`tracking.facebook_series.facebook_reel_plays_series`) and feeds it to `classify_facebook_reel_reach`, so Facebook is classified shadow-first beside YouTube. The run prints `SUPPRESSION facebook=<status> days=<n>` (`WARMUP` below 28 days) and the equivalent `SUPPRESSION youtube=` line.
- A backtest fixture (`tests/test_suppression_facebook_backtest.py`) shows the detector flags the August 2026 Facebook reel-reach collapse.

### Changed

- Facebook, Instagram, TikTok and YouTube captions are composed from independently rotated parts (an opener, a data-only detail or an engagement prompt for interactive shorts) instead of four fixed templates per platform, so a 12-short batch never repeats an opener.
- Generic hashtags rotate per short from a pool of six instead of every post carrying `#POVDriving #RoadTrip`; the place and region tags stay mandatory.
- `enqueue-plan` refuses a batch whose caption or YouTube title opens with the same six words as text already spooled in the last 60 days (`cross-batch-repeat`).

### Fixed

- A drive recorded the day after a journaled trip ends now joins that trip's journey: `extend_adjacent_journey` extends `trip.end_date` (and `duration_days`) by one day and adds the day stub, instead of the drive hook creating a separate `draft: true` journey. Ace Basin (2026-02-21) had been split off `sc-2026` this way. A trip starting the day after is not extended backwards, and two adjoining trips are refused.
- `publish-journal --replay-pending` now writes each ready entry's title and duration as YouTube shows them at replay time, not the values stored at drive time. A video retitled live before it published (Ace Basin LF 1) was going to reach the journal under its old title. A video still processing at upload reports a zero duration, and `plan_merge` now treats that as missing and falls back to ffprobe instead of journaling `00:00` (Ace Basin LF 2).
- `publish-journal --replay-pending` no longer strands a due entry whose journey file is gone: it flushes it into the journey that holds the entry's day (a trip range holding it, else the trip that ended the day before, extended on `--apply`), records the route there, and consumes the entry. Ace Basin's two long-forms had been deferred into a draft journey that should never have existed; once that draft was set aside, they would have stayed pending every hour. No match or an ambiguous day still keeps the entry pending.

## [0.3.16] - 2026-10-30

### Fixed

- A long-form whose retained GPS runs through exactly two counties of one state is now labelled `"A & B Counties, ST"` instead of falling back to the bare state. The route-claim fallback ladder gains a `counties` level between `county` and `state`; its boundary proof tests the route against the union of the two Census county polygons, the claim reaches Waypost's region claims, and the title and place-text gates accept the pair as naming the route. Ace Basin LF 1 (2026-02-21, Beaufort and Colleton) shipped as "South Carolina in 4K" because no such level existed.

## [0.3.15] - 2026-10-30

### Changed

- Pinned Waypost (`seo-manager`) to v0.4.0 (`97334eb`, Back-Road-Creative/waypost#95). The final-text review now accepts a region-only drive that has no town to name, and refuses a title, description or chapter that drops the region (Back-Road-Creative/waypost#94).

### Fixed

- The Windows release gate no longer refuses a tag pushed while main's CI is still running on that commit: it waits for the run, up to 30 minutes, and refuses only when CI failed, never started, or the wait ran out. v0.3.14's installer build was refused this way.
- `--day-gpx` slices each later chapter of a split Insta360 recording at its own start: the filename time plus the earlier chapters' durations. Before, every chapter was sliced at the recording start, so the second 30-minute chapter carried the first chapter's GPS (Phase A's 60 min start tolerance let it through). A chapter whose predecessor is missing from the source dir is refused. See `docs/pipeline/71-generic-source-ingest-full-drive-lf-mode.md`.
- Drive chapters no longer bind a town named inside a region's name ("Beaufort County" is not the town of Beaufort), and a chapter's window holds route places only, so Waypost's review stops refusing a whole long-form over `route_place_unknown:region-…`.
- The long-form work-space gate now prices every long-form the run still burns, not just the current one. Each final stays on the cache volume while the next long-form writes its three artifacts, so the gate before a day's first concat now sizes the peak: the worst long-form's work plus the finals burned before it. A later long-form whose final already exists is not counted again. Before this, a day could pass the gate for LF 1 and then stop at LF 2's gate hours later (Ace Basin, 2026-10-27: LF 2 needed 145.8 GiB, and ~125 GiB was left beside LF 1's final).
- A multi-LF day no longer ships an LF with no shorts. The day-wide shorts planner could put every top-scoring window in one LF's footage; the per-LF cap then trimmed that LF and nothing refilled the others. `fill_shorts_to_per_lf_capacity` now plans each under-capacity LF's missing shorts from that LF's own source window (stop mask and GPS-gap veto kept, other LFs' footage and already-picked shorts masked). The SHORTS-CONTRACT gate now judges the final post-cap, post-refill count, so an LF whose window truly cannot hold its share is refused unless `--allow-short-count` is passed.

## [0.3.14] - 2026-10-29

### Added

- `plan_inserts(..., still_motion="push_in")` renders still inserts with the existing eased push-in (up to the existing maximum scale) as a per-frame card sequence; the default `"none"` keeps the static card and encode unchanged.
- `InsertPlan.upscaled` and `InsertPlan.upscale_factor` record whether, and by how much, a clip insert is upscaled to the long-form frame.
- `--short-reframe center|tracked`, `--output-cadence fixed|source` and `--insert-still-motion none|push_in` on the drive command: opt-in switches for the tracked vertical reframe, source-rate output and the insert still push-in. Each defaults to today's behaviour, passes nothing extra to the encode when absent, and is remembered across a resume. `--output-cadence source` refuses a source rate it cannot keep (anything but 29.97, 30, 59.94 or 60 fps) rather than resampling it.
- `gomoveshift review-set {scan,stops,render}`: command group over the review-set libraries. `scan` lists candidate windows per condition from a score cache, `stops` writes the stop/kept runs of a sequence, `render` writes paired stills, excerpts and provenance. Documented in `docs/pipeline/169-review-set.md`. No existing command changes.
- `gomoveshift review-set pairs`: maps scan windows to `[source_t, output_t]` pairs through the stops document's output times, and lists every window it cannot pair (`cut`, `no_output_times`, `outside_runs`, `not_in_output`) instead of estimating. `review-set render --pairs` now also accepts that document.
- A drive writes the day's usable GPS fixes to `<stages_dir>/gps_points_<date>.json` beside `stop_mask_<date>.npz`, the file `review-set scan --gps` reads. The stop-mask file is unchanged.
- `gomoveshift.pipeline.review_set_render.render_review_set`: library helper that renders paired source/output PNG stills and full-speed re-encoded excerpts for a list of (source time, output time) pairs, with a `provenance.json` (package version, git sha or null, ffmpeg version, effective drive config, input sizes and sha256, synthetic flag). Refuses a non-empty output directory. Not wired into the CLI; nothing existing changes.
- `gomoveshift.pipeline.review_set_scan.scan_review_set`: library that proposes candidate review windows per lighting and motion condition (daylight, overcast, dusk/night, golden hour, tunnel, creeping, parked traffic, HDR gradients, GPS gaps) from the per-second score cache and, when supplied, the stop-mask states, GPS fixes and tonemap sidecar. Each window records the rule and thresholds that fired. Backlight, foliage and wet windshield report `unsupported` instead of being guessed; a missing optional input reports `no_input`. Nothing calls it yet, so existing output is unchanged.
- `gomoveshift.pipeline.review_set_stops` (library only, no CLI yet): reads a day's `stop_mask_<date>.npz` and emits one schema-versioned JSON per sequence with the contiguous MOVING/STOPPED/CREEPING/UNCERTAIN runs in source seconds, the kept/cut decision for each (from `mask`, so CREEPING is never cut), the mask summary, and, when an assembly receipt is given, each kept run's output time range from `EditTimeline`. Without a receipt the output times are omitted and the document says why.
- Opt-in source-cadence output (library parameter `output_fps`): a 59.94/60 fps source can keep its own rate through the master encode and the OST burn instead of being decimated to 29.97. The default is unchanged and stays 29.97. Only the source's own rate is accepted (`30000/1001`, `30`, `60000/1001`, `60`); any other value refuses with a clear error. The keyframe interval stays 2 s at the chosen rate, and the `fps` filter stays the chain tail after the privacy-blur composite.
- Opt-in tracked vertical reframe for shorts: `render_short_ffmpeg(..., reframe="tracked")` slides the 9:16 crop to follow the road using a low-pass, a dead zone and a pan-speed cap, so it never chases. The default `reframe="center"` produces the identical filter and ffmpeg arguments. Crop size, scaler and the declared upscale are unchanged, and shorts stay muted.

### Fixed

- `docs/pipeline/169-review-set.md` showed the wrong score-cache and GPS file names for `review-set scan`.
- A drive description's hook and `Location` line now name the first place in the LF label that holds every retained second, not the first town the label happens to say: "Beaufort County, South Carolina" over a route that also crosses Colleton County now prints "South Carolina", not "Beaufort". The upload's zero-tolerance place gate also runs where the text is made, so an audit (`--skip-upload`) pass refuses a description the upload would refuse (`place_outside_text`) instead of agreeing and failing at `videos.insert`.
- `gomoveshift drive --dry-run` (and `--list-lfs`/`--label-dry-run`) with `--youtube-upload` no longer runs the post-Phase-D journal hook, so a plan render no longer creates a draft journey on the site and then fails with "state['youtube_uploads'] is empty".

## [0.3.13] - 2026-10-28

### Added

- Regular long-form videos can carry a route-only map inset: one clip per video, rendered from an offline bundle and timed through the cut receipt (saved beside the concat as `<concat>.receipt.json`), composited in the existing OST encode and recorded in drive state. Not reachable until the `--map-inset` flags land; nothing changes when it is off.
- `gomoveshift/pipeline/map_inset.py`: renders an opt-in, route-only corner map inset as an RGBA `.mov` overlay plus a JSON receipt, from an offline Route Story bundle (imagery with the recorded route and a position marker, no road vectors, no network). The marker follows the source clock through the edit timeline and hides during cuts, insert holds, crossfades and GPS gaps. Privacy trim and zones apply before any framing or drawing, and the render refuses, listing every reason, rather than write a partial clip.
- `--map-inset roads` (`config.drive.map_inset = "roads"`): an opt-in third mode that renders like `route` and also draws the bundle's nearby roads under the route line, with the OpenStreetMap attribution on the credit strip. It refuses before any encode when the bundle has no usable road layer (missing file or manifest entry, degraded, or zero roads) and when no road lies in view. `route` and `off` are unchanged.
- `--map-inset off|route` on the drive command (plus `--map-inset-bundle`, `--map-inset-trim-start-m`, `--map-inset-trim-end-m` and a repeatable `--map-inset-privacy-zone`): opt-in route-only map inset on regular long-form videos, rendered from an offline bundle and composited inside the existing OST encode. Off is unchanged. `route` refuses before any encode, listing every missing input (bundle, trim, GPS), and never falls back silently. The settings persist across a resume, are part of each long-form video's re-burn fingerprint, and the per-video inset receipt is recorded in drive state.
- `apply_ost` takes an optional `map_inset` (`MapInsetOverlay`: an RGBA clip plus an x/y position). It is composited after the title and logo in the same encode, in explicit 10-bit formats so a 10-bit master keeps its gradients; the inset drops away when its clip ends. A missing clip is an error, never a silent encode without it. Without `map_inset` the ffmpeg command is unchanged.
- Route Story map bundles now carry an offline road layer: `roads.geojson`, the OpenStreetMap `highway` ways (motorway through residential, plus link ramps) inside the route bbox, fetched through the existing Overpass mirror list and recorded in a manifest `roads` block with ODbL provenance. The bundle manifest schema is now `route-story-bundle/2`; `/1` bundles still verify. A failed or empty road fetch marks the layer degraded without failing the prepare, and a cached bundle with degraded roads re-fetches only its roads.

### Changed

- Pinned `keycut` to v0.2.0. The day-master cut now goes through keycut's `extract_and_concat_ranges_with_receipt` and checks the live assembly receipt with `load_receipt`; a receipt that fails validation makes `extract_and_concat_segments` log the failing field and return None, since a time mapping built from it would be wrong.
- Pinned Waypost (`seo-manager`) to v0.4.0 (`97334eb`, Back-Road-Creative/waypost#94, #95). The final-text review accepts a town-less route (county and state regions only) instead of refusing it with `missing_field:route_places` and `region_claim_malformed`.

### Fixed

- A multi-part LF title ("… — Part 1 of 2") no longer refuses its final-text review: the GMS text policy (now `gms-route-claims-2`) counts "part" as filler. Reviews stored under the old policy go stale, so Phase D re-runs for pending LFs.
- A chapter's `segment_places` cites only retained-route places. Region ids there refused the LF (`route_place_unknown:region-…`).
- `reattach_with_chapters` on metadata that already carries chapters replaces them instead of raising `TypeError`.

## [0.3.12] - 2026-10-27

### Added

- `photos develop --hdr` now aligns each bracket frame onto the middle exposure before the merge (median-threshold bitmap translation, applied at the frame's own bit depth), so a handheld bracket no longer ghosts. A shift over 3% of the shorter side is skipped and recorded, a tripod bracket is bit-identical to before, and `--no-bracket-align` / `photos.develop_hdr_align = false` restores the unaligned merge. Rotation and deghosting are not handled. See `docs/pipeline/83-photo-pipeline.md`.
- `EditTimeline` in the same module: `output_to_source` (none in an insert hold, two weighted positions in a crossfade) and `source_to_output` (`None` for a cut second, never interpolated), built from a receipt plus optional `Crossfade` and `Insert` extras.
- `gomoveshift.pipeline.edit_timeline`: frozen dataclasses and a strict loader (`load_receipt`, `ReceiptError`) for the `keycut-assembly-receipt/1` assembly receipt, with a frozen test fixture. Every violation names its field. Nothing reads a receipt yet. Described in `docs/pipeline/167-edit-timeline.md`.
- Panorama stitching measures each seam's ghosting and exposure step (`measure_seam`). A seam past `MAX_SEAM_GHOST_FRACTION` or `MAX_SEAM_LUMA_STEP` is logged at WARNING and named in `PanoramaResult.message`; the panorama is still written unless `strict_seams=True`, which refuses it before the write. The measurements are on `PanoramaResult` and in the console's `run_panorama` dict (`seam_ghost_fractions`, `seam_luma_steps`, `seam_message`).
- `photos develop --hdr` fuses a 16-bit (RAW) bracket as float32 (OpenCV's 0-255 scale) instead of stepping each frame down to 8 bits first, so a smooth gradient keeps its sixteen-bit tonal precision through the merge; an all-8-bit bracket is byte-identical to before. This is still exposure fusion, not scene-linear HDR. See `docs/pipeline/83-photo-pipeline.md`.
- Opt-in GPS event captions on regular long-form videos: `--gps-captions {off,events}` (`config.drive.gps_captions`, default `off`, saved in drive state: a resume without the flag keeps the choice, a differing flag wins and is saved). `events` burns one "Entering <town>" card per town event of that LF's own chapters. A card naming a place no retained fix of the LF resolves to is suppressed and recorded (`state.regular_lf_captions`), the rest are spaced by `regular_lf_lower_third_min_gap_sec` (45 s) and shown for `regular_lf_lower_third_duration_sec` (8 s), separate from the superlong knobs. With captions requested and no retained-route evidence for an LF, the run refuses before any encode. `off` renders exactly as before. Cards are placed at chapter time plus the lead the file actually carries (probed `prepended` minus `concatenated`), since chapter times are LF-body-relative.
- The per-day stop mask is now derived from a per-second motion state (`MotionState`: moving, stopped, creeping, uncertain; `classify_motion_states`). `stop_mask_<date>.npz` gains an int8 `states` array beside `mask`; `mask` keeps its meaning (True is a stopped second, creeping is never True). Default output is unchanged.
- `stop_detection.creep_policy` (`remove`, the default and today's behaviour, or `keep`) and `stop_detection.creep_min_speed_kmh` (default 2.0, provisional pending tuning on labelled real drives). With `keep`, sustained GPS speed from `creep_min_speed_kmh` up to `stop_speed_kmh` is creeping and not masked.
- The day-first and per-day stop mask now honours `stop_detection.hysteresis`, which until now only affected the legacy optical dead-spot pass. The same key therefore now also changes the mask when enabled. It stays off by default.
- `grade_fallback` on the single-pass result and in the `.tonemap.json` sidecar records when the global LUT bake failed and the grade fell back to the 8-bit `eq` chain. `drive.strict_grade` (default off) refuses that fallback instead.

### Changed

- Changelog entries are now fragments in `changelog.d/<name>.md` (one or more `### <Section>` blocks), not edits to `CHANGELOG.md`, so parallel PRs no longer conflict on it. `tools/release.py` folds the fragments into the release by section (Keep a Changelog order, entries already under `[Unreleased]` first), then deletes them. A fragment with no heading, an unknown section or no entries is refused by the release tool and by `tests/test_changelog.py`.
- The shorts edited-to-source mapper, the chapter source-to-edited mapper and the assembler's chapter trim adjustment now share `EditTimeline`; their signatures and answers are unchanged. `MarkerMerger.map_to_edited_time` takes an optional `crossfade` (default 0, which is all the chapter generator can pass).
- The stabilise step is judged on camera motion instead of luma jitter, which cannot see a translating image. It keeps the vidstab output only when the shake residual (the high-frequency part of the phase-correlation camera trajectory, so a deliberate pan is not shake) drops to at most 75% of the input's and black-border coverage stays at or under 5%; otherwise it falls back to the input and logs why. Deflicker keeps the luma-jitter gate. The picture-steps record gains `input_residual`, `output_residual` and `border_coverage` for the stabilise step.

### Fixed

- HDR tonemap and wide-gamut conversion chains now end in 10-bit `yuv420p10le` (one shared `TONEMAP_OUTPUT_FORMAT`) instead of 8-bit `yuv420p`, which put an 8-bit hop (at most 256 levels per channel) ahead of the 16-bit grade. A 10-bit ramp through the chain keeps its levels.
- keycut is pinned at v0.1.2. It sizes its ffmpeg and ffprobe timeouts to the file they read, at a 20 MB/s floor, instead of using flat windows. A 110 GB day master on `/mnt/c` overran the 600s keyframe probe. Keyframes came back unknown, so every long-form range fell back to a CPU re-encode that decoded the master from the start, and a range late in the day could not finish inside its flat 3600s. keycut's re-encode fallback now seeks on the input side, decoding at most one GOP before the cut.
- `montage_builder.reencode_range_argv`, the trail opening's seam re-encode, follows keycut's new argv (`-ss S -i src -ss 0 -t D`). A seam late in a long-form video no longer decodes the whole film before it.
- Drive LF description chapters sit after the montage: GPS chapters were timed against the LF body, so every one after 0:00 was early by the montage length and disagreed with the photo markers. Phase D now shifts them by the lead the file carries (the recorded lead, or the trail opening's length); no lead record leaves them unchanged.
- Deflicker and vidstab-transform intermediates no longer inherit ffmpeg's defaults (h264, crf 23 for an `.mp4`). They are written as x265 at the long-form CRF and preset, keep the input's pixel format (10-bit stays 10-bit), and copy the input's colour range, matrix, primaries and transfer from an ffprobe, with primaries and transfer also set through `-x265-params`.
- The deflicker and vidstab-transform intermediates now pick their encoder like the day master: `hevc_nvenc` (long-form NVENC preset and CQ, main10 `p010le`, no `-r`) when a GPU works, libx265 only as the fallback. The choice is injected as `has_nvenc` from `stabilize.nvenc_available()`, so tests need no GPU.

## [0.3.11] - 2026-10-27

### Added

- Windows bundle builder (`packaging/windows/build_release.py`), launcher and per-user Inno Setup script: the embeddable Python 3.12 with the win_amd64 GPU wheels, a privacy audit and a 2 GiB per-asset size gate. Steps in `docs/install.md`.
- Windows release workflow (`.github/workflows/windows-release.yml`): a `vX.Y.Z` tag push gates the tag (on `main`, matches `pyproject.toml`, `ci` passed that commit), builds the installer on a hosted `windows-2025` runner, proves the installed app (silent per-user install as a standard user, Defender scan, `/healthz`, `gomoveshift scan` on a synthetic clip, uninstall) and creates a draft release with the installer and `SHA256SUMS`. A manual run is a dry run that creates no release. Steps in `packaging/windows/README.md`.
- The Windows bundle carries the `route-story-3d` extra (Playwright) and its pinned Chromium under `app\browsers`, and `framegrade.cmd` points `PLAYWRIGHT_BROWSERS_PATH` there, so Route Story 3-D runs offline. `build_release.py --skip-browser` leaves it out.

### Fixed

- An encode's moov atom rewrite (`+faststart`) now gets a stall window sized to the output, at a 20 MB/s floor (at least 1800s), instead of a flat 1800s. ffmpeg prints nothing while it shifts the whole file, and a 118 GB day master on `/mnt/c` was killed ~30 min into a healthy rewrite at ~52 MB/s, losing an 11-hour render. The window for that file is now 5900s.
- The Windows installer proof bounds every wait: the install gets 20 minutes, the Defender scan 20, each other command 5-10. A step that runs out prints what is still running as the proof user (with its command line) and the tail of the installer's log, instead of hanging the job until its 90-minute limit with no output, as the first dry run did. The proof runs the installer, the console and each command as the standard user through a scheduled task: started with `Start-Process -Credential` on a hosted runner, the installer got no desktop and exited 1 without writing its log. The helper no longer names a parameter `$Args`, PowerShell's automatic variable.
- The Windows installer proof grants its standard user the "log on as a batch job" right through the LSA API and reads it back by SID, then revokes it before removing the user. The second dry run stopped before installing because an exported security template names a local account rather than its SID, so the grant could not be confirmed from it.

### Changed

- CI runs the test suite on every logical CPU of the hosted runner (`-n logical`, 4 workers) instead of `-n auto`, which counted physical cores and ran 2 workers (the suite took ~20 min). Local runs keep `-n auto`.
- CI splits the test suite across four hosted runners (`FRAMEGRADE_TEST_SHARD=i/4`; each test lands in exactly one shard by a CRC32 of its node id). The required `test` check now waits for every shard, combines their coverage and holds it to the same 91% floor. Shard 1 also runs the secret scan, lint and type check.

## [0.3.10] - 2026-10-25

### Added

- `metrics export-evidence` emits EvidenceBundle schema 2 and carries Facebook shorts: each row has `platform`, `post_format` and a `day7` counter map (`views`, `reel_total_plays`, `reel_initial_plays`, `watch_time_seconds`, null when unreported) taken from the measured Facebook observation nearest age 7 days within 12h. Reel plays are never written into `views`. A Facebook short with no such observation is listed under `health.excluded` with `platform: facebook`. YouTube rows move `day7_views` to `day7: {views}`. Needs Waypost that accepts bundle schema 2.

### Changed

- Waypost pinned to v0.3.0 (`58168f5`, Back-Road-Creative/waypost#57, #58, #59): reads EvidenceBundle schema 2, keeps Facebook plays out of the YouTube cadence decisions and prints them as a per-platform reach line, and reports a metric nobody measured as unknown instead of 0.

## [0.3.9] - 2026-10-25

### Changed

- redactcam pinned to `2150869` (redactcam #17): when the blur-mask ffmpeg dies mid-write, the error carries ffmpeg's exit code, its stderr and how many frames were sent, instead of a bare `[Errno 32] Broken pipe` (the Ace Basin cabin repair, 2026-10-25). Masks and verdicts are unchanged.

## [0.3.8] - 2026-10-25

### Added

- `health backlog` launches a row that names a whole-day GPX with `--day-gpx` and `--camera-utc-offset-hours` from the row, so footage with no GPS of its own (Insta360) launches from the backlog; a row whose track is missing is skipped with that reason. Needs Waypost with the backlog `day_gpx` fields (Back-Road-Creative/waypost#46).

### Fixed

- A day's blur mask survives a rebuilt raw concat: when the episodes it was built from are unchanged and the raw is the same size, the finished detection is reused instead of re-run (a rebuilt 132 GB raw restarted a ~16 h pass). Masks made by earlier versions still match while their raw is untouched.
- A long-form's "Heading" line is worked out from the first fix of its first episode to the last fix of its last episode, not from one episode alone. An out-and-back drive that ends where it started now gets no heading instead of the direction of its return leg (Beaufort, 2026-02-20, said "Northeastbound"). The publish pass recomputes it from the episode tracks, so a drive encoded on an earlier version is corrected when it is published.
- The chapter list no longer opens with "Start - Beaufort County, South Carolina" followed by "Entering Beaufort County": an "Entering" chapter that names the start place is dropped. The chapter minimum still holds, because padding runs after the merge.

## [0.3.7] - 2026-10-24

### Added

- Preflight prints a non-blocking note beside the plan's ETA when the machine has fewer than 4 logical CPU cores or less than 8 GB total RAM (a machine sold as 8 GB is not flagged). The run is never refused for it.
- `gomoveshift --help` ends with the commands grouped by what they do, and its usage line no longer lists every command.

### Fixed

- A raw stream-copy concat (the episode ingest concat and the day-master raw concat) retries once when ffmpeg fails with `Cannot allocate memory` (`error code: -12`), the transient write failure a WSL `/mnt/c` mount returns on a ~25 GB file with RAM free. The partial output is removed first and the retry is logged at WARNING; any other failure, or a second ENOMEM, still fails at once.

### Changed

- `--publish` is checked when the command line is parsed: it takes a weekday (`mon`..`sun`, any case, or the full name) and anything else, such as a date, exits 2 with the accepted values instead of failing minutes into a run.
- `gomoveshift --version` appends the short commit when it is known, for example `gomoveshift 0.3.4 (abc1234)`.

## [0.3.6] - 2026-10-24

### Fixed

- A failed day-master encode keeps the raw concat instead of deleting it. The blur mask and the cabin verdict are keyed on its size and mtime, so the resume now reuses all three instead of re-concatenating and redoing blur detection and the cabin check (hours on a 4K day).

## [0.3.5] - 2026-10-24

### Changed

- redactcam pinned to `0ddd0c1` (redactcam #16): the blur-mask length check counts FFV1 packets instead of decoding every frame (52 min → seconds on a full 4K day), and the cabin verifier decodes only the frames it samples. Counts and verdicts are unchanged.

## [0.3.4] - 2026-10-23

### Fixed

- The import-time seed cadence (`schedule_constants`) reads the `gomoveshift` brand template through the same resolver as every other brand read, so a `GMS_BRANDS_DIR` template supplies the seed; it used to read the packaged file only.

## [0.3.3] - 2026-10-22

### Fixed

- The day-master disk check requires only what is still to be written: the raw concat's missing bytes plus a master up to the source's size (it was 1.5× the source, which counted an on-disk raw twice and under-sized the master), so a crashed day on a tight volume can resume.

## [0.3.2] - 2026-10-22

### Added

- `GMS_BRANDS_DIR`: a host brand-templates directory. `<GMS_BRANDS_DIR>/<slug>/` replaces the packaged template for that slug (whole directory, no per-file merge) for every `brand.yaml` / `settings.yaml` read, and `known_brands()` lists host-only slugs.

### Fixed

- Day-master privacy-blur detection checkpoints every 5 minutes of video, so a GPU crash mid-pass resumes instead of restarting a multi-hour detection; a checkpoint made under different evidence or detector settings is discarded.
- The resume recipe and the provenance sidecars now record the product's own commit: HEAD of a source checkout, or the commit `pip` recorded for a git-ref install. An installed package inside an unrelated work tree no longer records that tree's HEAD (it records null). `health check`/`heal` keep `--code-root` as the operator's directory.

## [0.3.1] - 2026-10-22

### Fixed

- A resume recipe now records `GMS_INTERMEDIATE_DIR`, and `health heal` relaunches with it, so a resumed drive stages where its saved state is instead of the home cache.

## [0.3.0] - 2026-10-21

### Added

- Console: GPU jobs (`drive`, `route-story-film`) run on a host worker through a
  file spool when `GMS_HOST_SPOOL_DIR` is set; the console queues, shows
  progress, cancels, refuses duplicates and answers 409 when the worker is not
  alive. The worker applies a request's registry-named `env` overrides and stops
  a job's process group on SIGTERM/SIGINT.
- Console: backend runs it did not launch (CLI or cron drives) list under
  `/drives/gates/pending` with their origin; `gomoveshift drive` and
  `gomoveshift pipeline` write `run_origin.json` (`GMS_RUN_ORIGIN`).
- Console: read-only `/publishing/reconcile` view, a `/schedule` read model that
  shows target, capacity, feasible output and scheduled Shorts separately, and
  `docs/console-inventory.md` with a test that fails when a route has no row.
- `--ost-system-review` (default off) lets the long-form, Shorts and superlong
  burn gates pass on a sealed per-surface route-check record instead of a person.
- Route claims: pinned Census county/state boundary proofs for retained-route
  labels; unresolved samples with a proof are reported as `samples_unresolved`.
- `gomoveshift health backlog --region R` launches the next backlog day as an
  audit-only drive, through the job runner (`$GMS_JOB_RUNNER`) under the lease
  script named by `$GMS_LEASE_SCRIPT` (default `bin/lease.sh`).

- `<GMS_INPUTS_DIR>/known_ids.txt` lists the channel's private and unlisted
  video ids that no uploads listing returns, one per line (`#` comments,
  repeats dropped). `site_sync/known_ids.py` `load_known_ids()` reads it;
  `build_channel_manifest` and `library-hygiene`'s `list_uploads` default to
  it instead of the package seed `FROZEN_KNOWN_IDS`, which stays empty. An
  absent file means no extra ids.
- `GMS_INPUTS_DIR` names the operator's own inputs directory
  (`paths.gms_inputs_dir()`), default `operator-inputs/` under the data home.
  The console reads Route Story launch profiles from its `route_story_profiles/`
  subdirectory, ahead of the existing locations. An empty value counts as unset;
  a value that is not an existing directory raises `InputsDirError` (a
  `ValueError`) naming the variable and the path, and the console answers 422 on
  `GET /route-stories/profiles` and 400 on a film launch with that message.
- CI runs a real clip through the grading path, from frame sampling through the
  LUT-baked libx265 encode, and checks the encoded pixels
  (`tests/test_grading_path_real_clip.py`). A missing `ffmpeg` or `libx265`
  fails it in CI instead of skipping it.

### Changed

- Zero-tolerance place gate extended to a Short's title, description and tags: each Short's measured route record is persisted (audit sidecar, plan) and checked before upload; a GPS-bearing Short with no persisted bins is refused as unverifiable.
- Waypost (`seo-manager`) and `gps-journey` pins move to their first release tags' commits: Waypost `v0.1.0` (`f879603d0275`, adds the `SEO_INPUTS_DIR` inputs layer) and gps-journey `v0.2.0` (`10f9f96ae2fd`, adds `GPS_INPUTS_DIR`), in `pyproject.toml` and `ci/siblings.txt`. Docs: `docs/pipeline/82-waypost-region-pin.md`.
- Zero-tolerance place gate: a place named in an LF title, OST, description or
  tags must hold every retained second; `route_claims.recheck_place_text`
  re-checks a persisted record offline.
- Long-form titles are approved against retained route evidence before encoding,
  and the decision is reused by metadata and upload checks.
- Locked pillow 13.0.0 and certifi 2026.10.19.

- Default locations are per-user instead of host-specific. Inputs, outputs,
  photo state and exports default to `input/`, `output/` and `photos/` under
  the data home (`GMS_DATA_HOME`, else `$XDG_DATA_HOME/gomoveshift`, else
  `~/.local/share/gomoveshift`). Caches and lock files live under the cache
  home (`GMS_CACHE_HOME`, else `$XDG_CACHE_HOME/gomoveshift`, else
  `~/.cache/gomoveshift`). Credential, token, key and SOPS-config files live
  under the config home (`GMS_CONFIG_HOME`, else `$XDG_CONFIG_HOME/gomoveshift`,
  else `~/.config/gomoveshift`). Every existing `GMS_*` variable keeps its name
  and still overrides its default; set the ones you relied on explicitly.
- Features that depend on a separate checkout or service (a site checkout, the
  SEO data directory, an intel database) have no default location. Unset means
  "not configured", and the message names the variable to set.
- Console container packaging: host paths in `docker/console-compose.yaml` are
  required variables with no defaults, and `GMS_SITE_HOST_PATH`,
  `GMS_NIGHT_HOST_ROOT` and `GMS_VID_OUTPUT_DIR` take effect only with their
  overlay file (`docker/console-site.yaml`, `docker/console-extra-output.yaml`).
  `docker/console-backup.sh` names extra volumes through
  `CONSOLE_OPTIONAL_VOLUME_NAMES`. The `GMS_HOST_GID` default is now `1000`; a
  deployment whose mounted directories are owned by another gid must set
  `GMS_HOST_GID` explicitly. See `docker/README.md`.
- The Waypost showcase bundle is stamped with the nearest tag of the checkout
  (`git describe --tags`).

### Removed

- Monorepo-specific helper scripts, the multi-tenant console overlay and its
  reprovisioning script, and internal governance documents.

### Fixed

- A resumed drive now rebuilds a `drive_plan.json` written by older phase B+C code instead of reusing it, so planner fixes such as the GPS-gap mask apply to drives that were already planned.
- Viewer-facing place names go through Waypost's locality rule (`seo_manager.core.locality`): a tract/vicinity name such as Longwood is dropped from `towns_traversed`, the per-LF place sequence (Route line, per-LF arc) and the description, an island named in its own geocode address stands in (else it is just dropped), and the "Driving through" sentence names each place once.
- Superlong parts are route-checked over their own retained ranges.
- Drive-text chapters bind to the first evidenced place in each title.
- Phase D no longer crashes on a claim id with no matching evidence place.
- `full_drive` planning and the Shorts planner cut GPS gaps with the route-claim
  gap rule, so planned clips are not refused later.
- Console alerts stay pending until delivered and retry with bounded backoff;
  duplicate schedules are refused; delivery state reads the same on every page.
- The review gate's placeholder check scans metadata values only.
- `queue reslot-overdue-manual` dry run reserves each proposed slot.
- `health heal` honours a `no-auto-resume` file beside a drive's `resume.json`.

- `docs/pipeline/96-packaging.md` linked the install guide as `install.md`,
  which resolves to `docs/pipeline/install.md` and 404s; it now links
  `../install.md`. `tests/test_docs_relative_links.py` fails any relative
  Markdown link in the repo root or `docs/` that does not resolve.

[Unreleased]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.282...HEAD
[0.3.282]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.281...v0.3.282
[0.3.281]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.280...v0.3.281
[0.3.280]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.279...v0.3.280
[0.3.279]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.278...v0.3.279
[0.3.278]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.277...v0.3.278
[0.3.277]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.276...v0.3.277
[0.3.276]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.275...v0.3.276
[0.3.275]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.274...v0.3.275
[0.3.274]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.273...v0.3.274
[0.3.273]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.272...v0.3.273
[0.3.272]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.271...v0.3.272
[0.3.271]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.270...v0.3.271
[0.3.270]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.269...v0.3.270
[0.3.269]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.268...v0.3.269
[0.3.268]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.267...v0.3.268
[0.3.267]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.266...v0.3.267
[0.3.266]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.265...v0.3.266
[0.3.265]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.264...v0.3.265
[0.3.264]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.263...v0.3.264
[0.3.263]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.262...v0.3.263
[0.3.262]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.261...v0.3.262
[0.3.261]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.260...v0.3.261
[0.3.260]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.259...v0.3.260
[0.3.259]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.258...v0.3.259
[0.3.258]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.257...v0.3.258
[0.3.257]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.256...v0.3.257
[0.3.256]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.255...v0.3.256
[0.3.255]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.254...v0.3.255
[0.3.254]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.253...v0.3.254
[0.3.253]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.252...v0.3.253
[0.3.252]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.251...v0.3.252
[0.3.251]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.250...v0.3.251
[0.3.250]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.249...v0.3.250
[0.3.249]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.248...v0.3.249
[0.3.248]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.247...v0.3.248
[0.3.247]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.246...v0.3.247
[0.3.246]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.245...v0.3.246
[0.3.245]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.244...v0.3.245
[0.3.244]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.243...v0.3.244
[0.3.243]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.242...v0.3.243
[0.3.242]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.241...v0.3.242
[0.3.241]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.240...v0.3.241
[0.3.240]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.239...v0.3.240
[0.3.239]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.238...v0.3.239
[0.3.238]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.237...v0.3.238
[0.3.237]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.236...v0.3.237
[0.3.236]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.235...v0.3.236
[0.3.235]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.234...v0.3.235
[0.3.234]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.233...v0.3.234
[0.3.233]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.232...v0.3.233
[0.3.232]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.231...v0.3.232
[0.3.231]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.230...v0.3.231
[0.3.230]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.229...v0.3.230
[0.3.229]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.228...v0.3.229
[0.3.228]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.227...v0.3.228
[0.3.227]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.226...v0.3.227
[0.3.226]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.225...v0.3.226
[0.3.225]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.224...v0.3.225
[0.3.224]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.223...v0.3.224
[0.3.223]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.222...v0.3.223
[0.3.222]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.221...v0.3.222
[0.3.221]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.220...v0.3.221
[0.3.220]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.219...v0.3.220
[0.3.219]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.218...v0.3.219
[0.3.218]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.217...v0.3.218
[0.3.217]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.216...v0.3.217
[0.3.216]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.215...v0.3.216
[0.3.215]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.214...v0.3.215
[0.3.214]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.213...v0.3.214
[0.3.213]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.212...v0.3.213
[0.3.212]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.211...v0.3.212
[0.3.211]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.210...v0.3.211
[0.3.210]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.209...v0.3.210
[0.3.209]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.208...v0.3.209
[0.3.208]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.207...v0.3.208
[0.3.207]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.206...v0.3.207
[0.3.206]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.205...v0.3.206
[0.3.205]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.204...v0.3.205
[0.3.204]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.203...v0.3.204
[0.3.203]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.202...v0.3.203
[0.3.202]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.201...v0.3.202
[0.3.201]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.200...v0.3.201
[0.3.200]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.199...v0.3.200
[0.3.199]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.198...v0.3.199
[0.3.198]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.197...v0.3.198
[0.3.197]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.196...v0.3.197
[0.3.196]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.195...v0.3.196
[0.3.195]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.194...v0.3.195
[0.3.194]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.193...v0.3.194
[0.3.193]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.192...v0.3.193
[0.3.192]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.191...v0.3.192
[0.3.191]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.190...v0.3.191
[0.3.190]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.189...v0.3.190
[0.3.189]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.188...v0.3.189
[0.3.188]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.187...v0.3.188
[0.3.187]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.186...v0.3.187
[0.3.186]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.185...v0.3.186
[0.3.185]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.184...v0.3.185
[0.3.184]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.183...v0.3.184
[0.3.183]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.182...v0.3.183
[0.3.182]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.181...v0.3.182
[0.3.181]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.180...v0.3.181
[0.3.180]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.179...v0.3.180
[0.3.179]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.178...v0.3.179
[0.3.178]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.177...v0.3.178
[0.3.177]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.176...v0.3.177
[0.3.176]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.175...v0.3.176
[0.3.175]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.174...v0.3.175
[0.3.174]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.173...v0.3.174
[0.3.173]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.172...v0.3.173
[0.3.172]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.171...v0.3.172
[0.3.171]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.170...v0.3.171
[0.3.170]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.169...v0.3.170
[0.3.169]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.168...v0.3.169
[0.3.168]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.167...v0.3.168
[0.3.167]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.166...v0.3.167
[0.3.166]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.165...v0.3.166
[0.3.165]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.164...v0.3.165
[0.3.164]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.163...v0.3.164
[0.3.163]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.162...v0.3.163
[0.3.162]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.161...v0.3.162
[0.3.161]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.160...v0.3.161
[0.3.160]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.159...v0.3.160
[0.3.159]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.158...v0.3.159
[0.3.158]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.157...v0.3.158
[0.3.157]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.156...v0.3.157
[0.3.156]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.155...v0.3.156
[0.3.155]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.154...v0.3.155
[0.3.154]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.153...v0.3.154
[0.3.153]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.152...v0.3.153
[0.3.152]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.151...v0.3.152
[0.3.151]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.150...v0.3.151
[0.3.150]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.149...v0.3.150
[0.3.149]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.148...v0.3.149
[0.3.148]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.147...v0.3.148
[0.3.147]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.146...v0.3.147
[0.3.146]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.145...v0.3.146
[0.3.145]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.144...v0.3.145
[0.3.144]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.143...v0.3.144
[0.3.143]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.142...v0.3.143
[0.3.142]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.141...v0.3.142
[0.3.141]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.140...v0.3.141
[0.3.140]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.139...v0.3.140
[0.3.139]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.138...v0.3.139
[0.3.138]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.137...v0.3.138
[0.3.137]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.136...v0.3.137
[0.3.136]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.135...v0.3.136
[0.3.135]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.134...v0.3.135
[0.3.134]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.133...v0.3.134
[0.3.133]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.132...v0.3.133
[0.3.132]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.131...v0.3.132
[0.3.131]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.130...v0.3.131
[0.3.130]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.129...v0.3.130
[0.3.129]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.128...v0.3.129
[0.3.128]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.127...v0.3.128
[0.3.127]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.126...v0.3.127
[0.3.126]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.125...v0.3.126
[0.3.125]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.124...v0.3.125
[0.3.124]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.123...v0.3.124
[0.3.123]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.122...v0.3.123
[0.3.122]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.121...v0.3.122
[0.3.121]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.120...v0.3.121
[0.3.120]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.119...v0.3.120
[0.3.119]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.118...v0.3.119
[0.3.118]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.117...v0.3.118
[0.3.117]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.116...v0.3.117
[0.3.116]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.115...v0.3.116
[0.3.115]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.114...v0.3.115
[0.3.114]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.113...v0.3.114
[0.3.113]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.112...v0.3.113
[0.3.112]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.111...v0.3.112
[0.3.111]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.110...v0.3.111
[0.3.110]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.109...v0.3.110
[0.3.109]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.108...v0.3.109
[0.3.108]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.107...v0.3.108
[0.3.107]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.106...v0.3.107
[0.3.106]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.105...v0.3.106
[0.3.105]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.104...v0.3.105
[0.3.104]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.103...v0.3.104
[0.3.103]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.102...v0.3.103
[0.3.102]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.101...v0.3.102
[0.3.101]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.100...v0.3.101
[0.3.100]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.99...v0.3.100
[0.3.99]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.98...v0.3.99
[0.3.98]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.97...v0.3.98
[0.3.97]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.96...v0.3.97
[0.3.96]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.95...v0.3.96
[0.3.95]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.94...v0.3.95
[0.3.94]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.93...v0.3.94
[0.3.93]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.92...v0.3.93
[0.3.92]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.91...v0.3.92
[0.3.91]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.90...v0.3.91
[0.3.90]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.89...v0.3.90
[0.3.89]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.88...v0.3.89
[0.3.88]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.87...v0.3.88
[0.3.87]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.86...v0.3.87
[0.3.86]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.85...v0.3.86
[0.3.85]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.84...v0.3.85
[0.3.84]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.83...v0.3.84
[0.3.83]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.82...v0.3.83
[0.3.82]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.81...v0.3.82
[0.3.81]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.80...v0.3.81
[0.3.80]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.79...v0.3.80
[0.3.79]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.78...v0.3.79
[0.3.78]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.77...v0.3.78
[0.3.77]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.76...v0.3.77
[0.3.76]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.75...v0.3.76
[0.3.75]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.74...v0.3.75
[0.3.74]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.73...v0.3.74
[0.3.73]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.72...v0.3.73
[0.3.72]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.71...v0.3.72
[0.3.71]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.70...v0.3.71
[0.3.70]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.69...v0.3.70
[0.3.69]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.68...v0.3.69
[0.3.68]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.67...v0.3.68
[0.3.67]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.66...v0.3.67
[0.3.66]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.65...v0.3.66
[0.3.65]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.64...v0.3.65
[0.3.64]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.63...v0.3.64
[0.3.63]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.62...v0.3.63
[0.3.62]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.61...v0.3.62
[0.3.61]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.60...v0.3.61
[0.3.60]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.59...v0.3.60
[0.3.59]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.58...v0.3.59
[0.3.58]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.57...v0.3.58
[0.3.57]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.56...v0.3.57
[0.3.56]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.55...v0.3.56
[0.3.55]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.54...v0.3.55
[0.3.54]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.53...v0.3.54
[0.3.53]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.52...v0.3.53
[0.3.52]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.51...v0.3.52
[0.3.51]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.50...v0.3.51
[0.3.50]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.49...v0.3.50
[0.3.49]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.48...v0.3.49
[0.3.48]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.47...v0.3.48
[0.3.47]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.46...v0.3.47
[0.3.46]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.45...v0.3.46
[0.3.45]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.44...v0.3.45
[0.3.44]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.43...v0.3.44
[0.3.43]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.42...v0.3.43
[0.3.42]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.41...v0.3.42
[0.3.41]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.40...v0.3.41
[0.3.40]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.39...v0.3.40
[0.3.39]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.38...v0.3.39
[0.3.38]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.37...v0.3.38
[0.3.37]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.36...v0.3.37
[0.3.36]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.35...v0.3.36
[0.3.35]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.34...v0.3.35
[0.3.34]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.33...v0.3.34
[0.3.33]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.32...v0.3.33
[0.3.32]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.31...v0.3.32
[0.3.31]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.30...v0.3.31
[0.3.30]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.29...v0.3.30
[0.3.29]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.28...v0.3.29
[0.3.28]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.27...v0.3.28
[0.3.27]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.26...v0.3.27
[0.3.26]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.25...v0.3.26
[0.3.25]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.24...v0.3.25
[0.3.24]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.23...v0.3.24
[0.3.23]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.22...v0.3.23
[0.3.22]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.21...v0.3.22
[0.3.21]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.20...v0.3.21
[0.3.20]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.19...v0.3.20
[0.3.19]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.18...v0.3.19
[0.3.18]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.17...v0.3.18
[0.3.17]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.16...v0.3.17
[0.3.16]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.15...v0.3.16
[0.3.15]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.14...v0.3.15
[0.3.14]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.13...v0.3.14
[0.3.13]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.12...v0.3.13
[0.3.12]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.11...v0.3.12
[0.3.11]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.10...v0.3.11
[0.3.10]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.9...v0.3.10
[0.3.9]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.8...v0.3.9
[0.3.8]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.7...v0.3.8
[0.3.7]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.6...v0.3.7
[0.3.6]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.5...v0.3.6
[0.3.5]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.4...v0.3.5
[0.3.4]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.3...v0.3.4
[0.3.3]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.2...v0.3.3
[0.3.2]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.1...v0.3.2
[0.3.1]: https://github.com/Back-Road-Creative/framegrade/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/Back-Road-Creative/framegrade/releases/tag/v0.3.0
