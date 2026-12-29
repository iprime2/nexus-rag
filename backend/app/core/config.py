"""Typed application configuration.

All configuration comes from environment variables prefixed with ``NEXUS_``
(optionally loaded from a local ``.env`` file). Pydantic validates the values
and converts them to the declared types **once, at startup**. A bad value
therefore stops the process immediately with a clear error, instead of failing
later in the middle of a request.

Settings are added group by group, when the feature that needs them is built
(Postgres in step 1.5, Redis/Qdrant/S3 in 1.6, …). Secrets use
``pydantic.SecretStr``, which prints as ``'**********'`` in logs, reprs and
error messages; the real value comes only from ``.get_secret_value()``.
"""

from datetime import timedelta
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Literal, Self

from pydantic import AnyHttpUrl, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL

from app.generation.models import AssemblySettings
from app.ingestion.chunking.models import MIN_CHUNK_SIZE, ChunkingSettings
from app.ingestion.embedding.models import PROVIDER_MAX_INPUTS, EmbeddingSettings
from app.ingestion.failures import JobSettings, RetryPolicy
from app.llm.models import ThinkingLevel
from app.vectorstore.models import VectorStoreSettings

# Next to docker-compose.yml, one level above backend/, wherever a command is started from.
# In the image there is no such file: Compose passes the values as environment variables.
ENV_FILE = Path(__file__).resolve().parents[3] / ".env"

LlmProvider = Literal["gemini", "anthropic", "openai", "deepseek", "openai_compatible", "fake"]
FALLBACK_PROVIDERS = frozenset({"gemini", "anthropic", "openai", "deepseek"})
MAX_FALLBACKS = 2  # GD3: a chain of at most three providers
# The setting that holds each provider's key (openai_compatible's is optional).
LLM_KEY_SETTINGS = {
    "gemini": "gemini_api_key",
    "anthropic": "anthropic_api_key",
    "openai": "openai_api_key",
    "deepseek": "deepseek_api_key",
}


def _parse_fallbacks(raw: str) -> list[tuple[str, str | None]]:
    """``"anthropic:claude-opus-5-6,deepseek:deepseek-chat"`` → pairs, validated."""
    pairs: list[tuple[str, str | None]] = []
    for entry in filter(None, (part.strip() for part in raw.split(","))):
        provider, _, model = entry.partition(":")
        if not model:
            raise ValueError(f"NEXUS_LLM_FALLBACKS entry {entry!r} must be provider:model")
        if provider not in FALLBACK_PROVIDERS:
            raise ValueError(
                f"{provider!r} can't be a fallback provider;"
                f" use one of {sorted(FALLBACK_PROVIDERS)}"
            )
        pairs.append((provider, model))
    if len(pairs) > MAX_FALLBACKS:
        raise ValueError(f"NEXUS_LLM_FALLBACKS allows at most {MAX_FALLBACKS} entries")
    return pairs


class Environment(StrEnum):
    LOCAL = "local"
    TEST = "test"
    STAGING = "staging"
    PRODUCTION = "production"


