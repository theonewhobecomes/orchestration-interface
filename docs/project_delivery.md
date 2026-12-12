# Project continuity and delivery

Each project browser entry identifies a canonical directory. Tabs use stable URLs.
The first entry reuses the installation ledger and its existing Codex conversation.
Additional entries have separate private ledgers, native thread IDs, project context,
proposals and build receipts. Registering the same directory reopens its entry.
The setup interview collects the brief, appearance, intent, access and output folder.
Only an approved build writes the two development checkouts. Its local terminal
condition is two verified builds. Delivery has a separate terminal condition.

The operational database is SQLite. A second embedded SQLite database projects
a graph of attributed messages, replies, proposals, runs, receipts and candidate
lessons. The director retrieves bounded source-linked excerpts at turn time with
the current project path and brief. SQLite transactions checkpoint indexing.
Recreating the graph from the ledger preserves the source of record. Matching
uses words in the question. Each sync takes up to 2,000 new rows per input table.
The implementation needs Python 3.11+, Git and a POSIX host for local assembly.
Database services, containers, GPUs and an external embedding provider are optional.
Project state stays on private local storage. Deployments have separate credentials.

## The work loop

| Phase | Owner | Input and output |
| --- | --- | --- |
| Intake | Director and intent analyst | Brief, bound project, objective and acceptance checks |
| Decompose | Dependency mapper and contract author | Scoped change, dependencies, time limit, concurrency and repair budget |
| Build | Component builder | Use a bounded artifact workflow or an approved feature branch. First implementation and review can use Luna. |
| Check | Acceptance checker | Compare evidence with the frozen criteria. The existing artifact runner repairs within budget, then escalates. |
| Open | Integration builder | Submit the existing feature branch for the bound GitLab project |
| Approve | Independent reviewer | Inspect the diff, successful MR pipeline and exact SHA. Record the reviewer identity. |
| Merge | Release assembler | Recheck protection, current provider approvals, mergeability and SHA |
| Deploy | Protected runner | Activate the merged revision, run the site's health contract and roll back on failure |
| Finish | Archivist | Record the deployed revision and deployment ID. The delivery workflow ends at five verified gates. |

Use **Fleet → Team directory** to inspect team assignments, responsibilities and
independent checks. The catalog defines ten teams and 37 roles. The director
does not launch them all. The artifact runner selects builder, optional intent
analyst, reviewer and archivist. A feature run supplies a structured multi-file change order. Existing feature
branches can also enter the delivery workflow. Model text alone carries no provider authority.

## Install the delivery lane

Every generated seed and candidate contains the same versioned GitLab pipeline.
For the system and target replica, publish each to its own selected GitLab project.
For an existing application, review and adapt its test and activation contracts
through its existing MR procedure before enabling this pipeline.

1. In **Set up → GitLab delivery**, bind the system and target app independently
   to an HTTPS origin, numeric project ID and default branch. Worker state must
   be the private ledger directory of the selected browser project.
2. Install the package on the trusted delivery host. Supply project-scoped tokens
   only to the individual worker invocation. The environment variable is
   `OI_<LANE>_<ACTION>_TOKEN`, e.g. `OI_TARGET_APPROVE_TOKEN`. Give `protect`
   a project maintainer, `open` a developer, `approve` a designated independent
   reviewer and `merge` an authorized merger. Status needs read access. Configure
   GitLab's approval rules, eligible reviewers and required independent review on
   each project. Keep tokens out of chat, repository files and untrusted MR jobs.
3. Run `oi-delivery --state-dir "$STATE" --lane target protect` once during the
   authorized setup. It admits existing compatible rules or creates a protected
   branch rule, requires a successful pipeline, enables stale approval resets,
   disables author/committer approvals and reviewer overrides, then reads settings back.
   Approval decisions require a GitLab installation that exposes these APIs and
   an applicable required approval rule. An
   existing permissive push rule requires separate owner reconciliation.
4. Attach an isolated test runner and a protected deployment runner tagged
   `oi-protected-deploy` to each project. Restrict the production environment
   and protected runner to authorized refs/projects. Review changes to CI config
   and deployment dependencies with your release owners.
