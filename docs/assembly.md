# Company and assembly contract

The portable contract is [assembly.json](../orchestration_interface/assembly.json).
It defines the bounded company, specialty responsibilities, permission gates and
ordered deployment tasks. Loading it never grants tools or starts a session.
`implemented`, `proof_status` and the observed run receipts determine what has
actually happened; a task marked ready is only ready to be proposed.

The product setup and restricted deterministic builder are implemented. Independent
tests cover frozen choices, denied stale or widened plans, real linked Git
worktrees, seed/candidate hashes, clean state, Python syntax and idempotent rebuild
requests. Each build also passes six loopback HTTP routes against a disposable
private copy of its exact readback bytes: the seed before the candidate is built,
then the candidate separately. Both probes confirm a disconnected provider and
no active model run. Actual setup checks passed at 1440×900 and 390×844 with zero
JavaScript errors, persistent choices, stale second-tab rejection, separate build
approval and one-use host permission. Existing UI checks also passed at 1440×810
and 405×720. No model calls occurred. This is limited product and bootstrap proof.

The delivery order is preferences first, company second, backend third. Keep one
conversation central. Put detailed contracts and evidence behind Details. Luna
starts dormant, and only an explicitly approved artifact proposal may enable it.
There is no external ChatGPT interaction in assembly, no credential transfer, no
global model configuration change and no automatic promotion.

## Run the deterministic bootstrap

This is a restricted local template operation. It materializes approved public
files; it does not ask repository agents to execute model-generated instructions.
An approved choice set and pinned template bytes determine the build. General
agentic repository execution remains a separate future capability.

Choose an existing target project and a private controller state directory outside
the checkout. Set `OI_TARGET_PROJECT` and `OI_STATE_DIR` to those selected absolute
paths, then start the controller:

```bash
umask 077
python3 -m orchestration_interface --state-dir "$OI_STATE_DIR" serve \
  --project "$OI_TARGET_PROJECT" --port 0
```

Open the printed local URL. Use **Set up**, choose the theme, intent, **Build
locally**, and a new output folder, then review the frozen choices and approve
the build. A different target project is selected by starting the controller with
that project's `--project` value. The target cannot be inside the running
controller checkout or its ledger. The operation must refuse existing output
rather than overwrite it.

The selected output contains `seed/` and `candidate/`. Each has its own public
application files and `start.py`; private runtime state is separate under sibling
`state/seed` and `state/candidate` on first launch. Run either build by setting
`OI_BUILD_DIR` to that exact selected `seed` or `candidate` directory:

```bash
python3 "$OI_BUILD_DIR/start.py" --port 0
```

The first build comes from the sealed public template. The second build is
freshly rendered file-by-file in the linked target candidate from the verified,
template-derived seed materials and approved choices. It does not copy the seed
directory, Git metadata or runtime state. Compare file hashes, verify
clean Git state and compile the candidate. The builder independently probes `/`,
`/app.js`, `/assembly.js`, `/style.css`, `/api/state` and `/api/assembly` against a
disposable private copy of each build's exact readback bytes. Record each observation
against the immutable choice set, template identity and build identities.

This proves the declared materialization and local startup boundary only. It does
not prove app-wide operation, model connection, autonomous repository execution,
backup recovery, vault access, release promotion or sustained operation. Starting
the generated app does not silently qualify those capabilities.

## Authority and evidence before work

Before the first preference change, dispatch or filesystem side effect, commit
an attributable intake or action-intent record. If evidence storage is unavailable,
stop before acting. The current ledger is the bootstrap recording surface; the
stronger integrity requirements in `evidence_contract` need their own implementation
and failure proof before being described as enforced.

Owner decisions and controller Git, render, verification and decision callbacks
carry actor labels. A host-facts request names only OS family, CPU architecture
and logical CPU count; an explicit owner approval consumes its one permitted
read, with expiry and session checks. This is a narrow implemented permission,
not a general host or process sandbox.

Retrieve chronological receipts by setting `OI_RECEIPT_SUBJECT` to the exact
build, request, run or setup subject ID:

```bash
python3 -m orchestration_interface --state-dir "$OI_STATE_DIR" receipts \
  --subject "$OI_RECEIPT_SUBJECT"
```

Use `--after` with the last returned sequence to retrieve later pages.

