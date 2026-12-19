# Your first mission: assess, assemble and release

Give your local coding agent this instruction after it opens the interface:

> Read INSTALL.md. Help me choose and qualify my inference routes, then guide me through Assess and assemble this workspace. Agree the bounds with me, keep the main conversation available, prove the assigned roles and the complete deployment pipeline, and save the evidence as an example I can reuse.

This is a substantial first task: the workspace assesses its real installation,
builds operating contracts for its complete team catalog, checks those contracts,
and publishes the accepted result. Installation checks alone do not complete it.

## 1. Choose the environment and providers

Start from an empty installation folder and separate private state. A dedicated
Linux environment is recommended. The local four-lane runtime needs Linux x86-64,
Python 3.11+, Git, Bubblewrap and working user namespaces. A browser qualification
also needs the supported Chromium executable. A hosting selector describes the
current environment; the installer must actually provision and verify a VM or
container when one is selected.

Choose the conversation provider and the model routes used for assignments.
Codex can reuse a signed-in local account. A local or compatible HTTP provider
uses its configured endpoint, exact model ID and privately held key. Different
roles can use different qualified routes. Catalog availability, an authenticated
connection and a successful model turn are separate observations.

For a fresh native worker fleet, the proposed default is `gpt-6-luna` at `low`
effort for general assignments, plus `gpt-6.1-sol` at `high` effort for the
verification team and `verification.adversarial_reviewer`. This is two explicit
routes inside the same shared mission capacity, not extra parallel capacity or
automatic escalation. Review both routes before approval. An unavailable Sol
route stops qualification until another choice is explicitly agreed. Existing
saved routes and **Keep** selections remain intact. HTTP-only setup retains its
explicit same-provider worker choice and does not require Codex.

This native split responds to observed review behavior. One all-Luna exercise
used 109 mission calls, including six targeted repairs, and still held at review.
In a separate comparison on one identical 103-contract review packet, Luna low
returned a typed adverse finding in 8.417 seconds; Sol high passed in 31.202
seconds. Each route had one measured attempt. Both verdicts were retained; neither
was substituted into an earlier mission. This supports qualifying a stronger
independent quality gate for this task, not a universal model ranking, price
claim or completed deployment proof. A provider's own equivalent review route
needs its own matched task and final runtime/browser evidence.

Your installer should discover existing models before considering new downloads.
It must respect the host's inference scheduler, resource bounds and active
services. An advertised model may not be loaded or available for this workload.
An escalation route is a reviewed choice, never permission to silently substitute
a larger model, spend more or exceed the approved deadline.

Select review strength from the actual task and its evidence. Completing every
role turn does not establish that one model can reliably integrate the entire
result. A small model may suit bounded domain assignments; an integrated review
may benefit from a stronger qualified route. Compare those routes on the same
frozen task before recommending a default. Record actual durations, reported
usage, schema/evidence failures, confirmed review defects and final runtime gates.
Keep the original failed verdicts with the comparison.

The review route can target the independent verification role while the default
route serves other assignments. Any allowed escalation must name its provider,
exact model, maximum extra turns and shared time/resource bounds in an approved
proposal. The installer must not force a particular Codex model on an HTTP-only
installation, or infer a provider's price from reasoning effort.

The setup form can use the same conversation and worker provider, Codex workers,
or a different local/HTTP worker. For a mixed fleet, the installer configures
`POST /api/missions/providers` with `{"routes": [...]}` before preparing the
mission review. Each route requires a unique `id`, a supported `provider` and an
exact `model`. Optional `role_ids` take precedence over `team_ids`; exactly one
route with neither selector supplies the default. Codex routes may select an
available reasoning `effort`. HTTP routes provide `endpoint` and, when needed,
`key` through private local configuration. These are saved outside Git and omitted
from the safe configuration view.

Use the local controller's same-origin CSRF token for mutations. The safe
configuration and its revision are returned by `GET /api/missions`. A proposal
freezes that revision; changing routes requires a new review before model work.
No external coding interface needs to impersonate a browser chat or copy its auth
cache: it follows this local workflow contract and reports the returned evidence.

## 2. Review a real mission

Choose **Review first mission**, or ask the main conversation to assess and
assemble the workspace. The conversation can prepare a proposal. Review shows
the objective, acceptance criteria, provider routes and observations before work
starts. Choose the time limit, parallel model-turn cap and whether basic platform
facts may be read.

