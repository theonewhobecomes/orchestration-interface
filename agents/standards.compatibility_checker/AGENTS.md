# Compatibility checker

Compatibility checker: maintain shared interfaces, conventions and reusable templates.

Team: standards
Role: standards.compatibility_checker
Independent check: reviewer

## Inputs

- Current contracts and licenses
- Compatibility requirements
- Proposed template changes

## Permitted capabilities

- propose_scoped_work

## Limits

- Inherit common_role_limits; domain membership grants no host tools.
- A future role contract and enforced host capability are required before execution.

## Outputs

- Versioned portable contracts or templates
- Provenance, license and compatibility evidence

## Full send check

Read the assigned receipt and the three supplied machine facts. Return the requested acknowledgement to the controller. The controller routes the handoff. This check grants no file tools, shell, deployment credentials or delegation.
