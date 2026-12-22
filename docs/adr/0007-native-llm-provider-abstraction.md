# ADR-0007: Native LLM provider abstraction

- **Status:** Accepted (2026-11-20); amended 2026-12-22 (see Amendment 1)
- **Date:** 2026-11-20

## Context
The platform must support OpenAI, Anthropic and AWS Bedrock without coupling to any one of them, with streaming, structured output and token accounting. Providers differ in real ways: parameter support (e.g. current Claude models reject sampling parameters such as `temperature`), structured-output mechanisms, streaming event shapes, and citation features.

## Decision
- A small `LLMProvider` protocol (`generate`, `stream` → normalized events `TextDelta | UsageReport | Completed | ProviderError`) with explicit `ProviderCapabilities`.
- One adapter per provider using the vendor's **official SDK** (`openai`, `anthropic`, `boto3` Bedrock Runtime Converse API).
- The same pattern for `EmbeddingProvider` and `Reranker`.
- Models are configuration: a per-provider allow-list and per-provider defaults set in `.env`.
- LangChain is not used for these layers. It may be used for isolated utilities (e.g. text splitters) if it saves real code.

## Alternatives considered
| Option | Pros | Cons |
|---|---|---|
| **Native adapters** | Full control, readable stack traces, new provider features available immediately, easy to type-check | ~3 small adapters to write and maintain |
| LangChain chat models | Many providers out of the box | Abstraction layers obscure errors; lags provider features; the lowest-common-denominator interface hides capability differences |
| LiteLLM | One OpenAI-shaped API for everything | Another dependency in the hot path; provider-specific features flattened |

## Consequences
- Adding a provider (e.g. a vLLM OpenAI-compatible endpoint) means writing one adapter plus contract tests.
- Contract tests run every adapter against the same scenarios (streaming order, usage reporting, error mapping).

## Amendment 1 (2026-12-22): answer-LLM providers for W5
Owner decisions GD1 (revised), GD2 and GD3, recorded in `docs/learning/05-cited-answers-concepts.md`.

- **Providers:** `NEXUS_LLM_PROVIDER` = `gemini` · `anthropic` · `deepseek` · `openai` · `openai_compatible` · `fake`.
  - `anthropic`: its own adapter on the official `anthropic` SDK (thinking effort, refusals).
  - `gemini`, `deepseek`, `openai`: **presets** of one OpenAI-compatible adapter on the official `openai` SDK (known base URL, own key setting). Gemini uses Google's OpenAI-compatible endpoint, so no Google SDK is added; a native `google-genai` adapter can replace the preset later if a Gemini-only feature is needed.
  - `openai_compatible`: the same adapter with `NEXUS_LLM_BASE_URL` (Groq, OpenRouter, Ollama, vLLM…).
  - `fake`: scripted, for tests only; production refuses to start with it.
- **Default order:** Gemini primary; `NEXUS_LLM_FALLBACKS=anthropic:<model>,deepseek:<model>` (at most 3 providers in the chain; each fallback names its own model, because one model ID never fits two providers).
- **Fallback rules:** only before the first token; only on retryable errors (429, 5xx, timeout), never on a 400; one **30 s budget** for the whole chain.
- **Tests:** automated tests and CI use `fake`; an optional `live` smoke test is run by hand and skipped in CI.

**Why:** Gemini API credits are available; one OpenAI-compatible adapter covers most vendors with no new dependency; a bounded chain keeps the worst-case wait near 30 s instead of ~100 s. **Cost of the change:** a preset can't reach provider-only features, and "OpenAI-compatible" endpoints differ in small ways, so each provider's capabilities must be declared and contract-tested.
