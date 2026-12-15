"""Countries and their regions: the one table of how a region is named and tagged.

Nothing else in ``journal_day`` knows a country by name. A journey can be in
Ireland, at home in the USA or anywhere else; the country comes from
``--country``, the GeoNames gazetteer's country code (column 9) or the model's
reading of the notes, and the region (an Irish county, a US state, a Canadian
province, ...) from ``--region``, the notes or the photos' GPS.

``STYLES`` holds the only per-country rules. A country missing from it uses the
plain region name (``North Carolina`` -> ``#NorthCarolina``) and its first-level
admin regions from the gazetteer; Ireland and Northern Ireland say ``County X``
(``#CountyCork``) and keep the fixed county list, because the GeoNames admin
levels there (provinces, council districts) are not how the counties are named.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

IRISH_COUNTIES = frozenset(
    {
        "Antrim",
        "Armagh",
        "Carlow",
        "Cavan",
        "Clare",
        "Cork",
        "Derry",
        "Donegal",
        "Down",
        "Dublin",
        "Fermanagh",
        "Galway",
        "Kerry",
        "Kildare",
        "Kilkenny",
        "Laois",
        "Leitrim",
        "Limerick",
        "Longford",
        "Louth",
        "Mayo",
        "Meath",
        "Monaghan",
        "Offaly",
        "Roscommon",
        "Sligo",
        "Tipperary",
        "Tyrone",
        "Waterford",
        "Westmeath",
        "Wexford",
        "Wicklow",
    }
)


@dataclass(frozen=True)
class Style:
    """How one country names its regions.

    ``prefix``: put before the region in the place line and its hashtag
    (``County `` -> ``County Cork``, ``#CountyCork``), and stripped from input.
    ``regions``: a fixed list the region must be in; empty means "an admin
    region of the country in the gazetteer". ``levels``: the GeoNames admin
    levels a photo's region is read from, first match wins.
    """

    prefix: str = ""
    regions: frozenset[str] = frozenset()
    levels: tuple[str, ...] = ("ADM1",)


_COUNTY = Style("County ", IRISH_COUNTIES, ("ADM2", "ADM1"))
STYLES: dict[str, Style] = {"Ireland": _COUNTY, "Northern Ireland": _COUNTY}
DEFAULT = Style()

# ISO 3166-1 alpha-2 (the GeoNames country code column) -> the name used in the
# place line and the country hashtag. A code missing here gives no country;
# pass --country instead.
COUNTRIES: dict[str, str] = {
    "AD": "Andorra",
    "AR": "Argentina",
    "AT": "Austria",
    "AU": "Australia",
    "BE": "Belgium",
    "BG": "Bulgaria",
    "BR": "Brazil",
    "BS": "Bahamas",
    "BZ": "Belize",
    "CA": "Canada",
    "CH": "Switzerland",
    "CL": "Chile",
    "CO": "Colombia",
    "CR": "Costa Rica",
    "CY": "Cyprus",
    "CZ": "Czechia",
    "DE": "Germany",
    "DK": "Denmark",
    "DO": "Dominican Republic",
    "EC": "Ecuador",
    "EE": "Estonia",
    "EG": "Egypt",
    "ES": "Spain",
    "FI": "Finland",
    "FO": "Faroe Islands",
    "FR": "France",
    "GB": "United Kingdom",
    "GL": "Greenland",
    "GR": "Greece",
    "GT": "Guatemala",
    "HR": "Croatia",
    "HU": "Hungary",
    "IE": "Ireland",
    "IL": "Israel",
    "IM": "Isle of Man",
    "IN": "India",
    "IS": "Iceland",
    "IT": "Italy",
    "JM": "Jamaica",
    "JP": "Japan",
    "KR": "South Korea",
    "LI": "Liechtenstein",
    "LT": "Lithuania",
    "LU": "Luxembourg",
    "LV": "Latvia",
    "MA": "Morocco",
    "MC": "Monaco",
    "ME": "Montenegro",
    "MT": "Malta",
    "MX": "Mexico",
    "NL": "Netherlands",
    "NO": "Norway",
    "NZ": "New Zealand",
    "PA": "Panama",
    "PE": "Peru",
    "PL": "Poland",
    "PR": "Puerto Rico",
    "PT": "Portugal",
    "RO": "Romania",
    "RS": "Serbia",
    "SE": "Sweden",
    "SG": "Singapore",
    "SI": "Slovenia",
    "SK": "Slovakia",
    "TH": "Thailand",
    "TR": "Turkey",
    "US": "United States",
    "UY": "Uruguay",
    "VN": "Vietnam",
    "ZA": "South Africa",
}
_CODES = {name.lower(): code for code, name in COUNTRIES.items()}
_CODES["northern ireland"] = "GB"
_LOOSE_PREFIX = re.compile(r"^(county|co\.?)\s+", re.IGNORECASE)


def style(country: str) -> Style:
    return STYLES.get(country.strip(), DEFAULT)


def country_name(code: str) -> str:
    return COUNTRIES.get(code.strip().upper(), "")


def country_code(name: str) -> str:
    return _CODES.get(name.strip().lower(), "")


def bare(country: str, region: str) -> str:
    """The region without its style prefix: ``County Cork``/``Co. Cork`` -> ``Cork``
    where the country says ``County X``; any other region as given."""
    region = " ".join(region.split())
    if style(country).prefix:
        return _LOOSE_PREFIX.sub("", region)
    return region


def label(country: str, region: str) -> str:
    """How the region reads in a place line: ``County Cork``, ``North Carolina``."""
    region = bare(country, region)
    return f"{style(country).prefix}{region}" if region else ""


def valid_region(country: str, region: str, admin_names: set[str] | None = None) -> str:
    """Why ``region`` is not a region of ``country``, or "" when it is (or cannot
    be checked: no fixed list and no admin names from a gazetteer)."""
    region = bare(country, region)
    if not region:
        return ""
    fixed = style(country).regions
    if fixed:
        if region not in fixed:
            return f"{region!r} is not a region of {country} (not in its list)"
        return ""
    if admin_names:
        names = {n.lower() for n in admin_names}
        if region.lower() not in names:
            return f"{region!r} is not an admin region of {country} in the gazetteer"
    return ""


def tag(text: str) -> str:
    """``#`` and the words run together, accents dropped: ``Sheep's Head`` ->
    ``#SheepsHead``; "" for nothing usable. At most 40 letters (the site's limit)."""
    plain = unicodedata.normalize("NFKD", text.replace("'s", "s").replace("’s", "s"))
    core = re.sub(r"[^A-Za-z0-9]", "", plain.encode("ascii", "ignore").decode())
    return f"#{core[:40]}" if core else ""


def hashtags(country: str, regions, area: str = "") -> list[str]:
    """``#<Country>``, the area, then one tag per region in order: the caption spec's
    stored order (``place.hashtags``), so Instagram's first five are the country and
    the most specific places, and the caption check finds the country first."""
    tags: list[str] = []
    for t in [tag(country), tag(area), *(tag(label(country, r)) for r in regions if r)]:
        if t and t not in tags:
            tags.append(t)
    return tags


def place_line(country: str, regions) -> str:
    """``County Cork`` / ``County Cork and County Kerry`` / ``North Carolina`` /
    just the country with no region; "" with neither."""
    named = [label(country, r) for r in regions if r][:3]
    if not named:
        return country.strip()
    if len(named) == 1:
        return named[0]
    return f"{', '.join(named[:-1])} and {named[-1]}"
