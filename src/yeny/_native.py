"""Centralized optional loader and capability flags for `yeny_native`."""

from __future__ import annotations

import os
from types import ModuleType

_DISABLE_FLAGS = ("1", "true", "yes")
_TOKENIZER_ATTRS = (
    "SimpleTokenizer",
    "WordTokenizer",
    "NgramTokenizer",
    "CharNgramTokenizer",
)
_SCORING_ATTRS = (
    "score_count_taat",
    "score_lite_taat",
    "score_core_taat",
)
_INDEXING_ATTRS = (
    "build_index_from_texts",
    "build_index_from_tokens",
)

native_module: ModuleType | None = None
NATIVE_VERSION: str | None = None
USING_NATIVE_TOKENIZERS: bool = False
USING_NATIVE_SCORING: bool = False
USING_NATIVE_INDEXING: bool = False


def _is_native_disabled() -> bool:
    return os.environ.get("YENY_DISABLE_NATIVE", "").lower() in _DISABLE_FLAGS


def refresh() -> None:
    """Re-evaluate `YENY_DISABLE_NATIVE` and load `yeny_native` capabilities."""
    global native_module, NATIVE_VERSION
    global USING_NATIVE_TOKENIZERS, USING_NATIVE_SCORING, USING_NATIVE_INDEXING

    if _is_native_disabled():
        native_module = None
        NATIVE_VERSION = None
        USING_NATIVE_TOKENIZERS = False
        USING_NATIVE_SCORING = False
        USING_NATIVE_INDEXING = False
        return

    try:
        import yeny_native as mod
    except ImportError:
        native_module = None
        NATIVE_VERSION = None
        USING_NATIVE_TOKENIZERS = False
        USING_NATIVE_SCORING = False
        USING_NATIVE_INDEXING = False
        return

    native_module = mod
    version_fn = getattr(mod, "version", None)
    NATIVE_VERSION = version_fn() if callable(version_fn) else None
    USING_NATIVE_TOKENIZERS = all(hasattr(mod, name) for name in _TOKENIZER_ATTRS)
    USING_NATIVE_SCORING = all(hasattr(mod, name) for name in _SCORING_ATTRS)
    USING_NATIVE_INDEXING = all(hasattr(mod, name) for name in _INDEXING_ATTRS)


refresh()

__all__ = [
    "native_module",
    "NATIVE_VERSION",
    "USING_NATIVE_TOKENIZERS",
    "USING_NATIVE_SCORING",
    "USING_NATIVE_INDEXING",
    "refresh",
]
