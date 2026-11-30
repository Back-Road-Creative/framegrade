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
| Drop look-alikes | 64-bit DCT pHash: within 5 bits, or 16 bits when shot within 60 s (same rule as the photo sort); the better-scoring shot stays | free |
| Places | EXIF GPS matched offline to the places the notes name, within 4 km (GeoNames `IE.txt`, CC BY 4.0). A photo never gets a place the notes don't name | free |
| Faces | OpenCV frontal-face cascade: a warning on the review page | free |
| Tidy notes, place photos | One model call (below), at most 16 candidate photos | one call or none |
| Checks | Refuse added numbers, names or brochure words; both units; photo labels; faces the model saw; caption layout | free |

`--ai` picks the one call:

- `none` (default): no model. The notes go in as written, the missing unit is
  added after each measurement (`2 km` becomes `2 km (about 1.2 miles)`), and the
  best photos are spread through the paragraphs in time order. Use `--place`,
  `--county` and `--area` for the captions.
- `claude-cli`: one `claude -p --model haiku` call on the machine's own Claude
  plan, with the photos as one labelled contact sheet. No API account.
- `api`: one Claude Haiku 5.5 call through the Anthropic SDK
  (`pip install anthropic`, `ANTHROPIC_API_KEY`). About 5k input and 1k output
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

Without `--apply` nothing is published. With `--apply` the day is saved to the
website through the journal API, signed as the phone app signs it
(`GMS_JOURNAL_SECRET` in the environment, the same secret as the Approval App's
`JOURNAL_SECRET`). It reads the day first and refuses to overwrite one already
there unless `--replace` is given, then reads it back after saving.

The Facebook and Instagram photo post is not sent from here: there is no live
Meta photo-post path yet. Post it from `captions.json` and the `instagram/`
folder, with the day link as the Facebook first comment.
