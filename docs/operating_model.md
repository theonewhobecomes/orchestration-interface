# One conversation, bounded execution

Operating contract for the broader environment. The shipped mission recipes
exercise bounded environment assessment, full-catalog operating-contract assembly,
independent checking and local deployment. The artifact workflows remain available
for narrower work. The [first mission](first_mission.md) states the required proof;
other domain capabilities require their own actual tools and qualification.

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

Choose and qualify exact provider/model routes for the installation before
approval. Main chat has its own provider selection; worker routes can select
specific roles or teams, with one default route for the remaining assignments.
For example, a qualified local route can serve a selected domain while a separate
qualified route serves independent review. This describes supported routing, not
a model recommendation or proof that either route can complete the whole mission.
Compare routes on the same bounded task and freeze the selected configuration,
including any supported reasoning effort, in the proposal.

The local director has no subagents. An explicit team job selects its needed roles within an approved maximum;
repeated messages and retries cannot expand that maximum. A bounded solo action is a
distinct mode. Specialists cannot delegate. Independence comes from assignment
and evidence rules, not merely choosing a different model.

## Role and tool indexes

The generated public package exposes these catalog and workflow sources:

```text
AGENTS.md
orchestration_interface/assembly.json
orchestration_interface/fleet.json
orchestration_interface/workflows.json
agents/frontend.implementer/AGENTS.md
agents/frontend.verifier/AGENTS.md
managers/manager.frontend/AGENTS.md
teams/README.md
teams/index.json
teams/SHARED_POLICY.md
teams/frontend/AGENTS.md
teams/shared/AGENTS.md
```

Public domain pages link to the corresponding `agents/` and `managers/` contracts.
After a team plan is accepted, `organization.materialize` writes effective
installation contracts under the private state directory:

```text
teams/README.md
teams/index.json
teams/SHARED_POLICY.md
teams/frontend/AGENTS.md
teams/frontend/manager.frontend/AGENTS.md
teams/frontend/frontend.investigator/AGENTS.md
teams/frontend/frontend.implementer/AGENTS.md
teams/frontend/frontend.verifier/AGENTS.md
teams/shared/owner/AGENTS.md
teams/shared/assessor/AGENTS.md
```

Each accepted contract records responsibility, inputs, outputs, procedure, bounds,
independent checker, escalation and evidence. Its file identifies the source
mission. The shared policy and the current controller grant still govern its use.
Private observations and accepted contracts stay outside the public template and
Git. Stable catalog IDs appear in both the private `teams/index.json` and the Team
drawer. Build, Check and Release are visible by default; Full catalog exposes the
remaining domains. A bounded workflow selects the actual assignments.

Folders do not automatically register native Codex agents or enforce access. A role
loader must resolve and validate the hierarchy, then explicitly inject the selected
instructions for the target session. Generate native `.codex/agents/*.toml` files
when needed, with name, description, developer_instructions, model and effort.
Target-repository guidance and higher-priority policies still apply.

`orchestration_interface/workflows.json` declares the three shipped recipes:
`assemble_environment`, `interface_change` and `environment_check`. `missions.py`
admits their supported handlers, ordered operations and write scopes. Its review,
refine, start and stop APIs enforce the proposal lifecycle. Assessment uses
`assessment.py`; contract review uses `contract_review.py`; local lane operations
use `Projects.environment_action`. These controller operations require their
recorded authority, state preconditions and evidence. Adding a recipe name or
chat alias does not implement another tool or authorize a native agent action.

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

## Qualification boundary

Every shipped workflow must identify which observations were supplied, which
roles actually ran, which operations the controller performed and which acceptance
checks have independent evidence. The all-role assembly mission is a reusable
complex example, not a substitute for tool qualification in every domain. Expand
coverage and concurrency from recorded evidence. The public interface remains one
conversation with a scoped proposal and compact progress.

References:
- [Custom agents and concurrency](https://learn.chatgpt.com/docs/agent-configuration/subagents)
- [Authentication, models and usage](https://learn.chatgpt.com/docs/app-server)
- [Configuration and permissions](https://learn.chatgpt.com/docs/config-file/config-reference)

These describe platform mechanisms, not qualification of unimplemented adapters
or a guaranteed account-wide session maximum.
