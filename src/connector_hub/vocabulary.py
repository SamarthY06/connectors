"""The capability vocabulary: the same words mean the same thing on every device.

Drivers pick a subset of this in their manifest; they cannot invent new words.
That is what keeps the agent-facing tool set fixed as drivers are added.
"""

from __future__ import annotations

VOCABULARY: dict[str, dict[str, str]] = {
    "power": {
        "on": "turn the device on",
        "off": "turn the device off",
        "sleep": "put the device into standby",
        "wake": "wake the device from standby",
    },
    "volume": {
        "set": "set volume; args: level (0-100)",
        "up": "volume up; args: steps (default 1)",
        "down": "volume down; args: steps (default 1)",
        "mute": "toggle mute",
    },
    "media": {
        "play": "resume playback",
        "pause": "pause playback",
        "toggle": "toggle play/pause",
        "seek": "seek relative; args: seconds (negative = back; approximate)",
        "next": "next item",
        "previous": "previous item",
        "stop": "stop playback",
    },
    "navigate": {
        "up": "d-pad up; args: times (default 1)",
        "down": "d-pad down; args: times",
        "left": "d-pad left; args: times",
        "right": "d-pad right; args: times",
        "ok": "select / enter",
        "back": "go back; args: times",
        "home": "go to the home screen",
        "menu": "open the menu",
    },
    "apps": {
        "list": "list launchable apps",
        "open": "open an app; args: app (name or package)",
        "close": "close an app; args: app (default: the foreground app)",
    },
    "text": {
        "type": "type text into the focused field; args: text, enter (bool, default false)",
    },
    "touch": {
        "tap": "tap the screen; args: x, y as fractions of the screen (0-1, top-left is 0,0)",
        "long_press": "press and hold; args: x, y (fractions), ms (default 800)",
        "swipe": "swipe; args: x1, y1, x2, y2 (fractions), ms (default 300)",
    },
    "open": {
        "url": "open a URL; args: url, app (optional)",
        "search": "search for something; args: query, app (optional)",
    },
}


def describe() -> str:
    """One line per capability, for tool descriptions."""
    lines = []
    for capability, actions in VOCABULARY.items():
        parts = "; ".join(f"{action} ({doc})" for action, doc in actions.items())
        lines.append(f"- {capability}: {parts}")
    return "\n".join(lines)


def validate(capabilities: dict[str, list[str]], where: str) -> None:
    """Raise ValueError if `capabilities` uses words outside the vocabulary."""
    for capability, actions in capabilities.items():
        if capability not in VOCABULARY:
            raise ValueError(f"{where}: unknown capability {capability!r}")
        for action in actions:
            if action not in VOCABULARY[capability]:
                raise ValueError(f"{where}: unknown action {capability}.{action}")
