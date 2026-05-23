"""Python MCP client for MoGen.

Connects to the `mogen mcp` stdio server and exposes every CLI subcommand
as a typed Python method.

Quick start:

    import asyncio
    from mogen_mcp import MogenClient

    async def main():
        async with MogenClient() as mogen:
            result = await mogen.build("chair.mog", out="chair.glb")
            print(result.text)

    asyncio.run(main())

For synchronous code, use `MogenClientSync`:

    from mogen_mcp import MogenClientSync

    with MogenClientSync() as mogen:
        print(mogen.build("chair.mog", out="chair.glb").text)
"""

from mogen_mcp.client import (
    MogenClient,
    MogenClientSync,
    MogenError,
    ToolCallResult,
)

__all__ = [
    "MogenClient",
    "MogenClientSync",
    "MogenError",
    "ToolCallResult",
]

__version__ = "0.1.0"
