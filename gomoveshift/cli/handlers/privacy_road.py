"""CLI adapter: fetch a road's geometry once and store it for the trail film's privacy zone.

The one network call is wired up here; ``route_story.road_geometry`` is pure.
Output names the file and counts, never the road.
"""

from __future__ import annotations

import sys

from ...pipeline.overpass_source import post_overpass_query
from ...pipeline.route_story import road_geometry


def cmd_privacy_road(args, config) -> int:
    """Write the road's lines to ``args.out`` as name-free GeoJSON."""
    try:
        counts = road_geometry.fetch_road(
            args.road,
            args.out,
            post=post_overpass_query,
            near=args.near,
            town=args.town,
            region=args.region,
            region_level=args.region_level,
            within_m=args.within_m,
        )
    except ValueError as exc:
        print(f"privacy-road: {exc}", file=sys.stderr)
        return 1
    print(f"Wrote {args.out} ({counts['ways']} ways, {counts['vertices']} points).")
    print(
        "Add it to photos.route_reel_privacy_roads in the config, as "
        f'"{args.out}" or "{args.out},BUFFER_M" (default buffer 1000 m).'
    )
    return 0
