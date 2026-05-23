"""Inspect a .glb via the MCP server.

    python examples/inspect_glb.py path/to/scene.glb
"""

from __future__ import annotations

import sys
from pathlib import Path

from mogen_mcp import MogenClientSync


def main(glb: Path) -> None:
    with MogenClientSync() as mogen:
        print(mogen.inspect(glb).text)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: inspect_glb.py <file.glb>")
    main(Path(sys.argv[1]))