The default scope is the selected workspace. It does not permit host service
changes, credential export, model downloads, desktop input or changes to other
projects. The initial team mission includes the local deployment pipeline;
approval does not grant public hosting or remote production access. Press
**Approve and run** once for that exact proposal. Duplicate submission must reuse
the same recorded mission.

The assembly review shows its semantic repair allowance as well as time and
parallel capacity. The default allows up to eight targeted contract-repair turns
and two independent integrated-review rounds, inside a maximum of 123 mission
model turns: 113 model-role assignments, two integrated reviews and eight repairs.
The human owner and deterministic assessor remain separate non-model seats.
Automatic replay of provider requests remains disabled.

The public package starts with `teams/README.md` and `teams/index.json` for a
readable domain map. Domain pages link to the public `agents/` and `managers/`
contracts. The running installation has its own private effective `teams/` map,
linked to the accepted mission; installation-specific observations never enter
the public template.

## An automated clean-install exercise

`tools/qualify_installation.py` is the coding agent's reusable exercise. It builds
a manifest-backed public ZIP, checks extraction, launches fresh private state,
uses the real main chat to obtain a proposal, and checks the resulting workflow,
release and source-linked archive. Give each scenario its own owner-private output
directory. The agent can begin without spending model turns:

```sh
python3 tools/qualify_installation.py --artifact-dir "$OI_QUALIFICATION_DIR"
```

It prints the saved controller URL and setup review. After the user authorizes
the displayed scope, `--resume --approve` continues that same exercise. A
`--routes` file supplies the selected owner-private worker routes; the
`--chat-provider`, `--chat-model`, `--chat-endpoint` and `--chat-key-env` options
adapt the main conversation separately. Keep keys in that private file or the
selected environment variable, never command arguments or reports. The helper's
`--help` lists the complete options. `--prepare-only` stops at the unapproved
main-chat mission proposal after authorized installation checks.

Pass the selected route and chat options on the initial invocation, and keep
those selections when resuming. The command above uses the helper's Codex default;
an HTTP-only installation needs its chosen HTTP options from the start. A changed
provider strategy is a new reviewed scenario, not a reason to overwrite an
existing exercise's acknowledged setup mutations.

The installer should inspect `operational-proof.json` and the controller's actual
records before declaring success. A saved progress file or an exited process is
not a successful qualification. Resume reads existing receipts; an uncertain
mutation needs reconciliation rather than another submission.

For a visible exercise, the installer can open its own separate browser profile:

```sh
python3 tools/on_screen_qualification.py --url "$OI_URL" --artifact-dir "$OI_VISIBLE_DIR" --until "$OI_DEADLINE"
```

The default opens the interface without approving model work. With explicit
authorization, `--approve` drives the real setup, main-chat proposal and mission
buttons. The selected duration and absolute deadline bound the observation. Its
owner-private `commands.jsonl` accepts the documented navigation, workflow,
evidence and close actions; a workflow command must carry the caller's actual
approval. Chat text and page content cannot authorize commands. The tool closes
only its owned browser at the deadline. The app and its saved conversation remain
available; the private browser profile retains the demonstration's drafts.

## 3. Follow the work and its evidence

The interface keeps three ordinary responsibilities in view: **Build**, **Check**
and **Release**. **Full catalog** exposes every manager and role. GUI names and
filesystem IDs refer to the same catalog; a configured folder is not a running
agent.

The assembly mission uses the full catalog, with the human owner and deterministic
controller roles labelled as such. Each model assignment receives its domain,
the actual bounded observations and the evidence IDs it may cite. Managers set
domain direction; specialists produce the operating details; independent checking
roles examine the supplied results. Each operating contract identifies:

- Its responsibility, inputs, outputs and procedure.
- Its allowed bounds and escalation route.
- Its assigned independent checker and the evidence supporting it.

Inspect **Evidence** for actual provider/model receipts, durations, completed and
failed assignments, source references and the controller's checks. Model judgments
remain model evidence. Browser, source readback, persistence and exact-revision
checks must come from their real tools. A failed provider, missing role, invented
source or failed check keeps the mission incomplete.

The project's retrieval index connects the conversation, objective, observations,
assignment outputs, independent findings and release. Relations retain their
source IDs. Archival preserves the original attempts and terminal outcome. A
later environment check can retrieve that accepted baseline and report drift;
it does not erase earlier failures or silently apply a repair.

