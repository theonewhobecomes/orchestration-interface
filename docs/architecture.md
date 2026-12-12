# Architecture and implementation boundary

The [operating model](operating_model.md) refines the proposed domain teams,
dispatcher, role/tool indexes, memory, onboarding and minimal user interface.
It is a design for subsequent work; current runtime capabilities remain below.

## Product

One responsive conversation surface. Fleet activity, work orders, and evidence
appear in a compact drawer. Avoid displaying forty simultaneous transcripts.
Agents report state through structured records; the user sees decisions and results.

The eventual organization is ChatGPT as the project orchestrator, a local Codex
director with no subagents, and domain teams with variable approved capacity.
The workflow selects needed roles; it does not activate a full fleet by default.
Configured identities do not imply concurrent running models. Model and reasoning
choices are configurable workload choices, not a guaranteed hierarchy of prices.

## Current implementation

```text
browser chat + proposal -> local Python HTTP server -> SQLite ledger
                              |                    -> private artifact files
                              +-> planning director (no delegation)
                              +-> approved workflow controller
                                     builder + optional intent analyst
                                     -> independent reviewer -> archivist
```

The single-user loopback server validates Host/Origin and a per-launch CSRF token.
Untrusted text uses textContent. Artifacts download as attachments and never run
with the controller origin. HTTP approval accepts only a saved proposal ID.
Proposals are immutable; an atomic transaction and unique index allow one active
run. Repeated approvals return the same run. Chat and workflow starts share a lock.

Three controller-owned templates produce an implementation brief, a static web
scaffold or a reviewed multi-file feature order. The project browser binds each
working directory to its own ledger and derived memory graph. A separate scoped
delivery worker handles publication and GitLab approval, merge and deployment
verification for either bound repository. See [project delivery](project_delivery.md). Model output is structured text, validated against explicit schema,
filename and size limits. Anchored directory descriptors and exclusive file
creation keep output under the private run directory. No shell, browser, external
app or repository actions are granted. Each role uses a fresh ephemeral Codex
thread with tools and native delegation disabled. The controller owns the process
for each role and closes only those processes on cancellation/deadline.

The assessor is deterministic and makes no model call. It chooses one builder,
optionally an intent analyst, then a separate reviewer and archivist. The approved
agent cap governs concurrent model turns, including review and archival. Current
templates select at most two parallel turns, regardless of a larger allowed cap.
The deadline spans all attempts; repairs cannot reset it. Retry exhaustion produces
escalation. No automatic retry of interrupted runs occurs on restart.

The reviewer must address every exact frozen criterion with a decision and
supporting evidence. A model verdict is labelled model evidence, never browser or
runtime proof. Ready-to-inspect artifacts retain acceptance_verified=false.
The archivist uses Luna and cannot execute SQL; the controller files candidate
lessons linked to run IDs. If archival cannot run, the controller still records
the terminal outcome and a candidate receipt without spending beyond the deadline.

SQLite stores conversations, the legacy contract queue, immutable proposals, runs,
role session/usage snapshots, lessons and append-only application events. New
workflow tables are additive to the initial schema. Process recovery marks prior
active runs uncertain, never automatically replays them. UI views are bounded;
older evidence remains in the database.

Credit estimates are rough projections using documented token rates. Provider
usage counters are recorded when available. Neither is an exact account debit or
a dollar/spend cap. Dollar budget requests fail validation. Time, concurrency and
retry limits are enforced in code rather than in a model prompt.

## Next execution boundary

Repository work needs an explicit host capability boundary, selected worktree,
acceptance commands and evidence checks before it can join this runner. Desktop
work needs isolated contexts or an exclusive input lease. Broader team manifests
are configuration only; they do not imply implemented workflows. Keep these
capabilities separate from the currently qualified artifact workflows.

## ChatGPT integration

The requested primary orchestrator is a dedicated ChatGPT Project with project
instructions and selected context. Do not modify account-wide instructions.
OpenAI documents project-scoped instructions and connected apps in projects:
https://help.openai.com/en/articles/10169521-projects-in-chatgpt

An MCP bridge is the intended structured connection for context, contracts, status,
evidence and replies. Candidate tools: get_context, submit_work_order, get_status,
get_evidence, submit_decision. Implement authentication and per-project capability
checks before exposing these tools remotely. The browser chat currently connects
to Codex only. No embedded ChatGPT session or project has been provisioned.

Qualify whether the target ChatGPT surface supports the required connected app and
continuation behavior. An iframe, a browser session, a model API, and a ChatGPT
Project are distinct integrations. A model API does not inherit project history.
Project-only memory currently has documented Work limitations; verify those
against the chosen account before selecting a background orchestration mechanism.
The initial bridge must support bounded request/reply even if unattended wakeup is
unavailable. Do not claim arbitrary remote control of existing ChatGPT turns.

Protocol references:
- https://learn.chatgpt.com/docs/app-server
- https://developers.openai.com/plugins/build/mcp-server

## Deployment

Start host-native: Python, the installed Codex CLI and one private state directory.
This avoids additional services and exposes actual host capabilities clearly.

A future container can package the controller/UI with persistent local SQLite
storage. Desktop, browser and repository execution stays in an authenticated host
runner. Do not make container deployment depend on mounting all of HOME or the
Docker socket. The optional X11 desktop adapter uses a role-bound five-minute lease for one
monitor. Frames stay in memory. A requested pointer operation checks a fresh
frame, the pinned application and its current bounds. Closing the controller,
changing the role permission, or stopping the session revokes the grant. SQLite
records the frame digest, action and native turn receipt.

A container alone is not a portable desktop-control solution. A container recipe
will ship after controller/host separation is implemented and tested.

## Development using the interface

Freeze a stable release and its acceptance criteria. Create a candidate Git
worktree with separate runtime state and bounded work orders. The stable controller
coordinates improvement; candidate code cannot replace that controller or alter
its ledger. Independent checks evaluate tests and change evidence. Promotion is a
separate recorded operation with migration/rollback verification and an explicit
release policy. Never recursively clone credentials, runtime databases or live
profiles into the candidate. A version label is not evidence of release readiness.
