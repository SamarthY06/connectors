"""Guard for the raw `run` escape hatch: refuse clearly destructive commands unless confirmed."""

from __future__ import annotations

import re

# (pattern, why). Deliberately broad: a false positive only costs one confirmation.
_DENY: list[tuple[str, str]] = [
    (r"\bwipe\b|master_clear|factory_reset|\brecovery\b", "factory reset / wipe"),
    (r"\brm\s+(-\w+\s+)*-\w*[rR]", "recursive delete"),
    (r"\brm\s+(.*\s)?(/system|/data|/vendor|/product)\b", "delete under a system path"),
    (
        r"\b(pm|cmd\s+package)\s+(uninstall|disable\S*|suspend|hide|clear)\b",
        "uninstall / disable / clear an app",
    ),
    (r"\b(reboot|shutdown|poweroff|halt)\b", "reboot or shutdown (remote control may not return)"),
    (r"\bdd\b", "raw disk write (dd)"),
    (r"\bmkfs\S*|\bformat\b|\bfastboot\b|\bflash\S*", "format / flash storage"),
    (r">\s*/dev/block|/dev/block/\S+\s*$", "write to a block device"),
    (
        r"settings\s+put\s+global\s+(adb_enabled|adb_wifi_enabled|development_settings_enabled)\s+0",
        "disable debugging (locks the hub out)",
    ),
    (
        r"setprop\s+(service\.adb|persist\.adb|persist\.sys\.usb)|\bstop\s+adbd\b|\btcpip\b",
        "change the debugging transport (locks the hub out)",
    ),
    (
        r"svc\s+(wifi|data|usb|bluetooth)\s+\S*(disable|setFunctions)|\bip\s+link\s+set\b.*\bdown\b"
        r"|\bifconfig\b.*\bdown\b",
        "take the network down",
    ),
    (r"\blocksettings\b", "change the lock screen credential"),
    (
        r"\bsetenforce\b|\bmount\b.*\bremount\b|\bchmod\s+-R\b|\bchown\s+-R\b",
        "change system security or permissions",
    ),
    (r":\(\)\s*\{", "fork bomb"),
]
_COMPILED = [(re.compile(pattern, re.IGNORECASE), why) for pattern, why in _DENY]


def check_command(command: str) -> str | None:
    """Return why `command` is considered destructive, or None if it is fine."""
    for pattern, why in _COMPILED:
        if pattern.search(command):
            return why
    return None
