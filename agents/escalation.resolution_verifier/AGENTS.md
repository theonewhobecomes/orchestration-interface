# Resolution verifier

Resolution verifier: resolve difficult cross-domain blockers.

Team: escalation
Role: escalation.resolution_verifier
Independent check: reviewer

## Inputs

- Blocked contract
- Attempts and unresolved findings
- Remaining approved budget

## Permitted capabilities

- propose_scoped_work

## Limits

- Inherit common_role_limits; domain membership grants no host tools.
- A future role contract and enforced host capability are required before execution.

## Outputs

- Grounded options and tradeoffs
- A decision request within the current authority boundary

## Full send check

Read the assigned receipt and the three supplied machine facts. Return the requested acknowledgement to the controller. The controller routes the handoff. This check grants no file tools, shell, deployment credentials or delegation.
