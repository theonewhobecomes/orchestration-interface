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
    knowledge_views = []
    with ledger.connect() as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='knowledge_lessons'").fetchone():
            from .knowledge import list_lessons
            knowledge_views = list_lessons(ledger)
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
            body = body[:4000]
            old = graph.execute("SELECT kind,body,stamp FROM nodes WHERE id=?", (key,)).fetchone()
            changed = old is None or tuple(old) != (kind, body, stamp)
            if changed:
                graph.execute("INSERT OR REPLACE INTO nodes VALUES (?,?,?,?)", (key, kind, body, stamp))
                graph.execute("DELETE FROM terms WHERE node=?", (key,))
            graph.execute("INSERT OR IGNORE INTO edges VALUES (?,?,?)", (parent, relation, key))
            if changed:
                graph.executemany("INSERT OR IGNORE INTO terms VALUES (?,?)",
                                  ((word, key) for word in _terms(body)[:200]))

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
                    mission_source = (source.execute("SELECT 1 FROM sqlite_master WHERE name='missions'").fetchone()
                                      and source.execute("SELECT 1 FROM missions WHERE id=?", (row["run_id"],)).fetchone())
                    put(f"lesson:{last}", "candidate_lesson", row["text"], row["created"],
                        ("mission:" if mission_source else "subject:") + row["run_id"], "yielded_lesson")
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
        if source.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='missions'").fetchone():
            for row in source.execute("SELECT data FROM missions ORDER BY rowid DESC LIMIT 256"):
                mission = json.loads(row["data"])
                key = "mission:" + mission["id"]
                put(key, "workflow", mission["objective"] + " " + " ".join(mission["acceptance"]),
                    mission["created_at"], "project", "has_workflow")
                if mission.get("source_message"):
                    graph.execute("INSERT OR IGNORE INTO edges VALUES (?,'requested',?)",
                                  ("message:" + str(mission["source_message"]), key))
                if mission.get("approved"):
                    grant = "grant:" + mission["contract_sha256"]
                    put(grant, "approved_scope", json.dumps(mission["bounds"], sort_keys=True),
                        mission["approved_at"], key, "authorized_by")
                for observation in mission.get("observations", []):
                    put(observation["id"], "observation", observation["kind"] + " " +
                        json.dumps(observation["data"], sort_keys=True), observation["observed_at"], key, "observed")
                release = mission.get("release") or {}
                if release.get("sha"):
                    put("release:" + release["sha"], "release", "Accepted local live revision " + release["sha"],
                        mission.get("completed_at", mission["created_at"]), key, "deployed_as")
                archive = mission.get("archive") or {}
                if archive:
                    put("archive:" + mission["id"], "archive", "Workflow example and private actor receipts: " + mission["objective"],
                        mission.get("completed_at", mission["created_at"]), key, "archived_as")
            cursor = graph.execute("SELECT last_id FROM cursors WHERE source='mission_records'").fetchone()
            last = cursor[0] if cursor else 0
            for row in source.execute("SELECT * FROM mission_records WHERE id>? ORDER BY id LIMIT 2000", (last,)):
                last = row["id"]
                record = json.loads(row["data"])
                output = record.get("output") or {}
                contract = record.get("contract") or output.get("contract") or {}
                finding = output.get("finding") or record.get("finding") or {}
                body = row["role_id"] + " " + row["phase"] + " " + finding.get("summary", "") + " " + "; ".join(contract.get("responsibility", []))
                controller_operation = row["phase"] == "operation" and record.get("receipt", {}).get("provider") == "controller"
                if controller_operation:
                    body += " Controller operation " + str(record.get("operation", "")) + "; " + str(record.get("status", "unknown"))
                    body += "; no model turn. " + json.dumps(output.get("data", {}), sort_keys=True)
                if type(output.get("passed")) is bool:
                    body += " Model contract review " + ("passed" if output["passed"] else "held") + "; runtime acceptance is separate."
                key = "mission_record:" + str(last)
                put(key, "controller_operation" if controller_operation else "role_result", body,
                    row["created"], "mission:" + row["mission_id"], "produced")
                if controller_operation:
                    for observation in output.get("sources", []):
                        identity = observation.get("id")
                        if not isinstance(identity, str) or not identity:
                            continue
                        if identity.startswith("operation-observation:"):
                            put(identity, "dated_controller_observation", "Dated controller observation " +
                                str(observation.get("sha256", "")) + " " +
                                json.dumps(observation.get("data", {}), sort_keys=True),
                                observation.get("observed_at", row["created"]), key, "observed")
                        elif graph.execute("SELECT 1 FROM nodes WHERE id=?", (identity,)).fetchone():
                            graph.execute("INSERT OR IGNORE INTO edges VALUES (?,'resolved_original',?)", (key, identity))
                actor = "actor:" + row["role_id"]
                graph.execute("INSERT OR IGNORE INTO nodes VALUES (?,?,?,?)", (actor, "role", row["role_id"], 0))
                graph.execute("INSERT OR IGNORE INTO edges VALUES (?,'assigned_to',?)", (key, actor))
                if row["phase"] == "operating_contract_proof":
                    for proof in record.get("evidence", []):
                        if isinstance(proof, dict) and str(proof.get("id", "")).startswith("controller:operating-contract-check:"):
                            put(proof["id"], "controller_structural_proof", proof["kind"] + " " + json.dumps(proof["data"], sort_keys=True),
                                row["created"], "mission:" + row["mission_id"], "structurally_checked")
                            graph.execute("INSERT OR IGNORE INTO edges VALUES (?,'supported_by',?)", (key, proof["id"]))
                for ref in output.get("evidence", []):
                    if isinstance(ref, str) and graph.execute("SELECT 1 FROM nodes WHERE id=?", (ref,)).fetchone():
                        graph.execute("INSERT OR IGNORE INTO edges VALUES (?,'supported_by',?)", (key, ref))
                for ref in set(contract.get("evidence", []) + finding.get("evidence", [])):
                    graph.execute("INSERT OR IGNORE INTO edges VALUES (?,'supported_by',?)", (key, ref))
                for checker in contract.get("independent_check", []):
                    graph.execute("INSERT OR IGNORE INTO nodes VALUES (?,?,?,?)", ("actor:" + checker, "role", checker, 0))
                    graph.execute("INSERT OR IGNORE INTO edges VALUES (?,'assigned_checker',?)", (key, "actor:" + checker))
                for peer in record.get("reviewed_role_ids", []):
                    previous = source.execute("SELECT id FROM mission_records WHERE mission_id=? AND role_id=? AND id<? ORDER BY id DESC LIMIT 1",
                                              (row["mission_id"], peer, last)).fetchone()
                    if previous:
                        graph.execute("INSERT OR IGNORE INTO edges VALUES (?,'reviewed',?)", (key, "mission_record:" + str(previous[0])))
            graph.execute("INSERT OR REPLACE INTO cursors VALUES ('mission_records',?)", (last,))
        if source.execute("SELECT 1 FROM sqlite_master WHERE name='knowledge_experiences'").fetchone():
            for row in source.execute("SELECT data FROM knowledge_experiences ORDER BY created DESC LIMIT 256"):
                experience = json.loads(row[0])
                put(experience["id"], "experience", experience["objective"] + " Outcome: " + experience["outcome"],
                    experience["created_at"], "mission:" + experience["mission_id"], "yielded_experience")
                for actor in source.execute("SELECT DISTINCT role_id FROM mission_records WHERE mission_id=?",
                                            (experience["mission_id"],)):
                    graph.execute("INSERT OR IGNORE INTO edges VALUES (?,'involved',?)",
                                  (experience["id"], "actor:" + actor[0]))
            for lesson in knowledge_views:
                put(lesson["id"], "lesson_" + lesson["state"], lesson["state"] + ": " + lesson["statement"] +
                    " Limits: " + "; ".join(lesson["limits"]) + " Counterexamples: " + "; ".join(lesson["counterexamples"]),
                    lesson["created_at"], lesson["experience_id"], "yielded_lesson")
                for other in lesson.get("contradicts", []):
                    graph.execute("INSERT OR IGNORE INTO edges VALUES (?,'contradicts',?)", (lesson["id"], other))
                if lesson.get("supersedes"):
                    graph.execute("INSERT OR IGNORE INTO edges VALUES (?,'supersedes',?)", (lesson["id"], lesson["supersedes"]))
                for transition in lesson["history"]:
                    for field, relation in (("owner_decision", "adopted_by"), ("receipt_id", "evidence_checked_by")):
                        if type(transition["details"].get(field)) is int:
                            graph.execute("INSERT OR IGNORE INTO edges VALUES (?,?,?)",
                                          (lesson["id"], relation, "event:" + str(transition["details"][field])))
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


