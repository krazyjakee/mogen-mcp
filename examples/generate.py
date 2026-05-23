"""Generate a .mog from a natural-language prompt.

    python examples/generate.py "a wooden stool" stool.glb

Needs whatever credentials `mogen` itself would use — env var, settings
file, or a stored OAuth bundle. The MCP server runs in the same
environment, so no extra wiring.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from mogen_mcp import MogenClient


async def main(prompt: str, out: Path) -> None:
    async with MogenClient() as mogen:
        result = await mogen.generate(prompt, out=out, plan=True)
        print(result.text)
        result.raise_for_error()


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit('usage: generate.py "<prompt>" <out.glb>')
    asyncio.run(main(sys.argv[1], Path(sys.argv[2])))
