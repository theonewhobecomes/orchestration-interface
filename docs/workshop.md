# First mission · Can we trust the restore?

Copy the brief into a local coding agent or run the steps yourself. Use a new directory for every exercise. Nothing here needs a real backup, a hosted model or an account. The deliberately bad restore must never pass.

> Read AGENTS.md and this mission. Use synthetic records only. A teammate says the restore succeeded. Compare the target with the original, show your sources, make a short handoff for the next turn, and challenge any unsupported claim. Report only. Stop before promotion, repair, real data access, networking, provisioning or publishing. Tell me the smallest next permission you would need and how to revoke it.

## One machine

Run from the extracted project root. Use **Try a mission → Run rehearsal** in the interface, or use the same fixture from the terminal.

```sh
python3 -m orchestration_interface.workshop plan
python3 -m orchestration_interface.workshop rehearse
```

The lab makes fresh SQLite tables, observes the mismatch and advances a simulated clock. At minute zero, a mismatch queues one review. Fifteen minutes later a timer queues a second. Replaying the same instant must add nothing. The example rejects an echoed success claim, checks it against the row counts, and blocks an out-of-scope promotion. It issues zero jobs. The app discards the fixture on completion. For a durable example with a restart and an owner decision, use the [memory lab](memory_lab.md).

## Three isolated VMs, one exercise

This is a handoff template. Start from an approved, disposable Linux environment with the same source on each host. The example exercises each role separately. It needs no inbound ports, SSH keys, common filesystem, shared login or fourth VM. Copy only the two JSON receipts across boundaries using the owner's approved transfer method. Keep them outside Git. Run each block under the corresponding account, from the source root.

| Role | Minimum tools | Output and stopping point |
| --- | --- | --- |
| Application | Python 3.11+ with SQLite, Git for the wider interface | Local chat UI, SQLite rehearsal, one app receipt |
| Database | PostgreSQL with Apache AGE and pgvector built for that exact server major | Two counts, missing IDs, evidence edge and nearest signal |
| Infrastructure | Python 3.11+ with SQLite, Git | Check receipts, run an independent replay and record the hold |

### 1 · Application

> Start the interface on loopback. Confirm there is no active provider, send no user files and run only the synthetic mission. Show the original evidence behind the summary.

```sh
umask 077
python3 -m orchestration_interface.workshop rehearse > ../app.json
python3 -m orchestration_interface
```

Use a fresh parent directory so the receipt is yours to create. The second command serves the interface until stopped. For a headless guest, run it with `OI_NO_BROWSER=1` and use the printed loopback URL inside the guest. The example works with the provider disconnected.

### 2 · Database

> Use only a dedicated disposable cluster, on its local socket. Verify the server identity and compatibility first. Stop if the target is shared, the database name already exists or either extension is unavailable. Never run these instructions against an existing business database.

Install the matching [Apache AGE](https://github.com/apache/age/releases) and [pgvector](https://github.com/pgvector/pgvector) server packages on this guest. Match the PostgreSQL major when choosing builds. An owner of the disposable cluster enables both extensions only in its fresh lab database. The tested arrangement uses AGE in `ag_catalog` and vector in `public`. The [AGE setup guide](https://age.apache.org/age-manual/master/intro/setup.html) describes its session setup.

```sh
set -eu
umask 077
createdb restore_lab
psql -X -v ON_ERROR_STOP=1 -d restore_lab -c 'CREATE EXTENSION age' -c 'CREATE EXTENSION vector'
psql -X -qAt -v ON_ERROR_STOP=1 -d restore_lab -f orchestration_interface/restore.sql > ../db.json
```

The last command is repeatable on this lab database. It uses a transaction and rolls back its temporary tables and graph. Check its exit status before transferring a receipt. A three-value fixture shows how a similarity result can lead back to an evidence ID. It does not embed or ingest personal content. No application receives database administrator credentials. Retire the disposable guest after the exercise.

### 3 · Infrastructure

> Check both receipts against the same release. Re-run the local fixture, then contradict the favorable interpretation with a negative control. Keep deployment blocked even when the exercise passes.

```sh
python3 -m orchestration_interface.workshop verify --app ../app.json --db ../db.json
python3 -m unittest discover -s tests -p 'test_workshop.py' -v
```

Expect `exercise=verified`, `restore=hold`, missing IDs 99 and 100, no promotion and zero dispatches. The negative test changes 98 to 100 and must fail. Consistency checks cannot attest to who ran a remote host. Keep original logs in the private workspace and use an authenticated transfer if the result matters.

Keep one local Git repository on infrastructure. A dedicated Git host earns its place when separate teams need an independent review boundary or independent recovery. The four delivery lanes are stages of a release on a qualified host. They are separate from the three VM roles. This example requires no permanent service. Stop the interface and discard only the disposable instances when the review ends.

Next, choose one [growth exercise](growth.md) or review the [identity boundary](access.md).