def graph_view(ledger: Ledger, focus: str | None = None, *, depth: int = 2, limit: int = 80) -> dict[str, Any]:
    """Read a bounded real neighbourhood; never synthesize missing graph nodes."""
    if (type(depth) is not int or not 1 <= depth <= 3 or type(limit) is not int or not 1 <= limit <= 200
            or focus is not None and (not isinstance(focus, str) or not 1 <= len(focus) <= 240)):
        raise ValueError("Choose graph depth 1–3 and at most 200 nodes")
    recall(ledger, "")
    with closing(sqlite3.connect(ledger.directory / "memory.sqlite3")) as db:
        db.row_factory = sqlite3.Row
        totals = {"nodes": db.execute("SELECT count(*) FROM nodes").fetchone()[0],
                  "relations": db.execute("SELECT count(*) FROM edges").fetchone()[0]}
        if focus:
            if not db.execute("SELECT 1 FROM nodes WHERE id=?", (focus,)).fetchone():
                return {"focus": focus, "nodes": [], "edges": [], "totals": totals, "truncated": False}
            chosen, frontier = {focus}, {focus}
            for _ in range(depth):
                if not frontier or len(chosen) >= limit:
                    break
                marks = ",".join("?" for _ in frontier)
                rows = db.execute(f"SELECT src,dst FROM edges WHERE src IN ({marks}) OR dst IN ({marks}) ORDER BY src,rel,dst LIMIT ?",
                                  (*sorted(frontier), *sorted(frontier), limit * 8)).fetchall()
                neighbours = sorted({endpoint for row in rows for endpoint in row} - chosen)
                frontier = {key for key in neighbours if db.execute("SELECT 1 FROM nodes WHERE id=?", (key,)).fetchone()}
                frontier = set(sorted(frontier)[:limit - len(chosen)])
                chosen.update(frontier)
        else:
            chosen = {row[0] for row in db.execute("SELECT id FROM nodes ORDER BY stamp DESC,id LIMIT ?", (limit,))}
        if not chosen:
            return {"focus": focus, "nodes": [], "edges": [], "totals": totals, "truncated": False}
        marks = ",".join("?" for _ in chosen)
        nodes = [dict(row) for row in db.execute(f"SELECT id,kind,substr(body,1,600) AS excerpt,stamp FROM nodes WHERE id IN ({marks}) ORDER BY kind,id", tuple(sorted(chosen)))]
        edges = [dict(row) for row in db.execute(f"SELECT src,rel,dst FROM edges WHERE src IN ({marks}) AND dst IN ({marks}) ORDER BY src,rel,dst LIMIT 1200",
                                                (*sorted(chosen), *sorted(chosen)))]
        return {"focus": focus, "nodes": nodes, "edges": edges, "totals": totals,
                "truncated": len(chosen) >= limit or totals["nodes"] > len(chosen)}
