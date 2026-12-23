import pytest


@pytest.fixture(autouse=True)
def _fake_database_password(monkeypatch: pytest.MonkeyPatch) -> None:
    """Live tests call a real model but no database; Settings still wants a password."""
    monkeypatch.setenv("NEXUS_POSTGRES_PASSWORD", "live-test-password")
