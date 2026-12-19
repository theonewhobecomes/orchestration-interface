# Release gates

## Workshop 0.5.0.dev3

This MIT-licensed development release provides a local interface for one operator. [Download the workshop ZIP](https://github.com/theonewhobecomes/orchestration-interface/releases/download/v0.5.0.dev3/orchestration-interface.zip) or inspect the [tagged source](https://github.com/theonewhobecomes/orchestration-interface/tree/v0.5.0.dev3). The [release page](https://github.com/theonewhobecomes/orchestration-interface/releases/tag/v0.5.0.dev3) identifies the version and archive digest.

1. Download `orchestration-interface.zip`. On Linux run `sha256sum orchestration-interface.zip`. On macOS run `shasum -a 256 orchestration-interface.zip`. Compare the result with the published SHA-256 before extracting.
2. Extract into an empty directory. In the extracted `orchestration-interface` folder run `python3 -m orchestration_interface --version`. Expect `0.5.0.dev3`.
3. Run `python3 -m orchestration_interface`, open the printed local address and choose **Try a mission → Run rehearsal**. The synthetic restore should stay on hold because two records are missing.

The rehearsal uses Python 3.11 or later with SQLite and Git. The [installation guide](../INSTALL.md) explains the additional Linux isolation, provider and approval requirements for the full delivery workflow. The ZIP contains no provider accounts or live infrastructure. Keep the listener on loopback and keep credentials outside the checkout.

For a previous version, use its own [release](https://github.com/theonewhobecomes/orchestration-interface/releases) and separate state. Keep the original checkout and state until you have verified any migration.

## Workshop preflight

Build from the approved source list only. Compare the version, file manifest, extracted modules, static assets and role instructions. Test the actual archive with fresh state. Keep provider credentials, imported profiles, chat histories, databases, model weights and development receipts outside the archive. Review the [example](workshop.md) on both phone and desktop. Keep the public release, provider activation and remote access as distinct decisions.

For the team workflow, use a fresh disposable local project for each browser check. Set `OI_TEST_URL` to that controller's loopback address, `OI_PLAYWRIGHT_PATH` to a local Playwright module, and `OI_CHROMIUM` to the Chromium executable. Run `node tests/manifest_browser_check.cjs` and `node tests/routine_review_browser_check.cjs` separately. The first posts synthetic notes, exercises an assisted watch, and grants and revokes real project tools. The second reviews two proposals and explicitly starts a local operational check. Both use disposable state and require no inference.

### Reproduce the workshop ZIP

Choose an unused output directory outside the checkout. Run the following from the source root.

```sh
python3 tools/qualify_installation.py --package-only --artifact-dir ../workshop-build
```

Distribute only `orchestration-interface.zip`. The command verifies its contents in a fresh extraction. The surrounding qualification record contains local paths and stays private. A matching manifest checks consistency. Obtain the archive digest separately from a trusted source before installation.

## Historical 0.2 local qualification

- 40 Python tests cover persistence, approval races, immutable criteria, bounded
  repair, cancellation, elapsed deadlines, concurrency and artifact path guards.
- Browser checks passed at 1440×810 and 405×720, including the existing contract
  queue, frozen proposal review, activity display and attachment downloads.
- A real Luna scaffold run completed builder/intent analysis, independent review
  and archival in 48 seconds, producing three files and a persisted candidate lesson.
- Independent browser qualification of that generated timer verified start,
  pause, reset and responsive layout. This is evidence for that candidate, not
  an automatic browser-verification capability in every workflow.
- A real brief run completed builder, reviewer and archivist in 20 seconds.
- A submitted real provider turn was stopped through the workflow endpoint; its
  terminal outcome and candidate receipt were saved without retry.

These are bounded local checks, not sustained load, dollar-budget enforcement,
desktop/repository execution or a 1.0 release qualification.

## First usable foundation

- Responsive conversation at 16:9 and 9:16, without horizontal overflow.
- Real Codex handshake, model metadata check, response streaming and interruption.
- Durable messages; recovery reports uncertainty without duplicating work.
- Work-order validation, idempotency and cancellation races covered by tests.
- No secrets, user-specific paths or private evidence in tracked source.
- Explicit product disclosure of unimplemented integrations.

## Before 1.0

- Qualify the intended ChatGPT Project connection and actual continuation behavior.
- Deliver a real work order through director, a variable team and independent
  verification; correlate every session, artifact and decision with its contract.
- Enforce scope, budgets, capacity and specialist limits, including failures.
- Verify reconnect, restart, cancellation, stale leases, duplicate delivery and
  orphaned child handling. Do not retry ambiguous side effects automatically.
- Implement authenticated host-runner capabilities and qualify desktop control on
  an explicitly selected target; preserve unrelated applications and sessions.
- Validate host-native installation and optional controller container packaging.
- Implement versioned DB migrations, backup/restore and rollback tests.
- Complete a candidate self-improvement cycle in isolated worktree/state, with
  independent acceptance evidence and a separately recorded promotion decision.
- Confirm license choice, supported platforms, public branding and release process.

Automated checks are necessary but do not establish all of these claims. Record
the exact build, environment, observed behavior and remaining limits for each gate.
