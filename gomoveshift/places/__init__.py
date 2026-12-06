"""Place names for every surface: one deterministic resolver, county level or finer.

Call these, never a geocoder directly, to put a place on screen or in text:

* :func:`place_label` / :func:`resolve_place`: one GPS point (a photo stop, a fix) to
  ``"Waterville, County Kerry"`` / ``"Colleton County, SC"``. Raises
  :class:`PlaceUnknown` when no county can be named, so the caller blocks instead of
  printing a bare country.
* :meth:`PlaceResolver.route_label`: a route's counties in travel order
  (``"County Kerry to County Cork"``).
* :func:`nearby_features`: the named peaks, beaches, headlands, lakes, islands and bays
  near a route, with distance and bearing, so a reel can label the places in view and
  not only where the camera stood.

``tests/test_place_resolver_gate.py`` holds new code to this: a module that reverse
geocodes on its own fails CI.
"""

from .model import NamedFeature, PlaceUnknown, ResolvedPlace
from .resolver import (
    RESOLVER_VERSION,
    PlaceResolver,
    bracket_geocode_fn,
    default_resolver,
    nearby_features,
    place_label,
    resolve_place,
)

__all__ = [
    "RESOLVER_VERSION",
    "NamedFeature",
    "PlaceResolver",
    "PlaceUnknown",
    "ResolvedPlace",
    "bracket_geocode_fn",
    "default_resolver",
    "nearby_features",
    "place_label",
    "resolve_place",
]
