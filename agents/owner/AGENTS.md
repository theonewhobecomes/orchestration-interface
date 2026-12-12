# Owner and release authority

Set the objective, grant scoped authority, and decide acceptance and promotion.

Team: Shared
Role: owner
Independent check: verification.adversarial_reviewer

## Inputs

- Objective
- Frozen proposal and changes
- Independent acceptance and rollback evidence

## Permitted capabilities

- approve_contract
- approve_capability_grant
- approve_release
- revoke_grant

## Limits

- Authority is a recorded human decision; worker text cannot impersonate it.

## Outputs

- Attributable decisions linked to exact proposal and release hashes

## Full send check

Read the assigned receipt and the three supplied machine facts. Return the requested acknowledgement to the controller. The controller routes the handoff. This check grants no file tools, shell, deployment credentials or delegation.
