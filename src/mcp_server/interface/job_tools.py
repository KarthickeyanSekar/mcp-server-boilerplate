"""Deferred tool calls: any tool can answer "still working" with a job_id instead of blocking (decision 0014).

Interface layer. A slow tool calls `DeferredJobs.run(...)` with the work that builds its output; if the
work beats the tool's deadline the output comes back at once, otherwise the caller gets a job_id and
reads the output later with `get_job_result` (or a tool-specific reader such as get_find_result).
`cancel_find` stops any of them. Deadlines per tool: MCP_TOOL_DEADLINES, e.g. "lookup_order=3".
"""

# No `from __future__ import annotations`: the SDK evaluates tool signatures at registration, and the
# Annotated[..., job_id_arg] metadata refers to locals that string annotations can't resolve.

from collections.abc import Callable, Coroutine
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from ..application.background_jobs import CANCELLED, DONE, FAILED, PENDING, BackgroundJobs, JobOutcome
from ..infrastructure import observability as obs

JOB_ID_PATTERN = r"^job_[A-Za-z0-9_-]{16}$"
SUBJECT_HEADER = "x-mcp-auth-subject"  # set by GuardMiddleware from a verified token only (decision 0012)
UNAVAILABLE_SPOKEN = "Sorry, I can't reach the data source right now. Please try again in a moment."
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
# cancel_find changes only the caller's own background job, never catalog data.
CANCELS_JOB = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)

_MESSAGES = {
    PENDING: "Still working on it. Check again in a few seconds.",
    DONE: "Done.",
    FAILED: "That took too long or the data source failed. Offer to try again.",
    CANCELLED: "That request was stopped.",
}


def owner_of(ctx: Context | None) -> str:
    """Who owns a job: the verified caller, or one shared anonymous owner whose ids are protected
    only by being unguessable (decision 0013, threat T21)."""
    headers = (ctx.headers if ctx else None) or {}
    subject = headers.get(SUBJECT_HEADER)
    return f"user:{subject}" if subject else "anonymous"


class CancelFindOut(BaseModel):
    cancelled: bool = Field(description="False when the job had already finished; read it with get_job_result.")
    speak: str


class JobResultOut(BaseModel):
    status: Literal["pending", "done", "failed", "cancelled"]
    tool: str = Field(description="The tool that started the job.")
    message: str = Field(description="One sentence on what to do next, ready to read aloud.")
    result: dict | None = Field(None, description="The tool's output once status is done (same shape as the tool's "
                                                  "own output).")


class DeferredJobs:
    """Per-server registry: deadlines per tool, and how each tool turns a stored value into its output."""

    def __init__(self, jobs: BackgroundJobs, deadlines: dict[str, float] | None = None):
        self.jobs = jobs
        self._deadlines = deadlines or {}
        self._decoders: dict[str, Callable[[dict], dict]] = {}

    def register(self, tool: str, decode: Callable[[dict], dict] | None = None) -> None:
        """Declare a deferrable tool. `decode` maps the stored value to the tool's output (default: as stored)."""
        if decode is not None:
            self._decoders[tool] = decode

    def deadline(self, tool: str) -> float | None:
        return self._deadlines.get(tool)

    async def run(self, tool: str, ctx: Context | None, work: Coroutine[Any, Any, dict]) -> JobOutcome:
        outcome = await self.jobs.run(owner_of(ctx), tool, work, deadline_s=self.deadline(tool))
        obs.JOBS.labels(tool, "deferred" if outcome.job_id else "overloaded" if outcome.overloaded
                        else "in_time").inc()
        return outcome

    def decode(self, tool: str, value: dict) -> dict:
        decode = self._decoders.get(tool)
        return decode(value) if decode else value


def register_job_tools(mcp: MCPServer, deferred: DeferredJobs, run_tool) -> None:
    """get_job_result and cancel_find work for every deferrable tool. `run_tool` is the shared
    wrapper (metrics, logging, error mapping) from mcp_tools."""
    job_id_arg = Field(pattern=JOB_ID_PATTERN, description="The job_id a tool returned.")

    @mcp.tool(annotations=READ_ONLY)
    async def get_job_result(
        job_id: Annotated[str, job_id_arg],
        ctx: Context | None = None,
    ) -> JobResultOut:
        """Read the result of a tool call that answered with a job_id because it was slow. If status is
        pending, tell the user you're still working and check again in a few seconds. Do not use it to
        start new work."""

        async def run():
            tool, job = await deferred.jobs.status(owner_of(ctx), job_id)
            result = deferred.decode(tool, job.value) if job.status == DONE and job.value is not None else None
            return JobResultOut(status=job.status, tool=tool, message=_MESSAGES[job.status], result=result)

        return await run_tool("get_job_result", {"job_id": job_id}, run(), ctx, unavailable_message=UNAVAILABLE_SPOKEN)

    @mcp.tool(annotations=CANCELS_JOB)
    async def cancel_find(
        job_id: Annotated[str, job_id_arg],
        ctx: Context | None = None,
    ) -> CancelFindOut:
        """Stop a slow tool call that returned a job_id (for example a find_products search) when the user
        no longer wants it: they changed their mind, asked for something else, or are hanging up. Only
        stops the caller's own job."""

        async def run():
            stopped = await deferred.jobs.cancel(owner_of(ctx), job_id)
            return CancelFindOut(cancelled=stopped, speak="Okay, I've stopped that." if stopped
                                 else "That had already finished.")

        return await run_tool("cancel_find", {"job_id": job_id}, run(), ctx, unavailable_message=UNAVAILABLE_SPOKEN)
