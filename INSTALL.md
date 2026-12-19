# Start with the interface

Extract the ZIP into a **new** folder or use a clean clone. Keep the original archive and compare its digest with a trusted release receipt. On Linux or macOS use Python 3.11 or later with SQLite and Git. In the extracted directory run:

```sh
python3 -m orchestration_interface
```

Use the printed loopback URL. **Try a mission** works offline without configuration. The regular command uses private state under the local state directory, keyed by this checkout, and creates a separate workspace. Reopening from the same folder resumes it. Use a different fresh directory and state for another operator. Stop with Ctrl+C. Never point a new installation at existing private state.

## For a local coding agent

> Start the interface locally. Show me the result of `python3 -m orchestration_interface.workshop rehearse`. Explain which two records are missing, why the release is held and what the next turn remembers. Show one next step. Stop before sign-in, provisioning, connecting a provider, importing any identity or releasing anything.

See [the three-role walkthrough](docs/workshop.md), [how to grow](docs/growth.md) and [identity and credentials](docs/access.md). Use the local exercise first. The rest of this document applies only to a separately requested full setup.

## Optional full installation and delivery lanes

Your goal includes a usable post-deployment workspace and a proved first mission.
Read [docs/first_mission.md](docs/first_mission.md). A healthy server, role folders,
two acknowledgements or a model's agreement cannot substitute for the full
assessment, assembly and release evidence. Preserve failed attempts and report
the exact scope you verified.

Confirm that the owner selected the full installation before enabling delivery lanes. Do the work and resolve routine choices. Ask only for missing
credentials, an ambiguous archive or destination, hosting choice, identity source,
or a change outside the installation scope. Do not turn this into a series of
commands the user must type.

Locate the downloaded Orchestration Interface ZIP. Verify its contents before
extracting: reject absolute/traversing paths and links escaping the selected folder.
Preserve existing files and use an empty installation directory. Read AGENTS.md.
Keep private state, credentials and imported identity material outside the source.

Ask one compact setup question: **Where should this run—an existing Linux VM,
container, microcluster node, or this machine—and do you want to bring an existing
identity?** Recommend a dedicated Linux environment. Detect the actual platform;
do not interpret a UI hosting choice as proof that a VM was created. Provision
only the chosen environment with authorized host tools. Do not alter unrelated
services or global Codex preferences. The four-lane host currently requires Linux
x86-64, Python 3.11+, Git, Bubblewrap and working user namespaces. Check actual
loopback networking inside the chosen isolation boundary; do not disable isolation
or open public listeners to make a probe pass.

Launch the interface immediately after Python and Git are available. The bootstrap
command detaches its local server, opens the browser and returns a review without
model turns unless `--approve` is supplied:

```sh
python3 -m orchestration_interface bootstrap --project /absolute/workspace --state /absolute/private-state
```

The workspace must exist; state must be outside it. The generated live application
and its rapid-dev, rapid-test and stage mirrors use the same accepted source
revision, separate writable state and separate local origins. The controller stays
outside those candidates. Reuse the printed URL for subsequent commands. Do not
launch duplicate controllers after a timeout; inspect the saved bootstrap receipt.

### Connect the main conversation and qualify worker routes

Inspect the providers already available to the user and recommend an exact,
qualified route. The interface supports Codex, local models and compatible HTTP
providers. Main conversation and worker assignments may use different providers.
Codex uses the signed-in account and its allowance; HTTP providers have their own
service limits. Do not invent price savings or describe a route as universally
free. Do not select an unavailable model or silently fall back after a failed call.

Discover local inference too. The interface checks model catalogs on loopback
ports 11434, 1234 and 8080 without loading models. Inspect other user-approved
local configuration when necessary; a missing catalog is not proof no models
exist. Adapt to Ollama, LM Studio or another OpenAI-compatible server if available.
Use the exact advertised model ID. For an existing remote/local router, use an
authorized local tunnel or add and qualify a scoped adapter; do not silently
reconfigure shared inference or download large weights.

For a chosen Codex route, reuse authentication on the target host. If missing,
run `codex login` or use **Sign in to Codex** in setup; the user completes the
browser sign-in. Never copy an auth cache into the application or preview
environments. A fresh native worker fleet uses Luna at low effort for general
assignments and Sol at high effort for the verification team and adversarial
reviewer. Review and qualify both exact routes before approval. If Sol is
unavailable, report that and agree another qualified configuration; do not silently
fall back. Existing saved routes and **Keep** selections are preserved. HTTP-only
setup keeps its explicit same-provider worker choice and does not add Codex.

The native split follows the recorded contract-review comparison in
[docs/first_mission.md](docs/first_mission.md); it is not a universal model ranking
or a substitute for this installation's acceptance gates. A local/HTTP route must
also qualify an actual bounded structured turn; a model catalog alone is
insufficient.

For Featherless, obtain the key through a private environment variable or the
password field in setup. Read the account's model catalog and select an exact
available model. Never put keys in command arguments, chat, source, screenshots,
or reports. A selected model is checked; unavailable models are not silently
replaced. Example commands below use shell variables populated locally by you:

