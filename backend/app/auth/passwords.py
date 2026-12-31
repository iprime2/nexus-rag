"""Password rule and hash. Pure functions, no I/O (docs/specs/login-and-rights.md, rule 3).

* **The rule is length** (LG2): NIST SP 800-63B asks for 15 characters when the password
  is the only proof, and against rules about digits and symbols. "Summer2026!" passes those
  and is one of the first guesses.
* **The hash is slow on purpose** (Argon2id). People choose passwords that can be guessed,
  so a thief with the database tries millions of them. An API key can't be guessed, so it
  gets a fast hash (``api_keys.py``).
"""

import re
import unicodedata

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError

MIN_LENGTH = 15
MAX_LENGTH = 200  # room for any password manager, but nobody makes us hash a megabyte
# Not a list of leaked passwords (a known limit in the spec), only what people type first.
_EASY_WORDS = (
    *("password", "passwort", "welcome", "letmein", "changeme", "admin", "nexusrag", "nexus"),
    *("1234567890", "123456789", "12345678", "123456", "qwertyuiop", "qwerty", "abcdefgh"),
)
_LEFT_OVER = 10  # characters that must remain without the easy words

# Above OWASP's minimum (19 MiB, 2 rounds). The settings are stored inside each hash, so
# raising them later doesn't break the passwords stored before.
_hasher = PasswordHasher(time_cost=2, memory_cost=46 * 1024, parallelism=1)


def _normalize(password: str) -> str:
    """The same letter can arrive as one character or as two; both must give one hash."""
    return unicodedata.normalize("NFC", password)


def why_refused(password: str, *, email: str, tenant_slug: str) -> str | None:
    """The reason, for the person who types it, or ``None`` when the password is fine."""
    password = _normalize(password)
    if len(password) < MIN_LENGTH:
        return f"the password needs at least {MIN_LENGTH} characters; three or four words work well"
    if len(password) > MAX_LENGTH:
        return f"the password can have at most {MAX_LENGTH} characters"

    def letters_and_digits(text: str) -> str:
        return re.sub(r"[\W_]", "", text.casefold())

    rest = letters_and_digits(password)
    own_words = [tenant_slug, *email.partition("@")[0].split(".")]
    easy = [*_EASY_WORDS, *(w for w in map(letters_and_digits, own_words) if len(w) >= 3)]
    for word in sorted(easy, key=len, reverse=True):
        rest = rest.replace(word, "")
    if len(rest) < _LEFT_OVER or len(set(rest)) < 5:
        return "the password is easy to guess; don't build it from common words, names or repeats"
    return None


def hash_password(password: str) -> str:
    return _hasher.hash(_normalize(password))


def verify_password(stored_hash: str, password: str) -> bool:
    """``ValueError`` when the stored value isn't a hash: broken data, not a wrong password."""
    try:
        return _hasher.verify(stored_hash, _normalize(password))
    except VerifyMismatchError:
        return False
    except InvalidHashError as error:
        raise ValueError("the stored password hash is not readable") from error
