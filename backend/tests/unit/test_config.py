from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr, ValidationError

from app.core.config import ENV_FILE, Environment, Settings
from app.ingestion.chunking import ChunkingSettings
from app.ingestion.embedding import EmbeddingSettings
from app.main import create_app
from app.vectorstore import VectorStoreSettings


def test_defaults_are_safe_for_local_development(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("NEXUS_ENVIRONMENT", "NEXUS_DEBUG", "NEXUS_DOCS_ENABLED"):
        monkeypatch.delenv(name, raising=False)

    settings = Settings(_env_file=None)

    assert settings.environment is Environment.LOCAL
    assert settings.debug is False
    assert settings.docs_enabled is True


def test_reads_prefixed_environment_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEXUS_ENVIRONMENT", "staging")
    monkeypatch.setenv("NEXUS_DEBUG", "true")

    settings = Settings(_env_file=None)

    assert settings.environment is Environment.STAGING
    assert settings.debug is True  # the string "true" was converted to a bool


def test_unprefixed_variables_are_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEBUG", "true")

    assert Settings(_env_file=None).debug is False


def test_reads_dotenv_file(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("NEXUS_ENVIRONMENT=staging\nNEXUS_DOCS_ENABLED=false\n")

    settings = Settings(_env_file=env_file)

    assert settings.environment is Environment.STAGING
    assert settings.docs_enabled is False


def test_environment_variables_override_dotenv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("NEXUS_ENVIRONMENT=staging\n")
    monkeypatch.setenv("NEXUS_ENVIRONMENT", "test")

    assert Settings(_env_file=env_file).environment is Environment.TEST


def test_invalid_value_fails_fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEXUS_ENVIRONMENT", "prod")  # typo for "production"

    with pytest.raises(ValidationError, match="environment"):
        Settings(_env_file=None)


def test_unknown_key_in_dotenv_fails_fast(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("NEXUS_DEUBG=true\n")  # misspelled NEXUS_DEBUG

    with pytest.raises(ValidationError, match="deubg"):
        Settings(_env_file=env_file)


def test_debug_is_rejected_in_production() -> None:
    with pytest.raises(ValidationError, match="NEXUS_DEBUG must be false"):
        Settings(_env_file=None, environment=Environment.PRODUCTION, debug=True)


def test_chunking_defaults_match_the_spec() -> None:
    settings = Settings(_env_file=None)

    assert settings.chunking == ChunkingSettings(chunk_size=500, chunk_overlap=50)
    assert settings.tokenizer_encoding == "cl100k_base"


def test_overlap_must_be_smaller_than_chunk_size() -> None:
    with pytest.raises(ValidationError, match="NEXUS_CHUNK_OVERLAP must be smaller"):
        Settings(_env_file=None, chunk_size=100, chunk_overlap=100)


def test_embedding_defaults_match_the_w3_spec() -> None:
    settings = Settings(_env_file=None)

    assert settings.embedding == EmbeddingSettings(
        model="text-embedding-3-small",
        dimensions=1536,
        batch_max_items=256,
        batch_max_tokens=50_000,
        max_attempts=5,
        backoff_base_seconds=1.0,
        backoff_cap_seconds=16.0,
        request_timeout_seconds=30.0,
    )
    assert settings.openai_api_key is None


def test_vector_store_defaults_match_the_w4_spec() -> None:
    settings = Settings(_env_file=None)

    assert settings.vector_store == VectorStoreSettings(
        alias="chunks",
        collection="chunks__text-embedding-3-small__v1",
        dimensions=1536,
        timeout_seconds=5,
    )


def test_the_collection_name_follows_the_embedding_model() -> None:
    # ADR-0003: one collection per model, so vectors of two models never mix.
    settings = Settings(
        _env_file=None, embedding_model="text-embedding-3-large", qdrant_collection_version=2
    )

    assert settings.vector_store.collection == "chunks__text-embedding-3-large__v2"


def test_a_batch_must_fit_the_largest_chunk() -> None:
    """Q14: a chunk bigger than any batch would fit nowhere, so refuse to start."""
    with pytest.raises(ValidationError, match="NEXUS_EMBEDDING_BATCH_MAX_TOKENS must be at least"):
        Settings(_env_file=None, chunk_size=6000, embedding_batch_max_tokens=4000)

    Settings(_env_file=None, chunk_size=4000, embedding_batch_max_tokens=4000)  # equal is fine


def test_the_batch_item_limit_stays_within_the_provider_cap() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, embedding_batch_max_items=2049)


def test_settings_are_immutable() -> None:
    settings = Settings(_env_file=None)

    with pytest.raises(ValidationError):
        settings.debug = True  # type: ignore[misc]


def test_create_app_fails_fast_on_invalid_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core import config

    config.get_settings.cache_clear()
    monkeypatch.setenv("NEXUS_ENVIRONMENT", "not-an-environment")
    try:
        with pytest.raises(ValidationError):
            create_app()  # no settings injected: reads the environment at startup
    finally:
        config.get_settings.cache_clear()


async def test_docs_can_be_disabled() -> None:
    app = create_app(Settings(_env_file=None, docs_enabled=False))

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        assert (await client.get("/docs")).status_code == 404
        assert (await client.get("/openapi.json")).status_code == 404
        assert (await client.get("/health/live")).status_code == 200


def test_env_example_is_valid_and_complete() -> None:
    """.env.example must load cleanly and document every setting."""
    example = Path(__file__).parents[3] / ".env.example"

    settings = Settings(_env_file=example)  # extra="forbid": unknown keys would fail

    documented = {
        line.split("=", 1)[0].removeprefix("NEXUS_").lower()
        for line in example.read_text().splitlines()
        if line.startswith("NEXUS_")
    }
    assert documented == set(type(settings).model_fields)


# VD7 (owner, 2026-12-21): the provider is chosen by a setting; production
# refuses the fake and refuses to start without the real provider's key.


def test_the_real_embedding_provider_is_the_default() -> None:
    assert Settings(_env_file=None).embedding_provider == "openai"


def test_the_fake_embedding_provider_is_refused_in_production() -> None:
    with pytest.raises(ValidationError, match="NEXUS_EMBEDDING_PROVIDER=fake"):
        Settings(
            _env_file=None,
            environment=Environment.PRODUCTION,
            embedding_provider="fake",
            openai_api_key=SecretStr("sk-test"),
        )


def test_production_needs_the_embedding_key() -> None:
    with pytest.raises(ValidationError, match="NEXUS_OPENAI_API_KEY"):
        Settings(_env_file=None, environment=Environment.PRODUCTION)


# W5 spec case A7: a budget smaller than one chunk could never fit the best passage.
def test_context_budget_below_chunk_size_refuses_to_start() -> None:
    with pytest.raises(ValidationError, match="NEXUS_CONTEXT_TOKEN_BUDGET"):
        Settings(_env_file=None, chunk_size=500, context_token_budget=499)


def test_answer_settings_have_the_spec_defaults() -> None:
    settings = Settings(_env_file=None)
    assert (settings.context_token_budget, settings.evidence_threshold) == (6000, 0.30)
    assert settings.assembly.context_token_budget == 6000


def test_a_lease_must_survive_a_missed_heartbeat() -> None:
    """H2-3: with a heartbeat as long as the lease, a living worker would lose its job."""
    with pytest.raises(ValidationError, match="NEXUS_JOB_HEARTBEAT_SECONDS"):
        Settings(_env_file=None, job_lease_seconds=100, job_heartbeat_seconds=51)
    assert Settings(_env_file=None).jobs.lease_seconds == 300


def test_env_file_is_the_one_docker_compose_reads() -> None:
    """The code lives in backend/, the settings file next to docker-compose.yml."""
    assert ENV_FILE.name == ".env"
    assert (ENV_FILE.parent / "docker-compose.yml").is_file()
    assert Settings.model_config["env_file"] == ENV_FILE
