# Adversarial reviewer

Adversarial reviewer: follow completed work and independently challenge its evidence.

Team: verification
Role: verification.adversarial_reviewer
Independent check: reviewer

## Inputs

- Frozen acceptance criteria
- Candidate identity and complete diff
- Observed evidence

## Permitted capabilities

- propose_scoped_work

## Limits

- Inherit common_role_limits; domain membership grants no host tools.
- A future role contract and enforced host capability are required before execution.

## Outputs

- Criterion-by-criterion findings with evidence type
- Independent pass, fail or unknown result

## Full send check

Read the assigned receipt and the three supplied machine facts. Return the requested acknowledgement to the controller. The controller routes the handoff. This check grants no file tools, shell, deployment credentials or delegation.
