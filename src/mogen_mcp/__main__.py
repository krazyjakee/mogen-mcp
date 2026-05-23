"""Tiny CLI for poking at the mogen MCP server.

    mogen-mcp list                       # list tools
    mogen-mcp call build input=chair.mog # call one tool

`mogen-mcp call <tool> key=value ...` keeps things simple — values are
interpreted as JSON when possible (so `json=true` works) and as plain
strings otherwise.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

from mogen_mcp.client import MogenClient, MogenError


def _parse_kv(pairs: list[str]) -> dict[str, object]:
    out: dict[str, object] = {}
    for pair in pairs:
        if "=" not in pair:
            raise SystemExit(f"argument must be key=value: {pair!r}")
        key, _, raw = pair.partition("=")
        try:
            out[key] = json.loads(raw)
        except json.JSONDecodeError:
            out[key] = raw
    return out


async def _list(args: argparse.Namespace) -> int:
    async with MogenClient(command=args.mogen) as client:
        for tool in await client.list_tools():
            print(f"{tool['name']}\n    {tool['description'] or ''}\n")
    return 0


async def _call(args: argparse.Namespace) -> int:
    arguments = _parse_kv(args.kv)
    async with MogenClient(command=args.mogen) as client:
        result = await client.call(args.tool, arguments)
    sys.stdout.write(result.text)
    if not result.text.endswith("\n"):
        sys.stdout.write("\n")
    return 2 if result.is_error else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mogen-mcp", description=__doc__.split("\n", 1)[0])
    parser.add_argument("--mogen", default="mogen", help="Path to the mogen binary (default: mogen)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="List every tool the server exposes")

    call = sub.add_parser("call", help="Call a single tool")
    call.add_argument("tool", help="Tool name, e.g. build / generate / moghub_discover")
    call.add_argument(
        "kv",
        nargs="*",
        help="Arguments as key=value. JSON-decoded when possible.",
    )

    args = parser.parse_args(argv)
    try:
        if args.cmd == "list":
            return asyncio.run(_list(args))
        if args.cmd == "call":
            return asyncio.run(_call(args))
    except MogenError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
