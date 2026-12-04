"""``gomoveshift queue share-story``: share one live post or reel to its Facebook
or Instagram story, by the pipeline (``meta_surfaces.share_story``). Dry run unless
``--apply``; the surface is read first, so a story already there is never doubled."""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path


def _content(conn, project: str, platform: str, image_url: str | None):
    """The story's content: a day reel from its publish plan, else the published
    photo delivery (its first photo from the Instagram request or ``image_url``)."""
    from ...publishing import meta_surfaces as ms

    if project.startswith("day-reel-"):
        from .dispatch_queue import _day_reel_contents, load_publish_plan

        found = [c for c in _day_reel_contents(conn, load_publish_plan) if c.key == project]
        return found[0] if found and platform in found[0].feed else None
    row = conn.execute(
        "SELECT * FROM deliveries WHERE project_name=? AND platform=? AND status='published' "
        "AND platform_post_id IS NOT NULL AND published_at IS NOT NULL ORDER BY id DESC",
        (project, platform),
    ).fetchone()
    if row is None:
        return None
    row, request, post_id = dict(row), {}, str(row["platform_post_id"])
    if platform == "instagram":
        from ...publishing.instagram_photo_delivery import instagram_photo_attempt

        try:
            attempt = instagram_photo_attempt(conn, row["id"]) or {}
        except Exception:  # noqa: BLE001 -- no photo ledger: not a photo delivery
            attempt = {}
        request, post_id = attempt.get("request") or {}, attempt.get("media_id") or post_id
    urls = [u for u in request.get("image_urls") or () if isinstance(u, str)]
    caption = str(request.get("caption") or "")
    return ms.Content(
        key=ms.content_key(row),
        kind="photo",
        feed={platform: ms.FeedPost(post_id, ms._when(row["published_at"]))},
        match_texts=(caption,) if caption else (),
        image_url=urls[0] if urls else image_url,
    )


def cmd_share_story(args, config, *, client=None, alert=None) -> int:
    from ...publishing import meta_surfaces as ms
    from ...publishing.queue import open_queue_db

    if args.apply:
        from ...operator_hold import publish_hold

        held = publish_hold()
        if held:
            print(f"Error: publishing is on hold ({held}); nothing posted", file=sys.stderr)
            return 1
    conn = open_queue_db(Path(config.seo.storage_path))
    try:
        content = _content(conn, args.project, args.platform, args.image_url)
        if content is None:
            print(
                f"Error: no published {args.platform} post or reel for {args.project}",
                file=sys.stderr,
            )
            return 1
        if client is None:
            from ...publishing.meta_auth import load_meta_credentials
            from ...publishing.meta_story_clients import FacebookStoryClient, InstagramStoryClient

            maker = {"facebook": FacebookStoryClient, "instagram": InstagramStoryClient}
            client = maker[args.platform](load_meta_credentials(Path(config.seo.credentials_dir)))
        if alert is None:
            from ...console import notify

            def alert(line):
                notify.notify("meta_auto_share_on", {}, line)

        line = ms.share_story(
            conn, content, args.platform, client=client, alert=alert,
            now=lambda: datetime.now(timezone.utc), apply=args.apply,
        )  # fmt: skip
    finally:
        conn.close()
    print(line)
    return 0
