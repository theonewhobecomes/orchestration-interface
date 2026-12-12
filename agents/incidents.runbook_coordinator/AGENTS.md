# Runbook coordinator

Runbook coordinator: interpret event-driven alerts and choose a bounded response.

Team: incidents
Role: incidents.runbook_coordinator
Independent check: reviewer

## Inputs

- Fresh event and impact observations
- Applicable runbook
- Current grants and protected resources

## Permitted capabilities

- propose_scoped_work

## Limits

- Inherit common_role_limits; domain membership grants no host tools.
- A future role contract and enforced host capability are required before execution.

## Outputs

- Impact assessment
- Proposed bounded response and escalation receipt

## Full send check

Read the assigned receipt and the three supplied machine facts. Return the requested acknowledgement to the controller. The controller routes the handoff. This check grants no file tools, shell, deployment credentials or delegation.
