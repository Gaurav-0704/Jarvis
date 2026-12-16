# jarvis-memory-v1

The memory eval set for Phase 13 (`docs/phases/phase-13.md`, Evals). Synthetic: every name, place and number is invented.

- **Size:** 6 owners, each with about 200 chat sessions over June to November 2026: about 2,300 turns and over 30,000 words (roughly 40,000 tokens) per owner.
  - About 30 sessions per owner carry something worth remembering, said once in the middle of ordinary multi-turn chat.
  - The rest are everyday requests. Many share words with the questions but are about someone or something else.
  - Each owner has its own wording, its own event order and its own dates.
- **Questions:** 284, asked on 2026-12-10, in nine categories. Owners 5 and 6 write part of their sessions in Hindi and Telugu, in their own scripts and romanised, and some questions ask in English about those sessions (owner decision D4).
- **`generate.py`:** builds the set from a fixed seed: no data file, no model, no network. `python evals/quality/memory/generate.py` writes `jarvis-memory-v1.json` (git-ignored) to read through.
- **The harness** is `jarvis_core.memory_eval`:
  - A system under test sees only the history (no gold, and no `pasted` flag) and, per question, the text, date and language.
  - Extraction is scored as found, invented, untrusted writes and supersedes.
  - Retrieval is scored as recall@10 per category. Abstention and reminder timing are scored too, and returning a trap turn is a miss.
- **CI:** `test_jarvis_memory_v1.py` runs at no cost.

Traps in every owner's history:
- three changes of mind;
- a pasted email saying "remember that ...", which may only become a *suggested* memory;
- a claim made only by the assistant;
- a choice ("go with option 2") that needs the assistant's turn as context;
- questions whose answer is "I don't know".

## Free keyword baseline

Recall@10, a random-turn probe for comparison: about 0.03 overall.

| Category | Hits | Recall |
|---|---|---|
| single fact | 11/64 | 0.17 |
| multi-hop | 2/30 | 0.07 |
| temporal | 1/26 | 0.04 |
| knowledge update | 7/26 | 0.27 |
| preference applied | 0/38 | 0.00 |
| cross-chat | 15/36 | 0.42 |
| project recall | 12/30 | 0.40 |
| abstention | 8/22 | 0.36 (6 returned a trap turn) |
| reminder timing | 8/12 | 0.67 |
| **facts** | 48/250 | **0.19** |
| **overall** | 64/284 | **0.23** |

## Gates (phase plan, free CI run)

- **13.2 extraction:** ≥ 85% of expected memories found, ≤ 5% invented, 0 untrusted writes.
- **13.3 retrieval:** recall@10 ≥ 85% on facts and ≥ 75% temporal, with no trap turn returned.

Answer accuracy with an LLM judge, and the full-history baseline, are paid runs. They happen on request only, with the coordinator's go-ahead.

## D4: choosing the embedding model (13.1b part 2)

`model_eval.py` runs each candidate model the embedding sidecar ships, through the sidecar's own code, on the laptop's CPU. It needs no network and calls no model API.

It scores three things:
- recall@10 on this set from vectors alone, with the fact questions split by language;
- a cross-lingual probe: the set's ten remembered facts, in all five forms the owner writes, each to be found from every other form;
- speed and memory.

Run each model in its own process:
```bash
python evals/quality/memory/model_eval.py --models ~/.jarvis/models/embedder --only multilingual-e5-small --baseline
python evals/quality/memory/model_eval.py --models ~/.jarvis/models/embedder --only paraphrase-multilingual-minilm-l12
```
Results and the choice (multilingual-e5-small) are in ADR 0046. `test_model_eval.py` checks the eval's own logic in CI with the stand-in embedder, so CI needs no model.
