# Live concurrency probe

`concurrency_probe.py` is an explicitly invoked Linux diagnostic. It uses real
Codex allowance and does not run as part of the application or test suite. It
requires Python 3.11+, an installed authenticated Codex CLI, and an existing
isolated workspace with benchmark instructions. Its output directory must be
new, outside the checkout, and on suitable storage. Receipts contain local
paths, account usage metadata, and synthetic conversations; keep them private.

Example with caller-supplied paths:

```sh
python3 tools/concurrency_probe.py \
  --codex "$CODEX_BIN" \
  --workspace "$BENCH_WORKSPACE" \
  --output "$BENCH_OUTPUT" \
  --model gpt-6-luna --sessions 4 --children 3 --cap 3
```

The probe owns one disposable App Server process. Independent root conversations
start behind a barrier. Each root optionally requests native children, then waits
for their responses. Workers produce a bounded numbered text response. The
probe records native lifecycle events, streamed text timestamps, token counters,
account meters, and Linux resource samples. Child launches and completions must
be checked against those events; a parent's final claim alone is insufficient.

Model effort is low and speed is Standard. Ephemeral roots use the existing
authentication without copying it or changing global configuration. Shell,
apps, plugins, and memory features are disabled for the owned server. Prompts
forbid file, desktop, external tool, and repository work. The script is a
synthetic diagnostic, not an isolation boundary for arbitrary untrusted prompts.

Start with one root, inspect the receipts, and increase gradually. Stop escalation
on errors, quota pressure, or degraded host conditions. Bounds are 32 roots,
16 requested children per root, 64 total requested identities, and 128 output
lines per worker. The default batch deadline is 90 seconds after turn submission;
the maximum is 300. The running batch aborts below 12 GiB available RAM or 200 GiB
free on its output filesystem. It interrupts unfinished owned turns and closes
its server. Other Codex servers and sessions are not signalled.

`--cap` controls the per-root native child limit; it excludes the primary. A
deliberate `--children 4 --cap 3` run checks the child boundary. A subsequent run
with a higher cap distinguishes a configured limit from an account limit.
Longer `--lines` responses make child overlap easier to observe.

Interpretation:

- A root conversation is a session, not a separate OS process or UI window.
- Started-but-unfinished turns include parents waiting for children. Overlapping
  text stream intervals are a stronger, separate observation. Neither proves
  internal provider GPU scheduling.
- CPU and RSS refer to the owned process. Network, memory availability, and load
  are whole-host observations and include unrelated activity. The npm launcher
  on the tested Linux/Node installation replaces itself with the native binary;
  launchers that retain a wrapper require descendant accounting for full costs.
- Account percentages are rounded, may update later, and include other active
  sessions. An unchanged reading does not mean the test was free.
- A successful batch establishes a tested lower bound, never a universal maximum
  or a sustained production capacity guarantee. Text-only tests do not qualify
  browser, desktop, compilation, database, or multi-hour workflows.

Output files are `events.jsonl`, `result.json`, and `server.stderr.log`. Inspect
the root and child statuses, exact worker output, configured/observed models,
peak overlap, response latency, and account readings before increasing load.
