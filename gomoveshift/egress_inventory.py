"""Every outbound host the ``gomoveshift`` package names, and what each is for.

This table ships inside the package so that anything that installs framegrade
(the workspaces staging service pins a release and scans the installed code)
reads the same list framegrade's own CI checked. A copy kept by hand elsewhere
drifts: a new host passed framegrade's check and then failed the staging repin
because the second copy had not been updated.

``tools/build_outbound_hosts.py`` checks this table against the code and
renders ``docs/outbound.md`` from it. Add a host here, with its reason, in the
same change that makes the code name it.
"""

from __future__ import annotations

# host -> (purpose, feature, direction, mode)
#   direction: "media/data out" (media, credentials, or location/query text leave the
#   workstation) or "GET-only" (a fixed request for public data; nothing of ours is sent)
#   mode: "default" (runs on a normal invocation) or "opt-in" (a flag/extra is required)
INVENTORY: dict[str, tuple[str, str, str, str]] = {
    "accounts.google.com": (
        "OAuth2 consent page the operator's browser opens during `gomoveshift youtube-auth`"
        " (the client config built from the shared token names it as auth_uri)",
        "YouTube upload/comment consent flow",
        "media/data out",
        "opt-in",
    ),
    "console.cloud.google.com": (
        "Setup hint text printed to the operator (not fetched by this service)",
        "Drive/YouTube credential setup instructions",
        "GET-only",
        "default",
    ),
    "copernicus-dem-30m.s3.amazonaws.com": (
        "Copernicus GLO-30 DEM fallback bucket",
        "Route Story offline map bundle",
        "GET-only",
        "default",
    ),
    "developers.facebook.com": (
        "Meta documentation link printed in a platform-limit refusal (not fetched by this service)",
        "Reel platform-limit refusals",
        "GET-only",
        "default",
    ),
    "data-osi.opendata.arcgis.com": (
        "Tailte Eireann 2026 statutory county GeoJSON download, SHA-256 verified before caching",
        "Retained-route boundary proof (Ireland)",
        "GET-only",
        "default",
    ),
    "drive.google.com": (
        "Drive share-link parsing and thumbnail/CSV link building",
        "Shorts/thumbnail hosting behind the Metricool CSV",
        "GET-only",
        "default",
    ),
    "elevation.nationalmap.gov": (
        "USGS 3DEP elevation for the trip bounding box",
        "Route Story offline map bundle",
        "GET-only",
        "default",
    ),
    "en.wikipedia.org": (
        "Cited source page of a public-domain day reel quote (reel_quote_pool), read once by"
        " `python -m gomoveshift.publishing.reel_quote pick` to verify its words",
        "Day reel quote verification (before the Approve)",
        "GET-only",
        "opt-in",
    ),
    "en.wikisource.org": (
        "Cited source page of a public-domain day reel quote (reel_quote_pool), read once by"
        " `python -m gomoveshift.publishing.reel_quote pick` to verify its words",
        "Day reel quote verification (before the Approve)",
        "GET-only",
        "opt-in",
    ),
    "s2maps.eu": (
        "Attribution link text in the Sentinel-2 cloudless credit (not fetched by this service)",
        "Route Story offline map bundle",
        "GET-only",
        "default",
    ),
    "tiles.maps.eox.at": (
        "EOX Sentinel-2 cloudless 2016 imagery (CC BY 4.0) for tracks outside the United States",
        "Route Story offline map bundle",
        "GET-only",
        "default",
    ),
    "gibs.earthdata.nasa.gov": (
        "NASA GIBS imagery fallback",
        "Route Story offline map bundle",
        "GET-only",
        "default",
    ),
    "github.com": (
        "One-time face-detector model fetch, SHA256-verified",
        "Privacy blur",
        "GET-only",
        "default",
    ),
    "gomoveshift.com": (
        "Confirms a just-published photo URL is live before handing it to Meta",
        "Photo publishing / brand site",
        "GET-only",
        "default",
    ),
    "graph.facebook.com": (
        "Meta Reels create/finish container calls and publishing-limit reads; "
        "also a video-bytes upload target",
        "Meta (Facebook/Instagram) Reels publishing",
        "media/data out",
        "opt-in",
    ),
    "huggingface.co": (
        "One-time plate/vehicle-occupant detector model fetches, SHA256-verified",
        "Privacy blur",
        "GET-only",
        "default",
    ),
    "imagery.nationalmap.gov": (
        "USGS NAIP orthoimagery for the trip bounding box",
        "Route Story offline map bundle",
        "GET-only",
        "default",
    ),
    "nominatim.openstreetmap.org": (
        "Reverse geocoding (GPS to place) and forward geocoding (operator "
        "location string to coordinates); sends GPS coordinates or the sanitized "
        "operator string",
        "Location resolution",
        "media/data out",
        "default",
    ),
    "ntfy.sh": (
        "Phone push notifications (TikTok inbox drafts with their caption, failed posts, "
        "missed slots); sends the notification title/body incl. captions, no media, no "
        "credentials",
        "Phone alerts (`console/notify.py`)",
        "media/data out",
        "opt-in",
    ),
    "oauth2.googleapis.com": (
        "OAuth2 token refresh (sends the client id/secret and refresh token)",
        "YouTube upload auth",
        "media/data out",
        "default",
    ),
    "open-upload.tiktokapis.com": (
        "TikTok Direct Post video upload target",
        "TikTok publishing",
        "media/data out",
        "opt-in",
    ),
    "open-upload.tiktokapis.us": (
        "TikTok Direct Post video upload target, US data-residency namespace",
        "TikTok publishing",
        "media/data out",
        "opt-in",
    ),
    "open.tiktokapis.com": (
        "TikTok OAuth token, creator_info, publish/init and publish/status "
        "API calls (not the upload byte stream itself)",
        "TikTok publishing",
        "media/data out",
        "opt-in",
    ),
    "overpass-api.de": (
        "POI/chapter discovery bbox query (Overpass mirror)",
        "Chapter generation",
        "GET-only",
        "default",
    ),
    "overpass.kumi.systems": (
        "POI/chapter discovery bbox query (Overpass canonical host)",
        "Chapter generation",
        "GET-only",
        "default",
    ),
    "overpass.private.coffee": (
        "POI/chapter discovery bbox query (Overpass mirror)",
        "Chapter generation",
        "GET-only",
        "default",
    ),
    "prd-tnm.s3.amazonaws.com": (
        "USGS GNIS Domestic Names zip, per state",
        "Route Story place-name labels",
        "GET-only",
        "default",
    ),
    "push.rehearsal.invalid": (
        "Never contacted: a reserved .invalid name (RFC 6761, it never resolves) that the"
        " rehearsal sandbox gives the phone-push URL, so a push during a rehearsal is"
        " recorded as an alert and any real send fails",
        "`gomoveshift rehearse` / `gomoveshift drill` sandbox",
        "GET-only",
        "opt-in",
    ),
    "registry.npmjs.org": (
        "Pinned MapLibre tarball, SHA512 SRI-verified",
        "Route Story scene rendering",
        "GET-only",
        "default",
    ),
    "rupload.facebook.com": (
        "Meta Reels video-bytes upload target",
        "Meta (Facebook/Instagram) Reels publishing",
        "media/data out",
        "opt-in",
    ),
    "services-eu1.arcgis.com": (
        "First redirect of the pinned Tailte county download (ArcGIS replica cache)",
        "Retained-route boundary proof (Ireland)",
        "GET-only",
        "default",
    ),
    "stg-arcgisazurecdataprodeu1.az.arcgis.com": (
        "Second redirect of the pinned Tailte county download (ArcGIS export CDN)",
        "Retained-route boundary proof (Ireland)",
        "GET-only",
        "default",
    ),
    "studio.youtube.com": (
        "Endscreen setup hint text printed to the operator (not fetched)",
        "YouTube endscreen sidecar",
        "GET-only",
        "default",
    ),
    "upload.us.tiktokapis.com": (
        "TikTok Direct Post video upload target",
        "TikTok publishing",
        "media/data out",
        "opt-in",
    ),
    "support.google.com": (
        "YouTube help link printed in a platform-limit refusal (not fetched by this service)",
        "Reel platform-limit refusals",
        "GET-only",
        "default",
    ),
    "www.facebook.com": (
        "Web origin used to build a clickable permalink from Graph's relative "
        "`permalink_url` (not fetched)",
        "Meta (Facebook/Instagram) Reels publishing",
        "GET-only",
        "opt-in",
    ),
    "www.googleapis.com": (
        "YouTube Data API (upload, metadata, playlists) and Drive API calls",
        "YouTube upload / metrics",
        "media/data out",
        "default",
    ),
    "www.tiktok.com": (
        "Web origin used to build a human-facing TikTok permalink (not fetched)",
        "TikTok publishing status",
        "GET-only",
        "opt-in",
    ),
    "www.instagram.com": (
        "Expected origin of an Instagram post's permalink, checked on read-back (not fetched)",
        "Instagram photo and carousel publishing",
        "GET-only",
        "opt-in",
    ),
    "www.topografix.com": (
        "GPX 1.1 XML namespace URI parsed/emitted in GPX files (not fetched)",
        "GPS track parsing",
        "GET-only",
        "default",
    ),
    "www2.census.gov": (
        "Pinned 2026 TIGER county/state ZIPs, SHA-256 verified before caching",
        "Retained-route boundary proof",
        "GET-only",
        "default",
    ),
    "youtu.be": (
        "Video permalink text built into descriptions, chapters and CSV rows (not fetched)",
        "YouTube metadata / shorts CSV",
        "GET-only",
        "default",
    ),
}
