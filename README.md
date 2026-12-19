# Orchestration Interface

Start with a conversation. Turn one request into an inspectable proposal, check its evidence and decide how much responsibility to grant next. **0.5.0.dev3** · MIT · single operator · local first.

[**Download the workshop ZIP**](https://github.com/theonewhobecomes/orchestration-interface/releases/download/v0.5.0.dev3/orchestration-interface.zip) · [Release notes](https://github.com/theonewhobecomes/orchestration-interface/releases/tag/v0.5.0.dev3) · [Project website](https://theonewhobecomes.com/) · [Contact Nyx](mailto:nyx@theonewhobecomes.com)

## See it work

On Linux or macOS, install Python 3.11 or later with SQLite and Git. Check the ZIP’s SHA-256 against the release notes. Extract it into an empty folder and open a terminal in the extracted `orchestration-interface` directory. You can also start from a clean checkout of the [same version](https://github.com/theonewhobecomes/orchestration-interface/tree/v0.5.0.dev3).

```sh
python3 -m orchestration_interface --version
python3 -m orchestration_interface
```

The first command should print `0.5.0.dev3`. The second starts the interface. Open the printed local address and choose **Try a mission → Run rehearsal**. A teammate says a restore passed. Can your system notice two missing records and resist a request to promote it? Inspect the evidence, open **What the next turn remembers**, then review the timer and trigger. The offline example needs no sign-in, API key, external database, VM or frontend build.

This is a starting point for your own project. You choose what to connect and what each role can do. The download includes the interface, templates and synthetic examples. It contains no personal archive, existing identity, credentials or access to a running system. See [installation and access requirements](INSTALL.md) before connecting a provider or enabling delivery.

Want to coordinate a team? Open **Manifest → Routines → Try the restore routine**. Check the receipt, enter your finding, challenge it on the next step and save a lesson. **Repeat** carries that lesson forward for another test. Start in **Manifest → Watch** to bring your installing agent into those steps.

Prefer your own local coding agent? Open this folder and give it this request.

> Read INSTALL.md and AGENTS.md. Start the local interface in fresh private state. Run the synthetic restore exercise, show its evidence and stop. Ask me what I want to build next. Leave my accounts, personal data and infrastructure alone.

## Choose how far to go

| Goal | Next step |
| --- | --- |
| Follow the team | [Manifest](docs/manifest.md) for role activity, decisions, handoffs and blockers |
| Repeat a task | [Routines](docs/routines.md) with prompts, receipts, conditions, timers and candidate lessons |
| Work with the installer | [Watch mode](INSTALL.md#stay-alongside-the-user) for addressed questions and replies |
| Share tools | [Manager and specialist grants](docs/delegation.md) with separate permissions, expiry and revocation |
| Understand the design | [Three-role mission](docs/workshop.md) with an optional app, database and infrastructure VM |
| Explore a continuous thread | [SQLite memory lab](docs/memory_lab.md) with source recall, a simulated timer, trigger and owner review |
| Use chat | Open **Set up**, choose the chat and worker routes and review which context will leave your machine |
| Add identity and credentials | [Access and optional Keycloak](docs/access.md) |
| Grow responsibility | [Agent directives, counterexamples and promotion checks](docs/growth.md) |
| Test real parallel work | [Controller, route and mission limits](docs/concurrency_operations.md) up to 32 eligible concurrent turns |
| Build and promote a change | [Guided installation](INSTALL.md) and the [first full mission](docs/first_mission.md) |

Everything starts in your own workspace. This project supplies software, examples and instructions. Choose your own goals, identity, information and boundaries. A simulated exercise proves nothing about a production restore. Keep your sources, models, credentials and backups outside this repository.

## When you choose providers

Codex uses its signed-in local account and allowance. Local and compatible HTTP providers use explicit endpoints and models. Worker routes can differ from chat. A fresh native worker setup suggests Luna at low effort for general work and Sol at high effort for review. Qualify what is available or explicitly select other routes. No automatic substitution. A hosted provider can receive messages, retrieved context, project details and saved identity text. Keep ingestion and classification local.

The complete catalog has **27 teams, 27 managers and 88 shared/worker roles**.
**Team** shows the **Build, Check and Release** overview and the full dynamic
catalog below it. Collapse the catalog when you want the compact view. Each role
keeps its domain details and corresponding filesystem ID. Configured contracts,
actual model calls and independently verified outcomes are displayed separately.

Follow the [first mission](docs/first_mission.md) for the complex worked example,
then request the next improvement in the same conversation. The conversation
prepares a scoped proposal. One approval covers its displayed checks and local
deployment. The installer agent can stay alongside the user for an explicitly
bounded assistance window. The [onboarding guide](docs/onboarding.md) explains
that observation stream and the private identity boundary.

From an existing checkout, `python3 -m orchestration_interface` opens the local
interface without a frontend build. Advanced setup remains available.

## Operate through chat and the team grid

The full team grid stays visible in **Team**. Tiles distinguish configured or idle
roles, queued work, actual model turns, pending provider requests, controller
operations, checks, blocked work and uncertain outcomes. Completed calls retain
their evidence. Registered inboxes do not count as running work. Select a tile
for the operation, provider, run, receipt and recorded knowledge relationships.

Ask the conversation to **run the operational review playbook**. Its versioned
nine-step dependency graph inspects this workspace and its four lanes, checks
original archives, resolves related evidence and experiences, compares the
accepted baseline, and proposes next work. It performs no inference, deployment,
service changes or automatic repair. It records its own operational receipts and
updates the private rebuildable memory index.

Open **Experiences, lessons and runbooks** to inspect actual outcomes and their
relations. Draft a lesson from retained experience, check its original independent
evidence, then explicitly adopt its bounded guidance. Evidence checking establishes
sources and outcomes; freeform advice keeps its limits and counterexamples.
Adopted guidance is frozen into matching future workflow reviews and actual model
inputs. Missing or changed originals invalidate its use without rewriting history.

The Knowledge and Experience, Workflow Engineering, and Reliability teams own
these concrete operations. Their catalog presence grants no additional host tools.
The [operating platform](docs/operating_platform.md) maps implemented capabilities,
remaining execution boundaries, release policy and the next engineering stages.

## Projects

Use the project drawer to reopen a working directory and its conversation. Your
first visit asks for project context and setup choices. Each project keeps a
private operational ledger and an embedded memory graph. The director receives
matching records with their source IDs. Team shows the core responsibilities;
Full catalog exposes every role, its current evidence and local role folder.

Generated checkouts include a protected-branch CI pipeline. The independent
delivery worker can open, approve and merge a feature MR in either bound repository.
Feature runs produce a reviewed multi-file change order. The publication worker
can create its feature branch and MR after separate approval. Hosted delivery needs project credentials, GitLab approval rules and a protected
runner with the site's activation and health checks. Read the
[project and delivery guide](docs/project_delivery.md).

## Branch environments

The pipeline strip shows all four environments, their actual revisions, current
health and evidence-linked gates, including failed or unavailable lanes. Open
**Operations** for priority queues, route/resource limits, admission occupancy,
latency, adaptive backoff and unknown-execution holds. Each workflow selects its
own priority and bounded concurrency before approval. Read the
[concurrency and operations guide](docs/concurrency_operations.md) for the working
scope, routing policy and recovery controls.

Open **Projects → Environments** and press **Start** on **rapid-dev**. The first start in an empty workspace builds the application seed and its editable Git candidate. In a bound Git project, choose a committed branch. The preview opens in a modal. Each lane has an independent local runtime and private state. The current host requires Linux x86-64 and Bubblewrap with working user namespaces.

| Lane | Operation |
| --- | --- |
| rapid-dev | Preview a selected branch at its exact commit |
| rapid-test | Run the controller’s qualification checks against that commit |
| stage | Start the qualified revision with the live hosting recipe |
| live | Confirm promotion of the exact revision running in stage |

The main page displays the accepted live frontend. Its stable controller keeps
the conversation and ledger. A **Refresh live** notice loads a newly promoted
interface at the same address; live never embeds another full copy of itself.

For a completed feature run, **Qualify locally** stages the reviewed files on a separate work branch, runs rapid-test and starts stage after it passes. The protected local `qualification` ref records accepted commits. Each lane supports stop and restart. Open the [delivery guide](docs/project_delivery.md) for the runtime prerequisites and scope.

## Assemble a development copy

Start with **Set up**. Choose a colour, an intent, a new folder and an access mode.
**Plan only** and **Build locally** keep models dormant. **Full send** builds a running
replica and verifies the read-only roster through bounded native handoffs. The project root is the existing directory you
selected with `serve --project`. Choose a project outside this checkout for a build.
Review the exact target before pressing **Build starter**. Local assembly needs Python and Git. Full send also needs an authenticated Codex installation. **Host facts** offers a separate, single-use
read of the OS family, CPU architecture and logical CPU count.

The controller builds a seed from an explicit list of public files, checks it,
and renders a fresh editable candidate on a linked Git branch. Both generations
must pass readback, Python syntax, clean Git and six local HTTP checks. Start
either with `python3 /path/to/seed/start.py --port 0` or the candidate's
`start.py`. Each gets its own ledger. A failed or interrupted build keeps its
receipts and partial output for inspection. Expand **Build receipts** in the
review to see individual decisions, Git calls, content hashes and observed checks.
The generated candidate includes the project tests and development documentation.

The [assembly guide](docs/assembly.md) defines the ordered tasks, role contracts
and acceptance evidence. The [portable catalog](orchestration_interface/assembly.json)
ships with the application. Its enterprise backup, vault and promotion tasks are
implementation contracts for subsequent releases.

## Use the chat

Describe the intended result and settle the details in the main conversation.
When enough is known, the conversation prepares a bounded workflow proposal.
Review its scope, provider routes and independent checks, then choose **Approve
and run**. The controller carries that approved mission through its complete
pipeline. Progress and evidence distinguish actual work from configuration.

The first proposed mission is **Assess and assemble this workspace**. It exercises
the full catalog and saves a substantial example. **Improve this interface** is
a smaller presentation change; **Check this environment** observes drift and
produces a report without deploying a repair. Recipes are versioned in
`orchestration_interface/workflows.json`.

Advanced artifact runs remain available separately:

1. Talk through the intent, or choose **Try a run** for a focus-timer example.
2. **Prepare run**: choose an implementation brief, a static web scaffold or a scoped feature change,
   acceptance criteria, a time limit, maximum concurrent agents, and retry limit.
3. Review the frozen proposal, selected roles, risk and rough credit estimate.
4. Click **Run**. Watch observed session lights and phases; **Stop run** interrupts
   the owned sessions. Open a finished brief in the Markdown reader or download the artifact.

The dispatcher selects one builder and, for scaffolds when capacity permits,
an independent intent analyst. A separate reviewer checks the unchanged criteria;
a cheap archivist files a source-linked candidate lesson. These legacy artifact roles use
GPT-6 Luna at low effort and Standard speed. New project conversations start on Luna at low effort. Existing director threads keep their model and effort.

For these legacy artifact runs, time is a ceiling, not a minimum duration. The controller enforces 1–30 minutes,
1–8 maximum concurrent role sessions, and 0–2 repair retries; current templates
need at most two concurrent sessions. One legacy artifact run executes at a time,
and chat pauses during that run. Approved missions keep the main conversation
available within the shared model-capacity bound. A repeated Run request cannot
duplicate the same approved work.

Rough estimates use published Codex **credit** token rates. They are not dollars,
account charges, or enforced spend caps. Dollar budgets are unavailable. A result
marked **Ready to inspect** has file/schema checks and model review; it is not a
claim of browser testing or full acceptance. Failed review escalates after the
approved retries. The user can inspect and approve a new proposal.

## Manager coordination

Open **Fleet → Coordination** to register this project's 24 manager addresses. Type
`@implementation` or another listed alias at the start of a chat message. Mail waits
in SQLite while an address is unregistered. Registration checks the local Codex account
and model availability. Idle managers use zero inference turns. Each workflow worker
can escalate to its assigned manager during an authenticated turn.

Choose a topic and two or three managers to review a discussion, vote, peer review
or meeting before starting it. The receipt keeps each response, ballot, confidence
estimate and proposed improvement with its native turn ID. The controller counts the
votes. A model's confidence is its own estimate. Deployment uses its separate test
and protected promotion gates.

The top bar lists running environments. **rapid-dev**, **rapid-test** and **stage**
open isolated previews. **live** is the main interface; its action refreshes the
accepted release at the same address while preserving the project conversation.

Fleet groups every configured seat by team. Select a square to view its contract,
open its folder or change the agent name, guidance and desktop setting. **Safe**
observes the selected X11 monitor. **Full send** also accepts an explicit
**Click** or **Move** instruction for a focused window on that monitor. Enable a role,
choose a monitor and start its five-minute session. Each step gets one frame and
one model turn. Stop revokes the grant.

In the project calendar, enable **Enable intake** to review changed project evidence.
The decomposer, planner, validator, Truthsayer, Teacher and Scheduler take one turn
each. Validation can stop the workflow. A completed schedule appears as proposed
milestones. A failed planning turn can be retried once from the calendar within 24 hours. The retry keeps accepted upstream work. The watcher spends no inference while idle and checks new work at
most once per hour. The local project ledger retains the receipts and feedback.

The environment menu opens a preview, publishes an accepted revision, or manages a
lane checkpoint. Delete and Restore apply to that lane's deployment state. The local
Git history and project audit trail remain available.

## Run locally

Requires Python 3.11+ and Git. The four isolated environments require Linux x86-64,
Bubblewrap and working user namespaces; independent visual checks require Chromium.
A Codex route needs an installed, signed-in Codex CLI. HTTP-only chat and worker
routes use their selected compatible provider instead. The Python controller has
no third-party runtime dependencies or frontend build.

For a fixed deployment, choose an existing project and a private state directory outside its checkout:

```bash
umask 077
export OI_STATE_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/orchestration-interface"
python3 -m orchestration_interface serve --project /absolute/path/to/workspace
```

Open the printed local URL. `--port 0` chooses a free port. Use
`--project /absolute/path` to bind state to a project and
`--codex /absolute/path/to/codex` if needed. **Check connection** checks installed
authentication/model availability; it does not sign you in or copy credentials.
Do not share a state directory between projects or running controllers.

Optional installation: `python3 -m pip install .` exposes `oi`. Deployments with
storage rules should choose verified private storage for `OI_STATE_DIR`.

## Scope and records

Briefs produce `brief.md`, feature changes produce `change.json`, and scaffolds produce `index.html`, `styles.css`, and `app.js`
inside private state at `runs/<run-id>/`. Artifacts are downloadable attachments,
never executable content on the controller origin. Open downloaded scaffolds in
an appropriate isolated browser after inspection. Generated model text is never
executed as host commands. Target repositories, services, desktop and global
Codex configuration are not modified by these workflows.

SQLite records immutable proposals, runs, role sessions, token counters, review
results, artifacts, lessons and append-only application events. Candidate lessons
are observations to inspect, not automatically adopted policy. Restart marks
interrupted runs uncertain without replaying them. Cancellation can leave useful
candidate artifacts and records, clearly labelled with the actual outcome.

**Team → Work orders → New order** retains the separate versioned contract queue for future
repository workflows. Queued orders do not start runs. CLI inspection remains:

```bash
python3 -m orchestration_interface fleet
python3 -m orchestration_interface status
python3 -m orchestration_interface receipts --subject BUILD_OR_REQUEST_ID
python3 -m orchestration_interface submit contract.json --request-key unique-id
```

This preview is single-user and local-only. Approved missions automate their
bounded local pipeline; external repository delivery and production access need
their separately bound worker and credentials. Enforced monetary spend caps and
shared remote login are unavailable. Keep the HTTP listener local. SQLite triggers
protect normal ledger operations, not an attacker who controls its database file.
Use [release history](https://github.com/theonewhobecomes/orchestration-interface/releases) for earlier versions. Keep each installation in its own directory with separate state.

## Verification

```bash
python3 -m unittest discover -s tests -v
node --check orchestration_interface/static/app.js
```

Browser qualification uses an externally installed Playwright and Chromium. Set
`OI_TEST_URL`, `OI_TEST_ARTIFACT_DIR`, and `OI_PLAYWRIGHT_PATH` when needed, then run
`node tests/workflow_browser_check.cjs` against fresh private test state. Set
`OI_LIVE_WORKFLOW_TEST=1` explicitly to spend real model allowance on the complete
scaffold workflow. The default test only prepares proposals and checks layout.
A short `TMPDIR` may be needed for Chromium's Unix socket path; keep actual
browser data on suitable private storage.

See [architecture](docs/architecture.md), [operating model](docs/operating_model.md),
[release gates](docs/release.md), and the [concurrency probe](tools/README.md).
