# mogen-mcp

**We’ve retired mogen-mcp along with [MoGen](https://github.com/krazyjakee/MoGen#why-we-retired-mogen).**

We built MoGen to simplify 3D models so LLMs could describe them in a
compact language. We were solving the wrong problem. LLMs can now write
Python scripts that create detailed models directly in Blender with ease.

Thank you to everyone who tried mogen-mcp, helped out, and shared feedback along the way.

## Overview

Python MCP client for [MoGen](https://github.com/krazyjakee/MoGen), the
procedural 3D model generator. Spawns `mogen mcp` over stdio and gives
every tool a typed Python method.

## Install

```sh
pip install mogen-mcp
```

You also need the `mogen` binary on `PATH`. Install it via the
[one-liner](https://github.com/krazyjakee/MoGen#install) or `cargo
install`.

## Quick start

```python
import asyncio
from mogen_mcp import MogenClient

async def main():
    async with MogenClient() as mogen:
        # Compile a .mog to GLB
        result = await mogen.build("examples/furniture/chair.mog", out="chair.glb")
        print(result.text)

        # Generate one from a prompt (needs LLM creds, same as the CLI)
        out = await mogen.generate("a wooden stool", out="stool.glb", plan=True)
        print(out.text)

asyncio.run(main())
```

Synchronous flavour:

```python
from mogen_mcp import MogenClientSync

with MogenClientSync() as mogen:
    print(mogen.check("chair.mog").text)
    print(mogen.build("chair.mog", out="chair.glb").text)
```

## Tool surface

Every `mogen` subcommand is wrapped. The MCP server lives in the mogen
repo at [`crates/mogen/src/commands/mcp.rs`](https://github.com/krazyjakee/MoGen/blob/master/crates/mogen/src/commands/mcp.rs)
— this client tracks its signatures.

| Method | What it does |
| ------ | ------------ |
| `build(input, *, out=None, format=None)` | Compile `.mog` → GLB (or FBX). |
| `parse(input)` | Print the parsed AST. |
| `check(input, *, json=False)` | Validate; `is_error` set on diagnostics. |
| `dump_scene(input, *, json=False)` | Lower to SceneGraph and dump. |
| `inspect(input)` | Summarize a `.glb`. |
| `thumbnail(input, *, out=None, size=None, yaw=None, pitch=None, bg=None)` | Render PNG. |
| `generate(prompt, *, out=None, dsl_out=None, plan=False, auto_refine=None, **llm)` | LLM-generate a `.mog`, compile. |
| `modify(input, prompt, *, out=None, dsl_out=None, plan=False, auto_refine=None, rewrite=False, **llm)` | LLM-edit, recompile. |
| `animate(input, prompt, *, out=None, dsl_out=None, **llm)` | LLM-edit animations only. |
| `repair(input, *, out=None, dsl_out=None, no_build=False, **llm)` | LLM-fix validation errors. |
| `textures(input, ...)` | Generate PBR textures. |
| `update(*, yes=False, check=False, force=False)` | Self-update the mogen binary. |
| `bench(*, prompts=None, ...)` | Run a prompt suite through `generate`. |
| `moghub_whoami` / `moghub_discover` / `moghub_info` / `moghub_download` / `moghub_comments` / `moghub_comment` / `moghub_like` / `moghub_unlike` / `moghub_notifications` / `moghub_publish` | Legacy MoGHub tools. The public service is retired. |

Every method returns a `ToolCallResult`:

```python
@dataclass
class ToolCallResult:
    text: str          # concatenated stdout + [stderr]\n... parts
    is_error: bool     # True when the underlying mogen process exited non-zero
    parts: list[str]   # raw parts from the MCP response
    raw: Any           # the raw mcp.types.CallToolResult, for power users

    def __bool__(self) -> bool: ...        # True when no error
    def raise_for_error(self) -> Self: ... # raises MogenError if is_error
```

Validation failures (`check` on a broken file) come back as
`is_error=True` rather than raising — the diagnostics are in `text` and
the caller usually wants them. `MogenError` is only raised for
transport-level problems (binary missing, RPC dies).

The `**llm` catch-all on `generate` / `modify` / `animate` / `repair`
accepts: `provider`, `model`, `thinking`, `style`, `api_key`,
`temperature`, `budget_tokens`, `max_repair_iters`, `seed`,
`cached_content`, `no_cache`, `dry_run`.

## Calling unknown tools

If mogen adds a tool after this package was published, call it by name:

```python
async with MogenClient() as mogen:
    result = await mogen.call("some_new_tool", {"arg": 1})
```

And to list whatever the server actually exposes:

```python
async with MogenClient() as mogen:
    for tool in await mogen.list_tools():
        print(tool["name"], "—", tool["description"])
```

## CLI

A tiny CLI ships for poking at the server from a shell:

```sh
mogen-mcp list
mogen-mcp call build input=chair.mog out=chair.glb
mogen-mcp call check input=chair.mog json=true
```

`key=value` arguments are JSON-decoded when possible (so `json=true`
becomes a real boolean) and treated as plain strings otherwise.

## Pointing at a custom mogen binary

```python
async with MogenClient(command="/opt/mogen/bin/mogen") as mogen:
    ...
```

Pass `env=` to set provider creds for the child, and `cwd=` to control
how relative paths in tool args are resolved.

## Development

```sh
pip install -e '.[dev]'
pytest    # tests are skipped if mogen isn't on PATH
ruff check src tests
```

## License

MIT — see [LICENSE](LICENSE).
