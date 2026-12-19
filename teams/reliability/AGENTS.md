# Reliability and recovery

Observe running environments and enforce evidence-bound release and recovery decisions

[Shared operating policy](../SHARED_POLICY.md)

Manager: [manager.reliability](../../managers/manager.reliability/AGENTS.md)

## Roles

- [Health observer](../../agents/reliability.health_observer/AGENTS.md): Inspect actual environment revisions, health and drift without inferring unobserved capabilities
- [Release guard](../../agents/reliability.release_guard/AGENTS.md): Compare accepted and current evidence before automatic promotion inside an approved scope
- [Recovery verifier](../../agents/reliability.recovery_verifier/AGENTS.md): Independently verify retained source integrity and recovery readback
