"""Read account allowances and summarize receipt-scoped token estimates.

Account reads never start a model turn. Published credit estimates are separate
from the account's reported balance and from included-plan quota percentages.
"""

import copy
import json
import math
import threading
import time
from decimal import Decimal, InvalidOperation
from typing import Any

from .codex import CodexRPC
from .ledger import Ledger


RATE_SOURCE = "https://learn.chatgpt.com/docs/pricing#token-rates"
RATE_CHECKED = "2026-12-05"
# Standard-speed credits per million: input, cached input, output. API-key
# billing, negotiated/legacy plans and other speed tiers are not priced here.
STANDARD_RATES = {
    "gpt-6.2-astra": (200, 10, 1000),
    "gpt-6-astra": (250, 25, 1250),
    "gpt-6.2-sol": (50, 2.5, 250),
    "gpt-6.1-sol": (50, 2.5, 250),
    "gpt-6.1-terra": (25, 1.25, 125),
    "gpt-6-sol": (50, 5, 250),
    "gpt-6-luna": (2.5, .25, 12.5),
    "gpt-5.6-sol": (100, 10, 500),
    "gpt-5.6-terra": (50, 5, 300),
    "gpt-5.6-luna": (5, .5, 30),
}
COUNTERS = {"inputTokens": "input_tokens", "cachedInputTokens": "cached_input_tokens",
            "outputTokens": "output_tokens", "reasoningOutputTokens": "reasoning_output_tokens",
            "totalTokens": "total_tokens"}


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and value >= 0 else None


def _credits(value: Any) -> dict[str, Any]:
    result: dict[str, Any] = {"status": "unavailable", "remaining": None,
                              "has_credits": None, "unit": "credits"}
    if not isinstance(value, dict):
        return result
    if type(value.get("hasCredits")) is bool:
        result["has_credits"] = value["hasCredits"]
    if value.get("unlimited") is True:
        return {**result, "status": "unlimited"}
    balance = value.get("balance")
    if isinstance(balance, bool) or not isinstance(balance, (str, int, float)):
        return result
    try:
        amount = Decimal(str(balance))
    except InvalidOperation:
        return result
    if amount.is_finite() and amount >= 0:
        # Keep the server's decimal representation; never manufacture a balance
        # from hasCredits, reset credits, a plan name or quota percentages.
        result.update(status="remaining", remaining=str(balance))
    return result


