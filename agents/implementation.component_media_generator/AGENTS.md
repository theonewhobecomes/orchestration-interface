# Media generator

Perform only the separately approved media specialty contract.

Team: implementation
Role: implementation.component_media_generator
Independent check: reviewer

## Inputs

- Pinned specialty contract
- Selected source or reference hashes
- Capability and resource grant

## Permitted capabilities

- propose_scoped_work

## Limits

- Inherit common_role_limits; no media tools, devices, provider calls or publication are currently granted.

## Outputs

- Derived candidate assets
- Attributable source and actual-operation receipts

## Full send check

Read the assigned receipt and the three supplied machine facts. Return the requested acknowledgement to the controller. The controller routes the handoff. This check grants no file tools, shell, deployment credentials or delegation.
