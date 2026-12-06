## Route Story film: road privacy zones and fast driving (`route_privacy.py`, `driving.py`, `road_geometry.py`)

The trail film hides where the owner lives by a road, not an address, and keeps the whole day,
drive included. It replaces the 500 m end trim of 196: a walk started away from home, or a GPS
switched on late, loses nothing.

### Road zones

- `film.py --privacy-road GEOJSON[,BUFFER_M]` (repeatable) loads a `route_privacy.RoadZone`: every
  line in the file (LineString, MultiLineString, polygon rings, points; a FeatureCollection,
  Feature or GeometryCollection) and a buffer, 1000 m by default. A point within the buffer of
  any segment of the road is cut, so side roads and driveways inside it go too.
- Masking (`route_privacy.mask_zones`) runs right after the day is selected, widened by the
  display smoothing's largest shift (`DISPLAY_SMOOTHING_MAX_SHIFT_M`), so the smoothed line can
  never be drawn back inside. A cut leaves a real gap: the two sides are never joined. An edge
  between two kept fixes that would cross a zone (sparse GPS, a fast drive) is broken too
  (checked every `EDGE_SAMPLE_M`, 10 m). A track wholly inside a zone is refused.
- A photo or clip whose map pin would sit inside a zone refuses the run, named
  (`film.pins_inside_zones`): leave it out of the photos folder.
- The journal day passes each `photos.route_reel_privacy_roads` entry (`FILE` or
  `FILE,BUFFER_M`); a missing or lineless file refuses the reel. Map place names and photo
  captions come only from track points outside every zone.
- Nothing about a zone reaches a public output, receipt or log: the receipt counts removed
  points and metres only. Keep the GeoJSON files on the machine.

`gomoveshift privacy-road --road NAME --out FILE (--near LAT,LON | --town T [--region R])`
writes the file once. It asks OpenStreetMap's public Overpass server (the mirror list in
`overpass_source`) for every `highway` way with that name within `--within-m` (15 km) of the
point or town, and stores the lines alone, with no name, readable by its owner only. No way
found, or ways spread more than 20 km apart (two roads share the name), is refused; `--near`
picks the right one. The output names the file and counts, never the road.

### Fast driving

`film.py --fast-driving` (the journal day always passes it) finds driving stretches by speed
(`driving.drive_spans`): GPS edges at 20 km/h or more, slower pieces up to 45 s (a junction,
traffic) bridged, edges over 50 m/s (spikes) or across a gap over 90 s ending a stretch, and
only stretches of 60 s or more kept. Inside a stretch the display keeps edges up to 50 m/s
instead of the activity's walking cap, so the drive is drawn, not dropped.

`assembly.plan_map_pacing` gives each drive 3 s of film (never more than it would get at the
walk's pace, all drives together never more than a quarter of the map) and spreads the walk over
the rest under one compression factor. A `RouteClock` warps route time so each map leg spaces its
frames evenly on the warped axis: the marker flies along the drive, then walks at an honest pace.
Without drives the pacing is exactly `plan_map_legs`. The dashboard still measures the drive;
the recap summary and the activity type use the walk alone. The receipt's `fast_driving` block
gives each stretch's times and film seconds.

Tests: `tests/test_route_story_road_privacy.py` (nothing drawn within a zone, a walk away from
home untouched, drive detection, pacing, the fetch tool) and `tests/test_journal_day_route_reel.py`.
