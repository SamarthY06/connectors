"""The MCP surface: six fixed tools, however many drivers exist. No driver touches this file."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from connector_hub import vocabulary
from connector_hub.hub import Hub, HubError

INSTRUCTIONS = """\
Controls devices in the user's home (TVs, projectors, ...). Connections are managed for you:
never try to connect, pair or find IP addresses yourself. Call `devices` to see what exists,
`state` to see what a device is doing, `act` to control it, `observe` to look at its screen.
Refer to a device by its friendly name ("projector"). If a call fails, the error says why in
plain words - relay it to the user rather than retrying blindly. Prefer `act`; use `run` only
when no capability covers the need.
"""

ACT_DOC = f"""Control a device using the shared capability vocabulary.

`device` is a friendly name or id. `capability` and `action` come from this vocabulary (a
device supports the subset listed by `devices`); `args` is an object with the named arguments:
{vocabulary.describe()}

Actions listed under a device's `risky_actions` are refused unless the user has clearly said
yes and you pass args.confirm=true.
A device with `strict: true` is personal (a phone or tablet). On it, never complete anything
that sends a message, makes a call or payment, deletes data or installs an app without first
telling the user exactly what will happen and hearing their yes. `touch` coordinates are
fractions of the screen, so they match what `observe` shows whatever its size.
Examples: act("projector", "media", "pause"); act("projector", "volume", "set", {{"level": 30}});
act("projector", "apps", "open", {{"app": "netflix"}});
act("projector", "open", "search", {{"query": "lofi beats", "app": "youtube"}})."""

RUN_DOC = """Escape hatch: run a raw command on the device and return stdout, stderr and exit code.

For android_adb devices the command runs as `adb shell <command>`. Use this only when `act`
cannot do the job. Commands that look destructive (factory reset / wipe, recursive delete,
uninstalling or disabling apps, reboot, dd / mkfs, turning debugging or the network off, ...)
are refused. Never pass confirm=true on your own initiative: first tell the user exactly what
the command will do, get their spoken "yes", and only then repeat the call with confirm=true.
On a device with `strict: true` every command needs that confirmation, not only destructive ones.
`timeout` is in seconds (max 120); long output is truncated."""


def build_server(hub: Hub) -> MCPServer[None]:
    @asynccontextmanager
    async def lifespan(_: MCPServer[None]) -> AsyncIterator[None]:
        await hub.start()
        try:
            yield
        finally:
            await hub.stop()

    server: MCPServer[None] = MCPServer("connectors", instructions=INSTRUCTIONS, lifespan=lifespan)

    @server.tool()
    async def devices() -> list[dict[str, Any]]:
        """List every known device: id, friendly name, driver, whether it is reachable and
        approved, and its capabilities with their actions. Start here."""
        return await hub.devices()

    @server.tool()
    async def state(device: str) -> dict[str, Any]:
        """What a device is doing now: awake or asleep, foreground app, what is playing
        (title, playing/paused) and the volume, where the device can report them."""
        try:
            return await hub.state(device)
        except HubError as exc:
            raise ToolError(str(exc)) from exc

    @server.tool(description=ACT_DOC)
    async def act(
        device: str, capability: str, action: str, args: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        try:
            return await hub.act(device, capability, action, args)
        except HubError as exc:
            raise ToolError(str(exc)) from exc

    @server.tool(structured_output=False)
    async def observe(device: str) -> Image:
        """Take a screenshot of the device's screen and return it as an image. Use it to see
        menus or check that an action worked. Protected video may appear black."""
        try:
            return Image(data=await hub.observe(device), format="jpeg")
        except HubError as exc:
            raise ToolError(str(exc)) from exc

    @server.tool(description=RUN_DOC)
    async def run(
        device: str, command: str, confirm: bool = False, timeout: float = 20.0
    ) -> dict[str, Any]:
        try:
            return await hub.run(device, command, confirm=confirm, timeout=timeout)
        except HubError as exc:
            raise ToolError(str(exc)) from exc

    @server.tool()
    async def rescan() -> dict[str, Any]:
        """Search the network for devices right now and return the updated device list. Use
        it when a device the user mentions is missing or shows as unreachable."""
        return await hub.rescan()

    return server
