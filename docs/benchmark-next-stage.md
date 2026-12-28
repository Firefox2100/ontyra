# Can Ontyra recover useful evidence before making another lookup?

The [execution report](benchmark-context-results.md) records the embedding fix and paired experiments. The [optimisation plan](benchmark-optimization-plan.md) tracks current decisions and open questions. This handoff preserves the original experiment design.

26 December 2026 · Research handoff · Proposed experiment, no change to defaults

**Test the relative selection cutoff first.** In the refreshed LongMemEval run, 130 questions had both labelled turns in the first eight ranks but received an incomplete pair. For 111 of those questions (85.4%), at least one turn had already failed selection. Changing only the packer could restore both original turns in at most the remaining 19. This conclusion concerns delivery of the labelled evidence. The effect on supported answers is still unknown.

## Evidence and interpretation

Of 500 questions, 470 were designated answerable. Among those, 228 had exactly two distinct labelled turns. The table pairs the current recall answer with the answer generated from gold evidence on the same question. Passes use the original deterministic scorer.

| Position of labelled turns | Questions | Both answers pass | Recall alone passes | Gold alone passes | Both fail |
| --- | ---: | ---: | ---: | ---: | ---: |
| One or both outside first eight | 42 | 6 | 1 | 25 | 10 |
| Both within eight, neither survives cutoff | 28 | 8 | 1 | 13 | 6 |
| Both within eight, one survives | 83 | 19 | 3 | 43 | 18 |
| Both within eight, both survive, incomplete delivery | 19 | 3 | 0 | 9 | 7 |
| Both within eight and delivered | 56 | 29 | 2 | 7 | 18 |
| **Total** | **228** | **65** | **7** | **97** | **59** |

The 111 cutoff misses comprise 28 + 83 questions. Gold alone passed 56 and recall alone passed four. Gold also changes distractors and presentation, so the difference cannot be attributed to the cutoff alone. In the 28 cases with neither turn surviving, extending only a relevant first hit would have no labelled anchor. In the delivered group, 18 failures common to both arms warrant a separate review of context, reader reasoning and scoring.

The fixture supplies oracle sessions and the trace is bounded. Full-history retrieval may lose evidence earlier. Two labels need not be the only sufficient evidence or even sufficient together. All 130 missing pairs fit within 2,400 raw characters before metadata, competing evidence and formatting. The [local estimator](../src/ontyra/services/recall_pack.py) translates this to at most 600 estimated tokens. Exact rendered fit remains unverified.

## How to reproduce the counts

- Local checkpoint `.benchmark-data/longmemeval-agent-localai-full-refresh-v1-qwen4-35b-a3b-heretic-external.json`, written 2026-12-26 12:33 UTC. Recorded Git revision `385cf2b`, reader `qwen4-35b-a3b-heretic`, scorer `longmemeval-expected-abstention-v2`.
- Recorded dataset SHA-256 `821a2034d219ab45846873dd14c14f12cfe7776e73527a483f9dac095d38620c`. Preserve the checkpoint locally. Keep raw outputs out of version control.
- Join `memory` and `oracle` rows on `id`. Exclude IDs ending in `_abs` for this diagnosis only. Keep memory rows with two distinct `expected_evidence` keys. Check both against `candidate_trace.candidates` at rank ≤ 8, then count `passed_cut` flags and compare with `retrieved_evidence`. Cross-tabulate the two arms’ `passed` flags.
- See the [refresh assessment](benchmark-refresh-research.md#final-assessment) and [full research notes](benchmark-evidence-research.md) for other question families, the scoring audit and Zotero item keys.

## Research behind the decisions

| Source | Method to test and its limit |
| --- | --- |
| [Set-level compatibility learning](https://arxiv.org/abs/2607.05712) and [budgeted summarisation](https://aclanthology.org/N10-1134/) | Reward complementary facts and discount repeated spans. Test nearly identical records from different transactions. Short annotated passages leave transfer to long histories uncertain. |
| [FEVER](https://aclanthology.org/N18-1074/) and [Sufficient Context](https://proceedings.iclr.cc/paper_files/paper/2025/hash/33dffa2e3d2ab74a783d1a8c292f66d9-Abstract-Conference.html) | Accept alternative complete evidence groups. Judge sufficiency before revealing the answer, then score correctness and support separately. |
| [HALT](https://aclanthology.org/2026.findings-emnlp.343/) and [Stop-RAG](https://arxiv.org/abs/2510.14337) | Compare stopping with a targeted follow-up from the same first pack. Fixed claims suit closed comparisons. An open count also requires evidence of completeness. |
| [Zep](https://arxiv.org/abs/2501.13956) and [Nous](https://arxiv.org/abs/2606.22030) | Test effective versus recorded time and preserve source lineage. Newer reports can be proposals. Repeated chunks can share one origin. Trust cannot grant access. |

## Next stage

1. **Restore the full-history control.** Isolate the 5,088-token embedding request against the 4,096-token limit. Test the longest prefixed input alone and bisect the batch. Confirm all 48 histories index before comparing arms. Track reader overflow separately.
2. **Freeze the evaluation.** Reserve untouched domains such as expenses, incidents and specification tables. Include single facts, comparisons, open counts, revisions, conflicting accounts, unanswerable questions and revoked records. Freeze the reader, prompt, scoring rubric and candidate order per question. Keep labels and hand-authored facets out of deployed selection logic.
3. **Run a paired two-by-two comparison** at 600 and 1,200 rendered tokens. Retain the unchanged production path as an additional reference if restricting to eight candidates changes its output.

| Eligible pool, first eight ranks | Rank-prefix packing | Compatible-set packing |
| --- | --- | --- |
| Existing cutoff | A | B |
| Relaxed relative margin | C | D |

Compare C against A first to isolate admission. Compare B against A and D against C to measure selection. Freeze the relaxed margin on development data. Score the eight singletons and up to 28 pairs for facet coverage, compatible subjects, times and units, and duplicate origins. Use identical rules for filling remaining space. Keep the option to return nothing.

4. **Protect access and measure harm.** Recompute [selection reasons](../src/ontyra/services/recall_fusion.py) from fixtures. A failed cutoff flag alone cannot authorise readmission. Preserve absolute abstention, positive scores, source restrictions and eligibility. Recheck revisions and revocations before model calls. Inspect caches, model inputs, results and traces for denied canaries.
5. **Decide using supported answers.** Blind reviewers to arms. Sample agreements as well as disagreements. Report paired wins and losses, question-level bootstrap intervals, complete groups, irrelevant evidence, unsupported answers, correct abstentions, tokens, calls and median/p95 latency by budget and domain. Save each completed case for resumption. Freeze acceptable cost and quality regressions before opening the holdout.

Promote only after supported-answer gains replicate on held-out domains within the agreed limits and protected exposures remain zero. If coverage improves alone, audit reader use and scoring. If complete groups cannot fit, test excerpt boundaries. If evidence is absent from the pool, compare a wider single call with parallel requests and one adaptive lookup under matched budgets. Keep follow-up decisions in the caller.
