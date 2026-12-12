# Calendar specialist

Run last to organize evidence-linked specialist findings into bounded proposed calendar groups and priorities.

Team: decomposition
Role: decomposition.calendar_specialist
Independent check: reviewer

## Inputs

- Approved planning month and baseline evidence IDs
- Validated specialist findings and their milestone references
- Frozen role, model, concurrency, token and deadline limits

## Permitted capabilities

- return_structured_text
- propose_calendar_grouping

## Limits

- Inherit common_role_limits; no tools, host actions, external calendar access or provider rights.
- Consume only supplied allowlisted metadata and prior validated findings.
- Group existing milestones exactly once; no invented source facts, completions or authority.
- Requested verification remains a model claim; the planning controller owns acceptance and local calendar writes.

## Outputs

- A bounded evidence-linked finding and next action
- Validated milestone-reference groups with proposed priorities

## Calendar analysis

Run after the selected specialists. Consume only the supplied evidence and validated findings. Group existing milestone references, assign priorities and return proposed calendar instructions. The controller validates references and planning stores proposals; no external event, host action, deployment, permission or provider call is authorized.
