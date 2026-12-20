"""Native Rust index-building primitives, hydration helpers, and bundle orchestration."""

from __future__ import annotations

import array
from collections.abc import Sequence
from typing import Any, NamedTuple

from ... import _native
from ..compact import CompactDocLengths, CompactDocNorms, CompactPostings
from ..nlp import SimpleTokenizer
from ..parallel import parallel_preprocess


class NativeIndexBundle(NamedTuple):
    """Hydrated compact index artifacts returned by the fused native builder."""

    index: dict[str, CompactPostings]
    doc_lengths: CompactDocLengths
    doc_norms: CompactDocNorms | None


def _require_native_module() -> Any:
    if not _native.USING_NATIVE_INDEXING or _native.native_module is None:
        raise RuntimeError("Native indexing backend is not available.")
    return _native.native_module


def get_native_tokenizer_spec(preprocessor: Any) -> tuple[str, int | None] | None:
    """Return `(tokenizer_kind, n)` when *preprocessor* advertises a native spec."""
    spec_fn = getattr(preprocessor, "_native_spec", None)
    if not callable(spec_fn):
        return None
    spec = spec_fn()
    if spec is None:
        return None
    kind, width = spec
    return (str(kind), None if width is None else int(width))


def hydrate_postings(
    postings: Sequence[tuple[str, bytes, bytes]],
) -> dict[str, CompactPostings]:
    """Wrap raw native posting byte buffers into `CompactPostings`."""
    arr = array.array
    cp = CompactPostings
    return {
        term: cp(arr("i", ids_b), arr("I", frq_b))
        for term, ids_b, frq_b in postings
    }


def hydrate_doc_lengths(dl_bytes: bytes) -> CompactDocLengths:
    """Wrap raw native uint32 byte buffer into `CompactDocLengths`."""
    return CompactDocLengths(array.array("I", dl_bytes))


def hydrate_doc_norms(norms_bytes: bytes) -> CompactDocNorms:
    """Wrap raw native float64 byte buffer into `CompactDocNorms`."""
    return CompactDocNorms(array.array("d", norms_bytes))

def build_fused_index_bundle(
    texts: list[str],
    preprocessor: Any,
    *,
    compute_norms: bool = False,
) -> NativeIndexBundle:
    """Run the fused native indexing pipeline and return hydrated compact structures."""
    native_mod = _require_native_module()
    effective_preprocessor = SimpleTokenizer() if preprocessor is None else preprocessor
    spec = get_native_tokenizer_spec(effective_preprocessor)
    if spec is not None:
        kind, n = spec
        postings, dl_bytes, norms_bytes = native_mod.build_index_from_texts(
            texts, kind, n, compute_norms
        )
    else:
        tokenized = parallel_preprocess(texts, preprocessor, SimpleTokenizer())
        postings, dl_bytes, norms_bytes = native_mod.build_index_from_tokens(
            tokenized, compute_norms
        )

    return NativeIndexBundle(
        index=hydrate_postings(postings),
        doc_lengths=hydrate_doc_lengths(dl_bytes),
        doc_norms=hydrate_doc_norms(norms_bytes) if norms_bytes is not None else None,
    )


__all__ = [
    "NativeIndexBundle",
    "get_native_tokenizer_spec",
    "hydrate_postings",
    "hydrate_doc_lengths",
    "hydrate_doc_norms",
    "build_fused_index_bundle",
]
