## Shared place resolver

`gomoveshift.places` turns a GPS point, or the points of a route, into a place a
viewer can check: a county or finer, never a country alone. Every caller that
names a place should use it. It is deterministic: the same point and the same data
on disk give the same answer, and no language model is involved.

Interface:

- `resolve_place(lat, lon, live=None) -> ResolvedPlace` and
  `place_label(lat, lon, live=None) -> str` ("Waterville, County Kerry",
  "Colleton County, SC"). Both raise `PlaceUnknown` (a `ValueError` with `reason`,
  `lat`, `lon` and `transient`) when no source names a county.
- `default_resolver(live=None).route_label(points)`: the counties a route passes
  through in travel order ("County Kerry to County Cork"). `route_counties` gives
  the list. Points may be dicts (`lat`/`lon` or `latitude`/`longitude`), `(lat, lon)`,
  `(t, lat, lon)` (`gps_points_<date>.json` rows) or objects with `lat`/`lon`.
- `nearby_features(points, kinds=None, radius_km=None, limit=None)`: named peaks,
  passes, beaches, headlands, lakes, islands, bays, waterfalls and valleys near the
  route. Each has a name, kind, distance and compass bearing from the nearest route
  point, and an elevation where the gazetteer has one. The list is sorted nearest
  first.
- `bracket_geocode_fn(live)`: the bracket route's geocoder (see below).

Sources are tried in this order. The first that names a county wins.

1. The answer cache, `GMS_PLACES_CACHE_DIR` (default `<cache home>/places`). Its key
   is the point rounded to 5 decimals plus the data version. A definitive unknown
   is cached; a transient one, where only the live source failed, is not.
2. The official county polygons the boundary proof already pins ([80](80-census-boundary-proof.md)):
   Census TIGER 2026 counties (US, public domain) and Tailte Éireann 2026 statutory
   counties (Ireland, CC BY 4.0, © Tailte Éireann). They are read only when already
   cached and their SHA-256 matches the pin. The resolver never downloads. A fix
   within the shore margin (250 m in Ireland, about 300 m in the US) of a county
   keeps that county.
3. A GeoNames gazetteer (CC BY 4.0, © GeoNames) read from `GMS_GAZETTEER_DIR`
   (default `<cache home>/geonames`): every `*.txt` country dump there, plus the
   ADM1/ADM2 rows it holds. The county of the nearest populated place within 10 km
   names the point, unless an official set covers the point's box and has no county
   polygon there. That is open water, and the resolver refuses it rather than give
   the nearby town's county to a point at sea.
4. The run's cached Nominatim client (`live`), last and only when given. A county
   it names for a covered coast is refused the same way.

A town or village within 3 km and in the same county is added to the label. It comes
only from the gazetteer.

Nothing in the resolver names Ireland or any county. The county style ("County
Kerry", "Colleton County, SC") comes from `journal_day.regions`.

### Bracket route

`--bracket-gpx` and `queue attest-bracket-place` geocode both bracket fixes through
`bracket_geocode_fn(live)`. The official polygon answers first, so a fix that
Nominatim answered with "Ireland" only still has its county. A fix the resolver
cannot place falls back to the live client's own answer, as before.

### Heal

A drive failure that is a `PlaceUnknown`, or bracket fixes that agree only on the
country, is the heal class `place_unknown` (`health/retry_policy.py`). Its fingerprint
uses `places.resolver.data_identity()` (the resolver version, the gazetteer files'
names and sizes, and which boundary archives are cached) in place of the package
versions. Heal tries such a drive once, then refuses it with the reason and sends one
`health_heal_place_unknown` alert. It tries again only when that identity, the
manifest row or the config changes. A release alone is never a retry.

### Short route records

Phase D re-measures a day sidecar row whose route record has no `bins` (measured
before the zero-tolerance gate) from `gps_points_<date>.json`, with the same
measurement the render used, and writes it back. A row that cannot be measured is
left for the place gate to refuse.

### Gate

`tests/test_place_resolver.py` holds the fixture points to county or finer, with the
network refused, determinism checked and the unknown points raising.
`tests/test_place_resolver_gate.py` refuses any new direct reverse-geocoder call
outside `gomoveshift.places`. The modules that had direct calls when the resolver
landed are listed there with a count that may only go down. The same test refuses a
bracket route handed the live geocoder.
