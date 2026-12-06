### Added

- `gomoveshift.places`: one shared, deterministic place resolver. `resolve_place(lat, lon)` / `place_label(lat, lon)` name a GPS point at county level or finer (a town or village within 3 km when the gazetteer has one), from the official county polygons already pinned for the boundary proof (Census TIGER 2026 counties, Tailte Éireann 2026 counties) and a GeoNames gazetteer read from `GMS_GAZETTEER_DIR` (default `<cache home>/geonames`). The run's cached Nominatim client is only the last source. Answers are cached on disk (`GMS_PLACES_CACHE_DIR`) by rounded coordinates and data version. A point with no county (open water, or no data) raises `PlaceUnknown` with the reason; a country alone is never answered. `route_label(points)` gives "County Kerry to County Cork" in travel order, and `nearby_features(points)` lists peaks, passes, beaches, headlands, lakes, islands, bays, waterfalls and valleys near a route with distance and compass bearing. Nothing is downloaded: with no data on disk the resolver says so in its reason.

### Changed

- The bracket route (`--bracket-gpx`, and `queue attest-bracket-place`) names each bracket fix through the resolver, so an official county polygon wins over a Nominatim answer that held only the country. A fix the resolver cannot place falls back to the live answer as before.
- Phase D re-measures a Short's route record that has no `bins` (measured before the zero-tolerance place gate) from the day's `gps_points_<date>.json` before it composes the Short's text, and writes it back to the day sidecar. A row with no GPS fix in its clip, no geocoder or a failed measurement is left as it was, and the place gate still refuses it.

### Fixed

- A drive that fails because no county-or-finer place exists (`PlaceUnknown`, or bracket fixes that agree only on the country) is a new heal class, `place_unknown`. Its fingerprint is the resolver and its data on disk instead of the package versions, so heal tries it once, then refuses it with the reason and sends one alert, and tries again only when the place data, the resolver, the manifest row or the config changes. Before, every release relaunched it hourly (the Kerry fix-up job, 2026-12-05).
