"""Pure functions that turn adb / dumpsys text into structured data."""

from __future__ import annotations

import re
from typing import Any

_MAC = re.compile(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")
_STATUS = {
    "PLAYING": "playing",
    "PAUSED": "paused",
    "STOPPED": "stopped",
    "BUFFERING": "buffering",
    "NONE": "idle",
}


def normalize_mac(mac: str) -> str | None:
    """'C8:96:..' or '8:3a:..' -> 12 lowercase hex digits; None for junk or all-zero MACs."""
    parts = mac.strip().lower().split(":")
    if len(parts) != 6:
        return None
    padded = ":".join(p.zfill(2) for p in parts)
    if not _MAC.match(padded) or padded == "00:00:00:00:00:00":
        return None
    return padded.replace(":", "")


def parse_props(text: str) -> dict[str, str]:
    """Parse `key=value` lines, dropping empty and 'null' values."""
    props = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        value = value.strip()
        if sep and value and value != "null":
            props[key.strip()] = value
    return props


def pick_mac(props: dict[str, str]) -> str | None:
    """Hardware MAC from `if_<name>=<operstate> <mac>` props, preferring an interface that is up."""
    candidates = []
    for key, value in props.items():
        if not key.startswith("if_"):
            continue
        state, _, mac = value.rpartition(" ")
        if normalized := normalize_mac(mac):
            candidates.append((state.strip() != "up", key, normalized))
    return min(candidates)[2] if candidates else None


def parse_awake(text: str) -> str | None:
    match = re.search(r"mWakefulness=(\w+)", text)
    return match.group(1).lower() if match else None


def parse_foreground(text: str) -> str | None:
    """Foreground package from `dumpsys window` focus lines."""
    for key in ("mCurrentFocus", "mFocusedApp"):
        match = re.search(rf"{key}=.*?\su\d+\s([\w.]+)/", text)
        if match:
            return match.group(1)
    return None


def parse_media(text: str) -> dict[str, Any] | None:
    """Now-playing from `dumpsys media_session`: the playing session, else the first active."""
    sessions: list[dict[str, Any]] = []
    for line in (raw.strip() for raw in text.splitlines()):
        if line.startswith("package="):
            sessions.append({"app": line.removeprefix("package="), "active": False})
        elif not sessions:
            continue
        elif line.startswith("active="):
            sessions[-1]["active"] = line == "active=true"
        elif line.startswith("state=PlaybackState"):
            if match := re.search(r"state=(\w+)\(\d+\), position=(-?\d+)", line):
                state = match.group(1)
                sessions[-1]["status"] = _STATUS.get(state, state.lower())
                sessions[-1]["position_s"] = max(int(match.group(2)), 0) // 1000
        elif line.startswith("metadata:") and "description=" in line:
            fields = line.split("description=", 1)[1].rsplit(", ", 2)
            fields += ["null"] * (3 - len(fields))
            title, artist = (None if f == "null" else f for f in fields[:2])
            sessions[-1].update(title=title, artist=artist)
    active = [s for s in sessions if s.pop("active") and "status" in s]
    if not active:
        return None
    playing = [s for s in active if s["status"] == "playing"]
    return (playing or active)[0]


def parse_volume(text: str) -> dict[str, int] | None:
    """`cmd media_session volume --get` -> level (0-100) plus the raw scale."""
    match = re.search(r"volume is (\d+) in range \[(\d+)\.\.(\d+)\]", text)
    if not match:
        return None
    raw, low, high = (int(g) for g in match.groups())
    level = round(100 * (raw - low) / (high - low)) if high > low else 0
    return {"level": level, "raw": raw, "raw_max": high}


def parse_packages(text: str) -> list[str]:
    """`pm list packages` output and `query-activities --brief` output -> package names."""
    packages = []
    for line in (raw.strip() for raw in text.splitlines()):
        if line.startswith("package:"):
            packages.append(line.removeprefix("package:"))
        elif match := re.fullmatch(r"([\w.]+)/[\w.$]+", line):
            packages.append(match.group(1))
    return list(dict.fromkeys(packages))


def parse_screen_size(text: str) -> tuple[int, int] | None:
    """Current (rotation-aware) screen size: `cur=WxH`, else the last `wm size` line."""
    found = re.search(r"cur=(\d+)x(\d+)", text) or None
    if found is None:
        sizes = re.findall(r"size: (\d+)x(\d+)", text)
        if not sizes:
            return None
        return int(sizes[-1][0]), int(sizes[-1][1])
    return int(found.group(1)), int(found.group(2))
