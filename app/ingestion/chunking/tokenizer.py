"""Token counting.

The chunker only needs to *count* tokens, so it depends on this one-method
interface instead of on tiktoken directly (like injecting an interface in
NestJS). Tests pass a fake that counts words; production uses the tokenizer of
the embedding model, because the model enforces its input limit in its own
tokens. Changing the embedding model therefore means changing the encoding and
re-indexing (requirements A-11).
"""

from typing import Protocol

import tiktoken


class TokenCounter(Protocol):
    def count(self, text: str) -> int: ...


class TiktokenCounter:
    """Counts tokens with OpenAI's tokenizer.

    ``cl100k_base`` is the encoding of ``text-embedding-3-small``. tiktoken
    downloads the encoding's data file on first use and caches it on disk
    (``TIKTOKEN_CACHE_DIR``); the deployment image must include or allow that.
    """

    def __init__(self, encoding_name: str = "cl100k_base") -> None:
        self._encoding = tiktoken.get_encoding(encoding_name)

    def count(self, text: str) -> int:
        # disallowed_special=(): a document that happens to contain text like
        # "<|endoftext|>" is counted as ordinary text. tiktoken's default raises
        # an error, which would fail ingestion of that document.
        return len(self._encoding.encode(text, disallowed_special=()))
