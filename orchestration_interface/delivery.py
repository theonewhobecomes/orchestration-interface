"""Trusted GitLab operations for one explicitly bound project and protected branch."""

import argparse
import fnmatch
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .ledger import Ledger
from .change import prepare


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class GitLab:
    def __init__(self, origin: str, token: str):
        self.base = origin + "/api/v4"
        self.secret = token
        self.opener = build_opener(NoRedirect())

    def call(self, method: str, route: str, body: dict | None = None) -> Any:
        data = json.dumps(body).encode() if body is not None else None
        req = Request(self.base + route, data=data, method=method,
                      headers={"PRIVATE-TOKEN": self.secret, "Content-Type": "application/json"})
        with self.opener.open(req, timeout=15) as response:
            raw = response.read(2_000_001)
            if len(raw) > 2_000_000:
                raise ValueError("Provider response exceeded the configured bound")
            return json.loads(raw) if raw else {}


def bind(ledger: Ledger, lane: str, origin: str, project_id: int, branch: str) -> dict:
    """Save an owner-selected provider identity without contacting the provider."""
    if lane not in {"system", "target"}:
        raise ValueError("Choose system or target")
    url = urlsplit(origin)
    if (url.scheme != "https" or not url.hostname or url.username or url.password
            or url.query or url.fragment or url.path not in {"", "/"} or type(project_id) is not int
            or project_id < 1 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./-]{0,119}", branch)):
        raise ValueError("Specify an HTTPS GitLab origin, numeric project ID and exact branch")
    value = {"origin": "https://" + url.netloc, "project_id": project_id, "branch": branch}
    with ledger.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        for row in db.execute("SELECT key,value FROM metadata WHERE key IN ('delivery:system','delivery:target')"):
            existing = json.loads(row["value"])
            if row["key"] == "delivery:" + lane:
                if existing != value:
                    raise ValueError("This lane is bound to another target. Use separate project state.")
                return existing
            if (existing["origin"], existing["project_id"]) == (value["origin"], project_id):
                raise ValueError("Choose a distinct repository for each lane")
        db.execute("INSERT INTO metadata VALUES (?,?)", ("delivery:" + lane, json.dumps(value)))
        ledger._event(db, "delivery.bound", lane, {"actor": "owner", **value})
    return value


