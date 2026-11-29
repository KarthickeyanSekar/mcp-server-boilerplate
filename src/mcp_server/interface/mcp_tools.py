"""MCP adapter: tool schemas, descriptions, output caps and error mapping.

This layer translates between MCP and the application. It holds no business rules.
"""


import asyncio
import json
import logging
import time
from dataclasses import asdict
from typing import Annotated, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ..application.product_service import ProductService
from ..application.voice_search import say_price
from ..application.voice_sessions import KIND as FIND_KIND
from ..application.voice_sessions import SessionResult, VoiceSessionService, session_from_value
from ..domain.errors import DomainError, DownstreamUnavailable, ProductNotFound
from ..domain.models import ProductQuery
from ..infrastructure import observability as obs
from ..infrastructure.request_context import request_id_var
from .job_tools import JOB_ID_PATTERN, DeferredJobs, owner_of

log = logging.getLogger("mcp_server.tools")

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
UNAVAILABLE_SPOKEN = "Sorry, I can't reach the catalog right now. Please try again in a moment."
PAGE_SIZE_MAX = 50


# Output models: the SDK derives each tool's outputSchema from these and returns
# structuredContent plus a serialized TextContent block (MCP 2026-07-28 tools spec).
class ProductOut(BaseModel):
    sku: str
    name: str
    category: str
    price: float
    in_stock: bool


class SpokenItemOut(BaseModel):
    sku: str
    name: str
    price: float
    price_spoken: str
    in_stock: bool


class FindProductsOut(BaseModel):
    speak: str = Field(description="One or two sentences ready to be read aloud to the user.")
    items: list[SpokenItemOut]
    more_available: int
    understood: dict
    needs_clarification: bool = Field(False, description=(
        "True when the request was too vague to answer: `speak` is then a question for the user, "
        "`options` the short answers they can give, and `items` is empty."))
    options: list[str] = Field(default_factory=list, description="Choices to offer when needs_clarification is true.")
    timed_out: bool = Field(False, description=(
        "True when there is no answer yet: `items` is empty. With a `job_id` the search is still running; "
        "without one, `speak` offers to try again."))
    job_id: str | None = Field(None, description="Set while a slow search runs: pass it to get_find_result.")
    result_id: str | None = Field(None, description="Pass to describe_match when the user picks one of the items.")


class DescribeMatchOut(BaseModel):
    speak: str = Field(description="One sentence about the chosen item, ready to read aloud.")
    item: ProductOut


class SearchResultOut(BaseModel):
    items: list[ProductOut]
    page: int
    total: int
    has_more: bool
    truncated: bool = False
    note: str | None = None


def cap_output(payload: dict, max_chars: int) -> dict:
    """Keep tool output within budget to protect the model's context (requirements §5)."""
    if len(json.dumps(payload)) <= max_chars:
        return payload
    items = list(payload.get("items", []))
    while items and len(json.dumps({**payload, "items": items})) > max_chars:
        items.pop()
    return {**payload, "items": items, "truncated": True,
            "note": "Output truncated. Narrow the query or use a smaller page size."}


async def run_tool(tool: str, args: dict, coro, ctx: Context | None = None,
                    unavailable_message: str = "The catalog is temporarily unavailable. Retry in a few seconds."):
    """Shared wrapper: metrics, tracing, logging and error mapping for every tool."""
    headers = (ctx.headers if ctx else None) or {}
    token = request_id_var.set(headers.get("x-request-id")) if headers.get("x-request-id") else None
    start = time.perf_counter()
    outcome = "ok"
    try:
        with obs.span(f"tool.{tool}", parent_headers=headers, tool=tool):
            return await coro
    except ProductNotFound as exc:
        outcome = "tool_error"
        raise ToolError(f"{exc} Use search_products to find valid SKUs.") from exc
    except DomainError as exc:
        outcome = "tool_error"
        raise ToolError(str(exc)) from exc
    except DownstreamUnavailable as exc:
        outcome = "unavailable"
        raise ToolError(unavailable_message) from exc
    except asyncio.CancelledError:
        outcome = "cancelled"  # client gave up; stop work and propagate
        raise
    except ToolError:
        outcome = "tool_error"
        raise
    except Exception as exc:
        outcome = "error"
        log.exception("tool failed", extra={"tool": tool})
        raise ToolError("Internal error while running the tool.") from exc  # never leak internals (§7)
    finally:
        elapsed = time.perf_counter() - start
        obs.TOOL_CALLS.labels(tool, outcome).inc()
        obs.TOOL_LATENCY.labels(tool).observe(elapsed)
        log.info("tool_call", extra={"tool": tool, "arguments": args, "outcome": outcome,
                                     "latency_ms": round(elapsed * 1000, 1)})
        if token is not None:
            request_id_var.reset(token)