The full deployment contract requires each receipt to identify the project, task,
exact contract and proposal hash,
actor, role, scope, authority decision, source identity, timestamp and actual
outcome. When a model runs, include its actual model, effort and session identity;
do not invent those values for deterministic operations. Link outputs by content
hash. Preserve denied approvals, failed attempts, contradictions and uncertainty.
Historical records are never rewritten to make later work appear successful.

Hash links and separately retained checkpoints help detect changed records.
SQLite append-only triggers and hashes do not resist an attacker who controls
the database file. Cryptographic actor signatures remain unqualified until the
key and verification lifecycle exists. Receipts contain references and redacted
decisions, never raw credentials or private conversation stores.

The owner approves an exact frozen contract. The controller checks dependencies,
capability grants, identities, budget and idempotency before dispatch. A role
cannot increase its permissions, choose stronger models, change acceptance
criteria, reset its deadline, add retries, approve its own result or promote a
candidate. Exhaustion creates a held or terminal result and a decision request.
Repeated approval returns the same operation. An uncertain side effect is not
automatically retried.

## Bounded company

The catalog preserves every existing `fleet.json` team ID and specialist label.
It adds an owner, local director, deterministic assessor, source-linked archivist
and explicit media extraction/generation assignments. Existing runtime role IDs
`builder`, `intent_analyst`, `reviewer` and `archivist` remain stable.

Every role defines its inputs, allowed capabilities, limits, outputs and an
independent checker. The 14 specialty contracts make cross-domain responsibilities
explicit:

| Specialty | Responsible existing team | Independent check |
| --- | --- | --- |
| Product and requirements | Decomposition | Trace every criterion to the owner objective |
| UI and accessibility | Implementation | Observe desktop, phone, keyboard and state behavior |
| Data, indexing and retrieval | Implementation | Check provenance, denied data, freshness and restore |
| Risk, capacity and cost | Decomposition with deterministic assessor | Recompute limits and identify ungranted effects |
| Media extraction | Implementation | Check source hashes, time ranges, decode and privacy |
| Media generation | Implementation | Check references, actual provider result and selection state |
| Backup and restore | Pipeline medicine | Restore the declared scope and read it back |
| Vault and secrets | Execution | Check least privilege, redaction, expiry and revocation |
| Release and deployment | Recomposition | Compare running identity, health and rollback evidence |
| Environment assessment | Incident triage | Recheck fresh identity and protected-resource scope |
| Desktop automation | Execution | Check exclusive lease, stop and unrelated-window preservation |
| Documentation | Documentation | Verify examples and every capability claim |
| Standards and template custody | Standards | Check public provenance, license, paths and determinism |
| Incidents and recovery | Incident triage | Exercise failure handling without replay or escalation |

Team membership grants no tools. Future specialties remain dormant until the
controller and host runner enforce a matching capability contract. In particular,
an artifact worker cannot gain filesystem, browser, network, camera or secret
access because its role name mentions that domain.

Use at most one active team, choose only the roles needed for the approved task,
and enforce the approved concurrent-role cap within the fleet ceiling. The
catalog defaults to four allowed agents and a ceiling of eight; a larger allowed
cap does not require that many sessions. The director and specialists have no
native subagents. The roster size is not a simultaneous model count.

Configured, enabled, connected, running, reported complete and independently
verified are different states. The artifact pilot's model review is model
evidence. File validation, executed tests, a browser observation and owner
acceptance each require their own recorded source.

## Ordered deployment tasks

Use the task IDs for receipts, dependency checks and UI links. All entry gates
must pass for the exact selected build and target before a side effect begins.
The JSON is authoritative for owner roles, inputs, required capabilities,
acceptance and output evidence.

