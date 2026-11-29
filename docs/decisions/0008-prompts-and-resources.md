# 0008: Add MCP prompts and resources

**Status:** Accepted · 2026-11-29 · Supersedes the "MCP resources" and "MCP prompts" rows in [decision 0006](0006-phase3-scope.md)

## Context
MCP servers offer three primitives, each triggered by someone different:

| Primitive | Who triggers it | Good for |
|---|---|---|
| **Tools** | The model, when it decides to | Actions and lookups during a task |
| **Resources** | The user or client, by attaching it | Read-only context the user wants in the conversation |
| **Prompts** | The user, by picking one (often a slash command) | Reusable, guided multi-step workflows |

Decision 0006 deferred resources and prompts because the catalog alone didn't need them. The Redis tools change that: debugging a key is a repeated multi-step workflow, and attaching a key's value as context is a natural resource.

## Decisions
| Name | Kind | Registered | Why |
|---|---|---|---|
| `catalog://categories` | Resource (JSON) | Always | Lets a client show or attach the valid category values without a tool call |
| `find_product(need)` | Prompt | Always | Packages the search → choose → get flow and forbids inventing products |
| `redis://keys/{key}` | Resource template (JSON) | With the Redis tools | Attach a key's type, TTL, size and bounded value as context. Same prefix rule and caps as the tools. |
| `debug_redis_key(key, symptom?)` | Prompt | With the Redis tools | Guided read-only debugging: info → key info → read by type → check TTL → explain; tells the model to treat values as data |

## Consequences
- Resources and prompts go through the same HTTP guard (rate limits, body cap, Origin checks) but not the per-tool limits or loop detection, which key on tool names.
- Prompts are text the model follows, so wording changes can change behaviour. Treat them like tool descriptions: review changes and add eval cases when a prompt is used widely.
- Keys containing `/` or `..` can't be read through the resource template (the SDK's path-safety checks reject them); use the tools instead.
