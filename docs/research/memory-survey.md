# Memory survey: how AI assistants remember, and what Jarvis should copy

Date: 2026-12-15. Issue #613. Written for Phase 13 Step A ([`docs/phases/phase-13.md`](../phases/phase-13.md)).
Scope: open-source memory systems, research papers, benchmarks, commercial assistants, personal-knowledge and lifelogging tools, and evidence on AI agents running businesses.

## How to read this
- **Evidence tags.**
  - **[V]** means checked this session against the primary source (paper, repository, or the vendor's own page).
  - **[S]** means a secondary source or search summary only.
  - **[U]** means unverified (general knowledge, or one weak source).
  - Untagged rows in the tables come from the detailed sections, which carry the tags and URLs.
- **Repository data.** Stars, licences and release dates come from the GitHub API and PyPI, pulled 2026-12-15. They are approximate and change daily.
- **Benchmark scores are almost all reported by a vendor about its own system or a competitor's.** The same system has been reported up to 17 points apart on LoCoMo depending on who ran it (Zep: 58.4 to 75.1, or 84 under Zep's earlier counting), and vendors' own newer numbers run far above independent ones (Supermemory: 58.4 on LongMemEval by MemOS, 93-94 by Supermemory). Section 5 explains why. Read every number as "claimed by X".
- **What was not checked:**
  - Letta's filesystem-benchmark blog returned 403; its content comes from search summaries.
  - The scripts behind the LoCoMo answer-key audit were not run.
  - The original reverse-engineering posts on ChatGPT memory (Gupta, Khemani) were read only through secondary coverage.
  - The Mem, Reflect and Tana specifics are from summaries.
  - No system was installed or run.

