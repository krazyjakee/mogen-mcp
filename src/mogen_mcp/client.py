"""Async + sync MCP clients that wrap `mogen mcp`.

The mogen MCP server speaks JSON-RPC over stdio and exposes every CLI
subcommand as a tool. This module spawns it as a subprocess and gives
each tool a typed Python method.

Tools that return non-zero (e.g. `check` on a broken `.mog`) are surfaced
as `ToolCallResult` with `is_error=True` rather than raising — the LLM /
caller usually wants to see the stderr diagnostics. A `MogenError` is
only raised when the RPC itself fails (binary missing, transport dies).
"""

from __future__ import annotations

import os
import queue
import threading
from concurrent.futures import Future
from contextlib import AbstractAsyncContextManager, AbstractContextManager, AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path
from types import TracebackType
from typing import Any, Awaitable, Callable, Iterable, Sequence

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.exceptions import McpError
from mcp.types import TextContent

PathLike = str | os.PathLike[str]


class MogenError(RuntimeError):
    """Raised on transport-level failures (binary missing, RPC errored)."""


@dataclass
class ToolCallResult:
    """Result of a single tool call.

    `text` is the concatenation of every text part the server returned.
    The server emits stdout first (if any) then a `[stderr]\\n...` part
    (if any). `is_error` is set when the underlying `mogen` process
    exited non-zero — the call still succeeded at the RPC layer, but
    diagnostics are in `text`.
    """

    text: str
    is_error: bool = False
    parts: list[str] = field(default_factory=list)
    raw: Any = None

    def __bool__(self) -> bool:
        return not self.is_error

    def raise_for_error(self) -> "ToolCallResult":
        if self.is_error:
            raise MogenError(self.text or "mogen tool returned an error")
        return self


def _strify(p: PathLike) -> str:
    return str(Path(p))


def _arg_dict(pairs: Iterable[tuple[str, Any]]) -> dict[str, Any]:
    """Build a JSON-shaped dict, dropping `None`s and rendering paths."""
    out: dict[str, Any] = {}
    for key, value in pairs:
        if value is None:
            continue
        if isinstance(value, Path):
            out[key] = str(value)
        else:
            out[key] = value
    return out


# Common LLM flags accepted by generate / modify / animate / repair.
_LLM_COMMON_FIELDS = (
    "provider",
    "model",
    "thinking",
    "style",
    "api_key",
    "temperature",
    "budget_tokens",
    "max_repair_iters",
    "seed",
    "cached_content",
    "no_cache",
    "dry_run",
)


def _llm_common(kwargs: dict[str, Any]) -> dict[str, Any]:
    """Pop the common LLM flags from kwargs (mutates) and return them."""
    extracted: dict[str, Any] = {}
    for name in _LLM_COMMON_FIELDS:
        if name in kwargs:
            value = kwargs.pop(name)
            if value is not None:
                extracted[name] = value
    if kwargs:
        unexpected = ", ".join(sorted(kwargs))
        raise TypeError(f"unexpected keyword arguments: {unexpected}")
    return extracted


