### Changed

- `journal-day` captions follow the caption spec shared with the phone app
  (svc-media-bridge `docs/caption-spec.md`, golden cases copied to
  `tests/fixtures/caption_spec.json`): the place line (else the heading), then the
  day's own first one or two sentences of the website text instead of the model's
  `social_text` (still generated, no longer used by a caption, and no longer checked:
  a number, name or brochure word only there no longer blocks the run). Facebook ends with
  `Full story: gomoveshift.com (Journeys)` and up to 8 hashtags; Instagram with its
  first five hashtags and `Full story at the link in our bio.` last (at most 2200
  characters, else the run is blocked).
- The first comment on both networks is the photos' place labels in photo order
  joined by ` · `; with fewer than two, `<date> in full on gomoveshift.com (Journeys)`
  on Facebook and `<date> in full: link in our bio.` on Instagram. The Facebook first
  comment no longer carries the day link. `captions.json` and the media bridge's
  inbox file gain `instagram.first_comment`.
- Hashtags are stored and shown as country, area, then regions in order (was country,
  regions, area), so Instagram's first five of `place.hashtags` are the same set the PC
  kept before.
