"""Inspectable atomic admission within explicitly approved model capacity."""

from __future__ import annotations

import math
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager

DEFAULT_CAPACITY = 8
MAX_CAPACITY = 32
PRIORITIES = {"high": 0, "normal": 1, "background": 2}
_REQUEST_FIELDS = {"run_id", "task_id", "role_id", "workflow", "route_id",
                   "resource_id", "provider", "model", "kind", "routing_rule", "project_id"}


def request_metadata(request: dict | None) -> dict:
    """Keep identity without prompts, endpoints, keys or arbitrary task content."""
    return {key: value[:200] for key, value in (request or {}).items()
            if key in _REQUEST_FIELDS and isinstance(value, str)}


def _percentile(values: deque, percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[max(0, math.ceil(len(ordered) * percentile) - 1)], 4)


class AdmissionGroup:
    """An atomic lease; unknown execution retains all of its physical occupancy."""

    def __init__(self, pools: list[ModelSlots], entry: dict, *, recovered: bool = False):
        self.pools, self.id = pools, entry["id"]
        self.request, self.priority = entry["request"], entry["priority"]
        self.enqueued, self.started = entry["enqueued"], time.monotonic()
        self.stage = "quarantined" if recovered else "admitted"
        self.reason = "recovered_unknown_execution" if recovered else None
        self.held, self.released = recovered, False
        self.receipt_id: str | None = None
        self.submitted_at: float | None = None
        self.held_since = time.monotonic() if recovered else None

    def mark_submitted(self, receipt_id: str | None = None) -> None:
        """An outbound request/turn start is distinct from admission."""
        with ModelSlots._condition:
            if not self.released:
                self.stage = "provider_inflight"
                self.receipt_id = receipt_id or self.receipt_id
                self.submitted_at = self.submitted_at or time.monotonic()

    def hold(self, reason: str = "uncertain") -> None:
        """Retain capacity when the caller stops without terminal evidence."""
        with ModelSlots._condition:
            if not self.released:
                self.held, self.stage, self.reason = True, "quarantined", reason[:200]
                self.held_since = self.held_since or time.monotonic()

    def release(self, evidence: dict | None = None) -> None:
        """Release once; the provider adapter establishes terminal evidence."""
        with ModelSlots._condition:
            if self.released:
                return
            self.released = True
            self.terminal_evidence = evidence
            now = time.monotonic()
            for pool in self.pools:
                pool._active.pop(self.id, None)
                pool._durations.append(max(0, now - self.started))
                if self.held_since is not None:
                    pool._hold_durations.append(max(0, now - self.held_since))
                if self.submitted_at is not None and evidence and evidence.get("kind") in {
                        "turn_completed", "http_response", "http_rejection", "late_http_response", "provider_terminal"}:
                    pool._request_durations.append(max(0, now - self.submitted_at))
            ModelSlots._condition.notify_all()

    def feedback(self, outcome: str) -> None:
        """Apply measured outcomes to targets within every approved hard cap."""
        for pool in self.pools:
            pool.feedback(outcome)


