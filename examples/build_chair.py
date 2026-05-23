"""Compile a .mog to GLB via the MCP server.

    python examples/build_chair.py path/to/chair.mog
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from mogen_mcp import MogenClient


async def main(mog: Path) -> None:
    async with MogenClient() as mogen:
        check = await mogen.check(mog)
        print(check.text)
        if check.is_error:
            return

        result = await mogen.build(mog, out=mog.with_suffix(".glb"))
        print(result.text)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: build_chair.py <file.mog>")
    asyncio.run(main(Path(sys.argv[1])))
