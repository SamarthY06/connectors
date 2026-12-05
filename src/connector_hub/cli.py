"""`connectors` command line: run the MCP server and manage which devices are approved."""

from __future__ import annotations

import argparse
import asyncio
import sys

from connector_hub import config
from connector_hub.hub import Hub
from connector_hub.loader import load_drivers
from connector_hub.registry import Registry, RegistryError


def _registry() -> Registry:
    return Registry(config.registry_path())


def _print_devices(registry: Registry) -> None:
    devices = registry.all()
    if not devices:
        print("No devices known yet. Run: connectors scan")
        return
    for d in devices:
        status = "approved" if d.approved else "NOT APPROVED"
        model = d.info.get("model", "")
        strict = "strict" if d.strict else ""
        print(f"{d.id:28} {d.name:20} {d.driver:12} {d.address:22} {status:13} {strict:7} {model}")


def cmd_serve(args: argparse.Namespace) -> int:
    from connector_hub.server import build_server

    hub = Hub(_registry(), load_drivers())
    server = build_server(hub)
    config.setup_logging(verbose=args.verbose)  # after the SDK, so stderr + file win
    server.run("stdio")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    _print_devices(_registry())
    return 0


def cmd_scan(args: argparse.Namespace) -> int:
    config.setup_logging(verbose=args.verbose, to_file=False)
    registry = _registry()
    hub = Hub(registry, load_drivers())
    found = asyncio.run(hub.scan())
    print(f"Found {len(found)} device(s), {sum(f['new'] for f in found)} new.")
    _print_devices(registry)
    for item in found:
        if not item["approved"]:
            print(
                f"\nTo allow the agent to use it:\n  connectors approve {item['id']} --name <name>"
            )
    return 0


def cmd_approve(args: argparse.Namespace) -> int:
    registry = _registry()
    device = registry.resolve(args.device)
    if args.name:
        clash = [
            d for d in registry.all() if d.id != device.id and d.name.lower() == args.name.lower()
        ]
        if clash:
            print(f"The name '{args.name}' is already used by {clash[0].id}.", file=sys.stderr)
            return 1
        device.name = args.name
    device.approved = True
    if args.strict is not None:
        device.strict = args.strict
    registry.upsert(device)
    mode = " (strict: raw commands always need a yes)" if device.strict else ""
    print(f"Approved {device.id} as '{device.name}'{mode}.")
    return 0


def cmd_add(args: argparse.Namespace) -> int:
    config.setup_logging(verbose=args.verbose, to_file=False)
    registry = _registry()
    hub = Hub(registry, load_drivers())
    found = asyncio.run(hub.add(args.address))
    if found is None:
        print(
            f"No driver could identify a device at {args.address}. For an Android phone, pair "
            "this computer first (Wireless debugging > Pair device, then `adb pair`).",
            file=sys.stderr,
        )
        return 1
    _print_devices(registry)
    if not found["approved"]:
        print(f"\nTo allow the agent to use it:\n  connectors approve {found['id']} --name <name>")
    return 0


def cmd_forget(args: argparse.Namespace) -> int:
    registry = _registry()
    device = registry.resolve(args.device)
    registry.remove(device.id)
    print(f"Forgot {device.id} ('{device.name}'). It will reappear, unapproved, on the next scan.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="connectors", description=__doc__)
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging (stderr)")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("serve", help="run the MCP server on stdio").set_defaults(fn=cmd_serve)
    sub.add_parser("list", help="show known devices").set_defaults(fn=cmd_list)
    sub.add_parser("scan", help="discover devices on the network now").set_defaults(fn=cmd_scan)
    approve = sub.add_parser("approve", help="allow the agent to use a device")
    approve.add_argument("device", help="device id (or current name)")
    approve.add_argument("--name", help="friendly name the agent will use, e.g. projector")
    approve.add_argument(
        "--strict",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="personal device: every raw command needs the user's yes",
    )
    approve.set_defaults(fn=cmd_approve)
    add = sub.add_parser("add", help="register a device by address (host:port)")
    add.add_argument("address", help="e.g. the IP address & port shown under Wireless debugging")
    add.set_defaults(fn=cmd_add)
    forget = sub.add_parser("forget", help="remove a device from the registry")
    forget.add_argument("device", help="device id or name")
    forget.set_defaults(fn=cmd_forget)

    args = parser.parse_args(argv)
    try:
        return int(args.fn(args))
    except RegistryError as exc:
        print(exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
