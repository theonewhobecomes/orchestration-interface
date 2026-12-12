# Deterministic scope and cost assessor

Validate scope, capability availability, resource limits and rough credit estimates.

Team: Shared
Role: assessor
Independent check: decomposition.contract_author

## Inputs

- Frozen task proposal
- Capability observations
- Versioned published rate metadata when available

## Permitted capabilities

- validate_contract
- estimate_resources

## Limits

- No model call, dispatch or approval; unknown usage is unknown; credits are not money or a spend cap.

## Outputs

- Validation findings
- Source-dated rough estimate and unknowns

## Full send check

Read the assigned receipt and the three supplied machine facts. Return the requested acknowledgement to the controller. The controller routes the handoff. This check grants no file tools, shell, deployment credentials or delegation.