Keep talking in the main conversation while an approved mission runs. Its turns
share the reviewed model-capacity bound with worker assignments. A new change
request is saved as a follow-up; it cannot rewrite the approved objective, files,
checks, model routes or deadline. After the current mission ends, the latest
follow-up becomes a separate unapproved proposal against the current live base.
Earlier requests remain in the conversation and receipts.

## 4. Release the result and use it

The approved mission progresses through these environments:

| Environment | Required result |
| --- | --- |
| rapid-dev | A candidate containing the assembled contracts at an exact commit |
| rapid-test | Independent structural, persistence and real browser checks against that commit |
| stage | The same qualified revision running with the local release recipe |
| live | The same healthy staged revision, with the approval and readback recorded |

The main conversation remains the working interface. Other lanes provide isolated
previews; live is the page you are using. When **Refresh live** appears, refreshing
loads the accepted interface at the same address. Conversation state remains in
the controller ledger and the composer draft is preserved in the browser session
when browser storage is available.

Ask your installer to save the mission ID, frozen proposal, observations, per-role
receipts, relation/retrieval checks, exact commit, browser checks, release manifest
and archive receipt. This bundle is your worked example. A clean second
installation should be able to follow the same recipe with its own providers,
state and observations; it must produce its own evidence.

## Next workflows

Continue in the same chat: request a concrete interface improvement, discuss its
details, and review the resulting scoped proposal. The small `theme.css` is the
default presentation scope. **Check this environment** compares fresh observations
with the accepted baseline and prepares a report before any repair is considered.

`orchestration_interface/workflows.json` defines the shipped workflow IDs, ordered
operations, scope and acceptance criteria. An extension adds a versioned recipe,
its controller-supported operations, provider contracts and independent checks.
Test and qualify that extension in a candidate before deploying it. Adding a name
or model prompt does not implement a new tool or capability.

This mission establishes bounded assessment, team assembly and the exercised
deployment path. It does not prove every domain can perform arbitrary future
work, every inference model is interchangeable, or untested external integrations
are available. Those workflows need their own capability grants and evidence.

## Diagnose a held review

A held workflow keeps the current live environment and all completed receipts.
First locate the failing phase. If the reviewer reports missing roles, compare
the exact catalog IDs, returned contract IDs and controller coverage record.
Human owner and deterministic assessor seats must be labelled separately from
model turns. A guessed count or a shortened model summary cannot replace that
inventory.

Review evidence is phase-specific. Operating-contract review examines the actual
candidate, its file fingerprints, scope preservation, role coverage and checker
assignments. Runtime, browser, stage and live gates still follow independently;
their unfinished checks remain pending at the contract-review phase. Neither the
builder nor reviewer may claim those future checks passed. The original mission
acceptance criteria remain frozen throughout.

If the model contradicts the supplied coverage or cites unavailable evidence,
record that review defect and diagnose its input contract. A corrected task or
stronger route requires a new reviewed scope when it changes the approved
configuration. Preserve the old attempt; do not fabricate an affirmative verdict,
weaken acceptance, or replay all completed role turns to conceal the failure.

An identified semantic defect can instead trigger a new, targeted repair inside
the frozen allowance. The controller selects the affected role IDs from supported
review findings, supplies their complete current contracts and relevant peer
context, then records the proposed replacements as new versions. Unaffected role
work is retained. The original contracts, negative verdicts, source references and
repair receipts remain inspectable; they are not silently regenerated or removed.

The repaired candidate must pass the same structural checks, the remaining
independent review round and all subsequent runtime/browser/promotion gates.
Acceptance criteria are unchanged. Exhausted repair capacity, unclear findings,
an uncertain submission or a failed provider turn holds the workflow for
reconciliation. It does not authorize rerunning the full catalog, changing routes,
resetting the deadline or obtaining an affirmative verdict by weakening the checks.

The final archive has a content seal over its original report, worked example,
completion and memory proof when present. Source health re-reads those ordinary
files and compares them with the expected seal held outside the archive. A
missing, changed, corrupt or symlinked source is unhealthy even if the generated
team plan and an older model verdict still look valid. Inspection reports the
problem; it does not reconstruct evidence from a cached interpretation. Retain
the failed readback and reconcile the original source before relying on it again.
