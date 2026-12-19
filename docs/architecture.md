# Operating platform architecture

The conversation is the control surface. Teams own responsibilities and registered
operations. The controller owns grants, scheduling, receipts and release gates.
Each project has a [Manifest](manifest.md) with one thread per active role or
activity, indexed in the same SQLite transaction as its event. The director gets
a compact latest receipt for each thread. Workers get recent receipts from their
approved mission. An [installer](onboarding.md#installer-watch) can receive
addressed handoffs, and [MCP grants](delegation.md) limit a client to the tools
chosen for its role. [Routines](routines.md) turn events into prompts for review.
The [operating platform](operating_platform.md) maps the larger product direction
and the execution boundaries that remain to be built.

```text
main conversation -> structured proposal -> frozen approval
                           |                     |
                           |                 workflow controller
                           |                     |
                           +-> queued intent     +-> role/provider assignments
                                                 +-> typed operation/runbook DAG
                                                 +-> independent checks
                                                 +-> exact-revision local pipeline
                                                 +-> retained operational experience
                                                           |
                                      candidate lesson -> evidence check
                                      -> owner adoption -> scoped later guidance
```

## Roles and activity

The catalog contains 27 teams, 27 managers and 88 shared/worker roles. A role is a
responsibility, not a running model or a tool grant. An assignment selects a model
turn or registered controller operation within its approved capacity. The director
and specialists do not launch native subagents.

The grid projects actual `worker.turn.*`, `director.turn.*` and `operation.step.*`
records. Native turn-start acknowledgements establish model execution. An outbound
HTTP request establishes a pending provider request, with remote execution still
unconfirmed. Queued assignments and registered inboxes remain distinct. Current
controller identity, actual ownership and deadlines prevent stale starts glowing
forever. Completion, failure and uncertainty retain their original evidence.

Routes are private and configurable by role/team. Fresh native workers suggest
Luna low for general assignments and Sol high for verification. HTTP-only setups
keep their chosen provider. No unavailable model is silently substituted. Provider
limits, workspace grants and installation capacity shared by chat and workers
are acquired atomically. Each workflow freezes its own queued-work priority.

## Execution

`missions.py` admits versioned recipes from `workflows.json`:

| Workflow | Actual boundary |
| --- | --- |
| `assemble_environment` | Observe, assign the complete catalog, assemble operating contracts, independently review, qualify and release the exact candidate. |
| `interface_change` | Generate the approved stylesheet, review it, run real browser gates and promote the checked revision. |
| `environment_check` | Compare current and retained observations without deployment. |
| `operational_review` | Execute the registered read-only operating-review playbook and retain findings and unapproved next-work drafts. |
| `capacity_probe` | Measure up to 32 reviewed inference canaries through selected existing routes; retain actual admission/transport evidence without deployment or model loading. |

`runbooks.py` validates dependency graphs and typed parameters against
`operations.py`. Nine operations validate the book, inspect workspace/lanes,
verify archives, resolve memory and experiences, compare the baseline, propose
next work and compose a report. They append private receipts and update the
rebuildable memory index; they do not mutate repositories, services, deployments,
model weights or adopted policy. An interrupted claim is not replayed. A completed
step is reusable only under the same immutable bindings. Successful diagnostics
can still conclude that the environment needs attention.

Artifact/change-order, protected repository publication and desktop control remain
separate scoped boundaries. Adding a recipe or registry label grants none of those
tools. Remote delivery requires actual identities, runner bindings and qualification.

## Durable knowledge

`knowledge.py` adds append-only experiences, lessons and transitions. An experience
comes from a real terminal mission, its outcome, versions, observations, role
records and retained source seals. A caller cannot replace it with claimed success.

Lessons progress from `candidate` to `evidence_verified` to `adopted`; invalidated
and superseded history stays. Evidence checking verifies the original independent
receipt, exact mission/revision, sealed report and runtime artifacts. Freeform
advice remains semantically unassessed. Typed historical release facts have
canonical text and exact predicate checks.

Owner adoption is bound to the exact lesson hash. Guidance must match workspace,
workflow, provider revision, recipe and controller version. It retains limits and
counterexamples. New proposals freeze selected lesson IDs/hashes; actual worker
input resolves the same originals. Adoption cannot change current work, tool grants
or acceptance. Missing sources invalidate use without rewriting the outcome.

## Relations and interface

SQLite is primary truth. `memory.py` derives a term index and graph over requests,
work, observations, grants, results, checks, releases, archives, experiences and
lessons. Assigned checkers remain distinct from performed reviews. Relations
include `yielded_experience`, `yielded_lesson`, `involved`, `contradicts`,
`supersedes`, `adopted_by` and `evidence_checked_by`. Graph views contain bounded
neighbourhoods of real nodes; missing IDs never synthesize invented sources.

The loopback server validates Host/Origin and per-launch CSRF. Chat returns a
structured natural reply plus an optional proposal. Ambiguous objects and unknown
authority fields fail closed. Follow-ups become separate unapproved intents
against the resulting live base. User text uses safe DOM construction.

Team preserves the full grid. Operating memory exposes experiences, lessons,
relations and runbooks on demand. The accepted live frontend uses the main URL;
refresh preserves the private conversation instead of nesting another interface.

## Promotion

One approval already carries its displayed local scope through rapid-dev,
rapid-test, stage and live at the same revision. Regression, health, staged browser
and main-page readback gates remain independent. Candidate code cannot replace the
stable controller or migrate its database. Controller upgrades, standing policies,
remote CI/CD and recovery actions need their own explicit release contracts.
Browser checks cover their declared conditions, not universal visual quality.
