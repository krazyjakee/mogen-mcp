"""Browse the MoGHub public feed.

    python examples/moghub_browse.py [query]
"""

from __future__ import annotations

import asyncio
import sys

from mogen_mcp import MogenClient


async def main(query: str | None) -> None:
    async with MogenClient() as mogen:
        result = await mogen.moghub_discover(query=query, limit=10)
        print(result.text)


if __name__ == "__main__":
    q = sys.argv[1] if len(sys.argv) >= 2 else None
    asyncio.run(main(q))