def register_tools(mcp: MCPServer, service: ProductService, categories: list[str], max_output_chars: int,
                   voice: VoiceSessionService | None = None, deferred: DeferredJobs | None = None) -> None:
    Category = Literal[tuple(categories)]  # type: ignore[valid-type]

    if voice is not None:
        _register_voice_tools(mcp, voice, Category)
        if deferred is not None:  # get_job_result can read find_products jobs too
            deferred.register(FIND_KIND, lambda v: _find_out(session_from_value(v), count=False).model_dump())

    @mcp.tool(annotations=READ_ONLY)
    async def search_products(
        query: Annotated[str, Field(min_length=1, max_length=100, description="Words in the product name, e.g. 'monitor'.")],
        category: Annotated[Category | None, Field(description="Optional category filter.")] = None,
        in_stock_only: Annotated[bool, Field(description="Only return items currently in stock.")] = False,
        page: Annotated[int, Field(ge=1, le=1000)] = 1,
        page_size: Annotated[int, Field(ge=1, le=PAGE_SIZE_MAX)] = 10,
        ctx: Context | None = None,
    ) -> SearchResultOut:
        """Search the product catalog by name. Use this when the user describes a product but has
        no SKU. Do not use it to fetch a known SKU; use get_product instead."""
        args = dict(query=query, category=category, in_stock_only=in_stock_only, page=page, page_size=page_size)

        async def run():
            result = await service.search(ProductQuery(query, category, in_stock_only), page, page_size)
            return SearchResultOut(**cap_output({"items": [asdict(p) for p in result.items], "page": result.page,
                                                 "total": result.total, "has_more": result.has_more},
                                                max_output_chars))

        return await run_tool("search_products", args, run(), ctx)

    @mcp.tool(annotations=READ_ONLY)
    async def get_product(
        sku: Annotated[str, Field(pattern=r"^SKU-\d{4}$", description="Product SKU, e.g. 'SKU-1001'.")],
        ctx: Context | None = None,
    ) -> ProductOut:
        """Get full details for one product by SKU. Use this when the SKU is known."""

        async def run():
            return ProductOut(**asdict(await service.get(sku)))

        return await run_tool("get_product", {"sku": sku}, run(), ctx)


def _find_out(s: SessionResult, count: bool = True) -> FindProductsOut:
    r = s.result
    if count:
        if s.job_id:
            outcome = "pending"
        else:
            outcome = ("timed_out" if r.timed_out else "clarified" if r.needs_clarification
                       else "answered" if r.matches else "no_match")
        obs.VOICE_OUTCOMES.labels(outcome).inc()
    u = r.understood
    return FindProductsOut(
        speak=r.speak,
        items=[SpokenItemOut(sku=m.product.sku, name=m.product.name, price=m.product.price,
                             price_spoken=say_price(m.product.price), in_stock=m.product.in_stock)
               for m in r.matches],
        more_available=r.more_available,
        understood=({"terms": u.terms, "max_price": u.max_price, "in_stock_only": u.in_stock_only} if u else {}),
        needs_clarification=r.needs_clarification,
        options=r.options,
        timed_out=r.timed_out,
        job_id=s.job_id,
        result_id=s.result_id,
    )


