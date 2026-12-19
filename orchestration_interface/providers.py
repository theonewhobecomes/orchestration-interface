"""Project-local chat provider settings; keys never enter the ledger or API output."""

import json
import os
import re
import stat
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any
from collections.abc import Callable

BASE = "https://api.featherless.ai/v1"


class ProviderRequestError(ValueError):
    """Safe transport metadata without provider bodies or credentials."""

    def __init__(self, message: str, http_status: int | None = None):
        super().__init__(message)
        self.http_status = http_status


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if fp is not None:
            fp.close()
        raise ValueError("Provider redirect refused")


class Featherless:
    """Use the official API and keep project credentials outside the source tree."""

    def __init__(self, directory: Path):
        self.path = directory / "providers.private.json"
        self.provider = "featherless"

    def endpoint(self) -> str:
        return BASE

    def settings(self) -> dict:
        if not self.path.exists():
            return {}
        fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd) as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("Provider settings must be a private regular file")
            return json.load(stream)

    def configure(self, model: str, key: str = "") -> None:
        self._save(model, key, self.endpoint())

    def _save(self, model: str, key: str, endpoint: str) -> None:
        """Bind model and credential to one endpoint in a single atomic update."""
        if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/:-]{0,199}", model):
            raise ValueError("Choose an exact Featherless model ID")
        if not isinstance(key, str) or len(key) > 4096 or any(c.isspace() for c in key):
            raise ValueError("Enter a valid provider key")
        saved = self.settings()
        if saved.get("endpoint", BASE) != endpoint:
            saved.pop("key", None)
        saved.update(model=model, endpoint=endpoint)
        if key:
            saved["key"] = key
        fd, name = tempfile.mkstemp(prefix="provider-", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w") as stream:
                json.dump(saved, stream)
            os.replace(name, self.path)
        finally:
            Path(name).unlink(missing_ok=True)

    def key(self) -> str:
        return self.settings().get("key") or os.environ.get("FEATHERLESS_API_KEY", "")

    def snapshot(self) -> dict:
        return {"model": self.settings().get("model") or os.environ.get("FEATHERLESS_MODEL", ""),
                "key_available": bool(self.key()), "endpoint": self.endpoint()}

    def _connection(self) -> tuple[str, str]:
        return self.endpoint(), self.key()

    def request(self, route: str, payload: dict | None = None, timeout: float = 25,
                *, on_submitted: Callable[[], None] | None = None) -> dict:
        endpoint, key = self._connection()
        if not key and self.provider == "featherless":
            raise ValueError("Add your Featherless key in Set up, or choose Codex chat")
        request = urllib.request.Request(endpoint + route,
            data=json.dumps(payload).encode() if payload is not None else None,
            headers={**({"Authorization": "Bearer " + key} if key else {}),
                     "Content-Type": "application/json", "X-Title": "Orchestration Interface"})
        try:
            if on_submitted is not None:
                on_submitted()
            with urllib.request.build_opener(NoRedirect).open(request, timeout=timeout) as reply:
                body = reply.read(4_000_001)
            if len(body) > 4_000_000:
                raise ValueError("Provider response exceeds the local limit")
            result = json.loads(body)
            if not isinstance(result, dict):
                raise ValueError("Invalid provider response")
            return result
        except urllib.error.HTTPError as exc:
            # Provider bodies may echo credentials or prompts; never publish them.
            code = exc.code
            exc.close()
            raise ProviderRequestError(f"{self.provider} returned HTTP {code}; check the connection, model and allowance", code) from None
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise ProviderRequestError("Chat provider is unavailable; no request was replayed") from None

    def check(self) -> dict:
        model = self.snapshot()["model"]
        if not model:
            raise ValueError("Choose a Featherless model in Set up")
        # Models can be public; /plan verifies that this key is authenticated.
        plan = self.request("/plan")
        if plan.get("id") == "feather_request_pricing" and str(plan.get("credits", "unknown")) in {"0", "0.0", "0.000000000"}:
            raise ValueError("Featherless authenticates but has zero inference credits. Choose Codex or a local model, or manage your provider account.")
        self.request("/models/" + urllib.parse.quote(model, safe="/"))
        return {"provider": "featherless", "authenticated": True,
                "model": model, "catalog_checked": True, "inference_verified": False,
                "checked_at": time.time()}

    def complete(self, messages: list[dict[str, str]], model: str, *, timeout: float = 90,
                 on_submitted: Callable[[], None] | None = None) -> dict[str, Any]:
        return self.request("/chat/completions", {"model": model, "messages": messages,
                            "max_tokens": 2048, "stream": False}, timeout=timeout, on_submitted=on_submitted)


class LocalModels(Featherless):
    """Explicit loopback OpenAI-compatible inference; no model download or launch."""

    def __init__(self, directory: Path):
        self.path = directory / "local-provider.private.json"
        self.provider = "local"

    def key(self) -> str:
        return self.settings().get("key", "")

    _default_endpoint = "http://127.0.0.1:11434/v1"

    def _connection(self) -> tuple[str, str]:
        # A concurrent route edit cannot pair a previous key with a new URL.
        saved = self.settings()
        return saved.get("endpoint", self._default_endpoint), saved.get("key", "")

    def endpoint(self) -> str:
        return self._connection()[0]

    def configure_local(self, endpoint: str, model: str, key: str = "") -> None:
        target = urllib.parse.urlsplit(endpoint)
        if (target.scheme != "http" or target.hostname not in {"127.0.0.1", "localhost", "::1"}
                or target.username or target.password or target.query or target.fragment
                or target.path.rstrip("/") != "/v1" or not target.port):
            raise ValueError("Choose an explicit loopback model URL ending in /v1; use a local tunnel for a remote server")
        self._save(model, key, endpoint.rstrip("/"))

    def snapshot(self) -> dict:
        return {"model": self.settings().get("model", ""), "key_available": bool(self.key()),
                "endpoint": self.endpoint()}

    def check(self) -> dict:
        model = self.snapshot()["model"]
        rows = self.request("/models").get("data", [])
        if not model or not any(row.get("id") == model for row in rows):
            raise ValueError("The selected model is not advertised by the local server")
        return {"provider": "local", "model": model, "catalog_checked": True,
                "inference_verified": False, "checked_at": time.time()}


class Compatible(LocalModels):
    """An explicitly selected HTTPS or loopback OpenAI-compatible chat provider."""

    def __init__(self, directory: Path):
        self.path = directory / "compatible-provider.private.json"
        self.provider = "compatible"

    _default_endpoint = ""

    def configure_local(self, endpoint: str, model: str, key: str = "") -> None:
        # Share the worker endpoint boundary without introducing a second policy.
        from .provider_workers import _endpoint

        admitted = _endpoint(endpoint, "compatible")
        self._save(model, key, admitted)

    def check(self) -> dict:
        return {**super().check(), "provider": "compatible"}


def discover_local() -> list[dict]:
    """Probe three common loopback catalogs only; never scan a network or load weights."""
    found = []
    for port in (11434, 1234, 8080):
        endpoint = f"http://127.0.0.1:{port}/v1"
        try:
            with urllib.request.build_opener(NoRedirect).open(endpoint + "/models", timeout=.5) as reply:
                body = reply.read(262145)
            if len(body) > 262144:
                continue
            rows = json.loads(body).get("data", [])
            models = [row["id"] for row in rows if isinstance(row, dict) and isinstance(row.get("id"), str)]
            if models:
                found.append({"endpoint": endpoint, "models": models[:100], "observed": "catalog only"})
        except (OSError, ValueError, AttributeError):
            continue
    return found
