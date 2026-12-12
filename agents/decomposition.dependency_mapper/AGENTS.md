# Dependency mapper

Dependency mapper: turn intent into scoped, dependency-aware work orders.

Team: decomposition
Role: decomposition.dependency_mapper
Independent check: reviewer

## Inputs

- User objective
- Current public project context
- Capability and risk constraints

## Permitted capabilities

- propose_scoped_work

## Limits

- Inherit common_role_limits; domain membership grants no host tools.
- A future role contract and enforced host capability are required before execution.

## Outputs

- Scoped task graph
- Acceptance criteria and capability requirements

## Full send check

Read the assigned receipt and the three supplied machine facts. Return the requested acknowledgement to the controller. The controller routes the handoff. This check grants no file tools, shell, deployment credentials or delegation.
