# 0005 Transactional outbox + Celery dispatch, LangGraph graphs for long-running flows

**Context.** Spec 8.3 asks for LangGraph-orchestrated flows that survive restarts and pause for human decisions. Spec 8.4 lists the events that chain the agents. The existing code already used a transactional outbox (`outbox_events`), processed by Celery when a broker is configured and in-process otherwise. The two had to work together, and nothing could be skipped when a worker crashes.

**Decision.**
- Two LangGraph graphs (`app/conductor/graphs.py`):
  - The **package graph** runs unseal → vendor checks (A2) → leveling (A3) → `await_award`. It pauses at `await_award` with `interrupt()`, and `POST /decisions` resumes it with `Command(resume=...)`.
  - The **item graph** runs submittal review (A4) → lead time (A5) → risk (A7) → alternatives (A8). Alternatives run only when the late probability reaches the trigger.
- **Node bodies** call the existing handlers in `workflow.py`, so agent runs, normalised rows, passport stamps and SSE events are the same whichever path drives them.
- **Checkpointer:**
  - `SqliteSaver` on SQLite, in a separate file so it never contends for the app's write lock;
  - `PostgresSaver` on PostgreSQL;
  - `InMemorySaver` otherwise.
- **Node retry:** each node retries 3 times with exponential backoff and runs inside a savepoint.
- **Outbox:** every 8.4 event is still written to the outbox. Events a graph handled are marked `done` with `handled_by: graph ...`, which keeps the audit trail.
- **Fallback:** the outbox alone drives the chain when LangGraph is unavailable or `CONDUCTOR_GRAPHS=off`.
- **Sweeper:** a Celery beat job re-dispatches outbox rows left `pending` or stuck in `processing`. Agent runs are idempotent per (event id, agent) through `agent_runs.idempotency_key`.

**Consequences.**
- **Separate commits.** The checkpoint store and the application database commit separately. A crash between the two can leave a checkpoint ahead of the data. The sweeper re-dispatches the event and the item graph restarts from its entry node. Because runs are idempotent, data is never skipped, but a step can run twice.
- **Postgres not tested.** `PostgresSaver` has not been run against a real PostgreSQL in this environment. Only the SQLite and in-memory savers are covered by tests (`tests/test_conductor_spec.py`).
- **Two code paths.** Graph and outbox are both maintained. `CONDUCTOR_GRAPHS=off` gives a known-good rollback.
