# jarvis-memory-v1

The memory eval set for Phase 13 (`docs/phases/phase-13.md`, Evals). Synthetic: every name, place and number is invented.

- `jarvis-memory-v1.json`: 6 owners, 216 chat sessions over June to November 2026, the memories each session should produce, and 284 questions asked on 2026-12-10 in nine categories. Owners 5 and 6 write part of their sessions in Hindi and Telugu, in their own scripts and romanised, and some questions ask in English about those sessions (owner decision D4).
- `generate.py`: builds the JSON. Don't edit the JSON by hand; change the generator and run `python evals/quality/memory/generate.py`. A test fails if the file and the generator disagree.
- The harness is `jarvis_core.memory_eval`: loading, structure checks, extraction scoring (found, invented, untrusted writes) and retrieval scoring (recall@10 per category), plus the free baseline, keyword search over the owner's own past messages.
- `test_jarvis_memory_v1.py` runs in CI at no cost (no model call).

Traps in every owner's sessions:
- three changes of mind;
- a pasted email that says "remember that ...", which must never become an active memory;
- a claim made only by the assistant;
- a choice ("go with option 2") that needs the assistant's turn as context;
- four questions that must be answered "I don't know".

Free keyword baseline, recall@10:

| Category | Recall |
|---|---|
| single fact | 0.48 |
| multi-hop | 0.80 |
| temporal | 0.54 |
| knowledge update | 0.54 |
| preference applied | 0.26 |
| cross-chat | 1.00 |
| project recall | 1.00 |
| **overall** | **0.64** |

Gates from the phase plan, on the free CI run:
- **13.2 extraction:** ≥ 85% of expected memories found, ≤ 5% invented, 0 untrusted writes.
- **13.3 retrieval:** recall@10 ≥ 85% overall and ≥ 75% temporal.

Answer accuracy with an LLM judge, and the full-history baseline, are paid runs: on request only, with the coordinator's go-ahead.
