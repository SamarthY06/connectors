"""Friendly app names: map what people say ("netflix", "prime") to installed packages."""

from __future__ import annotations

import re
from urllib.parse import quote_plus

# alias -> package patterns, most specific first. Extra spoken forms go in _SYNONYMS.
ALIASES: dict[str, list[str]] = {
    "youtube": [r"^com\.google\.android\.youtube\.tv$", r"^com\.google\.android\.youtube$"],
    "youtube music": [r"youtube\.(tv)?music"],
    "youtube kids": [r"youtube\.tvkids", r"youtube\.kids"],
    "netflix": [r"^com\.netflix\."],
    "prime video": [r"^com\.amazon\.(amazonvideo|avod)"],
    "disney+": [r"disney"],
    "max": [r"^com\.(hbo|wbd)\."],
    "hulu": [r"^com\.hulu\."],
    "apple tv": [r"^com\.apple\.atve"],
    "spotify": [r"^com\.spotify\."],
    "twitch": [r"^tv\.twitch\."],
    "plex": [r"^com\.plexapp\."],
    "kodi": [r"^org\.xbmc\."],
    "vlc": [r"^org\.videolan\."],
    "chrome": [r"^com\.android\.chrome$", r"^com\.chrome\."],
    "play store": [r"^com\.android\.vending$"],
    "settings": [r"^com\.android\.tv\.settings$", r"^com\.android\.settings$"],
}
_SYNONYMS = {
    "prime": "prime video",
    "amazon": "prime video",
    "amazon prime": "prime video",
    "amazon prime video": "prime video",
    "disney": "disney+",
    "disney plus": "disney+",
    "hbo": "max",
    "hbo max": "max",
    "yt": "youtube",
    "appletv": "apple tv",
    "google play": "play store",
}
# In-app search deep links, by alias.
SEARCH_URLS = {
    "youtube": "https://www.youtube.com/results?search_query={q}",
    "netflix": "https://www.netflix.com/search?q={q}",
}


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def alias_of(package: str) -> str | None:
    for alias, patterns in ALIASES.items():
        if any(re.search(p, package) for p in patterns):
            return alias
    return None


def friendly_name(package: str) -> str:
    """The alias if we know the app, else a readable guess from the package name."""
    if alias := alias_of(package):
        return alias
    generic = {"com", "org", "net", "android", "app", "apps", "tv", "mobile", "client", "pt"}
    parts = [p for p in package.split(".") if p not in generic]
    return (parts[-1] if parts else package).replace("_", " ")


def resolve_app(query: str, packages: list[str]) -> str | None:
    """Find the installed package for a spoken app name or a package id."""
    if query in packages:
        return query
    wanted = _norm(query)
    alias = _SYNONYMS.get(wanted, wanted)
    for pattern in ALIASES.get(alias, []):
        for package in packages:
            if re.search(pattern, package):
                return package
    squashed = re.sub(r"[^a-z0-9]", "", wanted)
    matches = [p for p in packages if squashed and squashed in p.lower().replace(".", "")]
    return min(matches, key=len) if matches else None


def search_url(package: str, query: str) -> str | None:
    template = SEARCH_URLS.get(alias_of(package) or "")
    return template.format(q=quote_plus(query)) if template else None