def _account(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("Codex returned no account-limit object")
    buckets = value.get("rateLimitsByLimitId")
    if not isinstance(buckets, dict) or not buckets:
        single = value.get("rateLimits")
        buckets = {str(single.get("limitId") or "codex"): single} if isinstance(single, dict) else {}
    windows = []
    credit_rows = []
    for key, bucket in sorted(buckets.items()):
        if not isinstance(bucket, dict):
            continue
        limit_id = str(bucket.get("limitId") or key)
        credit_rows.append({"limit_id": limit_id, **_credits(bucket.get("credits"))})
        for name in ("primary", "secondary"):
            window = bucket.get(name)
            if not isinstance(window, dict):
                continue
            used = _number(window.get("usedPercent"))
            minutes = _number(window.get("windowDurationMins"))
            reset = _number(window.get("resetsAt"))
            label = str(bucket.get("limitName") or limit_id)
            if minutes:
                duration = f"{minutes / 1440:g}-day" if minutes % 1440 == 0 else (
                    f"{minutes / 60:g}-hour" if minutes % 60 == 0 else f"{minutes:g}-minute")
                label += " · " + duration + " window"
            else:
                label += " · " + name + " window"
            windows.append({"limit_id": limit_id, "window": name, "label": label,
                            "window_minutes": minutes, "used_percent": used,
                            "remaining_percent": max(0.0, 100 - used) if used is not None else None,
                            "resets_at": reset})
    main_credits = next((row for row in credit_rows if row["limit_id"] == "codex"), None)
    credits = {k: v for k, v in main_credits.items() if k != "limit_id"} if main_credits else _credits(None)
    return {"status": "available" if buckets else "unavailable", "checked_at": time.time(),
            "windows": windows, "credits": credits, "credits_by_limit_id": credit_rows,
            "ordinary_usage_allowed": value.get("ordinaryUsageAllowed")
            if type(value.get("ordinaryUsageAllowed")) is bool else None,
            "source": "Codex account/rateLimits/read", "error": ""}


def _tokens(value: Any) -> dict[str, int | None]:
    total = value.get("total", {}) if isinstance(value, dict) else {}
    if not isinstance(total, dict):
        total = {}
    return {target: total.get(source) if type(total.get(source)) is int and total[source] >= 0 else None
            for source, target in COUNTERS.items()}


def _estimate(model: str | None, tier: str | None, tokens: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {"status": "unavailable", "credits": None, "unit": "credits",
                              "source": RATE_SOURCE, "checked": RATE_CHECKED,
                              "rates_per_million": None, "reason": "Published model rate unavailable"}
    rate = STANDARD_RATES.get(model or "")
    if rate is None:
        return result
    result["rates_per_million"] = dict(zip(("input", "cached_input", "output"), rate))
    if tier not in {"default", "standard"}:
        result["reason"] = "Only a recorded Standard service tier is estimated"
        return result
    input_count, cached, output = (tokens[k] for k in ("input_tokens", "cached_input_tokens", "output_tokens"))
    if None in (input_count, cached, output) or cached > input_count:
        result["reason"] = "Complete valid input, cached-input and output counters are required"
        return result
    # Cached input is part of inputTokens; reasoning output is part of outputTokens.
    cost = ((input_count - cached) * Decimal(str(rate[0])) + cached * Decimal(str(rate[1]))
            + output * Decimal(str(rate[2]))) / 1_000_000
    result.update(status="estimated", credits=float(cost), reason="")
    return result


class Usage:
    """Cache explicit account reads and summarize this ledger's actual sessions."""

    def __init__(self, ledger: Ledger, executable: str = "codex"):
        self.ledger, self.executable = ledger, executable
        self.lock = threading.RLock()
        self.worker: threading.Thread | None = None
        self._rpc: CodexRPC | None = None
        self._closed = False
        self._account = {"status": "unavailable", "checked_at": None, "windows": [],
                         "credits": _credits(None), "credits_by_limit_id": [],
                         "ordinary_usage_allowed": None, "error": "Not refreshed",
                         "source": "Codex account/rateLimits/read"}

    def _notify(self, method: str, params: dict[str, Any]) -> None:
        # Reads are request-correlated. Do not turn unsolicited notifications
        # into new requests, model turns or polling subprocesses.
        pass

    def refresh(self) -> dict[str, Any]:
        """Schedule one read, coalescing concurrent requests; never start a turn."""
        with self.lock:
            if self._closed:
                raise RuntimeError("Usage reader is closed")
            if not self.worker or not self.worker.is_alive():
                self.worker = threading.Thread(target=self._refresh, daemon=True)
                self.worker.start()
        return self.snapshot()

    def _refresh(self) -> None:
        rpc = None
        try:
            self.ledger.record("usage.refresh.requested", "account", {"actor": "controller"})
            with self.lock:
                rpc = self._rpc
            if rpc is None:
                rpc = CodexRPC(self.executable, self._notify, startup_timeout=10)
                with self.lock:
                    if self._closed:
                        rpc.close(timeout=.2)
                        return
                    self._rpc = rpc
            value = _account(rpc.request("account/rateLimits/read", {}, timeout=10))
            self.ledger.record("usage.refresh.observed", "account", {"actor": "controller", **value})
            with self.lock:
                self._account = value
        except Exception as exc:
            with self.lock:
                self._account = {"status": "error", "checked_at": time.time(), "windows": [],
                                 "credits": _credits(None), "credits_by_limit_id": [],
                                 "ordinary_usage_allowed": None, "error": str(exc)[:400],
                                 "source": "Codex account/rateLimits/read"}
                self._rpc = None
            if rpc:
                rpc.close(timeout=.2)

    def _scope(self) -> dict[str, Any]:
        sessions: dict[tuple[str, str, str], dict[str, Any]] = {}
        with self.ledger.connect() as db:
            db.execute("BEGIN")
            for row in db.execute("SELECT id,data FROM runs ORDER BY created"):
                run = json.loads(row["data"])
                for agent in run.get("agents", []):
                    if not isinstance(agent, dict) or not agent.get("id"):
                        continue
                    key = ("workflow", row["id"], str(agent["id"]))
                    sessions[key] = {**agent, "source": "workflow", "subject": row["id"],
                                     "model": agent.get("model") or run.get("model"),
                                     "service_tier": agent.get("service_tier") or run.get("service_tier"),
                                     "receipt_sequence": None}
            for row in db.execute("SELECT sequence,kind,subject,payload FROM events "
                                  "WHERE kind IN ('session.finished','roll_call.role.finished',"
                                  "'director.usage.finished','manager.usage.finished') ORDER BY sequence"):
                payload = json.loads(row["payload"])
                if not isinstance(payload, dict):
                    continue
                source = {"session.finished": "workflow", "roll_call.role.finished": "roll_call",
                          "director.usage.finished": "director", "manager.usage.finished": "manager"}[row["kind"]]
                sid = payload.get("agent_id") if source == "workflow" else payload.get("session_id") or payload.get("thread_id")
                if not sid:
                    sid = "receipt:" + str(row["sequence"])
                key = (source, row["subject"], str(sid))
                sessions[key] = {**sessions.get(key, {}), **payload, "source": source,
                                 "subject": row["subject"], "id": str(sid),
                                 "receipt_sequence": row["sequence"]}
        reports = []
        for session in sessions.values():
            tokens = _tokens(session.get("token_usage"))
            reports.append({"source": session["source"], "subject": session["subject"],
                            "session_id": session["id"], "role": session.get("role"),
                            "model": session.get("model"), "effort": session.get("effort"),
                            "service_tier": session.get("service_tier"), "status": session.get("status"),
                            "receipt_sequence": session.get("receipt_sequence"), "tokens": tokens,
                            "estimate": _estimate(session.get("model"), session.get("service_tier"), tokens)})
        per_model = []
        for model in sorted({r["model"] or "unavailable" for r in reports}):
            group = [r for r in reports if (r["model"] or "unavailable") == model]
            per_model.append({"model": model, **self._summarize(group)})
        by_role = []
        for role in sorted({r["role"] or "unavailable" for r in reports}):
            group = [r for r in reports if (r["role"] or "unavailable") == role]
            summary = self._summarize(group)
            models = sorted({r["model"] or "unavailable" for r in group})
            by_role.append({"role": role, "model": models[0] if len(models) == 1 else "multiple",
                            "models": models, "session_count": len(group),
                            "tokens": summary["tokens"]["total_tokens"],
                            "tokens_complete": summary["token_counters_complete"]["total_tokens"],
                            "estimated_credits": summary["estimated_credits"],
                            "known_estimated_credits": summary["known_estimated_credits"],
                            "estimate_status": summary["estimate_status"]})
        return {"label": "This controller ledger: conversation, workflows and roll call",
                "account_wide": False, **self._summarize(reports), "per_model": per_model,
                "by_role": by_role,
                "sessions": reports[-100:], "session_rows_truncated": len(reports) > 100,
                "note": "Observed tokens and published credit estimates; not actual account charges or remaining balance. "
                        "Other chats, controllers and provider activity are outside this ledger."}

    @staticmethod
    def _summarize(reports: list[dict[str, Any]]) -> dict[str, Any]:
        tokens = {}
        complete = {}
        for key in COUNTERS.values():
            values = [r["tokens"][key] for r in reports if r["tokens"][key] is not None]
            tokens[key] = sum(values) if values else None
            complete[key] = bool(reports) and len(values) == len(reports)
        estimates = [r["estimate"]["credits"] for r in reports if r["estimate"]["credits"] is not None]
        status = "available" if reports and len(estimates) == len(reports) else "partial" if estimates else "unavailable"
        return {"session_count": len(reports), "reported_sessions": sum(r["tokens"]["total_tokens"] is not None for r in reports),
                "tokens": tokens, "token_counters_complete": complete, "estimate_status": status,
                "estimated_credits": round(sum(estimates), 10) if status == "available" else None,
                "known_estimated_credits": round(sum(estimates), 10) if estimates else None,
                "priced_sessions": len(estimates), "rates_source": RATE_SOURCE,
                "rates_checked": RATE_CHECKED, "unit": "credits"}

    def snapshot(self) -> dict[str, Any]:
        """Read cached account data plus local receipts without opening Codex."""
        with self.lock:
            account = copy.deepcopy(self._account)
            refreshing = bool(self.worker and self.worker.is_alive())
        scope = self._scope()
        windows = [w for w in account["windows"] if w["limit_id"] == "codex"]
        known = [w for w in windows if w["remaining_percent"] is not None]
        selected = min(known, key=lambda w: w["remaining_percent"]) if known else None
        credits = account["credits"]
        tokens = scope["tokens"]["total_tokens"]
        tokens_status = "available" if scope["token_counters_complete"]["total_tokens"] else (
            "partial" if tokens is not None else "unavailable")
        return {"account": account, "refreshing": refreshing, "scope": scope,
                "remaining_percent": selected["remaining_percent"] if selected else None,
                "window_minutes": selected["window_minutes"] if selected else None,
                "window_label": selected["label"] if selected else "Codex allowance unavailable",
                "resets_at": selected["resets_at"] if selected else None,
                "quota_status": "available" if selected else "unavailable", "windows": windows,
                "credits_remaining": credits["remaining"], "credits_status": credits["status"],
                "unlimited": True if credits["status"] == "unlimited" else (
                    False if credits["status"] == "remaining" else None),
                "tokens": tokens, "tokens_status": tokens_status,
                "estimated_credits": scope["estimated_credits"],
                "known_estimated_credits": scope["known_estimated_credits"],
                "estimate_status": scope["estimate_status"], "by_role": scope["by_role"]}

    def close(self) -> None:
        """Close only the reader-owned connection and prevent further refreshes."""
        with self.lock:
            self._closed = True
            rpc, self._rpc = self._rpc, None
        if rpc:
            rpc.close(timeout=.2)
        if self.worker and self.worker is not threading.current_thread():
            self.worker.join(timeout=.5)
