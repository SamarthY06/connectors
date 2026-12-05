"""End-to-end through the MCP layer, using the fake driver."""

from __future__ import annotations

import base64
import io

from conftest import approve
from mcp import Client
from PIL import Image

from connector_hub.hub import Hub
from connector_hub.server import build_server


async def test_fixed_tool_set_and_round_trip(hub: Hub) -> None:
    await approve(hub)
    async with Client(build_server(hub)) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        assert set(tools) == {"devices", "state", "act", "observe", "run", "rescan"}
        assert "confirm=true" in (tools["run"].description or "")
        assert "navigate" in (tools["act"].description or "")

        result = await client.call_tool(
            "act", {"device": "projector", "capability": "media", "action": "play"}
        )
        assert not result.is_error
        assert result.structured_content == {"ok": True, "device": "projector", "did": "media.play"}

        shot = await client.call_tool("observe", {"device": "projector"})
        (image,) = shot.content
        assert image.type == "image" and image.mime_type == "image/jpeg"
        assert Image.open(io.BytesIO(base64.b64decode(image.data))).format == "JPEG"


async def test_errors_reach_the_agent_in_plain_words(hub: Hub) -> None:
    await approve(hub)
    async with Client(build_server(hub)) as client:
        refused = await client.call_tool(
            "run", {"device": "projector", "command": "reboot bootloader"}
        )
        assert refused.is_error
        (text,) = refused.content
        assert text.type == "text" and "looks destructive" in text.text

        allowed = await client.call_tool(
            "run", {"device": "projector", "command": "reboot bootloader", "confirm": True}
        )
        assert not allowed.is_error
