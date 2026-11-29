# 0004: Clean (layered) architecture

**Status:** Accepted · 2026-11-29 · Release 0.2.0

## Decision
Split the code into `domain`, `application`, `infrastructure` and `interface` layers, wired together only in `bootstrap.py`. Dependencies point inward. An automated test (`tests/test_architecture.py`) fails the build if a layer imports something it shouldn't.

## Why
- **Swappable data source.** The sample catalog will be replaced by a real system. With a `ProductRepository` port, that's one new class plus one line in `bootstrap.py`.
- **Protocol isolation.** The MCP SDK already changed its API between 1.x and 2.x. Only `interface/` and `bootstrap.py` import it, so the next change stays contained.
- **Testability.** Use cases are tested without HTTP or MCP. Resilience behaviour is tested by injecting a failing repository.
- **Consistent protection.** Timeouts, retries and the circuit breaker live in one decorator (`ResilientProductRepository`) that wraps any repository.

## Consequences
- More files than a single-module server. That's acceptable at this size and pays off as tools are added.
- Contributors must put code in the right layer. `docs/architecture.md` explains where things go, and the architecture test catches mistakes.
