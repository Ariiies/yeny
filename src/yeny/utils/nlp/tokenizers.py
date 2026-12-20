import re
from typing import Any

from ... import _native


class PySimpleTokenizer:
    """Simple tokenizer: splits by whitespace."""
    def _native_spec(self) -> tuple[str, int | None] | None:
        if type(self).__call__ is not PySimpleTokenizer.__call__:
            return None
        return ("simple", None)

    def __call__(self, text: str) -> list[str]:
        return text.split()


class PyWordTokenizer:
    """Word tokenizer: extracts lowercase Spanish/ASCII words, ignoring numbers."""
    def _native_spec(self) -> tuple[str, int | None] | None:
        if type(self).__call__ is not PyWordTokenizer.__call__:
            return None
        return ("word", None)

    def __call__(self, text: str) -> list[str]:
        return re.findall(r"\b[a-záéíóúüñ]+\b", text.lower())


class PyNgramTokenizer:
    """Word n-gram tokenizer over whitespace-delimited tokens."""
    def __init__(self, n: int = 2):
        if n <= 0:
            raise ValueError("n must be greater than 0")
        self.n: int = n

    def _native_spec(self) -> tuple[str, int | None] | None:
        if type(self).__call__ is not PyNgramTokenizer.__call__:
            return None
        return ("ngram", int(self.n))

    def __repr__(self) -> str:
        return f"ngram_{self.n}_tokenizer"

    def __call__(self, text: str) -> list[str]:
        words = text.split()
        if len(words) < self.n:
            return []
        return [" ".join(words[i : i + self.n]) for i in range(len(words) - self.n + 1)]


class PyCharNgramTokenizer:
    """Lowercased sliding-window character n-gram tokenizer."""

    def __init__(self, n: int = 3):
        if n <= 0:
            raise ValueError("n must be greater than 0")
        self.n: int = n

    def _native_spec(self) -> tuple[str, int | None] | None:
        if type(self).__call__ is not PyCharNgramTokenizer.__call__:
            return None
        return ("char_ngram", int(self.n))

    def __repr__(self) -> str:
        return f"char_{self.n}gram_tokenizer"

    def __call__(self, text: str) -> list[str]:
        if len(text) < self.n:
            return []
        return [text[i : i + self.n].lower() for i in range(len(text) - (self.n - 1))]


_native.refresh()

SimpleTokenizer: Any
WordTokenizer: Any
NgramTokenizer: Any
CharNgramTokenizer: Any
USING_NATIVE_TOKENIZERS: bool = _native.USING_NATIVE_TOKENIZERS

if USING_NATIVE_TOKENIZERS and _native.native_module is not None:
    SimpleTokenizer = _native.native_module.SimpleTokenizer
    WordTokenizer = _native.native_module.WordTokenizer
    NgramTokenizer = _native.native_module.NgramTokenizer
    CharNgramTokenizer = _native.native_module.CharNgramTokenizer
else:
    SimpleTokenizer = PySimpleTokenizer
    WordTokenizer = PyWordTokenizer
    NgramTokenizer = PyNgramTokenizer
    CharNgramTokenizer = PyCharNgramTokenizer
