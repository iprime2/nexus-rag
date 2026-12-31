"""Password rule and hash (login spec, rule 3 and decision LG2)."""

import pytest

from app.auth.passwords import MIN_LENGTH, hash_password, verify_password, why_refused

GOOD = "green torque wrench 7"


@pytest.mark.parametrize(
    "password",
    [
        GOOD,
        "correcthorsebat",  # exactly 15, no digit, no symbol: length is the rule
        "größe über alles",  # letters outside English count as one character
        "x7" + "kq9wz4mv2" * 20,  # long ones from a password manager
    ],
)
def test_a_long_password_is_accepted(password: str) -> None:
    assert why_refused(password, email="sara@skybridge.example", tenant_slug="skybridge") is None


@pytest.mark.parametrize(
    ("password", "reason"),
    [
        ("", "at least 15"),
        ("Summer2026!", "at least 15"),  # passes the old "digit and symbol" rule
        ("x" * (MIN_LENGTH - 1), "at least 15"),
        ("k" * 201, "at most 200"),
        ("aaaaaaaaaaaaaaaaaaaa", "easy to guess"),
        ("password123456789", "easy to guess"),
        ("Admin-Admin-Admin", "easy to guess"),
        ("NexusRAG-2026-12-30", "easy to guess"),
        ("skybridge-sara.lee", "easy to guess"),  # company and own name
    ],
)
def test_a_weak_password_is_refused_with_the_reason(password: str, reason: str) -> None:
    refused = why_refused(password, email="sara.lee@skybridge.example", tenant_slug="skybridge")
    assert refused is not None
    assert reason in refused


def test_the_refusal_never_repeats_the_password() -> None:
    refused = why_refused("password123456789", email="a@b.example", tenant_slug="b")
    assert refused is not None
    assert "123456789" not in refused


def test_the_hash_fits_only_its_password() -> None:
    stored = hash_password(GOOD)
    assert verify_password(stored, GOOD)
    assert not verify_password(stored, GOOD + " ")
    assert GOOD not in stored


def test_the_same_password_gives_two_different_hashes() -> None:
    """Salted: equal passwords can't be seen in a stolen table."""
    assert hash_password(GOOD) != hash_password(GOOD)


def test_the_hash_is_at_least_as_slow_as_owasp_asks() -> None:
    kind, _, costs = hash_password(GOOD).split("$")[1:4]
    cost = dict(part.split("=") for part in costs.split(","))
    assert kind == "argon2id"
    assert int(cost["m"]) >= 19 * 1024
    assert int(cost["t"]) >= 2


def test_two_ways_to_type_the_same_letter_are_the_same_password() -> None:
    """A Mac may send "ü" as one character, another keyboard as "u" plus two dots."""
    assert verify_password(
        hash_password("gr\u00fcner Schraubenzieher"), "gru\u0308ner Schraubenzieher"
    )


def test_a_broken_hash_is_an_error_and_not_a_wrong_password() -> None:
    with pytest.raises(ValueError, match="hash"):
        verify_password("not-a-hash", GOOD)
