# Multi-photo Page post (photo set)

`FacebookPhotoSetDelivery` (`gomoveshift/publishing/facebook_photo_set_delivery.py`)
publishes ONE Facebook Page post that carries 2 to 10 approved photos, for a
journal day's gallery. Like `FacebookPhotoDelivery` it is an explicit, unwired
consumer: the media bridge injects it with its signed-approval authority, and no
production CLI or factory constructs it.

## Two kinds of write

1. Each photo goes up **unpublished** through `FacebookPagePhotoClient.upload_photo(...,
   published=False)`. An unpublished photo does not appear on the Page.
2. `FacebookPagePhotoClient.create_feed_post(message, photo_ids)` sends one
   `POST {page}/feed` with `message` and `attached_media[i]={"media_fbid": id}`
   in the approved order. This is the only public write.

`read_feed_post` then reads the post back (`id,is_published,from`) and the row is
confirmed only when the id, the Page owner and `is_published` all match.

## Checkpoints and holds

The ledger is two additive tables created by `init_photo_set_ledger`:
`facebook_photo_set_attempts` (one per delivery and per signed plan: the request
snapshot without bytes, when the post write started, and its receipt) and
`facebook_photo_set_children` (one per photo: when its upload started and the
photo id it returned).

- Every write is committed as started before it is sent.
- A photo upload that started with no photo id, or a post write that started
  with no post id, **holds** the delivery. Nothing is sent again; a person looks.
- A photo that never started, or a post that never started, needs a fresh
  trusted authorization whose plan, receipt, nonce, Page, caption and photo
  hashes match the recorded request. A different caption or photo order is
  refused.
- A refused Page token raises `PhotoSetAuthBlockedError`, which pauses Facebook
  the same way as the single-photo path.

Rows use `upload_kind = facebook_page_photo_set` and the statuses
`awaiting_facebook_photo_set_post_id` then `awaiting_facebook_photo_set_reconcile`.
The confirmed post id is stored as `platform_post_id`, so the existing first
comment drain can post the journal link on it.

Tests: `tests/test_publishing_facebook_photo_set.py`.
