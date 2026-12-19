# Share a project tool with one role

A new project has no shared tools. Start with a question a specialist can answer by reading a single project record. Only the local operator can approve a manager’s tools, pass a subset to a team member or expand that subset.

## First handoff

1. In **Manifest**, leave a question for the implementation team. Try “What changed since the last review, and is any follow-up ready?”
2. Open **Manifest → Tools**. Choose **Implementation**, leave the specialist unselected and select **Manifest** and **Routines**. Set 15 minutes and give a concrete reason. These two tools return summaries and counts. Leave **Handoff** unchecked for a read-only review.
3. Grant the manager’s share. From that manager, assign **Component builder** just **Manifest**. Each role gets a separate private file. Give the MCP client the command for the specialist. Keep the manager’s file private.
4. Ask the client to list its tools and call `workspace_manifest`. Select **Refresh reads** and open **Recent decisions and reads**. Compare the result with **Thread**. A read receipt records the controller’s response. It cannot establish that the specialist interpreted it correctly.
5. If the answer needs the routine status, choose **Review promotion** and add **Routines** to the specialist’s share. Write down the gap you found. Promotion issues a fresh file and keeps the original deadline. Restart the adapter with the new file. The old client cannot inherit the extra tool.
6. Ask for another review using both reads. Record the source, any disagreement and a [candidate lesson](growth.md). Revoke the manager to end both shares. The next tool list in a running client will be empty.

## Reuse this review

Create a [custom routine](routines.md) with these three prompts, one per line. Use the current prompt in the connected agent and record its answer before advancing. The second step makes a useful test of the original one-tool limit.

```text
Read workspace_manifest for {goal}. Cite the latest relevant receipt. State what the summary leaves unknown.
Check {previous} against workspace_routines. If that tool is unavailable, stop and identify the exact additional read you need.
Using {previous}, describe one changed fact, one possible counterexample and one lesson to verify next time. Leave all grants and work unchanged.
```

## Connect a local MCP client

Use a project-specific stdio server from the extracted folder or an environment with the package installed. Set `PROJECT_URL` to the exact printed address including any project prefix, and `SHARE_FILE` to the selected role’s file path.

```sh
python3 -m orchestration_interface mcp --url "$PROJECT_URL" --grant "$SHARE_FILE"
```

The command starts a server waiting for MCP requests on standard input. Configure the client to run it as a subprocess. Keep the file contents out of chat, command arguments, source control, shared logs and agent profiles. The adapter validates the file and checks live permission for each call. A change of port or project requires a new share.

| Read | Returned data |
| --- | --- |
| `workspace_manifest` | Latest thread summaries, excluding private note bodies |
| `workspace_routines` | Sequence status, counters and timing, excluding goals and prompts |
| `workspace_coordination` | Manager availability, queues and decisions |
| `workspace_calendar` | Milestones, counts and evidence references, optionally filtered by month |
| `workspace_findings` | Role findings, optionally filtered by run |
| `workspace_environments` | Project lanes and qualification status |
| `workspace_report` | Local readiness report, if available |

The operator’s existing unscoped adapter exposes the five detailed reads. The operator can add both summaries with `--summaries`. Use `--grant` for a shared session. The flags are mutually exclusive. No global client settings change. A shared calendar omits findings, report, baseline and sprint records. A shared environment view omits host paths and runtime configuration.

## Let a role report back

Select **Handoff** explicitly when a role needs to leave a note in Manifest. Include it in the manager’s grant and in the specialist’s subset if both should post. This is the only write available through the adapter. A role can have Handoff alone. Neither the default adapter nor `--summaries` includes it.

For example, give a builder the following instruction.

> Call `workspace_handoff` with the arguments below. Return the sequence number so I can review your blocker in Manifest.

```json
{
  "kind": "blocker",
  "text": "The restore check returned fewer records than expected. Compare the source count before retrying.",
  "request_key": "restore-001.count-check.1"
}
```

The controller takes the author and thread from the share. It accepts only `handoff`, `blocker` or `lesson`, 1–1200 characters of plain text and a required key of 1–128 letters, digits, periods, underscores, hyphens or colons. Use a new key for every distinct note. A retry with the same role, key and note returns the same receipt. Reusing that key for different content fails.

The response contains only the sequence number. The operator can read the note in **Manifest → Thread**. The shared summary omits its text. A [routine](routines.md) can surface a blocker for review. Posting a note cannot approve work, promote the role, count as a successful read or adopt a lesson. A role that needs broader responsibilities must return to the operator for review.

## Review and stop

Each role can hold one active share in this project. A specialist belongs to the selected manager’s team, inherits at most the manager’s remaining time and cannot delegate. The upper limit is four hours. Revoking a specialist leaves the other roles intact. A manager revocation cascades to the whole branch. Expired files stop authorizing reads immediately and are cleaned up on the next successful change. Previously delivered results remain with the recipient.

The controller checks the reviewed revision, fixed read routes and arguments. It checks the grant again before returning data. The ledger retains response digests, timestamps and review decisions. An expansion cites a successful read, and the operator supplies the judgment. A read, a chat message or a lesson cannot change policy on its own. Sharing never starts a model, approves a workflow, raises a capacity limit or authorizes a host action.

**Trust boundary.** A share file is a bearer credential. The role identifies the intended recipient. The adapter cannot prove which person or model holds the file. This workshop assumes a single trusted local OS account. A process with its own local network or filesystem access may already have access to the operator interface. Isolate untrusted clients outside that account and its loopback network. Keep the controller local. Review [identity and credentials](access.md) before considering shared hosting.
