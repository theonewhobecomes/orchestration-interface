# Repeat a task with evidence

Choose **Try the restore routine** on an empty [Manifest](manifest.md) for a three-step example. For your own task, open **Manifest → Routines → New routine**. Pick a sequence, describe the goal, then choose when to make the first prompt ready. The controller keeps the goal, prompts and outcomes in the current project's private SQLite ledger. You decide when to send a prompt or approve a proposed mission.

## Try two turns offline

1. Choose **My own sequence** and title it **Restore review**. Set the goal to **Check the synthetic restore and stop before promotion**.
2. Paste these two lines into **One prompt per line**.

   ```text
   Compare {goal} with {receipt}. Which rows are missing?
   A teammate says the restore passed. Challenge that claim using {previous}. What should we check next time?
   ```

3. Choose **After the offline restore rehearsal** and **Create routine**. The first step waits for a new receipt.
4. Choose **Run rehearsal** on the waiting routine. The controller checks a disposable copy and opens your prompt. Locate the cited rehearsal in Manifest.
5. Read the result and enter **Recovered 98 of 100 synthetic rows. Rows 99 and 100 are missing.** Choose **Save step**. The second prompt carries your observation and the receipt number.
6. Record **Hold promotion until the source and restore agree. Check row IDs as well as counts because duplicate records can conceal a gap.** Choose **Save lesson**.

This works without a model. **Preview full prompt** shows exactly what **Draft in chat** would put in the composer. Inspect the draft and your selected provider before sending anything. You can write one to eight steps of up to 600 characters. The three fields above expand once, with no evaluation of commands or nested fields. Repeated fields must leave room for prior findings in the chat buffer.

## Choose the next review

| When | What makes the prompt ready |
| --- | --- |
| Ready now | Creating or repeating this routine |
| After a delay | The first check after 1 to 43,200 whole minutes |
| After the offline restore rehearsal | A new local rehearsal receipt for the expected synthetic shortfall |
| When a team role posts a blocker | A registered manager or specialist reports a blocker in its own Manifest thread |
| When a team role posts a handoff | A registered manager or specialist posts a handoff in its own Manifest thread |
| After a mission completes cleanly | An approved mission completes without an attention flag |
| When a mission is held or needs attention | An approved mission is held or stopped, or its completed report flags a concern |

Use **For** to filter mission events by workflow. For example, follow a flagged **operational review** with **Hand off a thread**. That gives the next operator a place to record the disputed result, the minimum tool scope and the escalation point. A clean completion describes the recorded workflow outcome. Review its underlying evidence before drawing conclusions.

To triage incoming work, pair **Hand off a thread** with **When a team role posts a blocker**. The next matching `workspace_handoff` note opens a review with its receipt number, role and kind. The note itself stays in Manifest. Read it there and check its evidence before deciding who can help. Messages you or the installer address to that role do not trigger the review.

**Check triggers** evaluates saved conditions. The visible Routines tab periodically checks waiting items, and an active [installer watch](onboarding.md) checks on each poll. A rehearsal checks immediately. With no active watcher, time can pass while the interface is closed. The next check picks up an overdue reminder. The first matching receipt opens a cycle once. Refreshing the screen, retrying a check or replaying another event cannot advance a step.

## Ask the installer

With a connected installer, choose **Draft for installer** on a ready step. Check the recipient and remove any private details from the note before choosing **Post**. If a prompt exceeds the note limit, write a short question with the receipt number. A useful request for the example above is “Which two rows are missing, and what would you verify before another attempt?”

Keep the same browser tab open. On the installer's reply, choose **Use as step draft** to bring a short reply back to the current step. Check the original receipt before saving. The shortcut remembers the handoff in that page. If you reload, find the reply by its reference number in Manifest and enter your own summary.

## Review before delegating

**Review the workspace** and **Check for drift** offer **Review mission**. This opens a separate, unapproved proposal for the existing operational review or environment check. Inspect the scope before starting it. If you adjust the reviewed limits, the routine follows the replacement proposal. Choose **Check triggers** to refresh its status alongside your notes. The [operating platform](operating_platform.md) describes which local tools each recipe uses. A ready routine alone grants no execution rights.

For a local exercise, create **Hand off a thread** with **When a mission is held or needs attention** and filter it to the operational review. Next, create **Review the workspace** with **Ready now**, choose **Review mission**, read its limits and select **Approve and run**. The controller runs the nine review steps without inference or deployment. A fresh workspace can finish the review with missing baseline evidence. In that case, inspect the findings, then record the follow-up on the handoff. If the review passes cleanly, the handoff keeps waiting.

**Stop routine** closes the prompt sequence. Use the mission's own stop control for work already running. **Repeat** starts another cycle with the saved prompts and trigger. The previous candidate lesson remains a question to recheck. A note cannot verify evidence, approve a deployment, change permissions or adopt policy. Use **Experiences, lessons and runbooks** for evidence review and explicit adoption.

Manifest records step changes. The installer and the shared `workspace_routines` MCP tool receive status, timing and identifiers. Routine titles, goals, steps and notes stay out of that summary. The local routine view shows up to 32 active routines followed by recent closed ones, with 48 total rows.