class Delivery:
    def __init__(self, ledger: Ledger, lane: str, remote: GitLab):
        self.ledger = ledger
        self.lane = lane
        self.binding = json.loads(ledger.get("delivery:" + lane) or "null")
        if not self.binding:
            raise ValueError("Bind this lane first")
        self.remote = remote
        self.project_id = self.binding["project_id"]
        self.branch = self.binding["branch"]
        self.prefix = f"/projects/{self.project_id}"
        self.actor = remote.call("GET", "/user")["id"]
        info = self.read("")
        if info.get("id") != self.project_id or info.get("default_branch") != self.branch:
            raise ValueError("Provider identity or default branch differs from the binding")
        self.info = info

    def read(self, route: str) -> Any:
        return self.remote.call("GET", self.prefix + route)

    def change(self, method: str, route: str, data: dict, subject: str) -> Any:
        fields = {"actor": self.actor, "lane": self.lane, "project_id": self.project_id,
                  "method": method, "route": route,
                  "input_sha256": hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()}
        self.ledger.record("delivery.requested", subject, fields)
        try:
            result = self.remote.call(method, self.prefix + route, data)
        except Exception as exc:
            self.ledger.record("delivery.unconfirmed", subject, {**fields, "error": type(exc).__name__})
            raise
        self.ledger.record("delivery.responded", subject, {**fields, "id": result.get("id")})
        return result

    def rules(self) -> list[dict]:
        matching = []
        for page in range(1, 21):
            rows = self.read(f"/protected_branches?per_page=100&page={page}")
            matching.extend(r for r in rows if fnmatch.fnmatchcase(self.branch, r["name"]))
            if len(rows) < 100:
                return matching
        raise ValueError("Branch rule listing exceeded the inspection budget")

    def protection(self, provision: bool = False) -> None:
        rules = self.rules()
        for rule in rules:
            levels = rule.get("push_access_levels", [])
            if (rule.get("allow_force_push") is not False or not levels
                    or any(r.get("access_level") != 0 or r.get("user_id") or r.get("group_id")
                           or r.get("deploy_key_id") for r in levels)):
                raise ValueError("Existing matching branch rule permits direct or forced pushes")
        if not rules:
            if not provision:
                raise ValueError("Protected branch is missing")
            self.change("POST", "/protected_branches", {"name": self.branch, "push_access_level": 0,
                        "merge_access_level": 40, "allow_force_push": False}, self.lane)
        if (self.info.get("only_allow_merge_if_pipeline_succeeds") is not True
                or self.info.get("allow_merge_on_skipped_pipeline") is not False):
            if not provision:
                raise ValueError("The project must require successful, non-skipped pipelines")
            self.change("PUT", "", {"only_allow_merge_if_pipeline_succeeds": True,
                        "allow_merge_on_skipped_pipeline": False}, self.lane)
        policy = {"reset_approvals_on_push": True, "merge_requests_author_approval": False,
                  "disable_overriding_approvers_per_merge_request": True, "merge_requests_disable_committers_approval": True}
        observed = self.read("/approvals")
        if any(observed.get(key) is not value for key, value in policy.items()):
            if not provision:
                raise ValueError("Provider approval policy must prohibit self-review and reset stale approvals")
            self.change("POST", "/approvals", policy, self.lane)
        if provision:
            self.info = self.read("")
            self.protection()

    def open_mr(self, source: str, title: str, checks: list[str] | None = None, expected_sha: str | None = None) -> dict:
        if not source or source == self.branch or not title.strip():
            raise ValueError("Provide a feature branch and title")
        self.protection()
        head = self.read("/repository/branches/" + quote(source, safe=""))["commit"]["id"]
        if expected_sha and head != expected_sha:
            raise ValueError("Feature branch changed before MR submission")
        query = urlencode({"state": "opened", "source_branch": source, "target_branch": self.branch})
        previous = [m for m in self.read("/merge_requests?" + query) if m["source_project_id"] == self.project_id]
        if len(previous) > 1:
            raise ValueError("More than one matching merge request")
        result = previous[0] if previous else self.change("POST", "/merge_requests", {
            "source_branch": source, "target_branch": self.branch, "title": title,
            "description": "\n".join("- " + c for c in (checks or []))}, self.lane + ":" + head)
        return {"iid": result["iid"], "observed_source_sha": head, "url": result["web_url"]}

    def publish(self, order_id: str) -> dict:
        """Publish one frozen order onto a new feature branch and open its MR."""
        if not re.fullmatch("[a-f0-9]{64}", order_id):
            raise ValueError("Use an exact prepared change ID")
        self.protection()
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='feature_orders'").fetchone()
            row = db.execute("SELECT * FROM feature_orders WHERE id=?", (order_id,)).fetchone() if exists else None
            if not row or hashlib.sha256(row["frozen"].encode()).hexdigest() != order_id:
                raise ValueError("Unknown or changed work order")
            frozen = json.loads(row["frozen"])
            if frozen["lane"] != self.lane or frozen["binding"] != self.binding:
                raise ValueError("Work order belongs to another destination")
            if row["status"] == "opened":
                return json.loads(row["result"])
            if row["status"] != "prepared":
                raise ValueError("A publication was already attempted. Inspect its recorded branch and reconcile.")
            order = frozen["order"]
            head = self.read("/repository/branches/" + quote(self.branch, safe=""))
            if head["commit"]["id"] != order["base_sha"]:
                raise ValueError("Protected base changed. Review a new work order.")
            branch = "oi/change-" + order_id[:24]
            try:
                self.read("/repository/branches/" + quote(branch, safe=""))
            except HTTPError as exc:
                if exc.code != 404:
                    raise
            else:
                raise ValueError("Feature branch already exists")
            db.execute("UPDATE feature_orders SET status='publishing' WHERE id=?", (order_id,))
            self.ledger._event(db, "feature.approved", order_id, {"actor": self.actor, "branch": branch})
        try:
            # Branch creation is exclusive. Never append to an existing user branch.
            self.change("POST", "/repository/branches", {"branch": branch, "ref": order["base_sha"]}, order_id)
            result = self.change("POST", "/repository/commits", {"branch": branch,
                "commit_message": order["title"], "actions": [{"action": f["action"], "file_path": f["path"],
                "content": f["content"]} for f in order["files"]]}, order_id)
            if result.get("parent_ids") != [order["base_sha"]]:
                raise ValueError("Feature parent readback differs from the approved base")
            commit = result["id"]
            mr = self.open_mr(branch, order["title"], order["acceptance"], expected_sha=commit)
            published = {**mr, "branch": branch, "order_id": order_id}
        except Exception as exc:
            with self.ledger.connect() as db:
                db.execute("UPDATE feature_orders SET status='uncertain' WHERE id=?", (order_id,))
                self.ledger._event(db, "feature.unconfirmed", order_id, {"branch": branch, "error": type(exc).__name__})
            raise
        with self.ledger.connect() as db:
            db.execute("UPDATE feature_orders SET status='opened',result=? WHERE id=?", (json.dumps(published), order_id))
            self.ledger._event(db, "feature.mr.opened", order_id, published)
        return published

    def status(self, iid: int, sha: str) -> dict:
        """Count observed gates for this particular change and deployed revision."""
        if iid < 1 or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha):
            raise ValueError("Supply an IID and exact commit")
        self.protection()
        mr = self.read(f"/merge_requests/{iid}")
        if (mr.get("sha") != sha or mr.get("target_branch") != self.branch or
                mr.get("target_project_id") != self.project_id or mr.get("source_project_id") != self.project_id):
            raise ValueError("Change differs from the binding or expected SHA")
        subject = f"{self.lane}:{iid}:{sha}"
        pipe = mr.get("head_pipeline") or {}
        merged = mr.get("state") == "merged"
        revision = mr.get("merge_commit_sha") or mr.get("squash_commit_sha") or sha
        with self.ledger.connect() as db:
            approved = db.execute("SELECT 1 FROM events WHERE kind='delivery.approval.verified' AND subject=?",
                                  (subject,)).fetchone() is not None
        deployment = None
        if merged:
            query = urlencode({"environment": "production", "ref": self.branch, "status": "success",
                               "order_by": "id", "sort": "desc", "per_page": 100})
            deployment = next((d["id"] for d in self.read("/deployments?" + query)
                               if d.get("sha") == revision and d.get("ref") == self.branch
                               and (d.get("environment") or {}).get("name") == "production"), None)
        gates = {"protected_branch": True, "mr_pipeline": pipe.get("sha") == sha and pipe.get("status") == "success"
                 and pipe.get("source") == "merge_request_event",
                 "reviewed_sha": approved, "merged": merged, "deployed_revision": deployment is not None}
        complete = all(gates.values())
        if complete:
            with self.ledger.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                prior = db.execute("SELECT 1 FROM events WHERE kind='delivery.complete' AND subject=?", (subject,)).fetchone()
                if not prior:
                    self.ledger._event(db, "delivery.complete", subject, {"revision": revision, "deployment_id": deployment})
        return {"state": "complete" if complete else "pending", "gates": gates,
                "passed": sum(gates.values()), "total": len(gates), "deployment_id": deployment, "revision": revision}

    def decide(self, action: str, iid: int, sha: str) -> dict:
        if action not in {"approve", "merge"} or iid <= 0 or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha):
            raise ValueError("Supply a merge request IID and exact reviewed commit")
        route = f"/merge_requests/{iid}"
        subject = f"{self.lane}:{iid}:{sha}"
        self.protection()
        mr = self.read(route)
        if (mr.get("target_project_id") != self.project_id or mr.get("source_project_id") != self.project_id
                or mr["target_branch"] != self.branch or mr.get("sha") != sha):
            raise ValueError("Merge request scope or head changed")
        if action == "merge" and mr["state"] == "merged":
            return {"state": "merged", "sha": sha, "iid": iid}
        pipe = mr.get("head_pipeline") or {}
        if (mr["state"] != "opened" or mr.get("draft") or mr.get("has_conflicts") is not False
                or mr["author"]["id"] == self.actor or pipe.get("sha") != sha or pipe.get("status") != "success"
                or pipe.get("source") != "merge_request_event"):
            raise ValueError("Need an independent actor, open conflict-free MR and green MR pipeline on this SHA")
        approved = self.read(route + "/approvals")
        ids = {a["user"]["id"] for a in approved.get("approved_by", [])}
        with self.ledger.connect() as db:
            recorded = {json.loads(row[0])["actor"] for row in db.execute(
                "SELECT payload FROM events WHERE kind='delivery.approval.verified' AND subject=?", (subject,))}
        rules = self.read(route + "/approval_state").get("rules", [])
        if not any(rule.get("approvals_required", 0) > 0 for rule in rules):
            raise ValueError("No required approval rule applies to this merge request")
        if action == "approve":
            if self.actor not in ids or self.actor not in recorded:
                self.change("POST", route + "/approve", {"sha": sha}, subject)
            ids = {a["user"]["id"] for a in self.read(route + "/approvals").get("approved_by", [])}
            if self.actor not in ids or self.read(route)["sha"] != sha:
                raise ValueError("Approval readback failed")
            self.ledger.record("delivery.approval.verified", subject, {"actor": self.actor, "sha": sha})
            return {"state": "approved", "iid": iid, "sha": sha}
        if (self.actor in recorded or not ids.intersection(recorded) or approved.get("approvals_left") != 0
                or mr.get("detailed_merge_status") != "mergeable"):
            raise ValueError("Verified approval and all provider merge gates must pass")
        self.change("PUT", route + "/merge", {"sha": sha}, subject)
        observed = self.read(route)
        if observed["state"] != "merged" or observed["sha"] != sha:
            raise ValueError("Merge outcome unconfirmed")
        self.ledger.record("delivery.merge.verified", subject, {"actor": self.actor, "sha": sha})
        return {"state": "merged", "iid": iid, "sha": sha}


