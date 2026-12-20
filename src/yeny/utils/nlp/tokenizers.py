import os
import re
from typing import Any


class PySimpleTokenizer:
    """Simple tokenizer: splits by whitespace."""
    def __call__(self, text: str) -> list[str]:
        return text.split()


class PyWordTokenizer:
    """Word tokenizer: extracts lowercase Spanish/ASCII words, ignoring numbers."""
    def __call__(self, text: str) -> list[str]:
        return re.findall(r"\b[a-záéíóúüñ]+\b", text.lower())


class PyNgramTokenizer:
    """Word n-gram tokenizer over whitespace-delimited tokens."""
    def __init__(self, n: int = 2):
        if n <= 0:
            raise ValueError("n must be greater than 0")
        self.n: int = n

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

    def __repr__(self) -> str:
        return f"char_{self.n}gram_tokenizer"

    def __call__(self, text: str) -> list[str]:
        if len(text) < self.n:
            return []
        return [text[i : i + self.n].lower() for i in range(len(text) - (self.n - 1))]


_DISABLE_NATIVE = os.environ.get("YENY_DISABLE_NATIVE", "").lower() in (
    "1",
    "true",
    "yes",
)

SimpleTokenizer: Any
WordTokenizer: Any
NgramTokenizer: Any
CharNgramTokenizer: Any
USING_NATIVE_TOKENIZERS: bool

if not _DISABLE_NATIVE:
    try:
        import yeny_native as _yeny_native

        SimpleTokenizer = _yeny_native.SimpleTokenizer
        WordTokenizer = _yeny_native.WordTokenizer
        NgramTokenizer = _yeny_native.NgramTokenizer
        CharNgramTokenizer = _yeny_native.CharNgramTokenizer
        USING_NATIVE_TOKENIZERS = True
    except ImportError:
        SimpleTokenizer = PySimpleTokenizer
        WordTokenizer = PyWordTokenizer
        NgramTokenizer = PyNgramTokenizer
        CharNgramTokenizer = PyCharNgramTokenizer
        USING_NATIVE_TOKENIZERS = False
else:
    SimpleTokenizer = PySimpleTokenizer
    WordTokenizer = PyWordTokenizer
    NgramTokenizer = PyNgramTokenizer
    CharNgramTokenizer = PyCharNgramTokenizer
    USING_NATIVE_TOKENIZERS = False