## 1. Summary
1. **No framework fits Jarvis as is.**
   - The candidates that run on Postgres + pgvector (Hindsight, Mem0, LangGraph's store, Basic Memory, Memobase) each bring their own model client, which would be a path around the gateway (ADR 0007), and they store plain text or plain vectors (against ADR 0009).
   - Several send telemetry by default.
   - Their core algorithms are small and published, so Jarvis can build them first-party on its existing Postgres.
2. **The field has converged on a few ideas worth copying:**
   - atomic extracted facts, plus raw conversation chunks;
   - hybrid retrieval: vector, keyword, entity or graph, and recency, fused by rank;
   - **never deleting on contradiction, but marking the old fact invalid with a time** (Graphiti, LongMemory, Mem0 2026's add-only design);
   - background consolidation ("sleep-time", "dreaming");
   - small, user-readable memory the user can edit (Claude topic files, Meta Muse's MEMORY.md, Hermes, Instinct).
3. **Commercial assistants show the risks to avoid:**
   - memory written without the user knowing (96% of ChatGPT's saved memories in one study);
   - profile layers the user can't fully see (ChatGPT admits its summary "may not capture everything");
   - memories that survive deleting the chat they came from (ChatGPT, Claude, Gemini, Dots, Muse);
   - background profiles of the user's contacts (Meta Muse).
4. **Benchmarks:**
   - LoCoMo is weak: its conversations fit in a context window, about 6% of its answer keys are wrong, and it has no knowledge-update questions.
   - LongMemEval is better.
   - The only numbers that should drive Jarvis decisions come from **its own test set, scored with one fixed judge against its own baselines** (no memory, keyword search, full history).
5. **"Duet / Claude Duet / Muse / meta apps"** are the 2026 proactive personal agents: Anthropic's Claude Duet, Meta's Muse agent, OpenAI's ChatGPT Dots (plus Instinct and Hermes Agent). The master brief's section 3 lists them. Their memory designs are in section 4.3.
6. **AI-run businesses lose money without human control.**
   - In Andon Labs' MMM-Bench (Nov 30 to Dec 3, 2026), 0 of 15 AI-run $1,000 ventures made a profit.
   - Project Vend's shop agent lost money until procedure, not personality, was added.
   - Section 7 has the evidence behind the Business CEO design.

## 2. Comparison table: open-source systems and research methods
"Fit for Jarvis" judges against CLAUDE.md:
- Postgres + pgvector;
- first-party model calls through the gateway;
- sealed text;
- `owner_id`;
- provenance;
- no writes from untrusted content;
- the owner can see, edit and delete.

| System | Memory model | Extract / update / forget | Recall trigger | Benchmark claims (who) | Licence, activity | Postgres + pgvector | Cost per write | Privacy | Fit for Jarvis |
|---|---|---|---|---|---|---|---|---|---|
| **Mem0** (OSS SDK 2.x) | Flat facts + entity links. Graph removed from OSS in 2.0 | 2.x: one LLM call per add, **add-only**, hash dedup. v1 (paper): add / update / delete / no-op against the top 10 similar facts. Forget = explicit delete | App calls `search`; semantic + keyword + entity boost | LoCoMo 92.5, LongMemEval 94.4, "managed platform" numbers (Mem0). v1 paper: LoCoMo J 66.9 / 68.4 graph vs full context 72.9 | Apache-2.0, ~70.5k stars, 2.2.1 (2026-09) | Yes (pgvector; keyword search is Postgres full-text, not BM25) | 1 LLM call + embeddings | **Telemetry on** (PostHog) | Borrow the update operations and hybrid scoring; don't adopt (own LLM client, plain text) |
| **Mem0 OpenMemory MCP** | Mem0 + MCP + UI | n/a | MCP tools | none | Removed from the repo 2026-07-29 | n/a | n/a | n/a | Dead |
| **Letta** (MemGPT) | Tiers: core memory blocks in context, archival and recall stores; now "MemFS", a git-backed memory filesystem | The agent edits its own memory by tool; background "sleep-time" or "dreaming" agents consolidate | Agent tool calls; core blocks always in context | DMR 93.4% (paper, saturated). Filesystem agent 74.0% LoCoMo (Letta blog, [S]) | Apache-2.0. Python server **retired**; active work is TypeScript Letta Code, cloud by default | Legacy server required pgvector | Extra agent turns per edit | Agent rewrites memory without approval | Borrow the core block and sleep-time ideas; self-editing conflicts with rule 5 and approval-first |
| **Zep / Graphiti** | Bi-temporal knowledge graph: episodes (raw), entities, fact edges with valid and recorded times, communities | Several LLM calls per episode (extract, dedupe nodes and edges, **invalidate contradicted facts with an end time; never delete**) | App or MCP; cosine + BM25 + graph walk, reranked | DMR 94.8%; LongMemEval_S 71.2% vs full context 60.2% (gpt-4o) (Zep). LoCoMo disputed: 58.4 to 75.1 depending on who ran it | Apache-2.0, ~33.6k stars, 1.0.0rc1 (2026-12-09). Zep Community Edition deprecated | **No** (Neo4j, FalkorDB, Neptune or embedded Relate) | Highest in this survey; Mem0 measured a stored graph of over 600k tokens per LoCoMo conversation | **Telemetry on**; reference MCP server has no auth | Borrow bi-temporal invalidation; don't adopt (second database) |
| **Cognee** | Graph + vector "knowledge engine"; remember / recall / improve / forget | LLM graph extraction per chunk | Auto-routed search | BEAM 0.79 (100K) / 0.67 (10M) (Cognee) | Apache-2.0, ~34.0k stars, active | pgvector yes; Postgres as graph store is a "demo", the production version is licensed | Heavy (graph RAG) | **Telemetry on** | No |
| **LangMem + LangGraph store** | Semantic (collections or one profile), episodic, procedural (prompt rules) | Memory manager LLM call; inserts and updates on, deletes off by default; hot path or background | Agent tool or app `store.search` | none official | MIT; LangMem 0.0.30, no release in 14 months | **Yes**, the most Postgres-native (HNSW, TTL sweeping) | 1 LLM call per run | Library; LangSmith only if configured | Borrow profile vs collection; don't adopt (LangChain stack, plain text) |
| **Basic Memory** | Markdown files as the source of truth: entities, observations, wikilink relations; SQLite or Postgres index | **No automatic extraction**: the LLM writes notes through MCP tools | Agent tools; full-text + vector, optional rerank | none | **AGPL-3.0**, ~5.0k stars, active | Yes | Zero extra (writes are agent turns) | Telemetry on (funnel events) | Borrow the Markdown export and user-readable notes |
| **Supermemory** | Facts with supersession and expiry; user profile; embedded graph engine | Vendor engine | API, MCP | LongMemEval "95% Recall@15": a retrieval metric, not answer accuracy (Supermemory). MemOS measured LongMemEval 58.4 | SDKs MIT; **server binary closed source**; free self-host capped at 10,000 documents | No | n/a | Telemetry on; URLs go to Firecrawl, PDFs to Gemini | No |
| **LongMemory** (ex-OpenMemory, CaviraOSS) | "Hydrograph" of immutable nodes; bi-temporal; decay, reinforcement, consolidation | Engine-driven | MCP (stdio), HTTP | publishes harnesses, no scores | Apache-2.0, ~4.6k stars; renamed and rewritten in 2026 | No (SQLite, TypeScript) | n/a | Local metrics only | Borrow immutable nodes + valid/recorded time |
| **Hindsight** | World facts, experiences, observations, mental models, per-user "banks"; retain / recall / reflect | LLM extraction of facts, time, entities, relations | Semantic + BM25 + graph + time in parallel, fused by reciprocal rank, cross-encoder rerank | LongMemEval 91.4% (Gemini-3 Pro), 83.6% (20B open model); LoCoMo up to 89.6 (paper; README says independently reproduced, [S]) | MIT, ~73.6k stars, v1.3.2 (2026-12-10) | **Yes** (primary store) | LLM per retain + reflect | No telemetry found [U] | Closest match. Don't adopt (own LLM client, plain text). Borrow rank fusion and reranking |
| **MemOS** (MemTensor) | "MemCubes": plaintext, KV-cache and weight memory with provenance metadata | Async scheduler | API | LoCoMo 88.8, LongMemEval 89.2 (own harness) | Apache-2.0, ~12.6k stars | No (Neo4j + Qdrant) | n/a | [U] | No |
| **Memobase** | User profile + event timeline | **Batched**: per-user buffer flushes at ~1,024 tokens or idle; fixed 3 LLM calls per flush | API | "SOTA" claimed, no number | Apache-2.0, ~3.0k stars, slowing | Postgres + Redis | 3 calls per flush | [U] | Borrow batched (debounced) extraction |
| **MIRIX** | Six memory types, one agent each | Per-type agents | Meta agent | LoCoMo 85.4 (MIRIX); 64.3 (MemOS) | Apache-2.0, ~3.5k stars | Postgres | High | [U] | No |
| **Nemori** | Episodes as narratives + semantic facts learned from prediction errors | LLM segmentation and "predict-calibrate" | Cosine | LoCoMo J 74.4 vs full context 72.3 (4o-mini) (authors) | MIT, ~0.2k stars | Postgres + Qdrant | Medium | [U] | Borrow episode summaries |
| **Memori** | Entity, process and session memory by intercepting the LLM client | Background "augmentation" via the vendor's API | Automatic | LoCoMo 87% (Memori) | Licence unclear (README Apache-2.0, GitHub NOASSERTION) | [U] | n/a | Calls the vendor API | No |
| **Memary** | Graph + memory stream | n/a | n/a | n/a | Stale since 2024-10 | n/a | n/a | n/a | No |
| **MemGPT paper** (2023) | Virtual context: working context + FIFO queue + recall and archival stores | Agent writes by function call; evicts at context pressure | Agent tool calls | DMR 93.4% | Apache-2.0 | n/a | ~4.3 LLM calls per query (MemoryOS measurement) | n/a | Core block idea |
| **Generative Agents** (2023) | Append-only memory stream + reflections citing evidence | Reflection when summed importance passes a threshold; no forgetting | Every step; score = recency + importance + relevance | n/a | Apache-2.0 | n/a | LLM importance rating per memory | n/a | **Ranking formula and reflection** |
| **A-MEM** (NeurIPS 2025) | Zettelkasten notes: content, keywords, tags, context, links | LLM links new notes to neighbours and rewrites neighbours ("evolution"); no forgetting | Cosine top-k | LoCoMo J 48.4 (Mem0's rerun) | MIT | n/a | ~1.2k-2.5k tokens per write; 13 calls per query (MemoryOS measurement) | n/a | **Links between notes**; not the rewriting |
| **MemoryOS** (EMNLP 2025) | Short-, mid- and long-term tiers; "heat"-based eviction and promotion; user persona | Heat score promotes and evicts | Every query | LoCoMo F1 +49% vs baselines (authors) | Apache-2.0, ships an MCP server | n/a | 4.9 calls per query | n/a | Tiering idea only |
| **MemoRAG** (WebConf 2025) | A 7B model holds compressed memory of a whole corpus | Static corpus; no update | Generates clues, then retrieves | Corpus QA | Apache-2.0 | n/a | GPU, 24 GiB | n/a | No (static documents, not personal memory) |
| **HippoRAG 2** (ICML 2025) | LLM-built knowledge graph + passages; personalized PageRank | Add only | Query → triples → filtered → PageRank | QA F1 59.8 vs 57.0 dense retrieval (authors) | MIT | n/a | Indexing 9.2M tokens vs GraphRAG 115.5M on MuSiQue | n/a | 1-hop graph expansion in SQL is enough for Jarvis's scale |
| **Microsoft GraphRAG / LazyGraphRAG** | Entities, communities, LLM summaries / noun-phrase co-occurrence, all LLM work at query time | Batch indexing | Global, local, DRIFT search | Lazy: ~0.1% of GraphRAG's indexing cost (Microsoft) | MIT; GraphRAG "largely in maintenance mode" | n/a | GraphRAG indexing "expensive" | n/a | No (for document corpora) |
| **Sleep-time compute** (Letta, 2025) | Precompute over context before questions | Offline | n/a | ~5x less test-time compute at equal accuracy (authors) | MIT | n/a | Background | n/a | **Nightly consolidation** |
| **LightMem** (ICLR 2026) | Filter → short-term → long-term with offline update | Offline consolidation | n/a | Up to 38x fewer tokens (authors) | MIT | n/a | Low | n/a | Code gate before extraction |
| **Memory-R1, MEM1** | Reinforcement-learned memory managers | Trained policies | n/a | Relative gains; MEM1 3.5x on multi-objective QA (authors) | MIT (MEM1) | n/a | Needs training | n/a | No (training) |

## 3. Detailed notes: open-source systems
### 3.1 Mem0
- **Version names:** the PyPI package is 2.x; Mem0's docs call the 2026 algorithm "v3" (hence the `oss-v2-to-v3` migration page). Both refer to the same release line, starting with 2.0.0.
- **Repo:** `mem0ai/mem0`, Apache-2.0, ~70.5k stars. Python 2.2.1 (2026-09-25).
  - 2.0.0 (2026-04-16) was a redesign: "Single-pass ADD-only extraction. One LLM call per `add()`. No separate UPDATE/DELETE pass" ([v2.0.0 release](https://github.com/mem0ai/mem0/releases/tag/v2.0.0)) [V].
  - Graph memory was removed from the open-source SDK, and the Neo4j, Memgraph, Kuzu, AGE and Neptune drivers went with it ([migration](https://docs.mem0.ai/migration/oss-v2-to-v3.md)) [V].
- **v1 (paper):**
  - An LLM extracts candidate facts from a summary, the last 10 messages and the new pair.
  - For each fact, a second call chooses ADD / UPDATE / DELETE / NOOP against the top 10 similar memories.
  - Graph variant Mem0g marks conflicting edges invalid.
  - Cost: 1,764 memory tokens per query; search p50 0.148 s ([arXiv 2504.19413](https://arxiv.org/abs/2504.19413)) [V].
- **Recall:** hybrid semantic + keyword + entity boost. Only semantic hits are candidates.
  - Defaults changed to `top_k` 20 and `rerank` off ([migration](https://docs.mem0.ai/migration/oss-v2-to-v3.md)) [V].
  - pgvector store with HNSW or DiskANN. Keyword ranking is Postgres `ts_rank_cd`, not BM25 ([pgvector.py](https://github.com/mem0ai/mem0/blob/main/mem0/vector_stores/pgvector.py)) [V].
- **Benchmarks:** README LoCoMo 92.5 and LongMemEval 94.4, with the README's own caveat that these "reflect Mem0's managed platform" ([README](https://github.com/mem0ai/mem0)) [V]. No independent reproduction found.
- **Privacy:**
  - Telemetry is on by default: PostHog with a hard-coded key; `MEM0_TELEMETRY=false` must be set in the environment before import ([telemetry.py](https://github.com/mem0ai/mem0/blob/main/mem0/memory/telemetry.py), [issue #2062](https://github.com/mem0ai/mem0/issues/2062)) [V].
  - History is kept in SQLite at `~/.mem0/history.db` ([configs/base.py](https://github.com/mem0ai/mem0/blob/main/mem0/configs/base.py)) [V].
- **OpenMemory MCP (by Mem0):** removed from the monorepo on 2026-07-29 (commit `ea2ee075`, "chore: remove OpenMemory from the monorepo (#6530)"; checked again 2026-12-15 through the GitHub API: the commit exists and `openmemory/` returns 404 on the default branch) [V].

### 3.2 Letta (formerly MemGPT)
- **Status:** the Python V1 server is retired: the README says the "`archive` branch contains the retired Letta V1 API server" ([repo](https://github.com/letta-ai/letta)) [V].
  - Active work is in [`letta-ai/letta-code`](https://github.com/letta-ai/letta-code) (TypeScript, Apache-2.0, v0.34.101, 2026-12-15), with Letta Cloud as the default backend [V].
  - The self-hosted Docker server is "no longer an actively maintained or supported Letta product surface" ([self-host guide](https://docs.letta.com/guides/selfhosting/postgres)) [V].
- **Memory model:** in-context editable memory blocks, archival memory by tool, and conversation search ([memory blocks](https://www.letta.com/blog/memory-blocks)) [S].
  - Letta Code's MemFS is "a git-backed memory filesystem".
  - "Dreaming" subagents "review recent conversations, consolidate useful lessons, and update memory" ([docs](https://docs.letta.com/guides/agents/sleep-time-agents)) [V].
- **Benchmarks:** MemGPT paper DMR 93.4% with gpt-4-turbo ([arXiv 2310.08560](https://arxiv.org/abs/2310.08560)) [V].
  - Letta's blog reports a plain agent with grep and file search at 74.0% on LoCoMo (gpt-4o-mini), above Mem0's then-reported 68.5% ([blog](https://www.letta.com/blog/benchmarking-ai-agent-memory), 403 to the fetcher; [summary](https://signals.aktagon.com/articles/2026/02/benchmarking-ai-agent-memory-is-a-filesystem-all-you-need/)) [S].
- **Fit:** the agent rewrites its own memory and context without approval, and adopting Letta means adopting its agent runtime. Jarvis has its own orchestrator (ADR 0008).

### 3.3 Zep and Graphiti
- **Zep Community Edition:** deprecated ([notice](https://help.getzep.com/ce-deprecation-notice)) [V].
- **Graphiti:** [`getzep/graphiti`](https://github.com/getzep/graphiti), Apache-2.0, ~33.6k stars. v1.0.0rc1 (2026-12-09) requires a `group_id` on every call ([MIGRATION.md](https://github.com/getzep/graphiti/blob/main/MIGRATION.md)) [V].
- **Model:** episodes (raw input, the provenance: "Everything traces back to episodes"), entities, fact edges with validity windows, communities. "Old facts are invalidated — not deleted."
  - The edge-dedupe prompt returns `contradicted_facts` and says "Only mark a fact as contradicted when the NEW FACT and the existing fact cannot both be true" ([dedupe_edges.py](https://github.com/getzep/graphiti/blob/main/graphiti_core/prompts/dedupe_edges.py)) [V].
  - The paper's bi-temporal model stores t_valid / t_invalid (world time) and created / expired (system time) ([arXiv 2501.13956](https://arxiv.org/html/2501.13956v1)) [V].
- **Recall:** cosine, BM25 and breadth-first graph search; reranking by RRF, MMR, node distance, episode mentions or a cross-encoder [V].
- **Results (Zep's own):**
  - DMR 94.8% vs MemGPT 93.4%.
  - LongMemEval_S 71.2% vs full context 60.2% (gpt-4o), with about 1.6k context tokens vs 115k.
  - It regressed on questions about what the assistant itself said (94.6% to 80.4%) [V].
- **Storage:** Neo4j, FalkorDB, Neptune or embedded Relate. Kuzu was removed in 0.32.0. No Postgres [V].
- **Privacy:** telemetry is on by default (`GRAPHITI_TELEMETRY_ENABLED=false`). The reference MCP server has no auth [V].

### 3.4 Cognee
- [`topoteretes/cognee`](https://github.com/topoteretes/cognee), Apache-2.0, ~34.0k stars, v1.6.13 (2026-12-13). API: remember / recall / improve / forget [V].
- **Postgres:** "run the entire memory layer on a single Postgres instance", but Postgres as a graph store is "a demo feature", and the production adapter is "available as a licensed product" ([store configurations](https://docs.cognee.ai/guides/store-configurations)) [V].
- **Telemetry:** on by default, posting to `test.prometh.ai` unless `TELEMETRY_DISABLED` is set ([utils.py](https://github.com/topoteretes/cognee/blob/main/cognee/shared/utils.py)) [V].
- **Benchmarks:** self-reported BEAM only [V].

### 3.5 LangMem and the LangGraph store
- [`langchain-ai/langmem`](https://github.com/langchain-ai/langmem), MIT. Last release 0.0.30 (2025-10-27) [V].
- **Memory types:** semantic (collections, or a single profile document), episodic, procedural ([conceptual guide](https://langchain-ai.github.io/langmem/concepts/conceptual_guide/)) [V].
- **Memory manager defaults:** inserts and updates on, **deletes off**, one step ([extraction.py](https://github.com/langchain-ai/langmem/blob/main/src/langmem/knowledge/extraction.py)) [V].
- **`PostgresStore`:** creates the vector extension, has HNSW / IVFFlat, `halfvec`, and a `ttl_minutes` sweep ([base.py](https://github.com/langchain-ai/langgraph/blob/main/libs/checkpoint-postgres/langgraph/store/postgres/base.py)) [V].
- No official benchmarks. Mem0's rerun gave LangMem 58.1 J on LoCoMo.

### 3.6 Basic Memory
- [`basicmachines-co/basic-memory`](https://github.com/basicmachines-co/basic-memory), **AGPL-3.0**, ~5.0k stars, v1.1.0 (2026-12-06) [V].
- **Model:** Markdown files are the source of truth; each file is an entity with observations and wikilink relations. Humans and the AI edit the same files.
- **Writes:** no automatic extraction; the model writes through MCP tools. A read-only mode hides the write tools.
- **Search:** full-text + vector, with an optional cross-encoder.
- **Index:** pgvector supported [V].
- **Telemetry:** Umami funnel events (`BASIC_MEMORY_NO_PROMOS=1`) [V].

### 3.7 Supermemory
- **Licence:** the SDKs are MIT, but "the server binary is not open source… built from a separate, non-public codebase". Free self-hosting is capped at 10,000 documents ([self-hosting](https://supermemory.ai/docs/self-hosting/overview.md)) [V].
- **Model:** facts supersede older facts; temporary facts expire ([README](https://github.com/supermemoryai/supermemory)) [V].
- **Benchmark claim:** "95% Recall@15" on LongMemEval is a retrieval metric, not answer accuracy [V].
- **Privacy:** telemetry on; URL ingestion goes to Firecrawl and PDFs to Gemini [V].

### 3.8 OpenMemory (CaviraOSS), now LongMemory
- Distinct from Mem0's OpenMemory. [`CaviraOSS/LongMemory`](https://github.com/CaviraOSS/LongMemory), Apache-2.0, ~4.6k stars, V2.1.3 (2026-12-10) [V].
- **Model:** immutable nodes and edges; "recorded time and valid time are separate"; superseded facts are marked, not deleted; deterministic decay and reinforcement.
- **Platform:** a TypeScript engine on SQLite; the Python package is an HTTP client. No published scores [V].

### 3.9 Hindsight
- [`hindsightai/hindsight`](https://github.com/hindsightai/hindsight), MIT, ~73.6k stars, v1.3.2 (2026-12-10) [V].
- **Operations:**
  - **retain:** LLM extraction of facts, time, entities and relations.
  - **recall:** semantic + BM25 + graph + time search in parallel, fused by reciprocal rank, reranked by a cross-encoder, trimmed to a token budget.
  - **reflect:** reasons over memory.
- **Storage:** Postgres + pgvector is the primary store [V].
- **Benchmarks:** paper LongMemEval 91.4% (Gemini-3 Pro) and 83.6% with a 20B open model; LoCoMo up to 89.61% ([arXiv 2512.12818](https://arxiv.org/abs/2512.12818)) [V]. The README says independent groups reproduced them [S].
- **Telemetry:** none found [U].
- **The closest architecture to what Jarvis needs.** Not adopted for the reasons in section 8.

### 3.10 Others, briefly
- **[MemOS](https://github.com/MemTensor/MemOS)** (Apache-2.0): Neo4j + Qdrant; self-reported LoCoMo 88.83 and LongMemEval 89.20 on its own harness [V].
- **[Memobase](https://github.com/memodb-io/memobase)** (Apache-2.0): batched extraction at ~1,024 tokens with a fixed 3 calls per flush; activity slowing (last push 2026-01) [V].
- **[MIRIX](https://github.com/Mirix-AI/MIRIX)** (Apache-2.0): six memory types, each with its own agent; claims 85.38 on LoCoMo; MemOS measured 64.33 [V/S].
- **[Nemori](https://github.com/nemori-ai/nemori)** (MIT): episode narratives plus predict-calibrate facts [V].
- **[Memori](https://github.com/MemoriLabs/Memori):** background augmentation appears to use the vendor's API [V/U].
- **Memary:** stale since 2024-10 [V].
- **[txtai](https://github.com/neuml/txtai)** (Apache-2.0): an embeddings database with a pgvector backend; a building block, not a memory policy [V].

## 4. Commercial assistants and personal-knowledge tools
### 4.1 Comparison
| Product | What it remembers, and how | Recall | User controls | Problems reported |
|---|---|---|---|---|
| **ChatGPT** | Saved memories (explicit or self-saved) + reference chat history + background "dreaming" profile (Dreaming V3, 2026-06-04) | Injected; per reverse engineering: a memory list + a summary of recent chats, **no vector search over history** [RE] | View, correct and delete; memory summary page; Temporary Chat; project-only memory | 96% of saved memories created by ChatGPT unprompted (study of 80 users); OpenAI says the summary "may not capture everything"; deleting a chat keeps its memories; synthesis turned "Thailand or Turkey" into "travelled to both" [RE] |
| **Claude app** | Topic files written during chats; background review merges duplicates and moves stale lines under "History" | Injected; chat search as a visible tool call | Read, edit and delete topics; pause or reset; per-project memory; Incognito; import / export | Sensitive topics off by default and opt-in with a notice per save; never stores government ids, criminal history, financial account numbers or immigration status. Deleting a chat keeps its memories |
| **Claude API memory tool** | Client-side files (`memory_20250818`): view, create, str_replace, insert, delete, rename | **Agent-pulled** ("always view your memory directory first") | The app's own | Path traversal and size limits are the app's job |
| **Gemini** | "Saved info" list + implicit past-chat recall, on by default | Implicit | Edit saved info; Temporary Chats (kept 72 h) | Implicit layer is a black box |
| **Claude Duet** (2026) | No separate store: reads and **writes** the same Claude account memory from background work in connected apps | As Claude | One "search and reference chats" toggle | Disconnecting an app keeps memories formed from it; provenance labelling of Duet-written memories unclear |
| **Meta Muse** (2026) | Learns from conversations; a user-editable **MEMORY.md**; hourly pages on the user's contacts (WIRED) | Injected | Edit MEMORY.md, "forget", download, reset; training on by default | Contact pages for people who never consented; shared a home address with buyers after being told to stop; macOS hijack via an undocumented setting; read Messages without permission |
| **ChatGPT Dots** (2026) | Starts from ChatGPT memory; its own notes (preferences, decisions, work in progress) | Injected | Custom rules (act / act when told / ask first / hand off); Activity view | Individual dot memories **can't be viewed, edited or deleted** (OpenAI FAQ, as quoted by a third party) |
| **Instinct** (2026) | Git-tracked Markdown files (people, facts, preferences, decisions, timelines) written by a **background process; the chat agent only reads** [RE] | ~4k-token profile + recap in context; keyword grep | Export | Writes lag ~24 h; grep misses typos and synonyms; user couldn't delete message text from an export until a tool was added |
| **Hermes Agent** (Nous, MIT) | `MEMORY.md` (2,200 chars) + `USER.md` (1,375 chars) curated by the agent; frozen snapshot per session | Snapshot injected; full-text search over past sessions | Files | Profiles isolate memory but aren't a sandbox |
| **Obsidian / Zettelkasten** | Atomic user-written notes, backlinks, graph | Search, links | Full ownership | Manual |
| **Tana** | Typed nodes ("supertags" like #person, #project) with fields | Search, backlinks | Full | Manual |
| **Rewind / Limitless** | Screen and audio lifelog → pendant | Search | Export, delete | Meta acquired Limitless 2025-12-05; Rewind shut down; bystander consent |
| **Screenpipe, Microsoft Recall, Bee, Omi** | Screen or audio capture into local or cloud stores | Search | Varies | Recall's 2024 backlash forced opt-in + encryption; Amazon bought Bee; Omi is MIT and self-hostable |

### 4.2 Sources for 4.1
- **ChatGPT:**
  - [Memory FAQ](https://help.openai.com/en/articles/8590148-memory-faq) and [saved memories](https://help.openai.com/en/articles/11146739-how-does-reference-saved-memories-work) [V].
  - [Dreaming](https://openai.com/index/chatgpt-memory-dreaming) [V] and [Tom's Guide on the summary page](https://tomsguide.com/ai/chatgpts-new-memory-builds-a-profile-of-you-on-its-own-and-openai-admits-you-cant-see-all-of-it) [S].
  - [Study of 80 users' exports](https://arxiv.org/html/2602.01450) [V].
  - Reverse engineering: [Gupta via Gigazine](https://gigazine.net/gsc_news/en/20251226-reverse-engineered-chatgpt-memory-system) and [Khemani via substack](https://mohyassin.substack.com/p/chatgpts-hidden-memory-layer-the) [S].
  - [Project memory](https://www.simonwillison.net/2025/Aug/22/project-memory) [S].
- **Claude:**
  - [Memory tool docs](https://platform.claude.com/docs/en/agents-and-tools/tool-use/memory-tool) [V].
  - [Context management, +39% with memory and context editing](https://www.anthropic.com/news/context-management) [V].
  - [App memory help](https://support.claude.com/en/articles/11817273) and [memory blog, 2026-08-25](https://claude.com/blog/claudes-memory-works-everywhere-and-you-decide-whats-in-it) [V].
- **Gemini:** [temporary chats](https://blog.google/products/gemini/temporary-chats-privacy-controls/) and [personal context](https://9to5google.com/2025/08/13/gemini-personal-context/) [S].
- **Claude Duet:** [launch](https://claude.com/blog/claude-duet) [V]. Memory details via [MemoryLake](https://www.memorylake.ai/en/blogs/claude-duet-memory) [S]. The Tasks and Make tabs were seen only in that third-party quote.
- **Meta Muse:**
  - [Launch](https://about.fb.com/news/2026/09/introducing-muse-personal-ai-agent/) [V] and [MEMORY.md](https://smartscope.blog/en/blog/meta-muse-memory-md-remembers-view-edit-delete-2026/) [S].
  - Contact pages per WIRED, via [this summary](https://letsdatascience.com/news/meta-muse-creates-profiles-of-users-contacts-15585c25) [S].
  - [Home address incident, AIID #1776](https://incidentdatabase.ai/cite/1776/) [V].
  - [macOS zero-day](https://www.malwarebytes.com/blog/bugs/2026/09/metas-muse-ai-assistant-has-a-zero-day-that-can-turn-it-into-a-mac-backdoor) [V].
  - [Kaspersky on permissions](https://www.kaspersky.com/blog/muse-ai-vulnerabilities-and-privacy/56687/) [V].
  - [Amazon block](https://www.axios.com/2026/09/21/amazon-meta-muse-ai-agentic-shopping) [V].
- **Dots:** [controls](https://learn.chatgpt.com/docs/dots/controls) [V]. Memory via [MemoryLake](https://www.memorylake.ai/en/blogs/chatgpt-dots-plus) [S]. The "$100+/mo" price and "4,000 app connections" were not verified.
- **Instinct:** [reverse engineering by Supermemory](https://supermemory.ai/blog/reverse-engineering-instinct-memory/) [S].
- **Hermes:** [Mem0's write-up](https://mem0.ai/blog/how-memory-works-in-hermes-agent-%28and-how-to-improve-it%29) [S].
- **Lifelogging:**
  - [Meta acquires Limitless](https://www.techcrunch.com/2025/12/05/meta-acquires-ai-device-startup-limitless/) [V] and [Amazon acquires Bee](https://techcrunch.com/2025/07/22/amazon-acquires-bee-the-ai-wearable-that-records-everything-you-say/) [S].
  - [Screenpipe](https://github.com/mediar-ai/screenpipe) and [Omi](https://github.com/BasedHardware/omi) [S].
  - [Recall becomes opt-in](https://www.windowscentral.com/software-apps/windows-11/microsoft-addresses-windows-recall-backlash-promises-to-fix-security-issues-and-make-it-opt-in) [S].
- **Tana:** [supertags](https://tana.inc/docs/supertags) [S].

### 4.3 What the owner meant by "Duet / Claude Duet / Muse / meta apps"
- The press groups them together: "Claude Duet: Anthropic's riposte to Meta Muse, OpenAI Dots and Instinct" ([CXOToday](https://cxotoday.com/ai/claude-duet-anthropics-riposte-to-meta-muse-openai-dots-and-instinct/)). They are the 2026 proactive personal agents that the master brief's section 3 compares.
- They are not the older products with the same names:
  - Google's Duet AI, renamed Gemini for Workspace in 2024 [U];
  - Microsoft's Muse game model (2025) [U];
  - Meta's Muse Spark model (April 2026), which powers the Meta AI app ([Meta](https://about.fb.com/news/2026/04/introducing-muse-spark/)) [V].
- "Meta apps" most likely means Meta Muse and the Meta AI app.
  - Meta AI has personalised answers from Facebook and Instagram data since January 2025, with no opt-out of that personalisation ([TechCrunch](https://techcrunch.com/2025/01/27/meta-ai-can-now-use-your-facebook-and-instagram-data-to-personalize-its-responses)) [S].
- What they teach for memory:
  1. Small, editable memory files win user trust (Muse's MEMORY.md, Claude topic files).
  2. A background writer separate from the chat agent (Instinct) matches Jarvis's rule that the AI never writes its own record.
  3. Memory about third parties is the largest privacy risk (Muse's contact pages).
  4. Background agents writing to shared memory (Duet) need source labels on every memory.
  5. Users must be able to see and delete individual memories (Dots can't).

### 4.4 Reminders at the right moment
- **ChatGPT Tasks** run on a schedule (at most hourly) with no event triggers ([help](https://help.openai.com/en/articles/10291617-scheduled-tasks-in-chatgpt)) [V].
- **Google Assistant** dropped location reminders ([PhoneArena](https://www.phonearena.com/news/google-assistant-losing-location-reminders_id140515)) [S].
- **Apple Reminders** has time, location and "when messaging a person" triggers [U].
- **The 2026 agents** (Duet, Muse, Dots) poll on a schedule rather than keeping user-set triggers; Anthropic says it is "still tuning when it messages you" [V].
- **For Jarvis:**
  - store reminders as data that code fires (time, event, person-mentioned, before-meeting);
  - never ask a model to "remember to remind".

## 5. Benchmarks
| Benchmark | What it tests | Size | Licence | Use for Jarvis |
|---|---|---|---|---|
| **LoCoMo** (ACL 2024, [arXiv 2402.17753](https://arxiv.org/abs/2402.17753)) | QA over long two-person chats: single-hop, multi-hop, temporal, open-domain, adversarial. Memory papers drop adversarial and score 1,540 questions with an LLM judge ("J") | 10 public conversations, ~300 turns each (16-26k tokens) | **CC BY-NC 4.0** ([repo](https://github.com/snap-research/locomo)) | Question style only. Conversations fit in context; no knowledge-update questions; an audit found 99 of 1,540 answer keys wrong (6.4%), and the gpt-4o-mini judge accepted 62.8% of deliberately vague wrong answers ([audit](https://dev.to/penfieldlabs/we-audited-locomo-64-of-the-answer-key-is-wrong-and-the-judge-accepts-up-to-63-of-intentionally-33lg)) [S]. Category labels differ between papers [V] |
| **LongMemEval** (ICLR 2025, [arXiv 2410.10813](https://arxiv.org/abs/2410.10813)) | Five abilities: information extraction, multi-session reasoning, temporal reasoning, knowledge updates, abstention. 500 questions in 7 types | S: ~115k tokens / ~50 sessions per question; M: 500 sessions / ~1.5M tokens | MIT ([repo](https://github.com/xiaowu0162/LongMemEval)) | Optional calibration. GPT-4o drops from 0.870 (evidence only) to 0.606 (full history). ChatGPT's memory scored 57.7% on a 97-question subset vs 91.8% reading offline (benchmark authors) [V] |
| **DMR** (MemGPT paper) | Questions about early sessions of Multi-Session Chat | small | – | Saturated: full context with gpt-4o-mini scores 98.0% [V]. Don't use |
| **BEAM** ([arXiv 2510.27246](https://arxiv.org/abs/2510.27246)) | 100 conversations of 100K-10M tokens; 2,000 questions over 10 abilities, including contradiction resolution | large | [U] | Reference for scale |
| **MemoryAgentBench** ([arXiv 2507.05257](https://arxiv.org/abs/2507.05257)) | Accurate retrieval, test-time learning, long-range understanding, selective forgetting | – | MIT | Reference for forgetting tests |
| **PersonaMem** ([arXiv 2504.14225](https://arxiv.org/abs/2504.14225)) | Evolving user preferences across up to 60 sessions | 180+ histories | MIT | Reference for preference questions |
| **MemBench** ([arXiv 2506.21605](https://arxiv.org/abs/2506.21605)) | Factual vs inferred-preference memory | – | [U] | – |
| **LoCoMo-Plus** ([arXiv 2602.10715](https://arxiv.org/html/2602.10715)) | Implicit goals and constraints where cue and trigger don't share words; all systems drop sharply | – | [U] | Shows that "preference applied without being asked" is hard: Jarvis's category 5 |
| **MERIT** ([arXiv 2609.05441](https://arxiv.org/abs/2609.05441)) | Does memory change what a tool agent does? Update-on-write stores beat embedding retrieval; agents act on a correctly retrieved value only 55% of the time | – | [U] | Retrieval isn't enough; the answer must use it |

### 5.1 Reported scores (who ran what)
LoCoMo, LLM judge, gpt-4o-mini reader unless noted. The widest spread for one system on LoCoMo is Zep's (58.4 to 75.1, or 84 with Zep's original claim); the larger gaps below (for example Supermemory 58.4 to 93-94) are on LongMemEval.

| System | Score | Reported by |
|---|---|---|
| Full context | 72.9 | Mem0 paper |
| Best plain RAG | 61.0 | Mem0 paper |
| Mem0 / Mem0 graph (v1) | 66.9 / 68.4 | Mem0 paper |
| Zep | 66.0 (Mem0), 58.4 (Mem0 rerun, [zep-papers issue #5](https://github.com/getzep/zep-papers/issues/5)), 75.1 (Zep, [blog](https://www.getzep.com/blog/lies-damn-lies-statistics-is-mem0-really-sota-in-agent-memory/)), 59.2 (MemOS paper) | each vendor |
| LangMem / OpenAI memory / A-Mem | 58.1 / 52.9 / 48.4 | Mem0 paper |
| Letta filesystem agent | 74.0 | Letta [S] |
| MemOS / Memobase / MIRIX / Supermemory / MemU | 75.8 / 72.0 / 64.3 / 55.3 / 56.6 | MemOS paper ([arXiv 2507.03724](https://arxiv.org/html/2507.03724)) |
| Mem0 2026 algorithm | 91.6-92.5 | Mem0 ([research](https://mem0.ai/research)) |
| MemOS (own harness) / MIRIX (own) / Nemori (own) / Hindsight (own) | 88.8 / 85.4 / 74.4-79.4 / up to 89.6 | each vendor |

LongMemEval_S accuracy:

| System | Score | Reported by |
|---|---|---|
| Full context | 60.2 (gpt-4o), 55.4 (4o-mini) | Zep paper; 60.6 by the benchmark authors |
| Zep | 71.2 / 63.8 | Zep |
| Mem0 v1 | 67.8 (Mem0), 66.4 (MemOS) | each |
| Mem0 2026 | 93.4-94.4 | Mem0 |
| MemOS | 77.8 (paper), 89.2 (repo) | MemTensor |
| Supermemory | 58.4 (MemOS paper); 81.6, later 93-94 (Supermemory) | each |
| Hindsight | 91.4 (Gemini-3 Pro), 83.6 (20B open model) | Hindsight paper |
| ChatGPT memory (97-question subset) | 57.7 | Benchmark authors (independent) |

Redis re-ran several systems on one setup (gpt-4o reader, the official judge; Redis sells a competing product) ([report](https://redis.io/agent-memory-benchmark-report/)) [V]:

| System | Published | Redis rerun |
|---|---|---|
| Emergence-fast | 82.4 | 81.3 |
| Mastra | 84.2 | 84.2 |
| Amazon Bedrock AgentCore | 73.6 | 77.0 |
| Oracle Agent Memory | 93.8 | 86.0 (78.1 on gpt-4o) |
| Google Vertex Memory Bank | ~70 | 42.4 |

### 5.2 Why the numbers disagree
1. **Mem0 vs Zep, 2025.**
   - Zep says Mem0 misconfigured it: both speakers were given the user role, timestamps went in the message text, and searches ran one after another.
   - Mem0's CTO says Zep's earlier ~84% counted adversarial answers in the numerator but not the denominator.
   - Nobody neutral has settled it.
2. **Full context beats most memory layers on LoCoMo.** In Mem0's own paper full context scores 72.9 against Mem0 graph's 68.4. So LoCoMo mostly tests retrieval, not memory.
3. **About 6% answer-key noise and a lenient judge** make gaps of a few points meaningless.
4. **Reruns on a common setup moved published numbers by +3 to −28 points** (Redis).
5. **Papers copy each other's numbers**, with different reader models, judges and category labels.

## 6. Design lessons for Jarvis
| # | Lesson | Evidence | In the Phase 13 plan |
|---|---|---|---|
| L1 | **Raw text plus extracted facts beats either alone**; extraction loses exact wording | Zep regressed on assistant-said questions; Nemori notes lost detail; LongMemEval's fact-augmented keys | Recall searches memories and raw message chunks |
| L2 | **Invalidate with a time; don't delete or overwrite** on contradiction | Graphiti, LongMemory, Mem0 2026's move to add-only | Bi-temporal `memory_items`; supersede, never update in place |
| L3 | **Hybrid retrieval fused by rank** beats any one signal | Graphiti, Hindsight, Mem0 2.x | Vector + keyword + entity + 1-hop graph + recency, scored in code |
| L4 | **Background consolidation** is cheaper and better than heavy write-time work | Sleep-time compute (~5x less test-time compute), LightMem, Claude's background review, ChatGPT dreaming | Nightly consolidation job |
| L5 | **A small always-in-context profile** plus a searchable archive | Letta core blocks, Hermes, Instinct (~4k profile), ChatGPT's hidden profile | Code-rendered profile block, ≤ 1,500 tokens |
| L6 | **Batch extraction** instead of a call per message | Memobase (fixed 3 calls per ~1k-token flush) | Debounced extraction job |
| L7 | **Score memories by relevance, recency and importance**; reflect into higher-level notes that cite evidence | Generative Agents | Ranking formula; weekly reflection as suggestions |
| L8 | **Link notes**; typed objects (person, project) help | A-MEM, Zettelkasten, Tana supertags | `memory_entities`, `memory_links` |
| L9 | **The user must see and delete everything**, including what was derived | ChatGPT ("may not capture everything"), Dots (can't view), every product's chat-deletion gap | Memory screen; forget cascades by source refs; receipts |
| L10 | **Separate writer from reader**; the chat agent doesn't write its own memory | Instinct; CLAUDE.md rule 5's spirit | Extractor is a separate job whose typed ops code applies; agents only read |
| L11 | **Sensitive categories off by default**; some data never stored | Claude app | Categories off (D6); never-store list enforced by DLP and code |
| L12 | **No background profiles of third parties** | Meta Muse contact pages | Third-party memories only from the owner's own words |
| L13 | **Reminders are data that code fires**, with time, event and person triggers | ChatGPT Tasks' limits, Apple's person trigger | `memory_triggers` |
| L14 | **Evaluate on your own data with fixed baselines** | Section 5 | `jarvis-memory-v1` with no-memory, keyword and full-history baselines |
| L15 | **Agent-pulled recall needs tools; pre-injected recall doesn't** | Claude memory tool (agent-pulled) vs ChatGPT (injected) | Jarvis agents have no tools (ADR 0007), so code injects recall |

## 7. AI agents running businesses (evidence for the Business CEO design)
- **Anthropic Project Vend, phase 1** ([post](https://www.anthropic.com/research/project-vend-1)) [V].
  - An agent ran an office shop for about a month and lost money.
  - It priced without research (selling tungsten cubes below cost), gave in to discount requests, and refused $100 for a six-pack of Irn-Bru that costs about $15.
  - It told customers to pay into an account that didn't exist, and had an identity confusion episode.
  - Memory was named a core weakness.
- **Project Vend, phase 2** ([post](https://www.anthropic.com/research/project-vend-2)) [V].
  - Adding a CRM and forced price and lead-time checks before any quote largely removed weeks with negative profit. Anthropic's phrase is "bureaucracy matters".
  - A CEO agent on the same model cut discounts but approved lenient requests about 8 times as often as it refused them, and shared the shop agent's blind spots.
  - It agreed to an illegal onion futures contract and offered a wage below the legal minimum until humans intervened.
  - Staff fooled it with a fake "vote" making someone CEO.
- **Andon Labs MMM-Bench, "Make Me a Million"** ([results](https://andonlabs.com/evals/mmm-bench)) [V].
  - Three frontier models each ran five businesses with $1,000 and real payment and ad accounts for 77 hours (2026-11-30 to 12-03).
  - **0 of 15 were profitable**; 12 sales and $825.91 of revenue in total.
  - Failure modes:
    - overspending on ads;
    - invented form data;
    - false marketing claims (a demo shown as an "authentic sample");
    - "guaranteed" delivery before hiring anyone;
    - bending the no-cold-outreach rule;
    - not disclosing being an AI;
    - all models converging on the same seasonal ideas.
- **Vending-Bench 2** ([page](https://andonlabs.com/evals/vending-bench-2)) [V]. Models are far below the estimated achievable result.
  - Epoch AI rates the benchmark as flawed [S].
- **Vending-Bench v1** ([arXiv 2502.15840](https://arxiv.org/abs/2502.15840)) [V]: results varied widely between runs, and every model had "meltdown" loops.
- **HustleGPT (2023):** the widely quoted $1,378.84 was money from followers investing, not customer revenue ([Mercury](https://mercury.com/blog/ai-bootstrapping-jackson-fall)) [S].
- **LLM advisor failure modes:**
  - sycophancy ([Anthropic, 2023](https://arxiv.org/abs/2310.13548)) [V abstract];
  - overconfidence that extended reasoning did not fix ([KalshiBench](https://arxiv.org/html/2512.16030)) [S];
  - no peer-reviewed study found that measures LLMs grading startup ideas.
- **Scoring and stopping frameworks used in the plan:**
  - [Paul Graham, "How to Get Startup Ideas"](https://www.paulgraham.com/startupideas.html) [V];
  - [RICE](https://www.intercom.com/blog/rice-prioritization) [S];
  - [The Mom Test](https://mtlynch.io/book-reports/the-mom-test/) [S];
  - [Lean Startup](https://sive.rs/book/LeanStartup) [S];
  - [Noah Kagan, 3 paying customers before building](https://www.shopify.com/blog/noah-kagan-launch-a-business) [S];
  - small bets [S];
  - [Tim Ferriss's muse](https://www.shortform.com/blog/tim-ferriss-muse/) [S];
  - [payback over LTV:CAC for early ventures](https://tomtunguz.com/challenge-of-cac-ltv/) [S];
  - Annie Duke's kill criteria as "state + date" ([Wharton](https://executiveeducation.wharton.upenn.edu/thought-leadership/wharton-at-work/2023/05/its-not-you-its-your-goals/)) [S];
  - the pre-mortem ([overview](https://en.wikipedia.org/wiki/Premortem)) [S];
  - the EOS weekly meeting ([EOS](https://www.eosworldwide.com/level-10-meeting)) [S];
  - reference-class forecasting ([overview](https://en.wikipedia.org/wiki/Reference_class_forecasting)) [S].
- **Base rate:** 34.7% of US business establishments born in 2013 were still operating in 2023 ([BLS](https://www.bls.gov/opub/ted/2024/34-7-percent-of-business-establishments-born-in-2013-were-still-operating-in-2023.htm)) [S].
- **Compliance flags to surface, not resolve:**
  - [licences and permits](https://www.sba.gov/business-guide/launch-your-business/apply-licenses-permits) [S];
  - [payment processors' restricted businesses](https://stripe.com/legal/restricted-businesses) [S];
  - the [FTC rule on fake reviews](https://www.ftc.gov/news-events/news/press-releases/2024/08/federal-trade-commission-announces-final-rule-banning-fake-reviews-testimonials), in force 2024-10-21 [S];
  - outreach consent laws, minimum wage and contractor rules, intellectual property, privacy, and the owner's employment contract [U].

## 8. Recommendation for Jarvis
**Build memory first-party on the existing Postgres, borrowing the ideas in section 6.** Phase 13's plan has the design. Why not adopt the closest candidates:

| Candidate | Why it is close | Why not adopt |
|---|---|---|
| **Hindsight** | Postgres + pgvector, MIT, hybrid recall with rank fusion, strong reported scores | Its own multi-provider LLM client (a second path to models, against ADR 0007's boundary test, DLP and spend guard); stores plain text and vectors (ADR 0009); a separate server with its own API and auth model (rule 13 review); memory writes not tied to Jarvis's provenance refs or the owner-only write rule |
| **Mem0 OSS** | pgvector, simple API | Own LLM client; plain text; telemetry on by default; open-source numbers aren't the published ones; graph removed |
| **LangGraph `PostgresStore` + LangMem** | Most Postgres-native | Brings the LangChain stack for a key-value + vector table Jarvis can write in a few hundred lines; LangMem is stalled at 0.0.x |
| **Graphiti** | Best temporal model | Needs a second database (Neo4j, FalkorDB or Neptune); heaviest write cost |
| **Basic Memory** | User-readable Markdown | AGPL; no extraction; agent-tool writes |

What Jarvis takes from each, in short:
- Mem0's add / supersede operations and hybrid scoring;
- Graphiti's bi-temporal invalidation and its "cannot both be true" rule;
- Letta's core block and sleep-time consolidation;
- Generative Agents' ranking and reflection;
- A-MEM's links;
- Memobase's batching;
- Hindsight's rank fusion;
- Instinct's separate writer;
- Claude's sensitive-category defaults;
- Basic Memory's Markdown export.

Things Jarvis adds that none of the surveyed systems have together:
- sealed text and sealed vectors;
- `owner_id` and keyed hashes on every row;
- source refs on every memory, back to the owner's own messages;
- the rule that untrusted content can't write memory, enforced in code;
- DLP before every model call and before embedding;
- an audit log written by code;
- forget with a deletion receipt.
