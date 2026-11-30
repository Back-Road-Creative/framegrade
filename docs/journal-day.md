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
| Faces | OpenCV frontal-face cascade: a warning on the review page | free |
| Tidy notes, place photos | One model call (below), at most 16 candidate photos | one call or none |
| Checks | Refuse added numbers, names or brochure words; both units; photo labels; faces the model saw; caption layout | free |

`--ai` picks the one call (default `claude-cli`):

- `none`: no model. The notes go in as written, the missing unit is
  added after each measurement (`2 km` becomes `2 km (about 1.2 miles)`), and the
  best photos are spread through the paragraphs in time order. Use `--place`,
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
  `#Ireland #County<County> #<Area>`.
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
API, signed as the phone app signs it (`GMS_JOURNAL_SECRET`, the same secret as
the Approval App's `JOURNAL_SECRET`). It reads the day first, refuses to
overwrite one already there unless `--replace` is given, and reads it back after
saving. **It starts no Facebook post**: only the phone journal's save files one.

Every day's photo post goes to both the Facebook Page and Instagram (owner rule,
2026-11-30), and every day reel to Facebook, Instagram and YouTube Shorts.
What no route posts yet: an Instagram photo post, and a carousel on either
platform, so those two are posted by hand in Business Suite with both accounts ticked. The Waypost post is one photo on Facebook; its caption can be replaced
with `captions.json`'s Facebook caption through `Waypost description`. Post
Instagram from `captions.json` and the `instagram/` folder by hand.
