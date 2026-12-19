# The operating platform

The product direction is a growing organization of agent teams operated through
one natural-language conversation. Teams own executable operations, inputs,
outputs, checks and retained experience. The interface makes their activity legible
without opening a transcript for every participant.

## The next working slice

Three new teams have concrete controller operations:

| Team | Roles | Execution boundary |
| --- | --- | --- |
| Knowledge and experience | Experience curator, evidence examiner, retrieval steward | Retain outcomes, verify original sources and retrieve scoped guidance. |
| Workflow engineering | Runbook author, workflow validator, playbook operator | Validate typed dependency graphs, execute approved read-only runbooks and propose next work. |
| Reliability and recovery | Health observer, release guard, recovery verifier | Inspect lanes and archives; compare the accepted baseline and report drift. |

Manager contracts share the catalog and filesystem index. Configured presence is
separate from an actual model turn or controller action. Operation registration
does not grant repository, host, device or network authority.

The operating-review playbook has real dependencies and condition-dependent
next-work drafts. It explains missing evidence or drift while withholding cached
reuse and unapproved repair. Repeated invocation cannot replay unknown work.
Another operation needs an executor, schema, grant, receipt and qualification.

## The grid

The team-and-agent layout remains the main operational view. Blue configured or
idle tiles are quiet. Actual admitted requests and controller work light their
owners. Checking, blocked work and uncertainty remain distinct. Completed activity
leaves a receipt and related knowledge. Reduced motion preserves all state labels.

## The learning loop

```mermaid
flowchart LR
    A[Actual outcome] --> B[Retained experience]
    B --> C[Candidate lesson with limits]
    C --> D[Original evidence checked]
    D --> E[Owner adopts scoped guidance]
    E --> F[Applicability and source recheck]
    F --> G[Frozen guidance in later work]
    G --> A
    F --> H[Invalidated or superseded history]
```

Observations, interpretations, checks and owner decisions have distinct IDs.
Relations connect work to sources, dependencies, artifacts and outcomes.
Contradictions and counterexamples stay. A model cannot promote its opinion to
policy, and repeated success alone does not establish a universal rule.

## CI/CD and autonomy

The current local pipeline automatically promotes the exact candidate through its
displayed checks after one scoped approval. Refresh brings the accepted frontend
to the same address with the conversation retained.

The broader platform should support owner-approved standing policies for routine
work: allowed repositories/paths, operations, provider/resource budgets, checks,
target lanes, escalation and rollback. A policy has a version and audit history;
each job still needs exact bindings and evidence. This slice does not silently
enable standing admission or automatic repair.

Protected remote CI/CD requires project identities, runner bindings, branch/review
rules, deployment receipts and recovery checks. `remote.deploy` remains a future
registry entry until its executor and bindings are qualified. The existing scoped
GitLab publication worker is a separate path.

## Engineering sequence

1. **Operating core:** live activity, typed operations, read-only playbooks,
   experience, lesson adoption and an inspectable graph.
2. **General development:** repository discovery, task decomposition, isolated
   worktrees, bounded patch/test tools and integrated acceptance.
3. **Release policies:** routine admission under recorded owner policy, protected
   CI/CD, environment-specific promotion, monitoring and verified rollback.
4. **Operations:** incident investigation and bounded recovery, migrations,
   maintenance schedules and provider/resource-aware assignment.
5. **Measured learning:** independent comparison tasks, regression-driven lesson
   assessment, contradiction review and deliberate changes to effective guidance.

Each stage should include a realistic saved workflow, actual receipts and a
failure/recovery example. This sequence describes the intended platform;
qualification reports establish what actually ran on an installation.