class MogenClient(AbstractAsyncContextManager["MogenClient"]):
    """Async client for the mogen MCP server.

    Use as an async context manager:

        async with MogenClient() as mogen:
            await mogen.build("chair.mog")

    Parameters
    ----------
    command:
        Path to the mogen binary. Defaults to `mogen` on PATH.
    extra_args:
        Extra args inserted between the binary and the `mcp` subcommand.
        Mostly useful for `--config` or future global flags.
    env:
        Environment overrides for the child process. Inherits the parent
        env when `None`.
    cwd:
        Working directory for the child. Paths in tool calls are
        resolved relative to this. Defaults to the current process cwd.
    """

    def __init__(
        self,
        command: str = "mogen",
        *,
        extra_args: Sequence[str] = (),
        env: dict[str, str] | None = None,
        cwd: PathLike | None = None,
    ) -> None:
        self._params = StdioServerParameters(
            command=command,
            args=[*extra_args, "mcp"],
            env=env,
            cwd=str(cwd) if cwd is not None else None,
        )
        self._stack: AsyncExitStack | None = None
        self._session: ClientSession | None = None

    # -- lifecycle ---------------------------------------------------------

    async def __aenter__(self) -> "MogenClient":
        # AsyncExitStack drives `__aenter__` / `__aexit__` on the nested
        # context managers in the same task. mcp.stdio_client wraps an
        # `anyio.create_task_group()` whose cancel scope is task-bound,
        # so calling its __aexit__ from a different task (or order) trips
        # "Attempted to exit cancel scope in a different task".
        stack = AsyncExitStack()
        try:
            try:
                read, write = await stack.enter_async_context(stdio_client(self._params))
            except FileNotFoundError as exc:
                raise MogenError(
                    f"could not spawn `{self._params.command}` — is mogen installed and on PATH?"
                ) from exc
            self._session = await stack.enter_async_context(ClientSession(read, write))
            try:
                await self._session.initialize()
            except McpError as exc:
                # The most common cause here is "Connection closed" —
                # the child wasn't actually an MCP server (wrong binary,
                # too-old `mogen` without the `mcp` subcommand, crashed
                # before initialization, etc).
                raise MogenError(
                    f"MCP initialization failed: {exc}. Is `{self._params.command}` a "
                    "recent mogen build with the `mcp` subcommand?"
                ) from exc
        except BaseException:
            await stack.aclose()
            self._session = None
            raise
        self._stack = stack
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        stack, self._stack, self._session = self._stack, None, None
        if stack is not None:
            await stack.__aexit__(exc_type, exc, tb)

    # -- low-level ---------------------------------------------------------

    @property
    def session(self) -> ClientSession:
        if self._session is None:
            raise MogenError("client is not connected — use it as an async context manager")
        return self._session

    async def list_tools(self) -> list[dict[str, Any]]:
        """Return the server's advertised tool catalog."""
        result = await self.session.list_tools()
        return [
            {
                "name": t.name,
                "description": t.description,
                "input_schema": t.inputSchema,
            }
            for t in result.tools
        ]

    async def call(self, tool: str, arguments: dict[str, Any] | None = None) -> ToolCallResult:
        """Call any tool by name. Use for tools added after this client
        was published — the typed methods cover the current surface."""
        result = await self.session.call_tool(tool, arguments or {})
        parts: list[str] = []
        for part in result.content:
            if isinstance(part, TextContent):
                parts.append(part.text)
        return ToolCallResult(
            text="\n".join(parts),
            is_error=bool(result.isError),
            parts=parts,
            raw=result,
        )

    # -- deterministic pipeline -------------------------------------------

    async def build(
        self,
        input: PathLike,
        *,
        out: PathLike | None = None,
        format: str | None = None,
    ) -> ToolCallResult:
        """Compile a `.mog` to GLB (or FBX when `format="fbx"`)."""
        return await self.call(
            "build",
            _arg_dict([
                ("input", _strify(input)),
                ("out", _strify(out) if out is not None else None),
                ("format", format),
            ]),
        )

    async def parse(self, input: PathLike) -> ToolCallResult:
        """Print the AST of a `.mog` file."""
        return await self.call("parse", {"input": _strify(input)})

    async def check(self, input: PathLike, *, json: bool = False) -> ToolCallResult:
        """Validate a `.mog`. `is_error` on the result iff diagnostics found."""
        return await self.call("check", {"input": _strify(input), "json": json})

    async def dump_scene(self, input: PathLike, *, json: bool = False) -> ToolCallResult:
        """Lower a `.mog` to a SceneGraph and dump it."""
        return await self.call("dump_scene", {"input": _strify(input), "json": json})

    async def inspect(self, input: PathLike) -> ToolCallResult:
        """Read a `.glb` and print its structure."""
        return await self.call("inspect", {"input": _strify(input)})

    async def thumbnail(
        self,
        input: PathLike,
        *,
        out: PathLike | None = None,
        size: int | None = None,
        yaw: float | None = None,
        pitch: float | None = None,
        bg: str | None = None,
    ) -> ToolCallResult:
        """Render a PNG preview of a `.mog`."""
        return await self.call(
            "thumbnail",
            _arg_dict([
                ("input", _strify(input)),
                ("out", _strify(out) if out is not None else None),
                ("size", size),
                ("yaw", yaw),
                ("pitch", pitch),
                ("bg", bg),
            ]),
        )

    # -- LLM-driven --------------------------------------------------------

    async def generate(
        self,
        prompt: str,
        *,
        out: PathLike | None = None,
        dsl_out: PathLike | None = None,
        plan: bool = False,
        auto_refine: int | None = None,
        **llm: Any,
    ) -> ToolCallResult:
        """Generate a `.mog` from a natural-language prompt and compile it.

        Extra keyword args are forwarded as LLM common flags (`provider`,
        `model`, `thinking`, `style`, `api_key`, `temperature`,
        `budget_tokens`, `max_repair_iters`, `seed`, `cached_content`,
        `no_cache`, `dry_run`).
        """
        args = _arg_dict([
            ("prompt", prompt),
            ("out", _strify(out) if out is not None else None),
            ("dsl_out", _strify(dsl_out) if dsl_out is not None else None),
            ("plan", plan or None),
            ("auto_refine", auto_refine),
        ])
        args.update(_llm_common(llm))
        return await self.call("generate", args)

    async def modify(
        self,
        input: PathLike,
        prompt: str,
        *,
        out: PathLike | None = None,
        dsl_out: PathLike | None = None,
        plan: bool = False,
        auto_refine: int | None = None,
        rewrite: bool = False,
        **llm: Any,
    ) -> ToolCallResult:
        """Modify an existing `.mog` with a natural-language prompt."""
        args = _arg_dict([
            ("input", _strify(input)),
            ("prompt", prompt),
            ("out", _strify(out) if out is not None else None),
            ("dsl_out", _strify(dsl_out) if dsl_out is not None else None),
            ("plan", plan or None),
            ("auto_refine", auto_refine),
            ("rewrite", rewrite or None),
        ])
        args.update(_llm_common(llm))
        return await self.call("modify", args)

    async def animate(
        self,
        input: PathLike,
        prompt: str,
        *,
        out: PathLike | None = None,
        dsl_out: PathLike | None = None,
        **llm: Any,
    ) -> ToolCallResult:
        """Add/edit animations on a `.mog` via the LLM."""
        args = _arg_dict([
            ("input", _strify(input)),
            ("prompt", prompt),
            ("out", _strify(out) if out is not None else None),
            ("dsl_out", _strify(dsl_out) if dsl_out is not None else None),
        ])
        args.update(_llm_common(llm))
        return await self.call("animate", args)

    async def repair(
        self,
        input: PathLike,
        *,
        out: PathLike | None = None,
        dsl_out: PathLike | None = None,
        no_build: bool = False,
        **llm: Any,
    ) -> ToolCallResult:
        """LLM-driven fix for validation errors."""
        args = _arg_dict([
            ("input", _strify(input)),
            ("out", _strify(out) if out is not None else None),
            ("dsl_out", _strify(dsl_out) if dsl_out is not None else None),
            ("no_build", no_build or None),
        ])
        args.update(_llm_common(llm))
        return await self.call("repair", args)

    async def textures(
        self,
        input: PathLike,
        *,
        out: PathLike | None = None,
        glb: PathLike | None = None,
        textures_dir: PathLike | None = None,
        style: str | None = None,
        model: str | None = None,
        force: bool = False,
        dry_run: bool = False,
        no_build: bool = False,
        api_key: str | None = None,
        zai_api_key: str | None = None,
        no_pbr: bool = False,
        no_normal: bool = False,
        no_metallic_roughness: bool = False,
        no_occlusion: bool = False,
        texture_size: int | None = None,
    ) -> ToolCallResult:
        """Generate PBR textures for every material in a `.mog`."""
        return await self.call(
            "textures",
            _arg_dict([
                ("input", _strify(input)),
                ("out", _strify(out) if out is not None else None),
                ("glb", _strify(glb) if glb is not None else None),
                ("textures_dir", _strify(textures_dir) if textures_dir is not None else None),
                ("style", style),
                ("model", model),
                ("force", force or None),
                ("dry_run", dry_run or None),
                ("no_build", no_build or None),
                ("api_key", api_key),
                ("zai_api_key", zai_api_key),
                ("no_pbr", no_pbr or None),
                ("no_normal", no_normal or None),
                ("no_metallic_roughness", no_metallic_roughness or None),
                ("no_occlusion", no_occlusion or None),
                ("texture_size", texture_size),
            ]),
        )

    # -- ops --------------------------------------------------------------

    async def update(
        self,
        *,
        yes: bool = False,
        check: bool = False,
        force: bool = False,
    ) -> ToolCallResult:
        """Self-update mogen from the latest GitHub release."""
        return await self.call(
            "update",
            _arg_dict([("yes", yes or None), ("check", check or None), ("force", force or None)]),
        )

    async def bench(
        self,
        *,
        prompts: PathLike | None = None,
        provider: str | None = None,
        model: str | None = None,
        thinking: str | None = None,
        max_repair_iters: int | None = None,
        budget_tokens: int | None = None,
        api_key: str | None = None,
        no_cache: bool = False,
    ) -> ToolCallResult:
        """Run a prompt suite through `generate` and report results."""
        return await self.call(
            "bench",
            _arg_dict([
                ("prompts", _strify(prompts) if prompts is not None else None),
                ("provider", provider),
                ("model", model),
                ("thinking", thinking),
                ("max_repair_iters", max_repair_iters),
                ("budget_tokens", budget_tokens),
                ("api_key", api_key),
                ("no_cache", no_cache or None),
            ]),
        )

    # -- moghub ------------------------------------------------------------

    async def moghub_whoami(self, *, server: str | None = None) -> ToolCallResult:
        return await self.call("moghub_whoami", _arg_dict([("server", server)]))

    async def moghub_discover(
        self,
        *,
        query: str | None = None,
        kind: str | None = None,
        tag: str | None = None,
        limit: int | None = None,
        offset: int | None = None,
        json: bool = False,
        server: str | None = None,
    ) -> ToolCallResult:
        return await self.call(
            "moghub_discover",
            _arg_dict([
                ("query", query),
                ("kind", kind),
                ("tag", tag),
                ("limit", limit),
                ("offset", offset),
                ("json", json or None),
                ("server", server),
            ]),
        )

    async def moghub_info(
        self,
        reference: str,
        *,
        json: bool = False,
        server: str | None = None,
    ) -> ToolCallResult:
        return await self.call(
            "moghub_info",
            _arg_dict([("reference", reference), ("json", json or None), ("server", server)]),
        )

    async def moghub_download(
        self,
        reference: str,
        *,
        version: int | None = None,
        out: PathLike | None = None,
        entry_only: bool = False,
        server: str | None = None,
    ) -> ToolCallResult:
        return await self.call(
            "moghub_download",
            _arg_dict([
                ("reference", reference),
                ("version", version),
                ("out", _strify(out) if out is not None else None),
                ("entry_only", entry_only or None),
                ("server", server),
            ]),
        )

    async def moghub_comments(
        self,
        reference: str,
        *,
        server: str | None = None,
    ) -> ToolCallResult:
        return await self.call(
            "moghub_comments",
            _arg_dict([("reference", reference), ("server", server)]),
        )

    async def moghub_comment(
        self,
        reference: str,
        body: str,
        *,
        server: str | None = None,
    ) -> ToolCallResult:
        return await self.call(
            "moghub_comment",
            _arg_dict([("reference", reference), ("body", body), ("server", server)]),
        )

    async def moghub_like(
        self,
        reference: str,
        *,
        server: str | None = None,
    ) -> ToolCallResult:
        return await self.call(
            "moghub_like",
            _arg_dict([("reference", reference), ("server", server)]),
        )

    async def moghub_unlike(
        self,
        reference: str,
        *,
        server: str | None = None,
    ) -> ToolCallResult:
        return await self.call(
            "moghub_unlike",
            _arg_dict([("reference", reference), ("server", server)]),
        )

    async def moghub_notifications(
        self,
        *,
        mark_read: bool = False,
        server: str | None = None,
    ) -> ToolCallResult:
        return await self.call(
            "moghub_notifications",
            _arg_dict([("mark_read", mark_read or None), ("server", server)]),
        )

    async def moghub_publish(
        self,
        input: PathLike,
        *,
        title: str | None = None,
        description: str | None = None,
        tags: str | None = None,
        license: str | None = None,
        visibility: str | None = None,
        message: str | None = None,
        thumbnail: PathLike | None = None,
        filename: str | None = None,
        module: bool = False,
        scene: bool = False,
        new: bool = False,
        server: str | None = None,
    ) -> ToolCallResult:
        return await self.call(
            "moghub_publish",
            _arg_dict([
                ("input", _strify(input)),
                ("title", title),
                ("description", description),
                ("tags", tags),
                ("license", license),
                ("visibility", visibility),
                ("message", message),
                ("thumbnail", _strify(thumbnail) if thumbnail is not None else None),
                ("filename", filename),
                ("module", module or None),
                ("scene", scene or None),
                ("new", new or None),
                ("server", server),
            ]),
        )


