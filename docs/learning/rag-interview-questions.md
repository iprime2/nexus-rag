# RAG interview questions (collected from outside sources)

Questions found outside the project, answered from NexusRAG's own design. Each answer says where in the project it is built, so it can be defended with code, not slogans. The questions are the source's; the answers and corrections are ours.

## Source 1: "Zero-leak enterprise AI RAG" (Instagram reel, Aagman Mehto / CareerSync, 2026-12-20, Hinglish, 75 s)

Scenario: a GenAI copilot over 10 lakh (1 million) internal PDFs, with no data leaks and no hallucinations. The reel's answers are short slogans; the "stronger answer" column is what to say in an interview.

| # | Question | The reel's answer | Stronger answer (NexusRAG) | Where we build it |
|---|---|---|---|---|
| 1 | What is the retrieval architecture? | Semantic chunking, hybrid search (BM25 + dense), cross-encoder reranker | Structure-aware token chunking first (semantic chunking costs an embedding per sentence and its gains are inconsistent; test it with the eval set). Dense search first, then hybrid with keyword search merged by RRF. A reranker only when the eval shows ranking errors that fusion doesn't fix. Every step is justified by a metric, not added by default | W2 ✅, W4, H4 (ADR-0006), reranker evidence-gated (ADR-0013) |
| 2 | An intern uses prompt injection to ask for the CEO's salary document. How does retrieval not leak it? | A pre-retrieval RBAC metadata filter inside the vector DB query | (1) The filter comes from the **authenticated identity**, added by backend code, never from the prompt or the model. (2) It is applied **inside** the search (filtered HNSW), not after it. (3) Postgres re-checks visibility when it fetches the text (defense in depth). (4) The model has no tools, so injected text can't fetch anything. NexusRAG v1 isolates **tenants**; per-user document permissions (ACL) inside one company are deferred to Phase 5 | W4 (ADR-0008), retrieval-workflow §3; ACL: ADR-0013 |
| 3 | The retriever finds the right chunks. How do you stop the LLM inventing numbers? | A groundedness verifier, strict inline citations, a "not found" fallback | Below a relevance threshold, return "insufficient evidence" **without calling the LLM**. Require a citation marker per claim, drop markers that point to no source and count them as a hallucination signal. Measure faithfulness on the eval set. A claim-by-claim verifier (a second model call) is an option when the metric shows a need, at the cost of latency and money | W5 (retrieval-workflow §10–11), EV; claim verifier: evidence-gated |
| 4 | How do you cut LLM cost and latency by 50% in production? | A Redis semantic cache for repeated questions; simple questions routed to a small distilled model | First measure where time and money go (Langfuse traces per stage). Cheap wins: cache query embeddings (exact hash), stream the answer (time to first token). A **semantic answer cache** must be keyed by tenant and permissions or it leaks answers across users, and must be invalidated when documents change. **Model routing** needs a quality check per route. The "50%" is the reel's claim, with no numbers behind it | Embedding cache: retrieval-workflow §4; semantic cache and routing: evidence-gated (Phase 4/7) |

### Corrections to the reel's answers
- "Pre-retrieval filter" alone is not enough: where the filter **comes from** matters (identity, not prompt), and a second check at hydration catches stale or deleted chunks.
- "Zero hallucinations" can't be promised; it can be measured and reduced. Say what you measure.
- The whisper transcript misheard terms: "cementic" = semantic, "RBC" = RBAC, "LLNAPI" = LLM API (checked against the on-screen text).

### Not planned yet (evidence-gated, see PROJECT_STATUS)
| Idea | When it would be worth it | Risk to handle |
|---|---|---|
| Semantic answer cache | Traces show many near-duplicate questions | Cross-tenant or cross-permission leaks; stale answers after a document changes |
| Model routing to a small model | Phase 4 comparison shows a small model matches quality on simple questions | Misrouted hard questions get worse answers; needs a per-route eval |
| Claim-level groundedness verifier | EV faithfulness shows unsupported claims that citation checks miss | Extra model call: latency and cost per query |