def main() -> int:
    """Run one scoped delivery operation in a separate credential-bearing process."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--lane", choices=["system", "target"], required=True)
    subs = parser.add_subparsers(dest="action", required=True)
    b = subs.add_parser("bind")
    b.add_argument("--origin", required=True)
    b.add_argument("--project-id", type=int, required=True)
    b.add_argument("--branch", default="main")
    subs.add_parser("protect")
    subs.add_parser("prepare").add_argument("order", type=Path)
    subs.add_parser("publish").add_argument("order_id")
    m = subs.add_parser("open")
    m.add_argument("--source", required=True)
    m.add_argument("--title", required=True)
    for action in ("approve", "merge", "status"):
        m = subs.add_parser(action)
        m.add_argument("--iid", type=int, required=True)
        m.add_argument("--sha", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        ledger = Ledger(args.state_dir)
        if args.action == "bind":
            result = bind(ledger, args.lane, args.origin, args.project_id, args.branch)
        elif args.action == "prepare":
            with args.order.open("rb") as handle:
                body = handle.read(768 * 1024 + 1)
            if len(body) > 768 * 1024:
                raise ValueError("Change file too large")
            result = prepare(ledger, args.lane, json.loads(body))
        else:
            binding = json.loads(ledger.get("delivery:" + args.lane) or "null")
            if not binding:
                raise ValueError("Bind this lane first")
            env_name = f"OI_{args.lane}_{args.action}_TOKEN".upper()
            token = os.environ.get(env_name)
            if not token:
                raise ValueError("Supply " + env_name + " to the dedicated delivery process")
            d = Delivery(ledger, args.lane, GitLab(binding["origin"], token))
            if args.action == "publish":
                result = d.publish(args.order_id)
            elif args.action == "protect":
                d.protection(provision=True)
                result = {"state": "branch protection verified", **binding}
            elif args.action == "open":
                result = d.open_mr(args.source, args.title)
            elif args.action == "status":
                result = d.status(args.iid, args.sha)
            else:
                result = d.decide(args.action, args.iid, args.sha)
        print(json.dumps(result, indent=2))
        return 0
    except (ValueError, KeyError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
