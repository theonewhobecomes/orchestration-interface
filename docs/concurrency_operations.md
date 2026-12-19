# Concurrency and operations

## Try one route, then grow

Start with a single configured route and check its usage budget. The controller
starts at eight simultaneous turns across all projects. A new native Codex route
defaults to eight and an HTTP route to one. A mission has its own reviewed
limit. The lowest applicable limit governs each request.

1. Ask the main conversation to **Check routing and concurrency**
   (`capacity_probe`). Enter one route ID in **Routes to check** and set
   **Parallel model turns** to one. Read the exact call count before approving.
   Real probes use the selected provider and can incur charges.
2. Inspect the result and save its report. Compare queue wait, request latency,
   total time, failures and observed in-flight requests on the next run.
3. When the controller is idle, open **Operations → Controller total →
   Controller capacity**. Review and save a shared ceiling from 1 to 32.
   Under **Provider routes**, open **Future route capacity** on the chosen
   route and review its separate ceiling from 1 to 32. Saving starts no work.
   These choices persist in the installation's private state. Changing either
   limit requires a fresh mission review.
4. Try a new check at two parallel turns, then increase in stages. For a
   16-turn test on one resource, the controller, route and mission must each
   allow at least 16. A controller at 16 with a route at 10 admits at most
   10 on that resource. Other projects can consume some of those slots.
5. Keep the smallest setting that delivers the desired throughput. Watch process
   memory, rate limits and latency. A native worker starts a local Codex process.
   If the system comes under pressure, lower the next mission's parallelism and
   reduce the saved ceilings once idle.

A probe can select one to eight distinct configured routes. Leaving the field
blank selects up to the first eight. At 1–8 parallel turns, the request budget
is twice the parallelism, capped at eight and large enough to cover every
selected route. At 9–32 turns it is one check per slot. Calls rotate through
the selected routes. Each reply must match a unique nonce and role. A failed
or uncertain attempt remains recorded and is never replayed. No deployment
is part of this diagnostic.

The report separates local admission from observed provider requests. A fast
request may finish between samples. A native acknowledgement or HTTP response
alone cannot establish the physical concurrency of a remote model server.
Use the retained measurements to compare actual performance on your workload.

## Dispatch and priority

Each workflow chooses **High**, **Normal** or **Background** priority in its
review. The selected priority, parallelism, deadline and adaptive choice are
part of the approval. Chat uses Normal unless its caller selects a priority.
Priority determines which eligible queued request starts next. Running
inference continues under its original grant and model.

Admission reserves workspace, controller and provider slots together.
Waiting work holds no slots. A blocked resource lets unrelated healthy routes
progress. Equal priorities use FIFO and older requests gain priority over
time. Cancellation and deadlines apply while waiting, before submission and
while observing a turn. Conversation text is retained before admission so a
cancelled queued chat keeps the user's message.

Role-specific routes take precedence over team routes, then the default route.
Operations shows that choice and the shared resource ID. Routes to the same
provider, model and normalized endpoint share the strictest cap, including
routes in other open projects. Loopback aliases cannot multiply capacity.
There is no automatic fallback, retry or model loading.

During an environment assessment, an independent role can start as soon as
a peer in the same phase finishes. Managers finish before specialists begin,
then independent review follows. Targeted repairs retain their separate budget
of at most eight roles with up to three in parallel.

Provider-routed workflows and chats in different projects share the controller
pool. Each project still admits one running deployment workflow. Extra chats
can prepare separate unapproved follow-up intents. The workspace returns to
its ordinary eight-turn ceiling after a mission. Legacy artifact runs, native
rollcalls, manager and desktop operations retain their exclusive gates.
Independent controller processes need an external shared scheduler to enforce
a workstation-wide limit.

## Pressure and recovery

Workers run on demand and drain when work finishes. HTTP 429 or 503 responses
can lower the effective route limit. Successful completions restore it gradually
within the configured and reviewed bounds. Inspect the reason and date of a
target change, cooldown, wait and latency statistics in Operations. The
controller measures request timing and makes no assumptions about GPU use.

Disabling a workflow's adaptive choice fixes its workspace target. The shared
provider can still reduce its own target under pressure. Provisioning VMs,
containers or model servers needs separate operations, provider bindings,
resource and spending bounds, and qualification.

A timeout or lost connection cannot establish that remote inference stopped.
Unconfirmed submissions retain their resource, workspace and controller
occupancy. A restart restores these holds without replaying them.

A late terminal response can resolve occupancy. Its output stays discarded
and its original task outcome stays unchanged. To reconcile manually, confirm
the request ended at the provider, add a note and release that one held receipt.
The ledger records an owner assertion. Original output stays discarded. This
control cannot release a currently known in-flight request.

## Inspect work and evidence

**Operations** shows occupied and admitted slots, provider requests, queue
times, route limits, adaptive state and uncertainty holds. Aliased routes
share a count. Submitted jobs appear separately from unapproved workflow
intentions. Missing metrics show unavailable, and a failed refresh marks the
prior observation stale. Polling stops when the panel closes. Bounded samples
live in the current process. Receipts retain outcomes and holds across restarts.

The pipeline strip keeps rapid-dev, rapid-test, stage and live visible, including
failed, stopped and unavailable lanes. Each card shows its running commit and
health. Connectors show checks for the desired revision. A new failed candidate
leaves an older healthy Live runtime green. Equal commit IDs alone cannot prove
a gate passed. Loaded frontend and accepted Live can differ until refresh.
Open a lane for its checks and previews.

For presentation changes the builder and reviewer receive selectors, visible
labels and input types from the approved committed interface. They must match
the requested control. Desktop and phone browser gates still determine whether
a change can reach Live, regardless of model review.

## API

| Operation | Input or result |
| --- | --- |
| `GET /api/performance` | Admission, route and queue snapshot including `management.max_concurrency` |
| `GET /api/pipeline` | Four lanes linked to their evidence |
| `GET /api/environments` | Full environment details and the same pipeline |
| `POST /api/performance/controller-capacity` | `{previous,max_concurrency}` when idle, both integers 1–32. The previous value must still match. |
| `POST /api/performance/route-capacity` | `{route_id,max_concurrency}` when idle, integer 1–32 |
| `POST /api/performance/reconcile` | `{receipt_id,evidence:{note},owner_confirmed:true}` for one quarantined request |

Mutations require the controller's same-origin token and preserve recorded
history. Snapshots omit keys, endpoints, task prompts and transcripts.

## Repeat the local checks

From the source checkout, run these tests without a provider account.

```sh
python3 -m unittest discover -s tests -p 'test_dispatch_integration.py' -v
python3 -m unittest discover -s tests -p 'test_capacity_probe.py' -v
```

The HTTP test holds concurrent requests on a loopback echo server and verifies
independent ceilings of 12, 10 and 32. On POSIX with executable temporary
storage, a separate test holds 12 disposable processes at the native adapter's
stdio protocol boundary. Both use deterministic replies. Verifying throughput
or quality on a real model requires a separately approved provider run.
