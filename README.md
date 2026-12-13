# Orchestration Interface

A small, local-first Codex chat with bounded workflows. One page, a few buttons,
and a durable SQLite ledger. MIT licensed. **0.2 development preview.**

## Start with the workshop ZIP

[**Download the workshop ZIP ↓**](https://github.com/theonewhobecomes/orchestration-interface/releases/download/v0.2.0-dev-film-de03125a/orchestration-interface-0.2-dev-film-de03125a.zip)

Sign in with an account that has access to this private preview. Save the ZIP in a new project folder, open your coding agent there, and say:

> We just downloaded this ZIP. Let’s begin. Read the README, build the local development environment and show me the first working screen.

The local preview needs Python 3.11 or later and Git. Once the preview opens, try asking for a change in chat: “Show the next action and the most recent result side by side on desktop and stacked on my phone.” Review the proposal, test it in the development copy, then decide whether to merge it.

## Start from a clone

From a fresh checkout on Linux or macOS, run:

```sh
python3 -m orchestration_interface
```

Python 3.11+ and Git are sufficient for the local build. Sign in to the Codex CLI for the agent run. The launcher opens a loopback URL on an available port and gives this checkout its own private state and workspace. Enter an optional project name, choose **Review launch**, read the destination, analysis scope and credit estimate, then choose **Launch**. **Advanced** offers a local build without model turns.

The seed and candidate verify independently. The live candidate opens as soon as its cold-start checks pass. Role findings arrive on a separate clock. Open **Projects → Calendar** for dated proposals, responsible roles, evidence and the published readiness report. The controller records the final calendar agent's ordering. The default path authorizes one local readiness document in the generated candidate. Full findings and host details stay in the private project ledger.

## Projects

Use the project drawer to reopen a working directory and its conversation. Your
first visit asks for project context and setup choices. Each project keeps a
private operational ledger and an embedded memory graph. The director receives
matching records with their source IDs. Fleet shows one square per role. Select it for the team, current evidence and local role folder.

Generated checkouts include a protected-branch CI pipeline. The independent
delivery worker can open, approve and merge a feature MR in either bound repository.
Feature runs produce a reviewed multi-file change order. The publication worker
can create its feature branch and MR after separate approval. Hosted delivery needs project credentials, GitLab approval rules and a protected
runner with the site's activation and health checks. Read the
[project and delivery guide](docs/project_delivery.md).

## Branch environments

Open **Projects → Environments** and press **Start** on **rapid-dev**. The first start in an empty workspace builds the application seed and its editable Git candidate. In a bound Git project, choose a committed branch. The preview opens in a modal. Each lane has an independent local runtime and private state. The current host requires Linux x86-64 and Bubblewrap with working user namespaces.

| Lane | Operation |
| --- | --- |
| rapid-dev | Preview a selected branch at its exact commit |
| rapid-test | Run the controller’s qualification checks against that commit |
| stage | Start the qualified revision with the live hosting recipe |
| live | Confirm promotion of the exact revision running in stage |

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

1. Talk through the intent, or choose **Try a run** for a focus-timer example.
2. **Prepare run**: choose an implementation brief, a static web scaffold or a scoped feature change,
   acceptance criteria, a time limit, maximum concurrent agents, and retry limit.
3. Review the frozen proposal, selected roles, risk and rough credit estimate.
4. Click **Run**. Watch observed session lights and phases; **Stop run** interrupts
   the owned sessions. Open a finished brief in the Markdown reader or download the artifact.

The dispatcher selects one builder and, for scaffolds when capacity permits,
an independent intent analyst. A separate reviewer checks the unchanged criteria;
a cheap archivist files a source-linked candidate lesson. All workflow roles use
GPT-6 Luna at low effort and Standard speed. New project conversations start on Luna at low effort. Existing director threads keep their model and effort.

Time is a ceiling, not a minimum duration. The controller enforces 1–30 minutes,
1–8 maximum concurrent role sessions, and 0–2 repair retries; current templates
need at most two concurrent sessions. One workflow runs at a time, and chat pauses
during it. A repeated Run request cannot duplicate the same approved work.

Rough estimates use published Codex **credit** token rates. They are not dollars,
account charges, or enforced spend caps. Dollar budgets are unavailable. A result
marked **Ready to inspect** has file/schema checks and model review; it is not a
claim of browser testing or full acceptance. Failed review escalates after the
approved retries. The user can inspect and approve a new proposal.

## Manager coordination

Open **Fleet → Coordination** to register this project's ten manager addresses. Type
`@implementation` or another listed alias at the start of a chat message. Mail waits
in SQLite while an address is unregistered. Registration checks the local Codex account
and model availability. Idle managers use zero inference turns. Each workflow worker
can escalate to its assigned manager during an authenticated turn.

Choose a topic and two or three managers to review a discussion, vote, peer review
or meeting before starting it. The receipt keeps each response, ballot, confidence
estimate and proposed improvement with its native turn ID. The controller counts the
votes. A model's confidence is its own estimate. Deployment uses its separate test
and protected promotion gates.

The top bar lists running environments. Select **rapid-dev**, **rapid-test**, **stage**
or **live** to switch the open preview. Closing the preview returns to the same project.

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

Requires Python 3.11+, Linux or macOS, and an installed, signed-in Codex CLI for
conversation and workflows. There are no runtime dependencies or frontend builds.
The adapter was qualified with Codex 0.174.0.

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

**Fleet → New order** retains the separate versioned contract queue for future
repository workflows. Queued orders do not start runs. CLI inspection remains:

```bash
python3 -m orchestration_interface fleet
python3 -m orchestration_interface status
python3 -m orchestration_interface receipts --subject BUILD_OR_REQUEST_ID
python3 -m orchestration_interface submit contract.json --request-key unique-id
```

This preview is single-user and local-only. Changing a bound repository requires the separate delivery worker. Remote login,
enforced spend caps and unattended promotion remain future work. Do not expose the HTTP server on a
shared/public network. SQLite triggers protect normal ledger operations, not an
attacker who controls its database file. No public release has been published.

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