class ModelSlots:
    """Priority plus aging/FIFO; grant all pools together and skip blocked routes."""

    _condition = threading.Condition(threading.RLock())
    _queue: list[dict] = []
    _sequence = 0

    def __init__(self, limit: int = DEFAULT_CAPACITY, *, aging_seconds: float = 30):
        self._validate_limit(limit)
        if isinstance(aging_seconds, bool) or not 0 < aging_seconds <= 3600:
            raise ValueError("Choose a positive aging interval of at most one hour")
        self.condition = self._condition
        self.limit = self.target = limit
        self.adaptive, self.peak = True, 0
        self.aging_seconds = float(aging_seconds)
        self._active: dict[str, AdmissionGroup] = {}
        self._waits: deque[float] = deque(maxlen=256)
        self._durations: deque[float] = deque(maxlen=256)
        self._request_durations: deque[float] = deque(maxlen=256)
        self._hold_durations: deque[float] = deque(maxlen=256)
        self._admitted = self._cancelled = self._failures = self._rate_limited = 0
        self._success_streak = self._rate_streak = 0
        self._cooldown_until = 0.0
        self.scaling = {"reason": "configured_initial_cap", "changed_at": time.time()}

    @staticmethod
    def _validate_limit(limit: int) -> None:
        if type(limit) is not int or not 1 <= limit <= MAX_CAPACITY:
            raise ValueError(f"Choose 1–{MAX_CAPACITY} active model assignments")

    @property
    def active(self) -> int:
        return len(self._active)

    def configure(self, limit: int, *, adaptive: bool | None = None) -> None:
        """Change approved limits without evicting work or forgiving uncertainty."""
        self._validate_limit(limit)
        if adaptive is not None and type(adaptive) is not bool:
            raise ValueError("Adaptive capacity must be a boolean")
        with self._condition:
            self.limit = limit
            if adaptive is not None:
                self.adaptive = adaptive
            self.target = limit
            self.scaling = {"reason": "owner_approved_capacity", "changed_at": time.time()}
            self.peak = self.active
            self._condition.notify_all()

    def feedback(self, outcome: str) -> None:
        """Observe pressure, then recover gradually; never provision or retry."""
        with self._condition:
            if outcome in {"rate_limited", "overloaded"}:
                self._rate_limited += int(outcome == "rate_limited")
                self._failures += 1
                self._success_streak = 0
                self._rate_streak += 1
                if self.adaptive:
                    self.target = max(1, self.target // 2)
                    self._cooldown_until = time.monotonic() + min(5, .25 * 2 ** min(4, self._rate_streak - 1))
                    self.scaling = {"reason": outcome, "changed_at": time.time()}
            elif outcome in {"failed", "uncertain"}:
                self._failures += 1
                self._success_streak = 0
            elif outcome == "completed":
                self._success_streak += 1
                if self.adaptive and self._success_streak >= max(2, self.target * 2):
                    previous = self.target
                    self.target = min(self.limit, self.target + 1)
                    self._success_streak = self._rate_streak = 0
                    if self.target != previous:
                        self.scaling = {"reason": "observed_successful_completions", "changed_at": time.time()}
            self._condition.notify_all()

    @classmethod
    def _rank(cls, entry: dict, now: float) -> tuple[int, int]:
        interval = min(pool.aging_seconds for pool in entry["pools"])
        aged = max(0, PRIORITIES[entry["priority"]] - int((now - entry["enqueued"]) / interval))
        return aged, entry["sequence"]

    @classmethod
    def _winner(cls, now: float) -> dict | None:
        ready = (entry for entry in cls._queue if not entry["stopped"]() and now < entry["deadline"]
                 and all(pool.active < pool.target and now >= pool._cooldown_until for pool in entry["pools"]))
        return min(ready, key=lambda entry: cls._rank(entry, now), default=None)

    @classmethod
    @contextmanager
    def admit_many(cls, pools: list[ModelSlots], deadline: float,
                   cancel: threading.Event | Callable[[], bool], *, priority: str = "normal",
                   request: dict | None = None) -> Iterator[AdmissionGroup]:
        """Acquire every pool atomically; waiting jobs consume no pool tokens."""
        if not isinstance(priority, str) or priority not in PRIORITIES:
            raise ValueError("Choose high, normal or background workflow priority")
        if type(deadline) not in {int, float} or not math.isfinite(deadline):
            raise ValueError("Use a finite monotonic deadline")
        unique = list(dict.fromkeys(pools))
        if not unique or any(not isinstance(pool, cls) for pool in unique):
            raise ValueError("Admission needs one or more model capacity pools")
        raw_stopped = cancel.is_set if isinstance(cancel, threading.Event) else cancel
        if not callable(raw_stopped):
            raise ValueError("Cancellation must be an Event or a boolean callback")
        try:
            if type(raw_stopped()) is not bool:
                raise ValueError("Cancellation callback must return a boolean")
        except Exception:
            raise ValueError("Cancellation callback must return a boolean without raising") from None
        with cls._condition:
            cls._sequence += 1
            entry = {"id": str(uuid.uuid4()), "sequence": cls._sequence, "enqueued": time.monotonic(),
                     "created_at": time.time(), "priority": priority, "request": request_metadata(request),
                     "pools": unique, "deadline": deadline, "cancel_error": False}
            def stopped() -> bool:
                try:
                    value = raw_stopped()
                    if type(value) is not bool:
                        raise ValueError("Cancellation callback must return a boolean")
                    return value
                except Exception:
                    entry["cancel_error"] = True
                    return True
            entry["stopped"] = stopped
            cls._queue.append(entry)
            try:
                while True:
                    now = time.monotonic()
                    if stopped() or now >= deadline:
                        for pool in unique:
                            pool._cancelled += 1
                        if entry["cancel_error"]:
                            raise ValueError("Cancellation callback became invalid before admission")
                        raise RuntimeError("Model assignment stopped before capacity admission")
                    if cls._winner(now) is entry:
                        group = AdmissionGroup(unique, entry)
                        for pool in unique:
                            pool._active[group.id] = group
                            pool.peak = max(pool.peak, pool.active)
                            pool._admitted += 1
                            pool._waits.append(max(0, now - entry["enqueued"]))
                        break
                    cls._condition.wait(min(.05, max(.001, deadline - now)))
            finally:
                cls._queue.remove(entry)
                cls._condition.notify_all()
        try:
            yield group
        finally:
            if not group.held:
                group.release()

    @contextmanager
    def admit(self, deadline: float, cancel: threading.Event | Callable[[], bool], *,
              priority: str = "normal", request: dict | None = None) -> Iterator[AdmissionGroup]:
        """Keep the existing two-argument admission hook."""
        with self.admit_many([self], deadline, cancel, priority=priority, request=request) as group:
            yield group

    @classmethod
    def recover_hold(cls, pools: list[ModelSlots], receipt_id: str,
                     request: dict | None = None) -> AdmissionGroup:
        """Restore unresolved occupancy even if it exceeds a newly lowered cap."""
        with cls._condition:
            unique = list(dict.fromkeys(pools))
            existing = next((group for pool in unique for group in pool._active.values()
                             if group.receipt_id == receipt_id), None)
            if existing:
                for pool in unique:
                    pool._active[existing.id] = existing
                    if pool not in existing.pools:
                        existing.pools.append(pool)
                    pool.peak = max(pool.peak, pool.active)
                return existing
            group = AdmissionGroup(unique, {"id": receipt_id, "priority": "normal",
                                           "enqueued": time.monotonic(), "request": request_metadata(request)},
                                   recovered=True)
            group.receipt_id = receipt_id
            for pool in unique:
                pool._active[group.id] = group
                pool.peak = max(pool.peak, pool.active)
            cls._condition.notify_all()
            return group

    def snapshot(self) -> dict:
        """Report real occupancy separately from actual provider execution."""
        with self._condition:
            now = time.monotonic()
            pending = sorted((entry for entry in self._queue if self in entry["pools"]),
                             key=lambda entry: self._rank(entry, now))
            queue = [{"id": entry["id"], "priority": entry["priority"],
                      "effective_priority": next(key for key, value in PRIORITIES.items()
                                                 if value == self._rank(entry, now)[0]),
                      "created_at": entry["created_at"],
                      "wait_seconds": round(max(0, now - entry["enqueued"]), 4),
                      "deadline_remaining_seconds": round(max(0, entry["deadline"] - now), 4),
                      "status": "waiting_global" if self.active < self.target
                      and any(other.active >= other.target or now < other._cooldown_until
                              for other in entry["pools"] if other is not self) else "queued",
                      "request": entry["request"]}
                     for entry in pending]
            active = [{"id": group.id, "receipt_id": group.receipt_id, "priority": group.priority,
                       "status": group.stage, "duration_seconds": round(max(0, now - group.started), 4),
                       "quarantine_held_seconds": round(max(0, now - group.held_since), 4)
                       if group.held_since is not None else 0,
                       "provider_request_seconds": round(max(0, now - group.submitted_at), 4)
                       if group.submitted_at is not None else None,
                       "request": group.request, "reason": group.reason} for group in self._active.values()]
            return {"active": self.active, "limit": self.limit, "hard_limit": self.limit,
                    "target": self.target, "effective_limit": self.target, "adaptive": self.adaptive,
                    "peak": self.peak, "queued": len(queue), "queue": queue, "admissions": active,
                    "provider_inflight": sum(row["status"] == "provider_inflight" for row in active),
                    "quarantined": sum(row["status"] == "quarantined" for row in active),
                    "oldest_wait_seconds": max((row["wait_seconds"] for row in queue), default=0),
                    "wait_p50_seconds": _percentile(self._waits, .5), "wait_p95_seconds": _percentile(self._waits, .95),
                    "duration_p50_seconds": _percentile(self._durations, .5),
                    "duration_p95_seconds": _percentile(self._durations, .95),
                    "occupancy_p50_seconds": _percentile(self._durations, .5),
                    "occupancy_p95_seconds": _percentile(self._durations, .95),
                    "provider_request_p50_seconds": _percentile(self._request_durations, .5),
                    "provider_request_p95_seconds": _percentile(self._request_durations, .95),
                    "quarantine_hold_p50_seconds": _percentile(self._hold_durations, .5),
                    "quarantine_hold_p95_seconds": _percentile(self._hold_durations, .95),
                    "duration_semantics": "capacity_occupancy_including_quarantine; provider_request latency requires a terminal observation",
                    "admitted_total": self._admitted, "cancelled_before_admission": self._cancelled,
                    "failures": self._failures, "rate_limited": self._rate_limited,
                    "cooldown_remaining_seconds": round(max(0, self._cooldown_until - now), 4),
                    "scaling": dict(self.scaling),
                    "aging_seconds": self.aging_seconds, "sample_limit": 256}