```sh
python3 -m orchestration_interface setup --url "$OI_URL" --provider featherless --model "$OI_MODEL" --approve
python3 -m orchestration_interface setup --url "$OI_URL" --provider codex --approve
python3 -m orchestration_interface setup --url "$OI_URL" --provider local --endpoint "$OI_LOCAL_URL" --model "$OI_MODEL" --approve
```

Use only the selected command. Featherless reads `FEATHERLESS_API_KEY`; a different
private environment variable can be named with `--key-env`. Local servers with an
API key should name their own variable. Selecting Codex does not copy credentials.

### Bring an existing identity

Ask for the user-selected source, then inspect and adapt its format. Preserve the
original. Import a concise identity profile using the setup form or
`--identity-file /private/profile.md --identity-name NAME`. This supplies private
identity context to the HTTP chat provider. It is **profile import**, not a claim
that the original model, all memories or conversation history were migrated.
For a full existing runtime, implement and independently verify its scoped bridge
or migration before claiming continuity. Never place private histories or keys in
the distributable ZIP. Starting fresh requires no import.

### Finish the whole local setup

One reviewed approval covers connection checks, manager registration, role-contract
checks, rapid-dev launch, independent rapid-test qualification, stage, then live,
and two short worker replies. The interface remains available while this runs.
Idle roles cost zero model turns. Twenty-seven teams provide domain coverage;
configured role folders are not simultaneously running models or universal tool
access. Execution and escalation still use real capability grants and evidence.

If setup stops, fix the reported cause and rerun setup with `--approve` to resume
its existing record. Completed lane operations are retained. Interrupted or failed
model turns are not blindly repeated. Never weaken acceptance checks to get green
lights. Final evidence must show all four healthy lanes at the same qualified SHA.

### Prove the first major change

Once installation checks pass, guide the user through **Assess and assemble this
workspace**. Agree the workspace scope, basic host observations, provider routes,
model-turn cap and deadline in its review. This is a separate, substantive mission
over the full catalog, including its human and controller seats. One approval
covers the displayed scope and its local four-lane release.

Use the clean-install exercise in `tools/qualify_installation.py` when qualifying
the distributable package. Read its `--help` and the worked guide before choosing
routes and bounds. Benchmark the domain and integrated-review assignments before
recommending a default review model. A stronger model or extra turn is available
only through the user's approved route and escalation budget. Preserve failed
reviews and distinguish a role-coverage check from a final deployed acceptance.

The default assembly approval includes up to eight targeted semantic contract
repairs and two integrated reviews within its displayed 123-turn mission budget
(113 model-role assignments, two reviews and eight repairs).
Repairs are new scoped assignments for identified role defects. Preserve original
contracts and negative verdicts; do not replay failed or uncertain provider turns
or rerun all 115 seats to replace an inconvenient history. Remaining qualification
gates and the original acceptance criteria stay required.

The controller must record real environment observations, attributable assignment
outputs, source-linked retrieval and relations, independent checks, the assembled
operating contracts, exact-revision promotion and archival evidence. Inspect the
result in both the Team drawer and its generated filesystem index. Main chat
discussions can prepare the next proposal; the user need not translate them into
a separate implementation-brief form.

Keep the original conversation available during candidate work. The accepted
frontend appears at the same live address after **Refresh live**. Do not embed
another full interface in live or replace the stable controller with candidate
Python code. Save the completed mission as the worked example described in
[docs/first_mission.md](docs/first_mission.md), then repeat the recipe in a clean
test installation using that installation's own provider configuration and state.

### Stay alongside the user

Open **Manifest → Watch**. Choose 15 minutes, one hour or four hours. Copy the
prompt to the local coding agent that installed the project. It contains the
exact address of the open project. An agent with a persistent terminal can run
the following example using that address as OI_URL.

```sh
python3 -m orchestration_interface watch --url "$OI_URL" --seconds 900 --assist
```

Keep stdin open and read each JSON line. Check the receipt, the requested work
and the owner's scope. For each new request in `requests`, write one JSON line
to stdin with its actual sequence number and your finding. For example, a
response to a synthetic restore question at receipt 123 might be

```json
{"sequence":123,"text":"The restore recovered 98 of 100 rows. Verify IDs 99 and 100 before promotion."}
```

Send a request with **Watch → Write to installer** or use **Draft for installer**
on a ready routine. Check the text before pressing **Post**. In the same tab,
select **Use as step draft** on a short reply to edit the finding and check its
evidence. Only **Save step** or **Save lesson** advances the review.

Without `--assist` the command only monitors status. Chat is excluded unless you
specifically choose `--include-chat`. The coding agent must stay connected to
interpret requests. The watcher runs no models or shell instructions from notes.
Use **End watch** to disconnect. Keep work inside the approved scope, use the
candidate environments and present the checks before promoting changes.

After the worked example, invite an expansive next task: **add image generation**,
**monitor my home network**, or **build an application**. Discover the required
tools, propose scope, obtain missing access, implement, test and verify the outcome.
These examples require their own capability grants and working integrations.
