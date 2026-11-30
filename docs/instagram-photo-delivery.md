# Instagram photo and carousel post

`InstagramPhotoDelivery` (`gomoveshift/publishing/instagram_photo_delivery.py`)
publishes ONE Instagram post for an approved journal day: a single photo, or a
carousel of 2 to 10 photos in the approved order. Like the Facebook photo paths
it is an explicit, unwired consumer: the media bridge injects it with its
signed-approval authority, and no production CLI or factory constructs it.

## How Instagram builds the post

`InstagramPhotoClient` (`gomoveshift/publishing/instagram_photo_client.py`):

1. `create_photo_container(image_url, caption)` for one photo, or
   `create_carousel_item(image_url)` per photo then `create_carousel(children, caption)`.
   Containers are private and expire on their own, so a lost answer costs nothing:
   a later run makes new ones (`InstagramContainerError`, queue state `retry`).
2. `container_status` is polled until `FINISHED`; `ERROR` or `EXPIRED` holds.
3. `quota_left()` reads the 24-hour publishing limit fresh. An unknown read counts
   as no quota left.
4. `publish(container_id)` (`media_publish`) is the **only public write**. Any
   unclear answer is `InstagramPublishUnknownError` and is never repeated.

Instagram fetches every `image_url` itself. Before any container is made the
delivery downloads each URL (no redirects, JPEG only, 8 MB cap) and requires its
sha256 to equal the approved photo's hash, in order. A URL that serves anything
else, including a re-encoded copy, holds the delivery.

## Checkpoints and holds

`init_instagram_photo_ledger` adds `instagram_photo_attempts`: the request
snapshot (no bytes), the container id, when the publish started, and the media id.

- The publish is committed as started before it is sent.
- A publish with no answer is never sent again. The delivery reads the account's
  25 newest posts and adopts the one whose caption is identical and whose
  timestamp is no earlier than two minutes before the checkpoint. None or several
  such posts hold the delivery for a person to look at.
- Confirmation reads the media back (`id,owner,permalink,caption,timestamp`) and
  requires the id, the account and the caption to match. The permalink is stored
  as `platform_post_id`.
- Before a publish starts, resuming needs a fresh trusted authorization whose
  plan, receipt, nonce, account, caption, photo hashes and URLs match the
  recorded request.
- A refused token raises `InstagramAuthBlockedError` (queue state `auth_blocked`).

Rows use `upload_kind = instagram_photo` or `instagram_carousel` and the
statuses `awaiting_instagram_photo_publish` then `awaiting_instagram_photo_reconcile`.

Tests: `tests/test_publishing_instagram_photo.py`.
