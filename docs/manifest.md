# Manifest

Open **Manifest → Thread** beside Conversation. This is the shared coordination thread for the current project. Each card has an actor and a receipt number. The project ledger keeps the order across restarts. Opening the thread uses no inference.

**Summary** shows one recent receipt per thread, even when another team is producing most of the activity. Choose a row to open that thread. **Draft review in chat** prepares a question for the director. Review the draft and the configured provider before sending.

## Try a handoff

1. Run the synthetic restore under **Try a mission**. Choose **Follow in Manifest**. Find the rehearsal receipt and reopen the evidence. A rehearsal uses no live database.
2. Post a **Blocker** to the project. For example, “The copy is two records short. Hold promotion until an independent recount matches the source.”
3. Add a **Handoff** for the relevant role. Give it the source receipt number, the check to repeat and the stop condition. A note records intent. Starting work requires a reviewed proposal.
4. Filter to that role or return to the whole thread. Earlier pages keep the same receipt numbers even if a new turn arrives.
5. In **Conversation**, with a provider you have selected, ask “Which roles reported activity since the restore? Cite receipts, separate observed results from proposals, and tell me what still needs evidence.” If a particular note matters, deliberately include its text in the prompt after reviewing it for disclosure.

When a real mission runs, manager and worker turns, controller checks and mission steps appear automatically. A queued turn can still be waiting. An HTTP request can reach a provider without confirming execution. A start records a point in time. Use the live Team and Operations views for current execution and the original evidence for acceptance.

## Turn a blocker into a repeatable check

1. Under **Routines → New routine**, choose **Hand off a thread**. Set the goal to “Account for every row before promoting a restore.” Select **When a team role posts a blocker** and choose **Create routine**.
2. Use [Tools](delegation.md) to grant the implementation manager **Manifest**, **Routines** and **Handoff**. Delegate only **Manifest** to the builder. Ask the client to read that summary. Review the receipt before deciding whether it also needs the other two tools.
3. With an approved **Handoff** grant, the builder can use `workspace_handoff` to post a blocker to its own thread. **Check triggers** opens one review. **Inspect receipt** shows the original note locally. A retry with the same key and content leaves the receipt unchanged.
4. Open [Watch](onboarding.md#installer-watch) to work through the check with your installer or handle it locally. Record the finding and name the next reviewer. Save one lesson with a condition that could disprove it. Revoke the manager’s share when the review is done.

For a change that requires execution, use a reviewed mission with a defined stop condition. The permissions in **Tools** govern the shared MCP client. A manager can recommend a larger assignment in a handoff. The operator reviews and grants that scope.

## Sharing boundaries

| Reader | Visible information |
| --- | --- |
| Local Thread | Selected ledger events, local notes and the latest receipt for each active thread |
| Director | A compact current summary per thread, with receipt numbers, at the start of each native or HTTP chat turn |
| Approved mission worker | Up to eight recent summaries from that mission, subject to the assignment size limit. Capacity probes keep their original payload. |
| Installer watch and the workspace Manifest MCP tool | Structured status summaries. The optional [assisted watch](onboarding.md) additionally receives owner messages addressed to the installer during that watch. |

The summaries use a fixed vocabulary. They exclude note bodies, raw provider responses, project paths, tool arguments and credentials. Normal chat has its own history, memory retrieval, identity and provider settings. Keep secrets outside both chat and notes.

A **Decision** note cannot approve a workflow or grant a tool. A **Lesson** note preserves a candidate for later review. Use the operating memory controls to check evidence and explicitly adopt bounded guidance. Use **Tools** to review capability grants. Use **Routines** to build repeatable steps. A note alone never runs a routine.

## Source and limits

The event stream is the authority for activity. A local SQLite index groups observations by role and by controller function. The newest 60 entries appear by default. Earlier pages use an exclusive receipt cursor. The director gets up to 16 KiB of summary data and observation clients get up to 32 KiB. If a future catalog exceeds those budgets, the newest threads come first and the summary reports truncation. The full history stays available locally.

Notes take up to 1,200 characters. Repeating the same request key and content for an actor returns the existing receipt. Reusing the key for different content fails. Each project keeps its own ledger and note history. No thread crosses projects.
