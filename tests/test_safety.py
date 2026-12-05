from __future__ import annotations

import pytest

from connector_hub.safety import check_command


@pytest.mark.parametrize(
    "command",
    [
        "am broadcast -a android.intent.action.MASTER_CLEAR",
        "recovery --wipe_data",
        "rm -rf /",
        "rm -fr /sdcard/Movies",
        "rm /system/app/Thing.apk",
        "pm uninstall --user 0 com.android.systemui",
        "pm disable-user com.android.launcher",
        "pm clear com.netflix.mediaclient",
        "cmd package uninstall com.example",
        "reboot bootloader",
        "reboot",
        "svc power shutdown",
        "dd if=/dev/zero of=/dev/block/mmcblk0",
        "mkfs.ext4 /dev/block/sda1",
        "settings put global adb_enabled 0",
        "setprop service.adb.tcp.port -1",
        "svc wifi disable",
        "echo x > /dev/block/sda",
    ],
)
def test_destructive_commands_are_flagged(command: str) -> None:
    assert check_command(command) is not None


@pytest.mark.parametrize(
    "command",
    [
        "getprop ro.product.model",
        "dumpsys media_session",
        "pm list packages -3",
        "input keyevent 85",
        "settings get global device_name",
        "ls /sdcard",
        "rm /sdcard/Download/tmp.txt",
        "am start -a android.intent.action.VIEW -d https://example.com/added",
        "settings put system screen_brightness 120",
    ],
)
def test_ordinary_commands_pass(command: str) -> None:
    assert check_command(command) is None
