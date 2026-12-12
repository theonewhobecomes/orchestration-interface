# One conversation, bounded execution

Design contract for the broader operating environment. The current preview ships
two bounded artifact workflows; other capabilities here remain proposed. See
README.md for the implemented boundary.

## Keep the product small

Use one conversation, contextual Set up / Start / Stop actions, and an optional
Details view. A compact activity chain represents observed session states, with
accessible labels and reduced-motion support. Put graphs, traces, role definitions
and detailed metrics behind Details. Onboarding tailors installation configuration;
it does not require rewriting the running UI for each machine.

## Separate roles, sessions, models and workflows

A role is a versioned responsibility and capability contract. A session is an
execution context scoped to a project and work order. Model and reasoning effort
are selected for an assignment. Reuse a session only when its project, access and
context are compatible. Product self-development and target-repository work use
separate sessions and worktrees.

Organize teams by domain: frontend, backend, data, DevOps, desktop automation,
environment assessment, independent verification, incidents, documentation and
standards. Decomposition, recomposition, stabilization and review are reusable
workflows across these domains. Catalog size does not determine active session count.

The dispatcher first checks scope, capabilities, permissions, resource conflicts,
project identity and available capacity in ordinary code. Use a small model when
interpreting intent requires judgment. Select stronger executors or reviewers when
complexity, uncertainty or consequences justify them. Reasoning effort is not a
guaranteed price or quality tier. Never silently substitute unavailable models.

Example mixed team, subject to provider availability:

| Assignment | Model | Effort |
| --- | --- | --- |
| Lead | GPT-6.1 Sol | medium |
| Architecture/escalation | GPT-6 Astra | high |
| Implementation | GPT-6.1 Sol | xhigh |
| Independent checking | GPT-6.1 Sol | high |

The local director has no subagents. An explicit team job selects its needed roles within an approved maximum;
repeated messages and retries cannot expand that maximum. A bounded solo action is a
distinct mode. Specialists cannot delegate. Independence comes from assignment
and evidence rules, not merely choosing a different model.

## Role and tool indexes

Proposed source layout:

```text
AGENTS.md
teams/index.json
teams/frontend/AGENTS.md
teams/frontend/implementer/AGENTS.md
teams/frontend/reviewer/AGENTS.md
teams/frontend/investigator/AGENTS.md
teams/backend/...
teams/devops/...
tools/index.json
workflows/onboarding.json
workflows/environment_assessment.json
workflows/scoped_change.json
workflows/incident_response.json
workflows/self_improvement.json
```

Each role defines purpose, responsibilities, required capabilities, allowed tools,
environment, inputs/outputs, procedures, budgets, escalation and cleanup. Keep
shared policy in one source. Private installation overlays stay outside Git.

Folders do not automatically register native Codex agents or enforce access. A role
loader must resolve and validate the hierarchy, then explicitly inject the selected
instructions for the target session. Generate native `.codex/agents/*.toml` files
when needed, with name, description, developer_instructions, model and effort.
Target-repository guidance and higher-priority policies still apply.

The tool index defines typed controller operations with schemas, actor authority,
idempotency, state preconditions and evidence requirements. Proposed chat aliases
include /goal, /plan, /assign, /checkpoint, /review, /replan, /escalate and /stop.
They are product commands, not a claim that sending these strings through App
Server invokes native Codex methods. Agents call the underlying structured tools.

## Bounded progression

Typical progression: intake -> observe -> plan -> ready -> execute -> verify ->
review -> complete. Blocked work and failed reviews create explicit bounded
revision loops. Each stage has entry conditions, allowed actions, exit evidence,
time/turn/tool budgets and escalation conditions.

Environment assessment produces observations and a proposed stabilization plan;
finding a problem does not grant authority to modify the machine. Decomposition
creates individually scoped tasks and an acyclic dependency graph. Recomposition
checks the integrated result against the original objective. Acceptance criteria
cannot be silently weakened to pass a review. Self- and peer-evaluations are reports;
acceptance is a separate decision based on evidence and authority.

## Memory and graph

Start with SQLite relations and full-text search. Represent projects, contracts,
tasks, runs, artifacts, findings, decisions and lessons with stable IDs. Relations
include depends_on, produces, supported_by, resolves and derived_from. Render the
node graph on demand from these records. No separate graph or vector service is
needed initially; add embeddings only when retrieval tests demonstrate a need.

Distinguish observations, proposals and verified lessons. Record source, timestamp,
project scope, relevant code/config version and validity state. Preserve superseded
or contradictory evidence. Workers cannot silently promote opinions into global
policy. Retrieve a small evidence-linked bundle for the current contract. Keep
private-memory export, deletion and retention separate from public role templates.

## Concurrency and desktop control

Track roles, open sessions, active turns and active tools separately. Native Codex
has a spawned-thread cap per parent; the controller also needs global work and
resource limits. Increase concurrency only after bounded load and workload tests. Forty configured team identities do not establish forty
simultaneous sessions. Account quotas are shared across sessions.

Native children inherit parent permissions and provider/MCP settings. A role file
cannot create a stronger sandbox. Use separate root sessions or host-enforced
capability boundaries when different access is required.

Four screen tiles do not isolate mouse or keyboard focus. A shared physical desktop
needs an exclusive input lease. True parallel input requires isolated desktops or
suitably isolated application automation contexts. Record owned windows, target
display/application, temporary files, worktree and cleanup actions per assignment.
Close only owned resources; preserve evidence and unrelated user work. Independent
script and repository jobs may run concurrently within their resource scopes.

## Onboarding

Collect workspace, protected paths, intended tasks, desktop permission, autonomy
level and resource budget in a short conversation. Offer explicit access profiles:

- Protected machine: selected readable sources and a designated writable workspace;
  protected data unreadable, network destinations separately controlled.
- Project development: writable target repository/worktree with scoped tools and
  checks; unrelated host state remains outside the grant.
- Disposable sandbox: broad authority inside verified isolation; host files,
  credentials and desktop are not implicitly included.

Read-only access still permits reading data. Network egress is a separate control.
The host runner must enforce these distinctions, not just a prompt or mode label.

Use the official Codex browser/device authorization flow; the user completes
sign-in and MFA. Reuse existing local authentication when appropriate. Codex login
does not itself embed a ChatGPT Project or grant programmable website conversation
access. Qualify the ChatGPT integration independently without copying credentials.

Generate a private installation manifest and effective role policies, run read-only
capability checks, then show a concise environment assessment. Demonstrate a small
real task in an explicitly selected scratch area: task, result, independent check,
cleanup receipt. Host service or permission changes require a matching grant and
work contract. Recheck environmental drift before later execution.

## Metrics

Default to active work, items needing the user, and quota remaining when available.
Use provider window labels and reset times. Credits and percentage quota are distinct;
do not invent units or combine ChatGPT and Codex balances. Missing telemetry is
unknown, not zero. Detailed tokens, latency, retries and evaluations stay in Details.

## Next deliverable

Implement the role loader, typed tool catalog and workflow engine without adding
dashboard panels. Prove one domain team end to end, including variable team size,
independent acceptance evidence and cleanup. Expand coverage and concurrency
from that evidence. The public interface remains one simple chat.

References:
- [Custom agents and concurrency](https://learn.chatgpt.com/docs/agent-configuration/subagents)
- [Authentication, models and usage](https://learn.chatgpt.com/docs/app-server)
- [Configuration and permissions](https://learn.chatgpt.com/docs/config-file/config-reference)

These describe platform mechanisms, not qualification of unimplemented adapters
or a guaranteed account-wide session maximum.
