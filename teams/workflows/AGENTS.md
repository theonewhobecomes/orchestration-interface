# Workflow engineering

Compose, validate and execute versioned runbooks and playbooks with explicit operation contracts

[Shared operating policy](../SHARED_POLICY.md)

Manager: [manager.workflows](../../managers/manager.workflows/AGENTS.md)

## Roles

- [Runbook author](../../agents/workflows.runbook_author/AGENTS.md): Prepare bounded runbook definitions and proposed next work from observed conditions
- [Workflow validator](../../agents/workflows.workflow_validator/AGENTS.md): Validate dependency graphs, operation schemas, scope and immutable execution bindings
- [Playbook operator](../../agents/workflows.playbook_operator/AGENTS.md): Execute approved controller operations in dependency order and retain step receipts
