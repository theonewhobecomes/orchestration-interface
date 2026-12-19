"""Prepare an optional Keycloak client for a separate access gateway. Offline only."""

import argparse
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit


def _url(value: str) -> tuple[str, str]:
    if not isinstance(value, str) or not value.isascii() or len(value) > 512:
        raise ValueError("Use one exact HTTPS URL")
    if not re.fullmatch(r"https://[a-zA-Z0-9.-]+(?::[0-9]+)?/[a-zA-Z0-9._~/-]+", value):
        raise ValueError("Use HTTPS without credentials, wildcards, query or fragment")
    u = urlsplit(value)
    labels = (u.hostname or "").split(".")
    if (any(not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", x)
            for x in labels) or u.port == 0 or any(x in {"", ".", ".."} for x in u.path.split("/")[1:])):
        raise ValueError("Use a fixed host and an unambiguous path")
    return "https://" + u.netloc, u.path


def client(callback: str) -> dict[str, Any]:
    """Create a client representation, without a realm, user, secret or grant."""
    origin, _ = _url(callback)
    return {
        "clientId": "workshop-gateway",
        "name": "Workshop gateway",
        "protocol": "openid-connect",
        "enabled": True,
        "publicClient": True,
        "redirectUris": [callback],
        "webOrigins": [origin],
        "standardFlowEnabled": True,
        "implicitFlowEnabled": False,
        "directAccessGrantsEnabled": False,
        "serviceAccountsEnabled": False,
        "fullScopeAllowed": False,
        "attributes": {"pkce.code.challenge.method": "S256"},
    }


def check(issuer: str, discovery: dict[str, Any]) -> dict[str, Any]:
    """Lint a saved discovery document, without fetching endpoints or validating tokens."""
    base, realm = _url(issuer)
    if not re.search(r"/realms/[A-Za-z0-9._~-]+$", realm):
        raise ValueError("Expected a Keycloak realm issuer")
    if not isinstance(discovery, dict) or discovery.get("issuer") != issuer:
        raise ValueError("Discovery issuer mismatch")
    for name in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        host, path = _url(discovery.get(name, ""))
        if host != base or not path.startswith(realm + "/"):
            raise ValueError("Unexpected realm endpoint")
    for field, required in (("response_types_supported", "code"),
                            ("code_challenge_methods_supported", "S256")):
        values = discovery.get(field, [])
        if not isinstance(values, list) or required not in values:
            raise ValueError("Authorization code and S256 must both be advertised")
    return {"metadata": "consistent", "login_tested": False, "access_granted": False}


def main() -> None:
    """Print a client proposal or review a local discovery document."""
    cli = argparse.ArgumentParser(description=__doc__)
    cmds = cli.add_subparsers(required=True, dest="action")
    cmds.add_parser("client").add_argument("--callback", required=True)
    lint = cmds.add_parser("check")
    lint.add_argument("--issuer", required=True)
    lint.add_argument("--metadata", type=Path, required=True)
    args = cli.parse_args()
    try:
        if args.action == "client":
            result = client(args.callback)
        else:
            if args.metadata.is_symlink() or not args.metadata.is_file():
                raise ValueError("Provide a regular metadata file")
            with args.metadata.open("rb") as stream:
                data = stream.read(262145)
            if len(data) > 262144:
                raise ValueError("Metadata exceeds 256 KiB")
            result = check(args.issuer, json.loads(data))
    except (OSError, ValueError, RecursionError) as exc:
        cli.error(str(exc))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
