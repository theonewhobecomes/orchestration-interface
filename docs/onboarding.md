# Guided setup and the installer handoff

The default journey continues from a healthy installation into the
[first assessment and assembly mission](first_mission.md). This separates
installation health from a complete, observed team exercise. The main conversation
can prepare a scoped workflow proposal; an explicit approval starts its bounded
execution and local deployment. Ordinary discussion does not spend background
worker turns by itself.

The default Team drawer shows Build, Check and Release. Its Full catalog contains
the complete configured roster. The filesystem team index and effective contracts
use those same team and role IDs. Mission evidence reports actual provider calls,
controller checks and human decisions separately.

The main page displays the accepted live frontend while its controller and ledger
remain stable. Other environments are previews, and the live action refreshes the
main page rather than embedding another interface. The browser preserves an
unsent composer draft in session storage when that storage is available.

The first-run panel presents a provider, hosting context and identity choice.
Advanced settings remain available. Opening the page, reading setup state and
discovering model catalogs do not spend model turns. The agent-facing entrypoint
is INSTALL.md. The short instruction deliberately fits in a sentence a person
can type.

`bootstrap` opens a detached loopback controller before the optional setup job.
`setup --url … --approve` submits one reviewed local setup, streams progress and
returns success only after the recorded checks finish. `GET /api/onboarding`
returns configuration and evidence without keys. All mutations keep the existing
Host/Origin and per-launch token checks. Preview environments cannot call setup
or provider configuration routes.

The setup record freezes the public template digest, existing source revision,
selected provider/model, local scope, two worker turns and a 15-minute deadline.
Repeated Start is idempotent. Resume is explicit; a restart records interruption.
Each environment uses the existing commit-only runtime, qualification and promotion
checks. The initial approval covers the local live copy. It does not authorize
public hosting, remote production deployment or another installation's live state.

The 27 manager addresses derive from fleet.json. All 88 worker and shared role contracts
derive from assembly.json. Domain workers route to their manager. Every domain
defines independent verification and escalation to the escalation manager, whose
terminal route is the owner. Registration proves provider connectivity and local
routing. Two provider replies prove only those two assigned turns. No always-running
swarm or unlimited capability claim follows from registration.

Featherless uses its official OpenAI-compatible API. Its plan endpoint checks the
credential; model catalog availability is distinct from a successful generation.
The selected local provider is an explicit loopback OpenAI-compatible endpoint.
Discovery reads only three conventional loopback catalogs; it never scans LANs or
loads weights. Chat is bounded to recent conversation and private identity context.
Compatible HTTP providers use an explicit HTTPS or loopback OpenAI-compatible
endpoint. The worker selector can reuse the conversation's provider and model, use
Codex, or select a different HTTP route before setup review. An HTTP-only selection
does not require Codex login. Codex remains available through its local account and
thread. Advanced role and team routes use the same provider-neutral worker contract.
Keys are stored only in private state, never in SQLite events or returned settings.
HTTP providers refuse redirects; failed calls are not automatically replayed.

Identity import accepts up to 24,000 characters of owner-selected profile text.
The source file is unchanged. History migration, model continuity and restoration
of another runtime need their own actual adapters and readback evidence. Imported
text is context, not tool authority. Generated source recipes never include it.

## Installer watch

[Start a watch](../INSTALL.md#stay-alongside-the-user) from **Manifest → Watch**.
Each project has one observer, a fixed deadline of at most four hours and a
45-second heartbeat window. Observation polls every ten seconds. Assisted mode
polls every three seconds, accepts replies on stdin and ends on EOF. Stop it from
the interface or interrupt the command. Disconnecting leaves the interface running.

The observer sees changed setup, routine and thread summaries. With `--assist`
it also sees **new** owner messages addressed to **Installer** after connection.
The controller accepts a single answer per request. Repeating the same answer
returns its receipt. A disconnected watch cannot reply, claim an earlier request
or renew the deadline. The separate `--include-chat` option shares up to 40 recent
messages. Leave it off unless you have reviewed that conversation for sharing.

A watch checks timers and event conditions. The installing agent must read
the feed, investigate findings and work within the approved scope. A heartbeat
alone cannot demonstrate agent availability or authorize a mission.

Provider references:
- https://featherless.ai/docs/quickstart-guide
- https://featherless.ai/docs/api-reference-models
- https://featherless.ai/docs/api-reference-plan
- https://learn.chatgpt.com/docs/auth