5. Install the trusted `oi-deploy` executable at `/usr/local/bin/oi-deploy` on
   that runner. Its admin-controlled `/etc/orchestration-interface/deploy.json`
   maps `projects.<numeric-id>` to `branch`, an owner-private `state` directory and
   absolute executable paths `activate`, `health`, `rollback` outside the checkout.
   Each hook receives `OI_SHA`, `OI_PREVIOUS_SHA`, `OI_PROJECT_ID`, `OI_CHECKOUT`
   and `OI_STATE_DIR`. Hooks must finish within 180 seconds. Activation installs
   the stated SHA. Health must verify the running revision. Rollback restores and
   verifies the prior revision or the initial undeployed state. Bind project
   runners and their OS accounts independently so jobs cannot replace the policy
   file, trusted executable or another project's deployment state.

Choose **Prepare run → Feature change** to freeze the base commit, specific file
paths and acceptance checks. The controller reads only those Git blobs after
approval. Luna fills a text change template, a separate reviewer checks it and
the controller saves `change.json`. Expand **Prepare for GitLab** on the completed
run and select the bound lane. This records the artifact digest and source run.

The same template can be supplied through the CLI. Its fields are `title`,
`base_sha`, `acceptance`, and `files`. Each file has `path`, `action` (create or
update) and complete UTF-8 `content`. Inspect the actual change and its file
hashes before a separate publication approval.

```bash
oi-delivery --state-dir "$STATE" --lane target prepare change.json
oi-delivery --state-dir "$STATE" --lane target publish "$ORDER_ID"
```

Publication uses the publish worker's project-scoped developer token. It creates
one fresh feature branch from the frozen protected head, commits the approved
files and opens the MR with its acceptance checks. A changed base, an existing
branch or an uncertain submission holds further publication for reconciliation.
The control and target lanes have independent bindings. An already-pushed
feature branch can use `open` directly. With the MR IID and independently
reviewed SHA:

```bash
oi-delivery --state-dir "$STATE" --lane target open --source "$FEATURE" --title "$TITLE"
oi-delivery --state-dir "$STATE" --lane target approve --iid "$IID" --sha "$SHA"
oi-delivery --state-dir "$STATE" --lane target merge --iid "$IID" --sha "$SHA"
oi-delivery --state-dir "$STATE" --lane target status --iid "$IID" --sha "$SHA"
```

Use `--lane system` for the controller project. The provider adapter supports
same-project MRs with detached MR pipelines at the source SHA. Merge trains,
forks and merged-results pipelines need their own evidence mapping. A green
protected push triggers deployment. An unconfirmed network write requires
readback. An interrupted activation is held for reconciliation. Status reports
completion only after an independent recorded approval, a green MR pipeline,
a merged revision and a successful production deployment for that revision.
A machine with local-only access can finish local setup while remote gates remain unverified.

