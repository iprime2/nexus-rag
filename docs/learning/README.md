# Learning Notes

One file per phase. Each explains the concepts that phase relies on, in plain language, with:
- **Where it shows up in NexusRAG** (links to the design or the code),
- **Interview questions** with answer sketches (AI engineering and FDE roles),
- **Try it yourself** exercises.

| Phase | Notes |
|---|---|
| 0: System design | [00-system-design-concepts.md](00-system-design-concepts.md) |
| 1: Foundation | [01-foundation-concepts.md](01-foundation-concepts.md) |
| 2: Ingestion (and H1 upload API) | [02-ingestion-concepts.md](02-ingestion-concepts.md) (written step by step) |
| 3: Embeddings (W3) | [03-embedding-concepts.md](03-embedding-concepts.md): embeddings, cosine similarity, batching, backoff with jitter, fake provider |
| 3: Vector search (W4) | [04-vector-search-concepts.md](04-vector-search-concepts.md): ANN and HNSW, Qdrant points and payloads, the tenant filter |
| 3: Cited answers (W5) | [05-cited-answers-concepts.md](05-cited-answers-concepts.md): grounded prompts, short source labels, citation checks, the evidence gate |
| 6: Evaluation (started early) | [06-evaluation-concepts.md](06-evaluation-concepts.md): revisions as metadata, baselines, Hit@5, golden set, data provenance |
| 3: Local v1 | [07-local-v1-concepts.md](07-local-v1-concepts.md): honest README, C4 diagrams, test summary |
| Admin panel | [08-admin-panel-concepts.md](08-admin-panel-concepts.md): sessions, roles, password hashes, CSRF |

**Interview questions from outside sources:** [rag-interview-questions.md](rag-interview-questions.md), answered from NexusRAG's design.

**Glossary:** [glossary.md](glossary.md) spells out every short form and project code (AC, W2, Hit@5, RRF …).

**Ownership:** [ownership.md](ownership.md) tracks who wrote each module and whether the owner can explain it. [defense-questions.md](defense-questions.md) holds the interview questions that move a module to `partly` / `yes`.
