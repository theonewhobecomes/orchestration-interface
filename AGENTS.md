# Orchestration Interface

Build a portable, open-source, Codex-first orchestration interface. Keep the
conversation central and the implementation small. Read README.md and
docs/architecture.md before changing runtime behavior.

The application director does not spawn subagents. Team definitions are
configuration, not authorization to launch teams during ordinary development.
Explicit user requests can authorize a development swarm. Runtime teams use the
approved workflow's selected roles and variable capacity, not a fixed trio.
Specialists cannot delegate. The controller enforces the active model count,
deadline and repair-attempt budget. Only an explicitly approved proposal starts
a workflow; repeated approval is idempotent. Candidate lessons are not policy.

Preserve existing user work and sessions. Never copy user authentication, private
conversations, host inventories, or deployment-specific paths into this repository.
Keep runtime state outside the checkout. Do not alter the user's global Codex or
ChatGPT configuration. All changes to code must stay in the intended repository.

Use Python 3.11+ standard-library runtime code and buildless HTML/CSS/JavaScript
until a concrete requirement justifies a dependency. Public Python functions need
type hints. Run `python3 -m unittest discover -s tests -v` after behavior changes.
Test the conversation at desktop landscape and phone portrait sizes after UI edits.

Report configured, connected, running, and verified states separately. Never label
a native Codex conversation as ChatGPT. A queued order is not a dispatched job.
Model agreement is not acceptance evidence. Reasoning effort is not a price tier.

Self-improvement uses a candidate Git worktree and separate test state. Never let
a candidate replace the running controller, rewrite its acceptance criteria, or
modify the stable release's database. No version 1.0 claim until release gates pass.

## New operator

Read INSTALL.md. Begin with the loopback interface and the offline exercise in
docs/workshop.md. No account, model, external database or VM is needed for that
exercise. Respect the chosen scope. Keep identity and credentials separate as
described in docs/access.md. Use docs/growth.md for the next proposal. Recheck
the original observations, preserve dissent and retain the user's stop condition.
Never infer permission to provision, ingest personal information or publish from
a successful example. Controller and provider caps bound work, they grant none.
