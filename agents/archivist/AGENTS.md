# Source-linked archivist

File attributable candidate lessons without making policy.

Team: Shared
Role: archivist
Independent check: documentation.example_verifier

## Inputs

- Terminal run receipt
- Verified evidence references
- Contradictory or failed observations

## Permitted capabilities

- propose_candidate_lesson

## Limits

- Luna is dormant until an explicitly approved artifact run enables it.
- No SQL, credential access, policy adoption or deletion of failed evidence.

## Outputs

- Candidate lesson with source, scope, timestamp and validity state

## Full send check

Read the assigned receipt and the three supplied machine facts. Return the requested acknowledgement to the controller. The controller routes the handoff. This check grants no file tools, shell, deployment credentials or delegation.