def _register_voice_tools(mcp: MCPServer, voice: VoiceSessionService, Category) -> None:  # noqa: N803
    job_id_arg = Field(pattern=JOB_ID_PATTERN, description="The job_id find_products returned.")

    @mcp.tool(annotations=READ_ONLY)
    async def find_products(
        utterance: Annotated[str, Field(min_length=1, max_length=300, description=(
            "What the user said, verbatim, e.g. 'a wireless mouse under twenty five bucks'."))],
        max_price: Annotated[float | None, Field(gt=0, description="Optional price ceiling in dollars; "
                                                 "overrides any price heard in the utterance.")] = None,
        in_stock_only: Annotated[bool | None, Field(description="Optional; overrides stock intent heard "
                                                    "in the utterance.")] = None,
        category: Annotated[Category | None, Field(description="Optional category filter.")] = None,
        ctx: Context | None = None,
    ) -> FindProductsOut:
        """Voice-first product finder. Pass the user's words as spoken; it handles spoken numbers,
        misheard names and price limits, and answers in one call with a sentence in `speak` you can
        read aloud plus at most 3 items. If the request is too vague it sets needs_clarification and
        `speak` is a question: ask it, then call again with the user's answer. If the catalog is slow it
        returns a job_id: say `speak`, then call get_find_result. When the user picks an item, call
        describe_match with result_id. Prefer this over search_products in voice conversations."""
        args = dict(utterance=utterance, max_price=max_price, in_stock_only=in_stock_only, category=category)

        async def run():
            return _find_out(await voice.find(owner_of(ctx), utterance, max_price, in_stock_only, category))

        return await run_tool("find_products", args, run(), ctx, unavailable_message=UNAVAILABLE_SPOKEN)

    @mcp.tool(annotations=READ_ONLY)
    async def get_find_result(
        job_id: Annotated[str, job_id_arg],
        ctx: Context | None = None,
    ) -> FindProductsOut:
        """Check a slow find_products search. Use only with a job_id from find_products. If it is still
        running, `timed_out` stays true: say `speak` and check again in a few seconds. Do not use it to
        start a new search."""

        async def run():
            return _find_out(await voice.check(owner_of(ctx), job_id))

        return await run_tool("get_find_result", {"job_id": job_id}, run(), ctx,
                               unavailable_message=UNAVAILABLE_SPOKEN)

    @mcp.tool(annotations=READ_ONLY)
    async def describe_match(
        result_id: Annotated[str, Field(pattern=r"^res_[A-Za-z0-9_-]{16}$",
                                        description="The result_id from find_products or get_find_result.")],
        choice: Annotated[int, Field(ge=1, le=3, description="Which item the user picked: 1, 2 or 3, "
                                     "in the order they were read out.")],
        ctx: Context | None = None,
    ) -> DescribeMatchOut:
        """Details for an item the user picked from a voice result ("tell me about the second one"),
        without searching again. Use the result_id from the latest find_products answer."""

        async def run():
            d = await voice.describe(owner_of(ctx), result_id, choice)
            return DescribeMatchOut(speak=d.speak, item=ProductOut(**asdict(d.product)))

        return await run_tool("describe_match", {"result_id": result_id, "choice": choice}, run(), ctx,
                               unavailable_message=UNAVAILABLE_SPOKEN)


def _owner(ctx: Context | None) -> str:
    """Who owns voice jobs and results: the verified caller, or one shared anonymous owner whose
    ids are protected only by being unguessable (decision 0013, threat T21)."""
    headers = (ctx.headers if ctx else None) or {}
    subject = headers.get(SUBJECT_HEADER)
    return f"user:{subject}" if subject else "anonymous"


def _find_out(s: SessionResult) -> FindProductsOut:
    r = s.result
    if s.job_id:
        outcome = "pending"
    else:
        outcome = ("timed_out" if r.timed_out else "clarified" if r.needs_clarification
                   else "answered" if r.matches else "no_match")
    obs.VOICE_OUTCOMES.labels(outcome).inc()
    u = r.understood
    return FindProductsOut(
        speak=r.speak,
        items=[SpokenItemOut(sku=m.product.sku, name=m.product.name, price=m.product.price,
                             price_spoken=say_price(m.product.price), in_stock=m.product.in_stock)
               for m in r.matches],
        more_available=r.more_available,
        understood=({"terms": u.terms, "max_price": u.max_price, "in_stock_only": u.in_stock_only} if u else {}),
        needs_clarification=r.needs_clarification,
        options=r.options,
        timed_out=r.timed_out,
        job_id=s.job_id,
        result_id=s.result_id,
    )