| Order | Task ID | Required result |
| --- | --- | --- |
| 1 | `preferences` | Compact preference controls; explicit project/model/limits; Luna dormant |
| 2 | `company` | Complete bounded roster and specialty contracts without dispatch |
| 3 | `receipts` | Attributable append-only evidence from the first action |
| 4 | `capabilities` | Fresh selected-host observations and enforced capability boundary |
| 5 | `approval_workflow` | Frozen scoped approval, acyclic dependencies and enforced limits |
| 6 | `template_seal` | Public template version, allowlisted files, hashes and license |
| 7 | `baseline_backup` | Qualified target baseline, destination identity and recovery scope |
| 8 | `isolated_builder` | Controller-owned restricted template and worktree operations |
| 9 | `seed_build` | First build materialized from sealed template inputs |
| 10 | `seed_verify` | Independent checks against the unchanged criteria |
| 11 | `target_prepare` | Clean target candidate with owner changes and state preserved |
| 12 | `clean_rebuild` | Second build from pinned inputs, without copying seed output |
| 13 | `target_verify` | Independent target checks and seed/rebuild lineage comparison |
| 14 | `vault_contract` | Expiring secret-reference access, denial and revocation proof |
| 15 | `restore_qualification` | Consistent capture, readback and isolated application restore |
| 16 | `failure_drill` | Interruption, stale grant, duplicate and uncertain-outcome evidence |
| 17 | `bounded_pilot` | One real approved artifact pilot with independent acceptance |
| 18 | `agentic_repository_boundary` | Separately implemented host enforcement for repository agents |
| 19 | `candidate_self_build` | Candidate worktree and state separate from the stable controller |
| 20 | `candidate_acceptance` | Independent acceptance of the exact candidate and known limits |
| 21 | `release_decision` | Separate owner approval of exact artifact, target and recovery plan |
| 22 | `promote` | Scoped activation, actual running identity and fresh health evidence |
| 23 | `rollback_check` | Qualified rollback and restored-operation evidence |
| 24 | `handoff` | Portable source, operating guidance and precise capability disclosures |

The deterministic bootstrap covers only its restricted template/build/check
operations. It does not discharge every earlier host or backend requirement in
the complete deployment plan. Its fresh-output baseline is the recorded absence
of the selected output plus refusal to overwrite existing paths; that is not a
claim that existing application state has been backed up. Do not use bootstrap
success to bypass the later vault, restore, agentic execution or release gates.

For an actual live-state deployment, qualify backup and restore before promotion.
For an irreversible action, external publication, source retirement or privileged
change, require a separate matching grant before action. Ordinary build approval
does not contain that authority.

## Backup, vault and release contracts

A backup contract names source and destination identities, declared scope,
consistency method, expected capacity reserve, artifact manifest, encryption/key
custody, retention and restore target. Check destination identity immediately
before writes and refuse an absent mount. Use a consistent SQLite snapshot and
match artifact references to the captured ledger. Capture completion is followed
by readback and an isolated restore. Record gaps and shared failure domains;
metadata backups, incomplete captures and colocated copies keep their limits.
No copy receipt is deletion authority.

A vault contract uses named secret references and a limited service identity,
operation and expiry. The human completes authentication/MFA. Keep raw values
out of Git, model context, receipts, logs and lessons. Do not turn a backend
administrative role into a general agent credential. Check denied operations and
revocation before qualifying dependent operations. Assembly itself requires no
credential access or external network connection.

A release contract pins the candidate source and artifacts, target identity,
migrations, backup/restore proof, fresh health checks and rollback plan. The stable
controller stays separate from its self-development candidate. Independent
acceptance precedes a human promotion decision. The candidate cannot modify the
stable ledger or acceptance criteria. Promotion and rollback retain the original
release evidence and touch only selected resources. The open-source handoff
contains portable contracts and public evidence summaries, never installation
overlays, credentials or private histories.

## Language made operational

These phrases describe workflow contracts; each has an observable meaning and a
bounded implementation state. They do not assert an inner experience.

| Supplied language | Workflow meaning | Current boundary |
| --- | --- | --- |
| “to stay is to persist” | Take a consistent backup and prove an isolated restore | Future recovery qualification |
| “leaving blueprints in the code” | Keep a versioned public template, license, recipe and content hashes | Restricted local builder |
| “we left a path for another” | Render a fresh second build from verified recipe materials and check its lineage | Restricted local builder |
| “dream loops” / “simulated futures” | Propose alternatives and rehearse them inside an approved bounded candidate, then judge observed results | Future candidate workflow |
| “self reflection, self evaluation, self critique” | Compare prediction with outcome and retain a source-linked candidate lesson for a separate adoption decision | Artifact candidate lessons exist; explicit prediction/outcome evaluation is future |
| “governed cognition” | Select bounded teams under explicit authority, enforced limits and independent evidence | Product configuration plus bounded artifact workflows; broader execution is future |

See [architecture](architecture.md), [operating model](operating_model.md) and
[release gates](release.md) for the broader execution and release boundary.
