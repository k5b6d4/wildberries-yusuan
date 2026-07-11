# WB API Dispatcher Design

Status: active design and maintenance contract.

Owner: API Dispatcher Maintainer.

## Purpose

This document defines the local unified dispatcher for Wildberries API traffic.
Its purpose is to coordinate requests from budget, bid, dashboard, and future
API clients without merging their business rules or exposing credentials.

The dispatcher is infrastructure. It owns transport coordination, pacing,
deduplication, cache policy, retry/backoff, circuit breaking, and request
audit metadata. It does not decide whether to top up a budget, start a
campaign, change a bid, or edit a whitelist.

## Architecture Position

```text
budget job / bid job / web / future API
                |
                v
        wb_api_client + request context
                |
                v
       loopback WB API dispatcher process
                |
                v
  WB Open API transport + isolated dispatcher state DB
```

The dispatcher must remain separate from:

- budget eligibility and top-up rules;
- keyword and recommendation bid strategy;
- dashboard presentation and UI permission policy;
- action approval decisions;
- seller token or cookie management outside the dispatcher process.

## Current Components

| Component | Responsibility |
| --- | --- |
| `wb/core/wb_api_dispatcher.py` | Persistent queue, leases, request priority, cache, endpoint gates, circuit breaker, and audit metadata. |
| `wb/core/wb_api_dispatcher_server.py` | Loopback JSON-lines IPC server and dispatcher client. |
| `wb/core/api_request_context.py` | Per-call source and priority metadata. |
| `wb/core/api_write_intent.py` | Credential-free write idempotency and verification metadata. |
| `wb/core/runtime_coordination.py` | Opt-in dispatcher phase coordination between jobs. |
| `wb/jobs/wb_api_dispatcher_job.py` | Local dispatcher process lifecycle and heartbeat. |
| `run_wb_api_dispatcher_supervisor.ps1` | Optional supervisor for the dispatcher process. |

The dispatcher state database must be isolated from `logs/monitor.db`. The
recommended default is `logs/wb_api_dispatcher.db`.

## Request Priorities

Lower numeric priority is dispatched first:

| Priority | Source | Intended use |
| --- | --- | --- |
| P0 | action | Verified live-action follow-up only. |
| P1 | budget | Budget monitor reads required for safety decisions. |
| P2 | bid | Bid monitor reads and verification reads. |
| P3 | web | Dashboard and non-critical diagnostic reads. |

Priority must not be used to bypass endpoint rate limits, a circuit breaker,
or a pending write verification.

## Activation State

The default operating mode is direct API access through the existing client.
The dispatcher is opt-in and local only.

- Read dispatching is enabled only when `WB_API_DISPATCHER_READS=1` and a
  loopback `WB_API_DISPATCHER_ADDRESS` is explicitly configured.
- The dispatcher job must bind only to `127.0.0.1`, `::1`, or `localhost`.
- A failed or stopped dispatcher must fail safely; operators may disable the
  opt-in flag and restart a caller to return to the existing direct-read path.
- Starting the supervisor alone does not authorize routing live writes.

## Read Rules

The API Dispatcher Maintainer may maintain read request coordination for
declared HTTPS read methods only.

- Keep WB token loading inside the dispatcher process.
- Do not persist Authorization values, tokens, cookies, raw request headers,
  request bodies, or raw WB error bodies in queue, cache, audit, or logs.
- Cache only explicitly allowed response payloads with endpoint-specific TTLs.
- Coalesce equivalent read requests where the response is safe to share.
- Respect endpoint pacing, especially `fullstats`, and honor `429` backoff.
- Record request metadata, queue wait, retries, status code, WB request id,
  and a sanitized error summary.

## Write Safety Boundary

Dispatcher write support is infrastructure only and is not a blanket approval
to route live budget or bid writes.

Before any write can be enabled through `WB_API_DISPATCHER_WRITES=1`, all of
the following must be true:

1. The caller creates an explicit `WriteIntent` with a deterministic
   idempotency key.
2. The action has passed its existing scope, dry-run, approval, and business
   rule checks.
3. The dispatcher records only non-secret action metadata and marks ambiguous
   outcomes as `needs_verification`.
4. The caller performs a domain-specific WB read-back verification before any
   retry.
5. The action/audit owner and the budget or bid owner approve the change in a
   separate review.

The dispatcher maintainer must not independently enable real top-ups,
campaign starts, keyword bid changes, or recommendation bid changes.

## Operations And Health Checks

The maintainer owns these operational checks:

- supervisor process state and restart backoff;
- dispatcher heartbeat freshness;
- loopback port availability;
- dispatcher state DB health, queue depth, lease expiry, and orphan recovery;
- endpoint cooldowns and open circuit state;
- cache expiry and cache growth;
- sanitized audit failures and repeated `429` or `5xx` responses.

Do not add the dispatcher to Windows Task Scheduler, auto-start, or an
existing monitor supervisor without an explicit owner decision. It remains an
opt-in local service.

## Change Rules

Every dispatcher change must include:

1. Tests for the affected queue, cache, retry, gate, or verification path.
2. A statement of whether budget, bid, web, or write behavior changes.
3. Proof that no token, cookie, password, request body, or raw response is
   persisted or returned to clients.
4. A rollback path: disable dispatcher environment flags and restart callers.
5. Documentation updates here when protocol, priorities, activation, or
   operational behavior changes.

## Non-Goals

This role does not own WB promotion strategy, campaign selection, budget
thresholds, bid scoring, dashboard design, seller-cookie access, or external
public API exposure.

Related documents:

- `docs/ARCHITECTURE.md`
- `docs/DATA_SOURCES.md`
- `docs/ACTION_AUDIT_DESIGN.md`
- `docs/WEB_ANALYTICS_DESIGN.md`
