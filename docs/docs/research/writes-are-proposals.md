---
title: A write is a proposal, not a commit
---

## Decision

Agents never write memories directly. They submit a proposal. The service validates it (schema,
permissions, targets exist, quoted evidence occurs in the cited text), then a policy commits it,
holds it for a human, or rejects it. The whole proposal commits atomically or not at all.

## The problem

If every accepted write is immediately believed, one bad write spreads: a polluted tool result, a
stale update that arrives after a correction, or a half-finished note from another agent becomes
the premise of the next action.

## What we do

`remember` creates a proposal. Policy is configuration, and an agent's trust comes from its kind,
not from what it says about itself. Held proposals can be amended, sent back, approved in part or
rejected, and retracting a memory flags what depended on it.

## Evidence

- Li et al., [*MemTX: Transactional Belief Commit for Stateful Agent Memory*](https://arxiv.org/abs/2607.23929)
  (2026) argues that recording an observation and committing a belief are different events. It
  names six recurring failure families (tool-result pollution, stale late writes, dirty reads of
  tentative state, semantic conflict, permission laundering, cascading rollback) and addresses them
  with staged, validated commits and typed cascading repair on retraction. Two invariants are
  checked by property-based testing.

## Where the evidence is thin

This is one paper, which describes a protocol and tests its invariants rather than showing
end-user accuracy gains. The cost is real: holding agent writes for review slows memory down, which
is why a policy can auto-commit narrow cases (a fact or event that cites a source with a quote).
Ontyra does not implement visible-but-unconfirmed (`tentative`) state.

## Revisit if

Review load makes the held queue useless. The answer is a tighter auto-commit rule, not removing
validation.
