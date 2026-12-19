"""Bounded, explicit-route inference diagnostics without deployment authority."""

from __future__ import annotations

import copy
import math
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable

from .capacity import MAX_CAPACITY, PRIORITIES
from .organization import actors


def _percentiles(values: list[float]) -> dict:
    ordered = sorted(values)
    return {"samples": len(ordered), **{name: round(ordered[max(0, math.ceil(len(ordered) * q) - 1)], 6)
            if ordered else None for name, q in (("p50", .5), ("p95", .95))}}


def _number(value: Any) -> bool:
    return type(value) in {int, float} and math.isfinite(value) and value >= 0


class _Cancellation:
    def __init__(self, owner: threading.Event, abort: threading.Event):
        self.owner, self.abort = owner, abort

    def is_set(self) -> bool:
        return self.owner.is_set() or self.abort.is_set()

    def __call__(self) -> bool:
        return self.is_set()


def execute_capacity_probe(ws: Any, item: dict, deadline: float,
                           cancel: threading.Event, on_result: Callable[[dict], None]) -> dict:
    """Run each frozen diagnostic once; failure aborts unsubmitted siblings.

    A successful nonce echo is evidence for this small request, not a role's
    semantic qualification, provider quality or physical parallel execution.
    The caller retains the original mission, controller grant and receipts.
    """
    probe = item.get("probe") or {}
    bounds = item.get("bounds") or {}
    if not isinstance(probe, dict) or not isinstance(bounds, dict):
        raise ValueError("The probe and its frozen bounds must be structured objects")
    route_ids, count = probe.get("route_ids"), probe.get("count")
    capacity, priority = bounds.get("max_agents"), bounds.get("priority", "normal")
    if (item.get("approved") is not True or not isinstance(item.get("id"), str) or not item["id"]
            or item.get("writes") != [] or item.get("candidate") or item.get("release")):
        raise ValueError("A capacity probe requires an approved read-only mission without a deployment")
    if (set(probe) != {"route_ids", "count"} or type(count) is not int or not 1 <= count <= MAX_CAPACITY
            or not isinstance(route_ids, list) or not 1 <= len(route_ids) <= count
            or any(not isinstance(key, str) or not key for key in route_ids)
            or len(set(route_ids)) != len(route_ids)):
        raise ValueError(f"Choose 1–{MAX_CAPACITY} probe requests and distinct selected routes within that count")
    if (type(capacity) is not int or not 1 <= capacity <= MAX_CAPACITY or not isinstance(priority, str) or priority not in PRIORITIES
            or "max_turns" in bounds and (type(bounds["max_turns"]) is not int or bounds["max_turns"] < count)):
        raise ValueError("The probe must fit its frozen concurrency, priority and model-turn budget")
    if not _number(deadline):
        raise ValueError("The probe needs its original absolute monotonic deadline")
    workers = ws.missions.providers
    configuration = workers.configuration()
    catalog = {row["id"]: row for row in configuration.get("routes", [])}
    if not set(route_ids) <= set(catalog):
        raise ValueError("A selected probe route is no longer configured")
    if item.get("provider_revision") and item["provider_revision"] != configuration.get("revision"):
        raise ValueError("Probe routes changed after the mission was frozen")
    roles = [role for role in actors() if role.get("team_id") == "inference" and role.get("execution") == "model"]
    if not roles:
        raise ValueError("The inference team has no registered model responsibilities")
    selected = [{key: catalog[route][key] for key in
                 ("id", "provider", "model", "effort", "max_concurrency", "resource_id") if key in catalog[route]}
                for route in route_ids]

    def snapshot() -> dict:
        return copy.deepcopy({"workspace": ws.model_slots.snapshot(),
            "global": getattr(ws, "shared_model_slots", None).snapshot()
                      if getattr(ws, "shared_model_slots", None) is not None else None,
            "providers": workers.operations_snapshot()})

    before = snapshot()
    started_at, started = time.time(), time.monotonic()
    local_abort, sample_stop = threading.Event(), threading.Event()
    combined = _Cancellation(cancel, local_abort)
    peak = {"observed_probe_admitted": 0, "observed_probe_provider_inflight": 0}

    def sample() -> None:
        admissions = ws.model_slots.snapshot().get("admissions", [])
        own = [row for row in admissions if (row.get("request") or {}).get("run_id") == item["id"]]
        peak["observed_probe_admitted"] = max(peak["observed_probe_admitted"], len(own))
        peak["observed_probe_provider_inflight"] = max(peak["observed_probe_provider_inflight"],
            sum(row.get("status") == "provider_inflight" for row in own))

    def monitor() -> None:
        while not sample_stop.is_set():
            sample()
            sample_stop.wait(.01)

    callback_lock = threading.RLock()

    def record(value: dict) -> None:
        with callback_lock:
            on_result(copy.deepcopy(value))

    def consult(index: int) -> dict:
        role, route = roles[index % len(roles)], route_ids[index % len(route_ids)]
        nonce = uuid.uuid4().hex
        task_id = item["id"] + ":capacity-probe:" + str(index + 1) + ":" + nonce
        row = {"index": index + 1, "task_id": task_id, "role_id": role["id"], "route_id": route,
               "nonce": nonce, "status": "not_started", "receipt": None}
        if combined.is_set() or time.monotonic() >= deadline:
            row["reason"] = "Stopped before submission; no provider request was made."
            return row
        task = {"phase": "capacity_probe", "objective": "Acknowledge this single bounded diagnostic by echoing the exact role and nonce.",
            "instructions": "Return the required JSON only. This diagnostic creates no tools, writes, model-load request, deployment permission or semantic-role qualification. Do not delegate or perform any other work.",
            "role_id": role["id"], "nonce": nonce, "acknowledged": "bounded_probe_acknowledged",
            "execution_context": {"run_id": item["id"], "task_id": task_id,
                "workflow": item.get("workflow", "capacity_probe"), "priority": priority},
            "output_schema": {"type": "object", "additionalProperties": False,
                "required": ["role_id", "nonce", "acknowledged"], "properties": {
                    "role_id": {"type": "string", "enum": [role["id"]]},
                    "nonce": {"type": "string", "enum": [nonce]},
                    "acknowledged": {"type": "string", "enum": ["bounded_probe_acknowledged"]}}}}
        record({"role_id": role["id"], "phase": "capacity_probe", "status": "assigned",
                "task_id": task_id, "route_id": route, "nonce": nonce,
                "receipt": {"model_turn": False, "provider_request_attempted": False, "inference_verified": False}})
        request_start = time.monotonic()
        result = None
        try:
            result = workers.run(role, task, combined, deadline, route_id=route)
            row["receipt"] = copy.deepcopy(result["receipt"])
            output, receipt = result["output"], result["receipt"]
            row["output"] = copy.deepcopy(output)
            if (output != {"role_id": role["id"], "nonce": nonce, "acknowledged": "bounded_probe_acknowledged"}
                    or receipt.get("provider_request_attempted") is not True
                    or receipt.get("inference_verified") is not True or receipt.get("status") != "completed"
                    or receipt.get("physical_execution_unconfirmed") is True
                    or receipt.get("role_id") != role["id"] or receipt.get("route_id") != route
                    or receipt.get("provider") != catalog[route]["provider"]
                    or receipt.get("model") != catalog[route]["model"]):
                raise ValueError("The reply or attributable provider receipt did not match this probe")
            row.update(status="completed", output=copy.deepcopy(output))
        except Exception as exc:
            receipt = getattr(exc, "receipt", None) or row["receipt"]
            row["receipt"] = copy.deepcopy(receipt) if receipt else None
            row["status"] = "uncertain" if ((receipt or {}).get("status") == "uncertain"
                or (receipt or {}).get("physical_execution_unconfirmed") is True) else "failed"
            if not receipt and combined.is_set():
                row["status"] = "not_started"
            row["error"] = "The bounded probe did not qualify; inspect its receipt. No retry or route fallback was made."
            local_abort.set()
        row["elapsed_seconds"] = round(time.monotonic() - request_start, 6)
        if row["status"] != "not_started":
            record({"role_id": role["id"], "phase": "capacity_probe", "status": row["status"],
                    "task_id": task_id, "route_id": route, "nonce": nonce,
                    **({"output": row["output"]} if "output" in row else {}),
                    "receipt": row["receipt"] or {"provider_request_attempted": False, "inference_verified": False},
                    **({"error": row["error"]} if "error" in row else {})})
        return row

    monitor_thread = threading.Thread(target=monitor, name="bounded-capacity-probe-observer", daemon=True)
    monitor_thread.start()
    try:
        with ThreadPoolExecutor(max_workers=capacity, thread_name_prefix="capacity-probe") as pool:
            futures = [pool.submit(consult, index) for index in range(count)]
            requests = sorted([future.result() for future in as_completed(futures)], key=lambda row: row["index"])
    finally:
        sample_stop.set()
        monitor_thread.join(1)
    after = snapshot()
    elapsed = time.monotonic() - started
    completed = sum(row["status"] == "completed" for row in requests)
    failed = sum(row["status"] == "failed" for row in requests)
    uncertain = sum(row["status"] == "uncertain" for row in requests)
    receipts = [row["receipt"] for row in requests if row["receipt"]]
    latencies = {}
    for label, field in (("queue_wait_seconds", "queue_wait_seconds"),
                         ("adapter_duration_seconds", "duration_seconds"),
                         ("provider_request_seconds", "provider_request_seconds")):
        latencies[label] = _percentiles([receipt[field] for receipt in receipts if _number(receipt.get(field))])
    return {"schema_version": 1, "workflow": item.get("workflow", "capacity_probe"), "run_id": item["id"],
        "status": "completed" if completed == count else "needs_attention" if failed or uncertain else "stopped",
        "started_at": started_at, "finished_at": time.time(), "requested": count,
        "attempted_requests": sum(receipt.get("provider_request_attempted") is True for receipt in receipts),
        "completed": completed, "failed": failed, "uncertain": uncertain,
        "skipped": sum(row["status"] == "not_started" for row in requests),
        "elapsed_seconds": round(elapsed, 6),
        "wall_throughput_requests_per_second": round(completed / elapsed, 6) if elapsed > 0 else None,
        "latencies": latencies, "routes": selected, "requests": requests,
        "snapshots": {"before": before, "after": after},
        "peak": {**peak, "sample_interval_seconds": .01,
            "workspace_historical_peak_after": after["workspace"].get("peak"), "physical_remote_peak": None},
        "deployments": 0, "writes": [], "models_loaded_by_controller": False,
        "limits": ["One attempt per request; no retry or provider fallback. A failed or uncertain result stops unsubmitted siblings.",
            "This small nonce-echo diagnostic does not qualify substantive role work, provider quality or universal speed.",
            "Observed admission and provider-inflight peaks are sampled controller occupancy, not physical remote model execution.",
            "Queue wait is controller admission delay; adapter duration includes request handling and validation. Missing provider-request timing stays unknown.",
            "Before/after scheduler counters and historical peaks include other installation activity; no capacity or model-load policy is changed."]}