class Settings(BaseSettings):
    """Process-wide configuration, read from ``NEXUS_*`` environment variables."""

    model_config = SettingsConfigDict(
        env_prefix="NEXUS_",
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        # Fail on unknown NEXUS_* keys in .env: a typo like NEXUS_DEUBG is an error, not ignored.
        extra="forbid",
        # Settings never change after startup.
        frozen=True,
        # `NEXUS_REDIS_PASSWORD=` (empty) means "not set" (None), not an empty password.
        env_ignore_empty=True,
    )

    environment: Environment = Environment.LOCAL
    debug: bool = False
    docs_enabled: bool = True

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    # "json": one JSON object per line, for machines (Docker, CloudWatch, Loki).
    # "console": coloured, human-readable lines, for local development.
    log_format: Literal["json", "console"] = "json"

    # PostgreSQL. Separate fields instead of one URL: the password can be
    # injected on its own (e.g. from AWS Secrets Manager), and it stays a
    # SecretStr so it never appears in logs or error messages.
    postgres_host: str = "localhost"
    postgres_port: int = Field(default=5432, ge=1, le=65535)
    postgres_db: str = "nexus"
    postgres_user: str = "nexus"
    postgres_password: SecretStr  # required: no default, so a missing password fails at startup
    # Connections kept open per process, plus temporary extras under load.
    # Small on purpose: total = processes x (pool + overflow) must stay under
    # Postgres max_connections (see docs/database-design.md §6).
    db_pool_size: int = Field(default=5, ge=1, le=50)
    db_max_overflow: int = Field(default=5, ge=0, le=50)
    db_pool_timeout_seconds: float = Field(default=10.0, gt=0)

    # Redis (Celery broker from Phase 2; rate limits and caches later).
    redis_host: str = "localhost"
    redis_port: int = Field(default=6379, ge=1, le=65535)
    redis_db: int = Field(default=0, ge=0)
    redis_password: SecretStr | None = None  # none locally; managed Redis uses one

    # Qdrant (vector store).
    qdrant_url: AnyHttpUrl = AnyHttpUrl("http://localhost:6333")
    qdrant_api_key: SecretStr | None = None
    # W4 (VD3): reads and writes use the alias <prefix>; it points at the
    # collection <prefix>__<embedding_model>__v<version> (ADR-0003). Bump the
    # version to re-embed into a new collection, then switch the alias. Tests
    # use their own prefix so they never touch a developer's data.
    qdrant_collection_prefix: str = Field(default="chunks", pattern=r"^[a-z][a-z0-9_]{0,40}$")
    qdrant_collection_version: int = Field(default=1, ge=1)
    qdrant_timeout_seconds: int = Field(default=5, ge=1, le=60)

    # S3-compatible object storage. Leave the endpoint and keys unset on AWS:
    # boto3 then talks to real S3 and takes credentials from the IAM role.
    s3_endpoint_url: AnyHttpUrl | None = None
    s3_region: str = "us-east-1"
    s3_bucket: str = "nexus-documents"
    s3_access_key_id: SecretStr | None = None
    s3_secret_access_key: SecretStr | None = None

    # Each dependency check in /health/ready must answer within this time.
    readiness_timeout_seconds: float = Field(default=2.0, gt=0, le=30)

    # Chunking (W2, docs/specs/w2-chunker.md). Sizes are in tokens of the
    # embedding model's tokenizer; cl100k_base belongs to text-embedding-3-small.
    # The model rejects inputs over 8,191 tokens, so chunks stay far below that.
    chunk_size: int = Field(default=500, ge=MIN_CHUNK_SIZE, le=8000)
    chunk_overlap: int = Field(default=50, ge=0)
    tokenizer_encoding: str = "cl100k_base"

    # Uploads (H1, docs/learning/02-ingestion-concepts.md → "Hardening H1").
    # 50 MiB per file (requirement A-5). The deadline covers receiving the
    # body only, so a client trickling bytes (slowloris) can't hold a
    # connection for ever; parsing has its own timeout below.
    max_upload_bytes: int = Field(default=50 * 1024 * 1024, ge=1)
    upload_deadline_seconds: float = Field(default=120.0, gt=0)
    upload_tmp_dir: Path | None = None  # None: the system temp directory
    # Each file is parsed in a child process that is killed at the timeout
    # and capped in memory (decision U6). Worst case per extract worker:
    # max_concurrent_extractions x extraction_memory_mb.
    extraction_timeout_seconds: float = Field(default=60.0, gt=0)
    extraction_memory_mb: int = Field(default=1024, ge=256)
    max_concurrent_extractions: int = Field(default=2, ge=1, le=32)

    # Background jobs (H2, docs/specs/h2-background-workers.md). A worker's lease
    # outlasts several missed heartbeats; one stage may take the limit at most.
    job_lease_seconds: float = Field(default=300.0, gt=0)
    job_heartbeat_seconds: float = Field(default=60.0, gt=0)
    job_stage_limit_seconds: float = Field(default=900.0, gt=0)
    # Waits between tries (full jitter), and how long an outage may last.
    job_retry_base_seconds: float = Field(default=30.0, gt=0)
    job_retry_cap_seconds: float = Field(default=1800.0, gt=0)
    job_outage_limit_seconds: float = Field(default=21_600.0, gt=0)
    # The sweeper (H2 rule 14): how often it looks, and when a job counts as forgotten.
    job_sweep_interval_seconds: float = Field(default=60.0, gt=0)
    job_unsent_after_seconds: float = Field(default=30.0, gt=0)
    job_unclaimed_after_seconds: float = Field(default=900.0, gt=0)
    # A tenant with this many unfinished jobs gets 429 for new files (H2 rule 6).
    max_unfinished_jobs_per_tenant: int = Field(default=5_000, ge=1)
    # Queues are named <prefix>.extract and <prefix>.embed. Tests use their own.
    job_queue_prefix: str = Field(default="ingest", pattern=r"^[a-z][a-z0-9-]{0,40}$")
    # Files one embed worker handles at once. Mostly waiting for the provider; more
    # workers don't help once the provider's rate limit is reached.
    max_concurrent_embeddings: int = Field(default=4, ge=1, le=64)

    # Embedding (W3, docs/specs/w3-embedding-batcher.md). Batches hold at most
    # this many chunks AND tokens (V2); temporary provider failures are retried
    # with full-jitter backoff (V3). Only our code retries: the SDK's own
    # retries are switched off (V1).
    embedding_model: str = "text-embedding-3-small"  # requirement A-11
    embedding_dimensions: int = Field(default=1536, ge=1)
    embedding_batch_max_items: int = Field(default=256, ge=1, le=PROVIDER_MAX_INPUTS)
    embedding_batch_max_tokens: int = Field(default=50_000, ge=1)
    embedding_max_attempts: int = Field(default=5, ge=1, le=10)
    embedding_backoff_base_seconds: float = Field(default=1.0, gt=0)
    embedding_backoff_cap_seconds: float = Field(default=16.0, gt=0)
    embedding_request_timeout_seconds: float = Field(default=30.0, gt=0)
    openai_api_key: SecretStr | None = None  # only needed for real embedding calls
    # VD7 (W4): "fake" gives deterministic vectors with no network or key, for
    # local stacks and CI. Production refuses it (see the validator below).
    embedding_provider: Literal["openai", "fake"] = "openai"

    @property
    def database_url(self) -> URL:
        """SQLAlchemy URL for the async psycopg driver.

        A ``URL`` object (not a string): its ``repr``/``str`` mask the password.
        """
        return URL.create(
            drivername="postgresql+psycopg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )

    @property
    def jobs(self) -> JobSettings:
        return JobSettings(
            lease_seconds=self.job_lease_seconds,
            heartbeat_seconds=self.job_heartbeat_seconds,
            stage_limit_seconds=self.job_stage_limit_seconds,
            retry=RetryPolicy(
                base=timedelta(seconds=self.job_retry_base_seconds),
                cap=timedelta(seconds=self.job_retry_cap_seconds),
                outage_limit=timedelta(seconds=self.job_outage_limit_seconds),
            ),
        )

    @property
    def embedding(self) -> EmbeddingSettings:
        return EmbeddingSettings(
            model=self.embedding_model,
            dimensions=self.embedding_dimensions,
            batch_max_items=self.embedding_batch_max_items,
            batch_max_tokens=self.embedding_batch_max_tokens,
            max_attempts=self.embedding_max_attempts,
            backoff_base_seconds=self.embedding_backoff_base_seconds,
            backoff_cap_seconds=self.embedding_backoff_cap_seconds,
            request_timeout_seconds=self.embedding_request_timeout_seconds,
        )

    @property
    def vector_store(self) -> VectorStoreSettings:
        return VectorStoreSettings(
            alias=self.qdrant_collection_prefix,
            collection=(
                f"{self.qdrant_collection_prefix}__{self.embedding_model}"
                f"__v{self.qdrant_collection_version}"
            ),
            dimensions=self.embedding_dimensions,
            timeout_seconds=self.qdrant_timeout_seconds,
        )

    # Cited answers (W5, docs/specs/w5-cited-answers.md §2). The budget counts
    # tokens of passage text; τ is a cosine similarity, calibrated later by EV.
    context_token_budget: int = Field(default=6000, ge=1)
    evidence_threshold: float = Field(default=0.30, ge=0.0, le=1.0)

    # The answer model (W5 decisions GD1-GD3, ADR-0007 Amendment 1). Gemini
    # first; fallbacks as "provider:model" pairs, at most two, tried in order
    # and only before the first token. The model is required unless "fake".
    llm_provider: LlmProvider = "gemini"
    llm_model: str | None = None
    llm_fallbacks: str = ""  # e.g. "anthropic:claude-opus-5-6,deepseek:deepseek-chat"
    llm_base_url: str | None = None  # only for openai_compatible (Ollama, vLLM, …)
    # A ceiling, not a target. Hidden thinking counts towards it (R6: up to 1,250
    # tokens measured for one short answer), so it is well above an answer's length.
    llm_max_output_tokens: int = Field(default=4096, ge=1, le=32_000)
    # How much the primary model thinks before it answers; None: its own default.
    llm_thinking_level: ThinkingLevel | None = None
    # Secrets. Each is needed only if its provider is in the chain.
    gemini_api_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None
    deepseek_api_key: SecretStr | None = None
    llm_api_key: SecretStr | None = None  # openai_compatible; local servers need none
    # CA2: connect 5 s; first token 20 s per provider within one 30 s budget
    # for the whole chain; 120 s for the whole answer.
    llm_connect_timeout_seconds: float = Field(default=5.0, gt=0)
    llm_first_token_timeout_seconds: float = Field(default=20.0, gt=0)
    llm_fallback_budget_seconds: float = Field(default=30.0, gt=0)
    llm_total_timeout_seconds: float = Field(default=120.0, gt=0)

    # Langfuse tracing (GD4, GD4a). Off unless enabled. Captured text (questions,
    # prompts, answers) leaves our systems, so it is a separate opt-in.
    # The base URL decides the data region: cloud.langfuse.com is the EU.
    langfuse_enabled: bool = False
    langfuse_capture_text: bool = False
    langfuse_base_url: str = "https://cloud.langfuse.com"
    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = None

    @property
    def llm_chain(self) -> list[tuple[str, str | None]]:
        """(provider, model) in call order: the primary, then the fallbacks."""
        return [(self.llm_provider, self.llm_model), *_parse_fallbacks(self.llm_fallbacks)]

    @property
    def fake_parts(self) -> tuple[str, ...]:
        """Stand-ins in use (local and CI only): answers made with them mean nothing."""
        parts = {
            "fake_embeddings": self.embedding_provider == "fake",
            "fake_llm": self.llm_provider == "fake",  # a fallback can't be fake
        }
        return tuple(name for name, fake in parts.items() if fake)

    @property
    def assembly(self) -> AssemblySettings:
        return AssemblySettings(
            context_token_budget=self.context_token_budget,
            evidence_threshold=self.evidence_threshold,
        )

    @property
    def chunking(self) -> ChunkingSettings:
        return ChunkingSettings(chunk_size=self.chunk_size, chunk_overlap=self.chunk_overlap)

    @model_validator(mode="after")
    def _a_batch_fits_the_largest_chunk(self) -> Self:
        # Q14: a chunk larger than any batch would fit nowhere. Refuse to start.
        if self.embedding_batch_max_tokens < self.chunk_size:
            raise ValueError("NEXUS_EMBEDDING_BATCH_MAX_TOKENS must be at least NEXUS_CHUNK_SIZE")
        return self

    @model_validator(mode="after")
    def _a_lease_survives_a_missed_heartbeat(self) -> Self:
        if self.job_heartbeat_seconds * 2 > self.job_lease_seconds:
            raise ValueError(
                "NEXUS_JOB_HEARTBEAT_SECONDS must be at most half of NEXUS_JOB_LEASE_SECONDS"
            )
        return self

    @model_validator(mode="after")
    def _the_best_passage_always_fits(self) -> Self:
        # W5 spec A5: passages are never cut, so a budget below one chunk could fit nothing.
        if self.context_token_budget < self.chunk_size:
            raise ValueError("NEXUS_CONTEXT_TOKEN_BUDGET must be at least NEXUS_CHUNK_SIZE")
        return self

    @model_validator(mode="after")
    def _overlap_is_smaller_than_chunk(self) -> Self:
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError("NEXUS_CHUNK_OVERLAP must be smaller than NEXUS_CHUNK_SIZE")
        return self

    @model_validator(mode="after")
    def _forbid_unsafe_production_flags(self) -> Self:
        # A cross-field rule: each field is valid on its own, but this combination isn't.
        if self.environment is Environment.PRODUCTION and self.debug:
            raise ValueError("NEXUS_DEBUG must be false when NEXUS_ENVIRONMENT=production")
        return self

    @model_validator(mode="after")
    def _production_embeds_for_real(self) -> Self:
        # VD7: fake vectors would make search silently useless, and a missing key
        # would only show up at the first question or job. Both stop production at startup.
        if self.environment is not Environment.PRODUCTION:
            return self
        if self.embedding_provider == "fake":
            raise ValueError("NEXUS_EMBEDDING_PROVIDER=fake is not allowed in production")
        if self.openai_api_key is None:
            raise ValueError("NEXUS_OPENAI_API_KEY is required in production")
        return self

    @model_validator(mode="after")
    def _llm_settings_are_consistent(self) -> Self:
        _parse_fallbacks(self.llm_fallbacks)  # raises on a malformed list
        if self.llm_provider == "openai_compatible" and not self.llm_base_url:
            raise ValueError(
                "NEXUS_LLM_BASE_URL is required for NEXUS_LLM_PROVIDER=openai_compatible"
            )
        if self.llm_provider == "anthropic" and self.llm_thinking_level == "minimal":
            raise ValueError("NEXUS_LLM_THINKING_LEVEL=minimal does not exist for anthropic")
        if not (
            self.llm_first_token_timeout_seconds
            <= self.llm_fallback_budget_seconds
            <= self.llm_total_timeout_seconds
        ):
            raise ValueError("LLM timeouts must nest: first token <= fallback budget <= total")
        return self

    @model_validator(mode="after")
    def _production_answers_for_real(self) -> Self:
        # GD2: a fake answer in production would look real. Every provider of
        # the chain must be callable at startup, not at the first question.
        if self.environment is not Environment.PRODUCTION:
            return self
        if self.llm_provider == "fake":
            raise ValueError("NEXUS_LLM_PROVIDER=fake is not allowed in production")
        if not self.llm_model:
            raise ValueError("NEXUS_LLM_MODEL is required in production")
        for provider, _ in self.llm_chain:
            setting = LLM_KEY_SETTINGS.get(provider)
            if setting is not None and getattr(self, setting) is None:
                raise ValueError(f"NEXUS_{setting.upper()} is required in production")
        return self

    @model_validator(mode="after")
    def _enabled_tracing_has_its_keys(self) -> Self:
        # Tracing fails open at run time, so missing keys would go unnoticed.
        if self.langfuse_enabled and not (self.langfuse_public_key and self.langfuse_secret_key):
            raise ValueError(
                "NEXUS_LANGFUSE_ENABLED=true needs NEXUS_LANGFUSE_PUBLIC_KEY and "
                "NEXUS_LANGFUSE_SECRET_KEY"
            )
        return self

    @model_validator(mode="after")
    def _s3_keys_come_in_pairs(self) -> Self:
        # Half a key pair would silently fall back to other credentials. Reject it instead.
        if (self.s3_access_key_id is None) != (self.s3_secret_access_key is None):
            raise ValueError(
                "Set both NEXUS_S3_ACCESS_KEY_ID and NEXUS_S3_SECRET_ACCESS_KEY, or neither"
            )
        return self


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings, built on first use and cached afterwards.

    ``lru_cache`` makes this a lazily created singleton (like a NestJS provider
    with the default scope). Tests don't call this; they build ``Settings(...)``
    explicitly and pass it to ``create_app``, so a developer's real ``.env``
    never affects test results.
    """
    return Settings()
