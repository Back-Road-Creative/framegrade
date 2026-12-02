# Journal day: `gomoveshift journal-day`

Turns a folder of the day's photos and the owner's notes into everything the
journal and the Meta photo post need, with one small AI call at most.

```
gomoveshift journal-day "<photos folder>" --notes notes.txt --day 12 \
    --ai claude-cli --facts verified-facts.md --gazetteer IE.txt
```

## What runs, and what it costs

| Step | How | Cost |
| --- | --- | --- |
| Rank photos | Sharpness (Laplacian variance), exposure (mean level and clipping), colourfulness (Hasler and Süsstrunk), on a 1024 px copy | free |
| Skip used photos | The used-media ledger (`docs/pipeline/192-used-media.md`): a photo within 5 pHash bits of one already posted, or a second shot of the same scene (16 bits, within 60 s), is left out, and the day's picks are recorded with their capture time | free |
| Drop look-alikes | 64-bit DCT pHash: within 5 bits, or 16 bits when shot within 60 s (same rule as the photo sort); the better-scoring shot stays | free |
| Places | EXIF GPS matched offline to the places the notes name, within 4 km (GeoNames `IE.txt`, CC BY 4.0). A photo never gets a place the notes don't name | free |
| County and place line | When the notes give no county or place line (a recap day), the county each placed photo was taken in, from the same `IE.txt` admin codes (nearest entry within 15 km). The county most photos share fills the county, any others join the hashtags, and the place line names them (`County Cork and County Kerry`), or reads `Ireland` when no photo GPS matches. Each fill is a warning on the review page | free |
| Faces | OpenCV frontal-face cascade: a warning on the review page | free |
| Tidy notes, place photos | One model call (below), at most 16 candidate photos | one call or none |
| Checks | Refuse added numbers, names or brochure words; both units; photo labels; faces the model saw; caption layout | free |

`--ai` picks the one call (default `claude-cli`):

- `none`: no model. The notes go in as written, the missing unit is
  added after each measurement (`2 km` becomes `2 km (about 1.2 miles)`). A
  `[photo N]` line puts the Nth candidate photo (in time order) with the words
  that follow it, and only marked photos are used; with no such lines, the best
  photos are spread through the paragraphs in time order. Use `--place`,
  `--county` and `--area` for the captions.
- `claude-cli`: one `claude -p --model haiku` call on the machine's own Claude
  plan, with the photos as one labelled contact sheet. No API account.
- `api`: one Claude Haiku call through the Anthropic SDK
  (`pip install anthropic`, `ANTHROPIC_API_KEY`, and the model id in
  `GMS_JOURNAL_MODEL`; no id is pinned in code). About 5k input and 1k output
  tokens a day, under a cent; `run.json` records the exact usage and cost.

The model is told the owner's rules: his words, first person, plain; nothing
added; both units; name the actual bays from the notes or the facts file; no
face photos. Whatever it returns is only a proposal: the checks above run on it
and a failed check writes nothing for publishing.

## What it writes (`--out`, default `journal-day-N` beside the photos)

- `Day N post picks/`: `01.jpg`... (2048 px, no EXIF, so no GPS leaves) and
  `post.txt` (`# Heading`, then each paragraph with its `[photo N]` lines before
  the words that describe them). This is the folder the phone journal's
  "Load from Drive" reads.
- `instagram/`: the same photos with portrait ones cropped to 4:3, because a
  carousel takes one shape.
- `captions.json`: Facebook caption and first comment (the day link), Instagram
  caption. Each starts with the place, keeps both units, has
  `Full story at the link in our bio.` on Instagram, and ends with
  `#Ireland #County<County> #<Area>` (one `#County` tag per county a recap
  day's photos came from).
- `review.html`: every photo with its scores and what happened to it, the
  checks, and the post text. Read it before publishing.
- `run.json`: the same as data, plus the model's draft and usage.
- `day-reel-request.json`, only with `--reel-video-id`: a
  `gms.day_reel_request/v1` request for every platform (Facebook, Instagram,
  YouTube Shorts) with the day link.

## Publishing

Without `--apply` nothing is published. The usual route from there:

1. Put the `Day N post picks` folder in Drive.
2. In the phone journal, **Load from Drive**, read it, **Save**.
3. That first save of a day with photos also files **Waypost journal day**: the
   media bridge drafts a Facebook post with the day's first photo, the heading
   and text as the caption and the day link as the first comment, and it waits
   for the phone approval (`svc-media-bridge`, "A saved journal day starts its
   own post").

`--apply` instead saves the day straight to the website through the journal
API, signed as the phone app signs it. The signing key is the Approval App's
`JOURNAL_SECRET`: `GMS_JOURNAL_SECRET` if set, else the `journal_secret` entry
of the SOPS file `journal_secret.json.enc` beside the Drive token
(`GMS_JOURNAL_SECRET_ENC` overrides the path). Store it once with
`gomoveshift journal-secret` (asks without echo, encrypts for the Drive token's
age keys, never prints it); `journal-secret --check` says whether it is there.
The key's readable copy is the Apps Script project **Approval App** (the live
Trip journal; **Media Bridge Approval** has no `JOURNAL_SECRET`) →
Project Settings → Script Properties → `JOURNAL_SECRET` (the Cloudflare Pages secret
of the same name cannot be read back). From another Windows account, save that value
in Notepad as `C:\Users\Public\journal-key.txt` and run
`gomoveshift journal-secret --from-file /mnt/c/Users/Public/journal-key.txt`: it
stores the key and deletes the file.
It reads the day first, refuses to overwrite one already there unless
`--replace` is given, and reads it back after saving.

One command then does the rest, with nothing posted by hand:

1. **Photo post, Facebook and Instagram.** The media bridge watches the site
   (`journal-trips.json` and each trip's days) and starts the same posts for a
   day saved by `--apply` as for a day saved on the phone: a Facebook draft with
   the day link as the first comment, and an Instagram draft whose caption ends
   `Full story at the link in our bio.`. Every journal day gets both, always
   (owner rule, 2026-11-30); each waits for its phone approval.
2. **Reel, Facebook, Instagram and YouTube Shorts.** With
   `--reel-video <file>`, `--apply` leaves the reel in the day-reels local inbox
   (`$GMS_DATA_HOME/day_reels/inbox`). The next hourly `day-reels --apply` blurs
   faces and plates, burns the site name and a 3 s `Day N` title card with the
   Irish flag (`--reel-title "Day 15 Recap"` changes the words), and queues it
   for all three with the day link as the Facebook and YouTube first comment. No
   route can queue a reel to fewer than the three.
3. **Clips used once.** The reel's frames (one every 2 s) go into the
   used-photo ledger as `reel:<trip>/day-N`; a later reel made mostly of the same
   clips is refused.
