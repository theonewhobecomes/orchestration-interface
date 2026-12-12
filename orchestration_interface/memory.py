"""A rebuildable per-project graph over attributed operational records."""

import json
import os
import re
import sqlite3
from contextlib import closing
from typing import Any

from .ledger import Ledger


def _terms(text: str) -> list[str]:
    common = {"the", "and", "what", "for", "that", "this", "you", "with", "how", "have", "our", "was", "can"}
    return list(dict.fromkeys(word for word in re.findall(r"[^\W_]{3,}", text.casefold()) if word not in common))


def recall(ledger: Ledger, query: str, *, skip_message: int | None = None) -> dict[str, Any]:
    """Catch up from stable primary keys, then retrieve a bounded set of linked records."""
    path = ledger.directory / "memory.sqlite3"
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    os.close(fd)
    with closing(sqlite3.connect(path, timeout=10)) as graph, graph, ledger.connect() as source:
        graph.row_factory = sqlite3.Row
        graph.executescript("""
            CREATE TABLE IF NOT EXISTS nodes(id TEXT PRIMARY KEY, kind TEXT, body TEXT, stamp REAL);
            CREATE TABLE IF NOT EXISTS edges(src TEXT, rel TEXT, dst TEXT, PRIMARY KEY(src,rel,dst));
            CREATE INDEX IF NOT EXISTS edges_dst ON edges(dst);
            CREATE TABLE IF NOT EXISTS terms(term TEXT, node TEXT, PRIMARY KEY(term,node));
            CREATE TABLE IF NOT EXISTS cursors(source TEXT PRIMARY KEY, last_id INTEGER);
        """)
        graph.execute("BEGIN IMMEDIATE")
        source.execute("BEGIN")
        graph.execute("INSERT OR IGNORE INTO nodes VALUES ('project','project','',0)")

        def put(key: str, kind: str, body: str, stamp: float, parent: str, relation: str) -> None:
            graph.execute("INSERT OR REPLACE INTO nodes VALUES (?,?,?,?)", (key, kind, body[:4000], stamp))
            graph.execute("INSERT OR IGNORE INTO edges VALUES (?,?,?)", (parent, relation, key))
            graph.executemany("INSERT OR IGNORE INTO terms VALUES (?,?)",
                              ((word, key) for word in _terms(body[:4000])[:200]))

        mail_columns = {c["name"] for c in source.execute("PRAGMA table_info(coord_mail)")}
        linked_mail = {"owner_message_id", "reply_message_id"} <= mail_columns

        # Each table is append-only in application use. A failed batch rolls back its cursor.
        for table, pk in (("messages", "sequence"), ("lessons", "id"), ("events", "sequence")):
            cursor = graph.execute("SELECT last_id FROM cursors WHERE source=?", (table,)).fetchone()
            last = cursor[0] if cursor else 0
            rows = source.execute(f"SELECT * FROM {table} WHERE {pk}>? ORDER BY {pk} LIMIT 2000", (last,))
            for row in rows:
                last = row[pk]
                if table == "messages":
                    put(f"message:{last}", row["role"], row["text"], row["created"], "project", "has_message")
                    if row["role"] == "assistant":
                        mail = (source.execute("SELECT owner_message_id FROM coord_mail WHERE reply_message_id=?",
                                               (last,)).fetchone() if linked_mail else None)
                        if mail is not None:
                            owner = mail[0]
                        else:
                            exclude = (" AND NOT EXISTS (SELECT 1 FROM coord_mail WHERE owner_message_id=sequence)"
                                       if linked_mail else "")
                            owner = source.execute("SELECT max(sequence) FROM messages WHERE role='user' AND sequence<?"
                                                   + exclude, (last,)).fetchone()[0]
                        if owner is not None:
                            graph.execute("INSERT OR IGNORE INTO edges VALUES (?,'answered_by',?)", (f"message:{owner}", f"message:{last}"))
                elif table == "lessons":
                    put(f"lesson:{last}", "candidate_lesson", row["text"], row["created"],
                        "subject:" + row["run_id"], "yielded_lesson")
                else:
                    subject = "subject:" + row["subject"]
                    graph.execute("INSERT OR IGNORE INTO nodes VALUES (?,?,?,?)",
                                  (subject, "subject", row["subject"], row["created"]))
                    graph.execute("INSERT OR IGNORE INTO edges VALUES ('project','tracks',?)", (subject,))
                    if row["kind"] == "run.approved":
                        proposal = json.loads(row["payload"]).get("proposal_id")
                        if proposal:
                            graph.execute("INSERT OR IGNORE INTO edges VALUES (?,'authorized_run',?)", ("subject:" + proposal, subject))
                    # Keep receipts locatable without copying raw tool payloads into prompts.
                    put(f"event:{last}", "receipt", row["kind"], row["created"], subject, "has_receipt")
            graph.execute("INSERT OR REPLACE INTO cursors VALUES (?,?)", (table, last))
        if source.execute("SELECT 1 FROM sqlite_master WHERE name='planning_findings'").fetchone():
            for table in ("planning_evidence", "planning_findings", "planning_milestones"):
                cursor = graph.execute("SELECT last_id FROM cursors WHERE source=?", (table,)).fetchone()
                last = cursor[0] if cursor else 0
                for row in source.execute(f"SELECT rowid AS seq,data FROM {table} WHERE rowid>? ORDER BY rowid LIMIT 2000", (last,)):
                    last = row["seq"]
                    item = json.loads(row["data"])
                    if table == "planning_evidence":
                        put(item["id"], "observation", item["kind"], 0, "subject:" + item["baseline_id"], "observed")
                    elif table == "planning_findings":
                        put(item["id"], "agent_finding", item["finding"]["summary"], 0,
                            "subject:" + item["run_id"], "reported")
                        graph.executemany("INSERT OR IGNORE INTO edges VALUES (?,'supports',?)",
                                          ((e, item["id"]) for e in item["evidence"]))
                    else:
                        put(item["id"], "proposed_milestone", item["title"] + " " + item.get("next_action", ""),
                            0, item["finding_id"], "proposed")
                graph.execute("INSERT OR REPLACE INTO cursors VALUES (?,?)", (table, last))
        if source.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='coord_records'").fetchone():
            cursor = graph.execute("SELECT last_id FROM cursors WHERE source='coord_records'").fetchone()
            last = cursor[0] if cursor else 0
            for row in source.execute("SELECT rowid AS seq,* FROM coord_records WHERE rowid>? ORDER BY rowid LIMIT 2000", (last,)):
                last = row["seq"]
                record = json.loads(row["data"])
                output = record["output"]
                body = output.get("improvement") or output.get("rationale") or output.get("summary") or output.get("text", "")
                key = "manager_record:" + row["id"]
                put(key, "manager_" + row["phase"], (record.get("role_id") or "@" + row["alias"]) + " (model opinion) " + body,
                    row["created"], "subject:" + (row["meeting_id"] or row["mail_id"]), "received")
                graph.executemany("INSERT OR IGNORE INTO edges VALUES (?,'informed',?)",
                                  (("manager_record:" + ref, key) for ref in record.get("sources", [])))
            graph.execute("INSERT OR REPLACE INTO cursors VALUES ('coord_records',?)", (last,))
        terms = _terms(query)[:12]
        results = []
        if terms:
            marks = ",".join("?" for _ in terms)
            rows = graph.execute(f"""SELECT id,kind,substr(body,1,800) AS excerpt, count(*) AS score
                 FROM terms JOIN nodes ON nodes.id=terms.node WHERE terms.term IN ({marks})
                 AND id != ? GROUP BY id ORDER BY score DESC,stamp DESC LIMIT 6""",
                                 (*terms, f"message:{skip_message}"))
            for row in rows:
                refs = [dict(edge) for edge in graph.execute("SELECT src,rel FROM edges WHERE dst=?", (row["id"],))]
                results.append({"source": row["id"], "kind": row["kind"], "excerpt": row["excerpt"], "links": refs})
        return {"brief": ledger.get("project_brief") or "", "matches": results}