Provider contracts are documented in the [GitLab approval API](https://docs.gitlab.com/api/merge_request_approvals/),
[protected branches API](https://docs.gitlab.com/api/protected_branches/) and
[merge requests API](https://docs.gitlab.com/api/merge_requests/).

## Full send on a development machine

Choose **Full send** during setup and review the folder, projected credits, role
count and escalation allowance. Approval starts a single bounded sequence.

1. The controller records the OS family, CPU architecture and logical CPU count.
   It requests current Codex account limits. Each worker receives the three facts
   and its role contract.
2. The controller builds the seed and candidate. Both contain
   `agents/<role-id>/AGENTS.md` for every role. The generated candidate starts on
   loopback with its own private ledger. **Open replica** opens that instance.
3. The controller checks the owner's consent receipt, the deterministic assessor
   and the director's provider connection. It then dispatches 34 native role
   turns. Each team receives a handoff from the preceding wave. Responses must
   return the role, a fresh nonce, the predecessor and the next handoff. Each
   accepted response and its usage are recorded. All filesystem and provider
   actions in setup belong to the local controller.
4. Luna runs at low effort, one team at a time, with at most four role sessions.
   The plan permits one Sol escalation for an invalid generated reply. Its time
   limit is ten minutes. Once 600,000 total tokens are observed the dispatcher
   stops issuing work. In-flight turns can add usage. The **Stop** control
   interrupts owned sessions. The replica stays available while its controller
   is running. Its standalone launcher is `python3 /path/to/candidate/start.py`.

The fleet board checks each role's contract on disk. Green means connected and
valid, blue means idle and valid, yellow means a review is needed, and red means
execution failed. Select a square to see its evidence or open its folder.
A verified handoff returns to blue when its session closes.

Usage remaining is the lowest reported remaining percentage across the primary
Codex quota windows. The credit balance comes directly from the account.
The breakdown uses observed token counters and published Standard rates to
estimate project usage. An unavailable counter or balance is shown as unknown.


## Calendar and local release

Quick launch freezes the workspace, fixed environment inventory, resource limits, and a single permitted local improvement. After verification, the controller runs role-specific checks and indexes evidence in SQLite. The calendar role groups the proposals. Dates are recommendations until an execution receipt establishes a completed action. Reopening a calendar or calling its API never starts a model.

The first local release publishes a portable count of verified roles and findings in `docs/workspace-readiness.md`. The controller checks the one-file change against its seed commit, fast-forwards the generated candidate, and reads the committed bytes over its loopback endpoint. Hosted MR approval and production activation use the separately bound delivery lanes described above.

`GET /api/workspace/calendar?month=YYYY-MM`, `GET /api/workspace/findings`, and `GET /api/workspace/report` read the selected project's records. An MCP client can start `python3 -m orchestration_interface mcp --url http://127.0.0.1:PORT` from the checkout, using the launcher's printed port. For a registered project include its `/p/<id>` prefix. The stdio server exposes those read operations, manager availability and advisory decisions, and the environment board. An owner reviews and authorizes new analysis in the UI.

## Environment lifecycle

The environment manager binds one project source. A self-assembled project uses its verified candidate. In an empty workspace the first rapid-dev start materializes a seed and linked candidate under `environment-source/`. The manager resolves a local branch to a commit before hosting it. Active worktree edits become eligible after commit. A reviewed feature order creates `work/<run-id>` from its frozen base through a private Git index. The developer's checked-out branch stays available throughout.

A separate loopback origin hosts each preview. The hosting backend currently requires Linux x86-64, Python, Git and Bubblewrap with working unprivileged user namespaces. Its isolated network contains its own loopback. Provider credentials, the workstation home directory and the controller ledger stay on the host. The browser accesses the candidate through a restricted local proxy. The host verifies the HTML, application state, calendar, local SQLite chat persistence and provider-action boundary. It also executes the controller’s pinned ledger and workflow-ledger regressions against the candidate. These checks run independently of the feature reviewer. The protected qualification ref lives in controller-private Git storage. Direct pushes are rejected and the controller requires evidence for the exact revision before promotion. Stage and live share a runtime recipe and use separate writable state.

The project API exposes `GET /api/environments`. Authenticated same-origin UI requests to `/api/environments/start`, `test`, `stop`, `change`, `promote`, `delete`, and `restore` perform the corresponding bounded actions. The MCP tool `workspace_environments` reads the board. Hosted GitLab publication and production deployment use their own configured delivery bindings.

The shipped GitLab CI definition also runs verification for a protected branch named `qualification`. The separate default-branch deploy job requires the protected runner and its site-owned activation policy.

A deployment checkpoint identifies one lane, its accepted commit, and its saved local
state. The owner confirms Delete with the lane name. Restore uses the checkpoint ID
and the current action version. Live also requires its typed name. Publishing a new
commit still goes through rapid-test and the protected qualification ref.

Project chat routes a leading manager alias to its durable inbox. Read a meeting's
discussion, ballots, peer ratings, and native turn receipts through
`GET /api/coordination?id=MEETING_ID`. The read-only MCP tool
`workspace_coordination` returns availability, queue counts, and advisory outcomes.