def _register_voice_tools(mcp: MCPServer, voice: VoiceSessionService, Category) -> None:  # noqa: N803
    job_id_arg = Field(pattern=r"^job_[A-Za-z0-9_-]{16}$", description="The job_id find_products returned.")

    @mcp.tool(annotations=READ_ONLY)
    async def find_products(
        utterance: Annotated[str, Field(min_length=1, max_length=300, description=(
            "What the user said, verbatim, e.g. 'a wireless mouse under twenty five bucks'."))],
        max_price: Annotated[float | None, Field(gt=0, description="Optional price ceiling in dollars; "
                                                 "overrides any price heard in the utterance.")] = None,
        in_stock_only: Annotated[bool | None, Field(description="Optional; overrides stock intent heard "
                                                    "in the utterance.")] = None,
        category: Annotated[Category | None, Field(description="Optional category filter.")] = None,
        ctx: Context | None = None,
    ) -> FindProductsOut:
        """Voice-first product finder. Pass the user's words as spoken; it handles spoken numbers,
        misheard names and price limits, and answers in one call with a sentence in `speak` you can
        read aloud plus at most 3 items. If the request is too vague it sets needs_clarification and
        `speak` is a question: ask it, then call again with the user's answer. If the catalog is slow it
        returns a job_id: say `speak`, then call get_find_result. When the user picks an item, call
        describe_match with result_id. Prefer this over search_products in voice conversations."""
        args = dict(utterance=utterance, max_price=max_price, in_stock_only=in_stock_only, category=category)

        async def run():
            return _find_out(await voice.find(_owner(ctx), utterance, max_price, in_stock_only, category))

        return await _run_tool("find_products", args, run(), ctx, unavailable_message=UNAVAILABLE_SPOKEN)

    @mcp.tool(annotations=READ_ONLY)
    async def get_find_result(
        job_id: Annotated[str, job_id_arg],
        ctx: Context | None = None,
    ) -> FindProductsOut:
        """Check a slow find_products search. Use only with a job_id from find_products. If it is still
        running, `timed_out` stays true: say `speak` and check again in a few seconds. Do not use it to
        start a new search."""

        async def run():
            return _find_out(await voice.check(_owner(ctx), job_id))

        return await _run_tool("get_find_result", {"job_id": job_id}, run(), ctx,
                               unavailable_message=UNAVAILABLE_SPOKEN)

    @mcp.tool(annotations=CANCELS_JOB)
    async def cancel_find(
        job_id: Annotated[str, job_id_arg],
        ctx: Context | None = None,
    ) -> CancelFindOut:
        """Stop a slow find_products search when the user no longer wants it (they changed their mind,
        asked for something else, or are hanging up). Only stops the caller's own search."""

        async def run():
            stopped = await voice.cancel(_owner(ctx), job_id)
            return CancelFindOut(cancelled=stopped, speak="Okay, I've stopped that search." if stopped
                                 else "That search had already finished.")

        return await _run_tool("cancel_find", {"job_id": job_id}, run(), ctx, unavailable_message=UNAVAILABLE_SPOKEN)

    @mcp.tool(annotations=READ_ONLY)
    async def describe_match(
        result_id: Annotated[str, Field(pattern=r"^res_[A-Za-z0-9_-]{16}$",
                                        description="The result_id from find_products or get_find_result.")],
        choice: Annotated[int, Field(ge=1, le=3, description="Which item the user picked: 1, 2 or 3, "
                                     "in the order they were read out.")],
        ctx: Context | None = None,
    ) -> DescribeMatchOut:
        """Details for an item the user picked from a voice result ("tell me about the second one"),
        without searching again. Use the result_id from the latest find_products answer."""

        async def run():
            d = await voice.describe(_owner(ctx), result_id, choice)
            return DescribeMatchOut(speak=d.speak, item=ProductOut(**asdict(d.product)))

        return await _run_tool("describe_match", {"result_id": result_id, "choice": choice}, run(), ctx,
                               unavailable_message=UNAVAILABLE_SPOKEN)


def register_ops_routes(mcp: MCPServer, service: ProductService, version: str = "", build_id: str = "") -> None:
    @mcp.custom_route("/healthz", methods=["GET"], include_in_schema=False)
    async def healthz(_: Request) -> JSONResponse:
        body = {"status": "ok", "version": version}
        if build_id:
            body["build"] = build_id
        return JSONResponse(body)

    @mcp.custom_route("/readyz", methods=["GET"], include_in_schema=False)
    async def readyz(_: Request) -> JSONResponse:
        try:
            await service.ready()
            return JSONResponse({"status": "ready"})
        except Exception:
            return JSONResponse({"status": "not ready"}, status_code=503)

    @mcp.custom_route("/metrics", methods=["GET"], include_in_schema=False)
    async def metrics(_: Request) -> Response:
        body, content_type = obs.metrics_payload()
        return Response(body, media_type=content_type)