_STOP = object()


class MogenClientSync(AbstractContextManager["MogenClientSync"]):
    """Synchronous wrapper around `MogenClient`.

    Internally runs a single long-lived task in an anyio blocking portal
    that opens the underlying `MogenClient`, then drains a thread-safe
    command queue. Every sync method enqueues an async closure for that
    task to execute, so the client (and its task-bound cancel scopes)
    only ever live on one task.

    If you're making lots of calls and you can spell `async`, use
    `MogenClient` directly — this wrapper is here for scripts and notebooks
    that don't want to bring an event loop in.
    """

    def __init__(
        self,
        command: str = "mogen",
        *,
        extra_args: Sequence[str] = (),
        env: dict[str, str] | None = None,
        cwd: PathLike | None = None,
    ) -> None:
        self._client_kwargs: dict[str, Any] = {
            "extra_args": tuple(extra_args),
            "env": env,
            "cwd": cwd,
        }
        self._command = command
        self._portal_cm: Any = None
        self._portal: Any = None
        self._queue: queue.Queue[Any] = queue.Queue()
        self._runner_future: Future[Any] | None = None
        self._ready = threading.Event()
        self._startup_exc: BaseException | None = None

    def __enter__(self) -> "MogenClientSync":
        self._portal_cm = anyio.from_thread.start_blocking_portal()
        self._portal = self._portal_cm.__enter__()
        try:
            self._runner_future = self._portal.start_task_soon(self._runner)
            self._ready.wait()
            if self._startup_exc is not None:
                exc, self._startup_exc = self._startup_exc, None
                raise exc
        except BaseException:
            self._portal_cm.__exit__(None, None, None)
            self._portal = None
            self._portal_cm = None
            self._runner_future = None
            raise
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        try:
            self._queue.put(_STOP)
            if self._runner_future is not None:
                try:
                    self._runner_future.result(timeout=15)
                except Exception:
                    pass
        finally:
            if self._portal_cm is not None:
                self._portal_cm.__exit__(None, None, None)
            self._portal = None
            self._portal_cm = None
            self._runner_future = None

    async def _runner(self) -> None:
        try:
            async with MogenClient(self._command, **self._client_kwargs) as client:
                self._ready.set()
                while True:
                    cmd = await anyio.to_thread.run_sync(self._queue.get)
                    if cmd is _STOP:
                        return
                    coro_fn, args, kwargs, fut = cmd
                    try:
                        result = await coro_fn(client, *args, **kwargs)
                    except BaseException as exc:
                        fut.set_exception(exc)
                    else:
                        fut.set_result(result)
        except BaseException as exc:
            if not self._ready.is_set():
                self._startup_exc = exc
                self._ready.set()
            else:
                # Surface the failure to any pending callers waiting on the
                # queue, then re-raise so the runner future records it.
                drained: list[Any] = []
                while True:
                    try:
                        drained.append(self._queue.get_nowait())
                    except queue.Empty:
                        break
                for cmd in drained:
                    if cmd is _STOP:
                        continue
                    _, _, _, fut = cmd
                    if not fut.done():
                        fut.set_exception(exc)
                raise

    def _run(
        self,
        coro_fn: Callable[..., Awaitable[Any]],
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        if self._portal is None:
            raise MogenError("client is not connected — use it as a context manager")
        fut: Future[Any] = Future()
        self._queue.put((coro_fn, args, kwargs, fut))
        return fut.result()

    # -- pass-throughs to MogenClient methods, dispatched onto the
    # runner task so the underlying cancel scopes stay task-bound.

    def list_tools(self) -> list[dict[str, Any]]:
        return self._run(lambda c: c.list_tools())

    def call(self, tool: str, arguments: dict[str, Any] | None = None) -> ToolCallResult:
        return self._run(lambda c, t, a: c.call(t, a), tool, arguments)

    def build(self, *args: Any, **kwargs: Any) -> ToolCallResult:
        return self._run(lambda c, *a, **kw: c.build(*a, **kw), *args, **kwargs)

    def parse(self, *args: Any, **kwargs: Any) -> ToolCallResult:
        return self._run(lambda c, *a, **kw: c.parse(*a, **kw), *args, **kwargs)

    def check(self, *args: Any, **kwargs: Any) -> ToolCallResult:
        return self._run(lambda c, *a, **kw: c.check(*a, **kw), *args, **kwargs)

    def dump_scene(self, *args: Any, **kwargs: Any) -> ToolCallResult:
        return self._run(lambda c, *a, **kw: c.dump_scene(*a, **kw), *args, **kwargs)

    def inspect(self, *args: Any, **kwargs: Any) -> ToolCallResult:
        return self._run(lambda c, *a, **kw: c.inspect(*a, **kw), *args, **kwargs)

    def thumbnail(self, *args: Any, **kwargs: Any) -> ToolCallResult:
        return self._run(lambda c, *a, **kw: c.thumbnail(*a, **kw), *args, **kwargs)

    def generate(self, *args: Any, **kwargs: Any) -> ToolCallResult:
        return self._run(lambda c, *a, **kw: c.generate(*a, **kw), *args, **kwargs)

    def modify(self, *args: Any, **kwargs: Any) -> ToolCallResult:
        return self._run(lambda c, *a, **kw: c.modify(*a, **kw), *args, **kwargs)

    def animate(self, *args: Any, **kwargs: Any) -> ToolCallResult:
        return self._run(lambda c, *a, **kw: c.animate(*a, **kw), *args, **kwargs)

    def repair(self, *args: Any, **kwargs: Any) -> ToolCallResult:
        return self._run(lambda c, *a, **kw: c.repair(*a, **kw), *args, **kwargs)

    def textures(self, *args: Any, **kwargs: Any) -> ToolCallResult:
        return self._run(lambda c, *a, **kw: c.textures(*a, **kw), *args, **kwargs)

    def update(self, *args: Any, **kwargs: Any) -> ToolCallResult:
        return self._run(lambda c, *a, **kw: c.update(*a, **kw), *args, **kwargs)

    def bench(self, *args: Any, **kwargs: Any) -> ToolCallResult:
        return self._run(lambda c, *a, **kw: c.bench(*a, **kw), *args, **kwargs)

    def moghub_whoami(self, *args: Any, **kwargs: Any) -> ToolCallResult:
        return self._run(lambda c, *a, **kw: c.moghub_whoami(*a, **kw), *args, **kwargs)

    def moghub_discover(self, *args: Any, **kwargs: Any) -> ToolCallResult:
        return self._run(lambda c, *a, **kw: c.moghub_discover(*a, **kw), *args, **kwargs)

    def moghub_info(self, *args: Any, **kwargs: Any) -> ToolCallResult:
        return self._run(lambda c, *a, **kw: c.moghub_info(*a, **kw), *args, **kwargs)

    def moghub_download(self, *args: Any, **kwargs: Any) -> ToolCallResult:
        return self._run(lambda c, *a, **kw: c.moghub_download(*a, **kw), *args, **kwargs)

    def moghub_comments(self, *args: Any, **kwargs: Any) -> ToolCallResult:
        return self._run(lambda c, *a, **kw: c.moghub_comments(*a, **kw), *args, **kwargs)

    def moghub_comment(self, *args: Any, **kwargs: Any) -> ToolCallResult:
        return self._run(lambda c, *a, **kw: c.moghub_comment(*a, **kw), *args, **kwargs)

    def moghub_like(self, *args: Any, **kwargs: Any) -> ToolCallResult:
        return self._run(lambda c, *a, **kw: c.moghub_like(*a, **kw), *args, **kwargs)

    def moghub_unlike(self, *args: Any, **kwargs: Any) -> ToolCallResult:
        return self._run(lambda c, *a, **kw: c.moghub_unlike(*a, **kw), *args, **kwargs)

    def moghub_notifications(self, *args: Any, **kwargs: Any) -> ToolCallResult:
        return self._run(lambda c, *a, **kw: c.moghub_notifications(*a, **kw), *args, **kwargs)

    def moghub_publish(self, *args: Any, **kwargs: Any) -> ToolCallResult:
        return self._run(lambda c, *a, **kw: c.moghub_publish(*a, **kw), *args, **kwargs)
