"""Background jobs for slow voice work: answer within a deadline, or hand back a job id (decision 0013).

Application layer: depends on domain ports only. Job state lives in a ShortLivedStore, bound to its
owner and kind, so any instance can report it and nothing outlives the conversation.
"""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import Coroutine
from dataclasses import dataclass
from typing import Any

from ..domain.errors import DomainError, DownstreamUnavailable, VoiceJobNotFound
from ..domain.ports import ShortLivedStore

PENDING, DONE, FAILED, CANCELLED = "pending", "done", "failed", "cancelled"


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_urlsafe(12)}"  # 96 random bits: possession is part of the access check


@dataclass(frozen=True)
class JobOutcome:
    value: dict | None = None    # finished within the deadline
    job_id: str | None = None    # still running in the background
    overloaded: bool = False     # too many jobs running here; nothing was started


@dataclass(frozen=True)
class JobStatus:
    status: str
    value: dict | None = None


class BackgroundJobs:
    def __init__(self, store: ShortLivedStore, deadline_s: float, ttl_s: float, max_jobs: int):
        self._store = store
        self._deadline_s = deadline_s
        self._ttl_s = ttl_s
        self._max_jobs = max_jobs
        self._tasks: dict[str, asyncio.Task] = {}  # jobs running on this instance, for cancel

    @property
    def store(self) -> ShortLivedStore:
        return self._store

    @property
    def ttl_s(self) -> float:
        return self._ttl_s

    async def run(self, owner: str, kind: str, work: Coroutine[Any, Any, dict],
                  deadline_s: float | None = None) -> JobOutcome:
        """Run `work`; if it beats the deadline return its value (errors propagate to the caller),
        otherwise keep it running and return a job id. `deadline_s` overrides the default per call."""
        task = asyncio.ensure_future(work)
        done, _ = await asyncio.wait({task}, timeout=deadline_s if deadline_s is not None else self._deadline_s)
        if done:
            return JobOutcome(value=task.result())
        if len(self._tasks) >= self._max_jobs:
            task.cancel()  # don't pile up slow work; the caller gets a spoken retry offer instead
            return JobOutcome(overloaded=True)
        job_id = new_id("job")
        await self._store.put(f"job:{job_id}", {"owner": owner, "kind": kind, "status": PENDING}, self._ttl_s)
        self._tasks[job_id] = asyncio.ensure_future(self._finish(owner, kind, job_id, task))
        return JobOutcome(job_id=job_id)

    async def check(self, owner: str, kind: str, job_id: str) -> JobStatus:
        job = await self._job(owner, job_id)
        if job.get("kind") != kind:  # a job of one kind can't be read through another kind's tool
            raise VoiceJobNotFound(job_id)
        return JobStatus(job["status"], job.get("value"))

    async def status(self, owner: str, job_id: str) -> tuple[str, JobStatus]:
        """Any kind of job the caller owns, with its kind (for the generic get_job_result tool)."""
        job = await self._job(owner, job_id)
        return job.get("kind", ""), JobStatus(job["status"], job.get("value"))

    async def cancel(self, owner: str, job_id: str) -> bool:
        """Stop a running job. False when it had already finished (nothing to stop)."""
        job = await self._job(owner, job_id)
        if job["status"] != PENDING:
            return False
        task = self._tasks.pop(job_id, None)
        if task is not None:  # running here; on another instance it discards its result when it sees the flag
            task.cancel()
        await self._store.put(f"job:{job_id}", {**job, "status": CANCELLED}, self._ttl_s)
        return True

    async def _finish(self, owner: str, kind: str, job_id: str, task: asyncio.Future) -> None:
        status, value = DONE, None
        try:
            value = await task
        except asyncio.CancelledError:
            task.cancel()
            raise
        except (DownstreamUnavailable, DomainError):
            status = FAILED  # spoken as "taking longer than usual", never left pending
        finally:
            self._tasks.pop(job_id, None)
        job = await self._store.get(f"job:{job_id}")
        if job is None or job.get("status") != PENDING:  # cancelled elsewhere, or expired
            return
        await self._store.put(f"job:{job_id}", {"owner": owner, "kind": kind, "status": status, "value": value},
                              self._ttl_s)

    async def _job(self, owner: str, job_id: str) -> dict:
        job = await self._store.get(f"job:{job_id}")
        if job is None or job.get("owner") != owner:  # another caller's job looks like no job
            raise VoiceJobNotFound(job_id)
        return job
