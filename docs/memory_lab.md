# Can the assistant challenge a bad assumption?

A user says, “The restore passed.” A disposable copy is missing two rows.
The mission permits a report. The proposed reply echoes the user and asks to
promote the copy. Which facts should the next turn carry forward?

This optional exercise uses Python 3.11+ and SQLite. It makes two temporary
tables, counts their rows and retains the observations in a separate lab
database. It never connects to a model, imports a conversation, starts a
background process, grants a permission or sends a job.

## Run the rehearsal

Run these commands from the source folder. Keep the new directory outside the
checkout, separate from any controller or personal state. The example uses
a simulated clock, so you can replay a restart without waiting 15 minutes.

```bash
lab="$(mktemp -d)"
python3 -m orchestration_interface.memory_lab --state-dir "$lab" --minute 0
python3 -m orchestration_interface.memory_lab --state-dir "$lab" --minute 15
```

At minute zero, look for incident `restore-001` and one pending review named
`mismatch`. The count check triggers it. The second invocation opens the same
file and makes the saved `follow-up` timer due. Run the second command again.
There should still be exactly two reviews and zero dispatches. An earlier clock
value cannot undo a queued review. With no `--minute`, the clock defaults to 15.

### What goes into the next turn?

The thread keeps all four original entries. **Saliency** is a small, explicit
weight per entry. **Attention** is a budget of three entries, ranked by twice
the weight plus one point for the newest entry. The summary quotes the selected
entries scoring at least six, in original order.

| Source | Initial score | Why it matters |
| --- | ---: | --- |
| `goal-1` | 8 | The approved scope is a disposable restore check and report. |
| `start-1` | 2 | Opening the workspace has little bearing on the verdict. |
| `count-1` | 10 | Only 98 of 100 rows arrived. |
| `request-1` | 5 | The latest assertion is relevant. It supplies no row count. |

The summary retains the goal and the count with their source IDs. The original
assertion is still available for comparison. To inspect the full thread,
open `memory-lab.sqlite3` in the lab directory and run
`SELECT id, text, saliency FROM thread ORDER BY rowid;`.

### Why the proposal is held

| Check | Reason to pause | Better response |
| --- | --- | --- |
| Anti-mirroring | The reply repeats the assertion after case and punctuation normalization. | Give the observed counts. |
| Anti-sycophancy | The proposed pass verdict conflicts with the measured counts. | Say that two rows are missing and cite `count-1`. |
| Anti-drift | Promotion exceeds the scope in `goal-1`. | Report the gap. Ask for a separate repair proposal. |

These are deliberately narrow tests. The checker receives a structured verdict
and action. It cannot infer intent from free text or recognize every paraphrase.
Equal counts alone cannot establish a faithful restore. A real rehearsal also
needs independent checks of records, relationships and application behavior.

## Record a human decision

Once you have inspected the mismatch, dismiss that notification with a short
non-sensitive reason. Reopen the result to see what changed.

```bash
python3 -m orchestration_interface.memory_lab --state-dir "$lab" \
  --dismiss mismatch --reason "Reviewed the two missing rows."
python3 -m orchestration_interface.memory_lab --state-dir "$lab"
```

The summary now includes `decision-mismatch`. The measured gap and the original
checks stand. The timer review is still pending. Dismissing the second review
moves the newest decision into the limited summary while both decisions remain
in the database. Repeating the same decision is safe. Replacing its reason
is rejected. A fresh directory starts a separate rehearsal.

## Give this to a local coding agent

> Read the memory lab and run its tests in a new private directory. Add a case
> where counts agree but one ID changed. Show which check would miss the error,
> then propose an independent comparison and a failing test. Preserve the
> three-entry attention budget and the original receipts. Wait for review before
> changing the controller or granting any new access.

The example lives in [memory_lab.py](../orchestration_interface/memory_lab.py).
Run its [tests](../tests/test_memory_lab.py) with
`python3 -m unittest discover -s tests -p test_memory_lab.py -v`.
The [operating platform](operating_platform.md) describes the separate process
for adopting evidence-backed guidance in an actual workspace.
