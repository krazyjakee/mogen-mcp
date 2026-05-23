"""Smoke tests against a real mogen binary.

These require `mogen` on PATH. Skipped otherwise so the unit-test
shape doesn't depend on the Rust build environment.
"""

from __future__ import annotations

import shutil
import textwrap
from pathlib import Path

import pytest

from mogen_mcp import MogenClient, MogenClientSync

pytestmark = pytest.mark.skipif(
    shutil.which("mogen") is None,
    reason="mogen binary not on PATH",
)

CHAIR_MOG = textwrap.dedent(
    """
    scene {
      box "seat" (pos=[0, 0.5, 0], size=[1.0, 0.1, 1.0])
      box "back" (pos=[0, 1.0, -0.45], size=[1.0, 1.0, 0.1])
    }
    """
).strip()


@pytest.fixture()
def chair(tmp_path: Path) -> Path:
    path = tmp_path / "chair.mog"
    path.write_text(CHAIR_MOG + "\n", encoding="utf-8")
    return path


async def test_list_tools_contains_build() -> None:
    async with MogenClient() as mogen:
        names = {t["name"] for t in await mogen.list_tools()}
    assert "build" in names
    assert "generate" in names
    assert "moghub_discover" in names


async def test_check_then_build(chair: Path) -> None:
    async with MogenClient() as mogen:
        check = await mogen.check(chair)
        assert not check.is_error, check.text

        glb = chair.with_suffix(".glb")
        result = await mogen.build(chair, out=glb)
        assert not result.is_error, result.text
        assert glb.exists()


def test_sync_check(chair: Path) -> None:
    with MogenClientSync() as mogen:
        check = mogen.check(chair)
    assert not check.is_error, check.text
