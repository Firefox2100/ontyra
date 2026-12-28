# When does a set of memories answer the question?

The [execution report](benchmark-context-results.md#structured-selection) records the outcome of the proposed comparison. The global cutoff stayed unchanged. Exact subject and field constraints became an opt-in retrieval path.

The proposed experiment tests whether a small set of eligible records covers the distinct facts a question needs. Keep the existing ranking weights as the control. An inexpensive starting point is to compare pairs drawn from the existing top eight. Measure how much that can help before adding another retrieval call.

This recommendation comes from reanalysing the [December refresh](benchmark-refresh-research.md#final-assessment). The methods below are research proposals. None of the external work establishes an improvement on Ontyra.

## What the checkpoint reveals

I grouped the 470 non-abstention questions in the fresh LocalAI reference by the number of distinct labelled turns. Each stage counts questions where **every** label was present. The trace is bounded, and the fixture contains oracle sessions. Even the first column therefore says little about candidate recall in a large personal store.

| Labelled turns | Questions | In captured candidates | Passed cutoff in trace | Delivered | Recall answer passed | Gold answer passed |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| One | 174 | 173 | 138 | 130 | 104 | 122 |
| Two | 228 | 228 | 75 | 56 | 72 | 162 |
| Three or more | 68 | 53 | 11 | 3 | 10 | 40 |

The two-label group is the clearest experiment. In 110 cases exactly one label passed the cutoff, in 43 neither passed, and in 75 both passed. A second step seeded only by a surviving relevant item would miss the 43 zero-hit cases. Production has no label oracle to tell it which situation applies.

| Two-label family | Cases | Both in top 2 | Top 5 | Top 8 | Top 10 | Both delivered |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Multi-session | 77 | 9 | 46 | 59 | 66 | 23 |
| Temporal | 73 | 5 | 41 | 54 | 59 | 14 |
| Updates | 68 | 12 | 50 | 63 | 66 | 15 |
| All families including direct and preference | 228 | 29 | 145 | 186 | 201 | 56 |

Ranks use the maximum final rank of the two labelled keys. Top eight puts both labels within reach in 186/228 cases. That is an upper bound before eligibility revalidation, selection and rendering. It is **not** a forecast of answer improvement. In 171/228 cases the pack already contained at least two records. More slots alone cannot explain the gap.

The deterministic scorer passed 31/56 answers with both labels delivered, 28/115 with one, and 13/57 with neither. Alternate support, coincidental matches and scoring errors can all explain the latter category. Record difficulty also varies across these groups. Use paired interventions to estimate causal effects.

## Transfer from other fields

### 1. Fact verification and diagnostic testing

FEVER scores claims against supporting evidence, and Sufficient Context separates context adequacy from the reader's ability to use it. Apply both ideas by annotating the smallest sufficient groups of source spans. For a purchase comparison, a receipt showing both dates is one sufficient group. Two independent order confirmations are another. Within a group require all components. Across groups accept any complete alternative. Include an explicit outcome for a question whose premise conflicts with the available record. [FEVER](https://aclanthology.org/N18-1074/) · [Sufficient Context](https://proceedings.iclr.cc/paper_files/paper/2025/hash/33dffa2e3d2ab74a783d1a8c292f66d9-Abstract-Conference.html)

The blind judge agreed with 28/30 sampled passes and called 23/30 misses correct. Of those 23, it considered 21 supported and two partially supported. It reused the reader model. Correctness and support need separate labels. A reviewer should first see question and evidence without the generated answer, then grade the answer without the arm, score or model identity.

Diagnostic-test research calls selective checking of outcomes partial verification. Sample both passes and misses within each family and retain their inclusion probabilities. To estimate aggregate disagreement, weight each stratum's independently adjudicated error rate by its population share. Oversample arm disagreements for diagnosis, retain a random sample of agreements, and bootstrap by question across paired arms. Prediction-powered inference is worth testing only after obtaining independent labels and checking whether model predictions reduce uncertainty over direct stratified estimation. [Partial verification bias](https://pubmed.ncbi.nlm.nih.gov/35124189/) · [Prediction-powered inference](https://arxiv.org/abs/2301.09633)

### 2. Operations research, extractive summarisation and set retrieval

Budgeted summarisation rewards coverage with diminishing returns. That is appropriate for duplicate records. A comparison also has **complementarity**. The value of a price with no currency can rise when paired with the currency declaration. A greedy diversity policy can discard one of two nearly identical rows whose only difference is the requested specification. Recent set-retrieval work explicitly models compatibility. Its learned scorer would require training data and is unnecessary for the first diagnostic. [Lin and Bilmes](https://aclanthology.org/N10-1134/) · [Set-level compatibility learning](https://arxiv.org/abs/2607.05712)

Test singletons and all 28 unordered pairs in the top eight of the eligible list. Score a set by the best support it offers for each requested facet, penalise repeated origin spans, then compare with a variant that rewards completing all required facets. Enforce a common subject and compatible units or dates where specified. Compare with a rank prefix and a relevance-per-token policy under the same rendered allowance. Count each provenance span once even when represented by multiple chunks. Do not claim the usual diminishing-returns guarantee for the completion bonus.

Use hand-authored facets only to estimate headroom. A deployable arm can use explicit caller-supplied facets or deterministic fields already present on a request. No access to labels, expected answers, family names or future revisions during selection. Include single-fact controls where the best singleton should win. For open counts, never assume that two matching records exhaust the set.

### 3. Sequential search and decision theory

On the **same 13** document questions, ordinary consult passed 10 and hand-written query parts passed 12. Nine passed both, three improved and one regressed. The loss was the power-budget question. The 66-question agent comparison gained two retrieval successes and lost none. These tests measure whether the required strings were found. Check final answer correctness independently.

Stop-RAG frames another lookup in terms of expected benefit. Multi-hop retrieval can derive a second query from an entity in the first response. Combine these ideas by asking for one missing facet only when the first pack supplies a usable anchor. For a comparison with no reliable anchor, test parallel queries from the original request. Keep this control logic in the caller. Reject follow-ups derived from instructions embedded in retrieved text. [Stop-RAG](https://arxiv.org/abs/2510.14337) · [Multi-step entity-centric retrieval](https://aclanthology.org/D19-5816/)

Compare one wider request, two independent facet requests and one adaptive follow-up. Match total candidate inspections and rendered tokens. Compare the two-call arms directly for latency and calls, and report the one-call cost separately. Save evidence displaced by the second call. A later lookup can be relevant while still making the final pack worse.

### 4. Temporal databases and accounting corrections

A fact can apply on Monday, be reported Wednesday and be corrected Friday. A question about Monday as understood on Wednesday differs from a question about Monday given today's corrections. Bitemporal data modelling makes this distinction explicit. Use the existing revision history and event metadata to represent effective time and recorded time where the source supports them. Keep the question clock separate. [Bitemporal history](https://martinfowler.com/articles/bitemporal-history.html) · [Zep](https://arxiv.org/abs/2501.13956)

Create matched cases for a late expense correction, a proposed schedule change that never happened, and an incident whose start and resolution appear in separate logs. Vary only the requested time perspective. Score subject, applicable revision, both endpoints and answer arithmetic independently. An as-of query must still respect current revocations and forgetting. Do not treat ingestion time as the event date when the latter is unknown.

### 5. Search indexing, access control and feedback integrity

The failed 48-case trial stopped during fixture embedding. The log shows a 5,088-token request to the embeddings endpoint with a 4,096-token limit. It does not establish whether one input or the batch exceeded the limit. Reproduce the failing batch on the same model, bisect it, and test the longest input alone including its prefix. If batching is the cause, limit batches by tokens and verify per-input vector equivalence. If a single input is too long, test sentence-bounded windows with stable offsets and revision identity. Preserve the full original text. Record truncation, duplicate hits and boundary-crossing facts. Reader packing remains a separate budget. [Elastic inference chunking](https://www.elastic.co/docs/explore-analyze/elastic-inference/inference-api)

Borrow the principle of evaluating access policy before user-defined processing from database row security. Construct the eligible set before scoring, expanding links or sending inputs to models. Revalidate the exact source revision on subsequent reads. Check denied and revoked canaries in the second lookup, caches, model requests and traces. With overflow skipping, authenticated fact delivery still reached only 29/71. Test excerpt selection inside the authorized set, preserving the separate permission gate. [PostgreSQL row security](https://www.postgresql.org/docs/current/ddl-rowsecurity.html)

A document split into many windows can simulate corroboration. Test duplicating one source ten times, then contrast that with independent corroboration and a genuine later correction. Group support by original source and revision lineage. Measure whether duplicates displace independent evidence or bias feedback-driven ranking. Provenance caps need a separate test for many genuinely distinct events recorded by a single trusted system. [Reliability-conditional updating and provenance caps](https://arxiv.org/abs/2606.22030)

## Full-text follow-up and paired diagnosis

**Test candidate admission before tuning the packer.** Of 228 two-label questions, 186 had both labels in the first eight ranks. Of those, 130 missed at least one label in delivery. In 111 of the 130 (85%), at least one had already failed the cut. A selector confined to survivors could directly restore both original labels in at most 19 of the 130. Alternative sufficient evidence could still help in any group.

| Location of the two labels | Cases | Both answers pass | Only recall passes | Only gold passes | Neither passes |
| --- | ---: | ---: | ---: | ---: | ---: |
| At least one outside top eight | 42 | 6 | 1 | 25 | 10 |
| Inside eight, neither passes cut | 28 | 8 | 1 | 13 | 6 |
| Inside eight, one passes cut | 83 | 19 | 3 | 43 | 18 |
| Inside eight, both pass cut, incomplete delivery | 19 | 3 | 0 | 9 | 7 |
| Inside eight, both delivered | 56 | 29 | 2 | 7 | 18 |

Join the refresh checkpoint's memory and oracle arms on question ID, using the frozen deterministic pass flags. For each non-abstention memory row with two distinct expected keys, intersect those keys with trace ranks 1–8, then inspect `passed_cut` and `retrieved_evidence`. Among the 111 cutoff misses, gold wins 56 and loses four. Gold changes distractors and presentation as well as support. These figures cannot predict the gain from relaxing the margin. Even when both turns arrived, 18 answers failed in both arms. Audit those for missing context, arithmetic, time interpretation and scorer error.

For all 130 incomplete deliveries within eight, the two raw labelled messages together were at most 2,400 characters, joining the oracle fixture's role-prefixed messages with a newline. That is at most 600 estimated tokens under [the local estimator](../src/ontyra/services/recall_pack.py). This excludes rendering overhead and competing items. Replay exact rendering at both budgets before attributing a miss to lack of space.

### What transfers from the papers

**Selection.** [Set-level retrieval](https://arxiv.org/pdf/2607.05712) trains with plausible passages that form incompatible sets and tests on relatively short, annotated passages. Borrow the challenging examples first. Swap one row for a near-identical row from a different order, owner or revision within an authorised fixture. A selector must reject the mismatch even if every facet appears somewhere. [BYOKG-RAG](https://aclanthology.org/2025.emnlp-main.1417/) studies graph retrieval and identifies pruning as a limitation. Test a bounded join on existing explicit identifiers against the same candidate list before exploring extra graph neighbours. Unknown relationships should remain unknown.

**Evidence sufficiency.** [Sufficient Context](https://proceedings.iclr.cc/paper_files/paper/2025/hash/33dffa2e3d2ab74a783d1a8c292f66d9-Abstract-Conference.html) separates answerability from reader performance. [HALT](https://aclanthology.org/2026.findings-emnlp.343/) checks anticipated claims at retrieval boundaries. Annotate required facts before inspecting model answers, distinguishing missing support from unresolved conflict. Test fixed claims on closed comparisons. On questions such as “how many incidents occurred?”, two verified incidents establish a lower bound. Require a complete source range or explicit total to establish completeness. A retrieved claim that reveals a new dependency should trigger review of the original decomposition.

**Stopping.** [Stop-RAG](https://arxiv.org/abs/2510.14337) estimates the value of continuing from search trajectories. [TASR](https://arxiv.org/abs/2606.13814) combines answer stability with calibrated model scores. Repeated answers can share the same missing premise. For an offline sample covering both apparent successes and failures, checkpoint the first pack and run both stop and continue branches from it. Record newly supported answers, previously supported answers lost through displacement, and extra cost. Compare always stop, always continue and missing-facet routing on the same questions. If the reader lacks the necessary logits, label repeated-answer agreement as a stability control. Fit any confidence threshold on separate domains and evaluate the actual decision cost.

**Corrections and trust.** [Zep](https://arxiv.org/abs/2501.13956) distinguishes fact validity from when the system recorded a change. A newer report can also describe a proposal or a rumour. Test explicit supersession, intended changes and conflicting independent reports separately. [Nous](https://arxiv.org/abs/2606.22030) limits the reliability of an observation by its provenance, including through intermediaries. It assumes origin information, and its conversational comparison on three conversations tied last-write tracking. Capping repeated votes from overlapping windows is a separate Ontyra hypothesis. Cross source reliability with duplication count, retaining independent same-source events. Never let reliability override authorisation.

### First controlled comparison

Freeze the eligible candidate order on a fresh split. Keep the exact production path as a reference. In a matched experiment use the top eight after mandatory eligibility checks, with either the existing cut or a relaxed relative margin, crossed with prefix or compatible-set selection. Hold the absolute abstention gate, positive-score requirement, explicit exclusions, provenance restrictions and rendering constant. Preserve the original reason for every exclusion. The [fusion trace](../src/ontyra/services/recall_fusion.py) records survival but a false flag alone does not identify a safe override. Recompute decisions in the fixture and recheck access before any model call.

Compare admission at fixed selection first. Then measure whether joint selection offsets any extra distraction. Include the 28-case failure pattern where neither label survives, so a strategy that only extends a strong first hit cannot win by construction. If wider admission adds complete groups but loses supported answers, inspect displaced evidence and conflicts before funding more retrieval. Keep all decisions in the evaluation harness until replicated.

## Experiment order and decisions

1. **Recover the full-history evaluation.** Resolve the embedding failure, confirm all 48 histories index, and record actual reader overflow. Use a fresh label when representation changes. Keep the failed 12-case slice for diagnostics. Recheck the Kev timeout, missing shared-tool scenario and confidential-minutes fixture separately.
2. **Measure feasible headroom.** On a fresh split, count complete groups in the eligible pool, in the top eight, after the cutoff and after exact rendering at 600 and 1,200 tokens. Also compute the cheapest sufficient group using labels offline. If few groups fit, improve excerpt boundaries before ranking.
3. **Test selection with retrieval held fixed.** Cross current versus top-eight candidate admission with prefix versus facet-aware packing. This isolates the effect of allowing additional eligible records from the effect of choosing them. Retain absolute relevance and abstention safeguards. Measure the oracle-facet ceiling separately from caller-generated facets.
4. **Spend extra calls only where the candidate pool falls short.** Compare the sequential and parallel strategies on untouched histories and documents, with direct facts, abstentions, updates and revoked records as controls. Test independent domains including expense claims, incident reports and specification tables.
5. **Make the decision on paired supported answers.** Report wins, losses, uncertainty, complete groups, unsupported answers, correct abstentions, displaced evidence, median and p95 latency, model calls and tokens. Predeclare the primary comparison. Require replication on held-out domains and zero protected exposures in the lifecycle suite. If coverage rises while supported answers stay flat, investigate reader use and scoring before expanding retrieval.

## Evidence trail

Local inputs are the refresh LongMemEval agent checkpoint, the 60-case oracle review, the three document result files and the ranking log under `.benchmark-data/`. Join by question ID. Exclude designated abstentions only for the coverage table. The original scores stay frozen. The restored Zotero Desktop API supplied indexed full texts for Sufficient Context (RXUQ9V4U), Stop-RAG (M74UHCXZ), Zep (4QP96N8T), Nous (XPLASJN4), BYOKG-RAG (6AC6CM46), TASR (R2HUDBNA) and HALT (CW68GK3L). The set retrieval paper was reviewed online. Public sources are linked at the point of use.
