# Keep identity, access and memory separate

A fresh workshop runs on loopback for one local operator. No account, Keycloak realm, identity import or provider key is needed for the rehearsal. The local OS account controls private state. A saved display name or writing style has no login authority. Keep different users in separate OS accounts, workspaces, controller processes and state directories.

## Credentials

- Keep account login and MFA with the provider. Never paste credentials into chat, a prompt, an example mission, a Git remote URL or a profile. Generated source excludes private state.
- Selecting a hosted conversation provider can send messages, project context, retrieved records and saved identity material. Use a dedicated local route and synthetic inputs first. Ingestion, classification and raw archive access stay local by design of the exercise.
- Local provider settings can contain a plaintext key in the private state directory. Restrict the account and backups. Prefer a provider login or a dedicated revocable key with the smallest useful quota. Never place shared master keys in a worker environment.
- Keep the database owner, runtime role, read-only checker and publisher separate. Bind a secret reference to one audience, target, scope and expiry. Use a deployment secret manager for teams. Keep only the reference and approval record in Git. A controller role cannot mint credentials.
- Test a wrong endpoint, a revoked grant and a new workspace. On a leak, stop the affected route, revoke at the issuer, rotate, check retained logs and requalify. Old transcripts and receipts never become proof of current access.

## Optional Keycloak path

Use a separate, approved OIDC gateway for remote access to an isolated user session. Keep the application listener private. The application does not accept identity headers, bearer tokens or shared remote sessions. A gateway alone cannot add user isolation to one shared controller.

1. Choose a development realm with normal owner sign-in and MFA. Review [Keycloak administration](https://www.keycloak.org/docs/latest/server_admin/) and [production requirements](https://www.keycloak.org/server/configuration-production). Never point a rehearsal at a live realm.
2. For a **public** gateway client capable of authorization code with PKCE S256, generate a proposal offline. Use your exact HTTPS callback. For a confidential gateway, use its supported client registration instead. Never give a browser a client secret.
3. Have the realm owner review the JSON. Only an approved operator registers the client. No user, credential, role grant, wildcard redirect or service account is supplied. Use a maintained OIDC client for the protocol. Enforce issuer, audience, time, state, nonce and token validation before access. Map the verified issuer and subject to one authorized private workspace. Deny unknown subjects by default.
4. Save the public [discovery metadata](https://www.keycloak.org/securing-apps/oidc-layers) from the approved realm at `ISSUER/.well-known/openid-configuration`. Check the exact issuer and endpoint layout offline.

```sh
python3 -m orchestration_interface.access client --callback https://access.example.invalid/oidc/callback
python3 -m orchestration_interface.access check --issuer https://id.example.invalid/realms/workshop --metadata ../discovery.json
```

The reserved example domains are documentation only. A consistent metadata file cannot prove login or grant access. Test a valid login, wrong redirect, missing PKCE, expired session, logout, revoked user and cross-workspace denial on the selected gateway before any remote use. Keep it off until those gates pass. Never use a development Keycloak server for production.
