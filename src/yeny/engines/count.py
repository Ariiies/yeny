from __future__ import annotations

import heapq
from typing import Any, Callable

from .. import _native
from ..exceptions import YenyEmptyCorpusError
from ..utils.compact import (
    CompactDocLengths,
    CompactPostings,
    freeze_doc_lengths,
    freeze_index,
    thaw_index,
)
from ..utils.index.core import build_index as build_idx_func
from ..utils.index.native import build_fused_index_bundle
from ..utils.index.stats import get_doc_len
from ..utils.mmap_storage import (
    LazyIndex,
    MmapDocLengths,
    MmapIdMap,
    MmapPostings,
    YnyHandle,
    open_yny,
    save_yny,
)
from ..utils.nlp import SimpleTokenizer
from ..utils.parallel import parallel_preprocess
from .base import BaseEngine, DocId


class CountEngine(BaseEngine):
    """Inverted-index engine scored by raw term-frequency counts.

    Scoring formula:
        score(d, Q) = sum(tf(t, d) for t in Q)

    Scores are unbounded floats with no document-length normalization or IDF.
    """

    # Inherits WordTokenizer fallback from BaseEngine.
    _default_preprocessor: Callable[[str], str | list[str]] | None = None

    def __init__(
        self,
        storage: Any | None = None,
        preprocessor: Callable[[str], str | list[str]] | None = None,
    ) -> None:
        super().__init__(storage=storage, preprocessor=preprocessor)
        self._yny_handle: YnyHandle | None = None

    @property
    def name(self) -> str:
        return "CountEngine"

    def build_index(self, corpus: list[str] | dict[Any, str]) -> None:
        """Build compact inverted index and doc lengths from list or dict input."""
        texts, self.id_map = self._normalize_corpus(corpus)
        if not texts:
            raise YenyEmptyCorpusError("Cannot index data: the corpus is empty.")

        self.total_docs = len(texts)
        if _native.USING_NATIVE_INDEXING and _native.native_module is not None:
            bundle = build_fused_index_bundle(
                texts, self.preprocessor, compute_norms=False,
            )
            self.index = bundle.index
            self.doc_lengths = bundle.doc_lengths
            return

        tokenized = parallel_preprocess(texts, self.preprocessor, SimpleTokenizer())
        self.index = build_idx_func(tokenized)
        raw_doc_lengths = get_doc_len(self.index, self.total_docs)
        self.doc_lengths = freeze_doc_lengths(raw_doc_lengths, self.total_docs)
        del tokenized, raw_doc_lengths

    def search(
        self,
        query: str | list[str],
        top_k: int = 10,
    ) -> list[tuple[DocId, float]]:
        """Return top-k matches ranked by raw query term frequency sum.

        Ties break deterministically by internal doc_id ascending (insertion order).
        """
        if isinstance(query, str):
            query = self.preprocessor(query)
            if isinstance(query, str):
                query = SimpleTokenizer()(query)

        if top_k <= 0 or not query or not self.index:
            return []

        # Aggregate duplicate query terms so each postings list is fetched once.
        term_weights: dict[str, int] = {}
        for token in query:
            term_weights[token] = term_weights.get(token, 0) + 1

        index_get = self.index.get
        term_postings: list[tuple[Any, int]] = []
        for token, weight in term_weights.items():
            postings = index_get(token)
            if postings is not None and len(postings) > 0:
                term_postings.append((postings, weight))
        if not term_postings:
            return []

        id_get = self.id_map.get
        native_mod = _native.native_module
        if _native.USING_NATIVE_SCORING and native_mod is not None:
            native_postings: list[tuple[Any, Any]] = []
            native_weights: list[float] = []
            total_docs = self.total_docs
            can_native = total_docs > 0
            if can_native:
                for postings, weight in term_postings:
                    if type(postings) is CompactPostings:
                        ids_buf = postings._doc_ids
                        frq_buf = postings._freqs
                    elif type(postings) is MmapPostings:
                        ids_buf = postings._ids_view
                        frq_buf = postings._frq_view
                    else:
                        can_native = False
                        break
                    if ids_buf[0] < 0 or ids_buf[-1] >= total_docs:
                        can_native = False
                        break
                    native_postings.append((ids_buf, frq_buf))
                    native_weights.append(float(weight))
            if can_native:
                ranked = native_mod.score_count_taat(
                    native_postings, native_weights, total_docs, top_k
                )
                mapped: list[tuple[DocId, float]] = []
                for doc_id, score in ranked:
                    ext_id = id_get(doc_id)
                    if ext_id is None:
                        continue
                    mapped.append((ext_id, score))
                    if len(mapped) >= top_k:
                        return mapped
                if len(mapped) < top_k and len(ranked) == top_k:
                    ranked_full = native_mod.score_count_taat(
                        native_postings, native_weights, total_docs, None
                    )
                    mapped = []
                    for doc_id, score in ranked_full:
                        ext_id = id_get(doc_id)
                        if ext_id is None:
                            continue
                        mapped.append((ext_id, score))
                        if len(mapped) >= top_k:
                            break
                return mapped

        if len(term_postings) == 1:
            postings, weight = term_postings[0]
            candidate_count = len(postings)
            if weight == 1:
                candidates = ((tf, -doc_id) for doc_id, tf in postings.items() if tf > 0)
            else:
                candidates = ((tf * weight, -doc_id) for doc_id, tf in postings.items() if tf > 0)
            use_heap = top_k < candidate_count
            ranked = heapq.nlargest(top_k, candidates) if use_heap else sorted(candidates, reverse=True)
            mapped: list[tuple[DocId, float]] = []
            for score, neg_doc_id in ranked:
                ext_id = id_get(-neg_doc_id)
                if ext_id is None:
                    continue
                mapped.append((ext_id, float(score)))
                if len(mapped) >= top_k:
                    return mapped
            if use_heap and len(mapped) < top_k:
                # Tombstones reduced top_k slice; fall back to full sort.
                full_candidates = (
                    ((tf, -doc_id) if weight == 1 else (tf * weight, -doc_id))
                    for doc_id, tf in postings.items()
                    if tf > 0
                )
                mapped = []
                for score, neg_doc_id in sorted(full_candidates, reverse=True):
                    ext_id = id_get(-neg_doc_id)
                    if ext_id is None:
                        continue
                    mapped.append((ext_id, float(score)))
                    if len(mapped) >= top_k:
                        break
            return mapped

        first_postings, first_weight = term_postings[0]
        if first_weight == 1:
            scores: dict[int, int] = {
                doc_id: tf for doc_id, tf in first_postings.items() if tf > 0
            }
        else:
            scores = {
                doc_id: tf * first_weight for doc_id, tf in first_postings.items() if tf > 0
            }
        scores_get = scores.get
        for postings, weight in term_postings[1:]:
            if weight == 1:
                for doc_id, tf in postings.items():
                    if tf > 0:
                        scores[doc_id] = scores_get(doc_id, 0) + tf
            else:
                for doc_id, tf in postings.items():
                    if tf > 0:
                        scores[doc_id] = scores_get(doc_id, 0) + tf * weight
        if not scores:
            return []

        use_heap = top_k < len(scores)
        if use_heap:
            ranked = heapq.nlargest(top_k, ((s, -d) for d, s in scores.items()))
        else:
            ranked = sorted(((s, -d) for d, s in scores.items()), reverse=True)

        mapped = []
        for score, neg_doc_id in ranked:
            ext_id = id_get(-neg_doc_id)
            if ext_id is None:
                continue
            mapped.append((ext_id, float(score)))
            if len(mapped) >= top_k:
                return mapped
        if use_heap and len(mapped) < top_k:
            # Tombstones reduced top_k slice; fall back to full sort.
            mapped = []
            for score, neg_doc_id in sorted(((s, -d) for d, s in scores.items()), reverse=True):
                ext_id = id_get(-neg_doc_id)
                if ext_id is None:
                    continue
                mapped.append((ext_id, float(score)))
                if len(mapped) >= top_k:
                    break
        return mapped

    def persist(self, name: str) -> None:
        """Persist engine state to the configured storage adapter."""
        if not self.storage:
            raise ValueError("No storage adapter configured in the engine.")

        from ..storage.metadata_storage import MetadataStorage

        if isinstance(self.storage, MetadataStorage):
            state = {
                "total_docs": self.total_docs,
                "id_type": self.id_type,
                "engine_name": self.name,
            }
            self.storage.save(state, name)
            return

        if self.index:
            sample = next(iter(self.index.values()))
            if isinstance(sample, CompactPostings):
                serializable_index = thaw_index(self.index)
            elif isinstance(sample, MmapPostings) or isinstance(self.index, LazyIndex):
                serializable_index = {tok: p.to_dict() for tok, p in self.index.items()}
            else:
                serializable_index = self.index
        else:
            serializable_index = self.index

        serializable_doc_lengths = (
            self.doc_lengths.to_dict()
            if isinstance(self.doc_lengths, (CompactDocLengths, MmapDocLengths))
            else self.doc_lengths
        )
        serializable_id_map = (
            self.id_map.to_dict()
            if isinstance(self.id_map, MmapIdMap)
            else self.id_map
        )

        state = {
            "index": serializable_index,
            "total_docs": self.total_docs,
            "doc_lengths": serializable_doc_lengths,
            "id_map": serializable_id_map,
            "id_type": self.id_type,
            "engine_name": self.name,
        }
        self.storage.save(state, name)

    def load_engine(self, name: str) -> None:
        """Load engine state from storage and freeze structures in memory."""
        if not self.storage:
            raise ValueError("No storage adapter configured in the engine.")

        state = self.storage.load(name)
        raw_index = state["index"]
        self.total_docs = state["total_docs"]
        raw_doc_lengths = state["doc_lengths"]
        raw_id_map = state.get("id_map", {i: i for i in range(self.total_docs)})
        self.id_type = state.get("id_type", "none")

        self.id_map = {int(k): v for k, v in raw_id_map.items()}
        self.index = freeze_index(raw_index)
        self.doc_lengths = freeze_doc_lengths(raw_doc_lengths, self.total_docs)
        del raw_index, raw_doc_lengths

    def _ensure_mutable(self) -> None:
        """Materialize read-only mmap views into heap containers and release handle."""
        if isinstance(self.id_map, MmapIdMap):
            self.id_map = self.id_map.to_dict()
        if isinstance(self.doc_lengths, (MmapDocLengths, CompactDocLengths)):
            self.doc_lengths = self.doc_lengths.to_dict()
        if isinstance(self.index, LazyIndex):
            raw = dict(self.index.items())
            self.index = {
                token: (
                    CompactPostings.from_dict(dict(p.items()))
                    if isinstance(p, MmapPostings)
                    else p
                )
                for token, p in raw.items()
            }
        if self._yny_handle is not None:
            self._yny_handle.close()
            self._yny_handle = None

    def add_documents(self, new_docs: list[str] | dict[Any, str]) -> None:
        """Incrementally merge new documents into the compact index."""
        self._ensure_mutable()
        start_id = self.total_docs

        if isinstance(new_docs, dict):
            new_texts = list(new_docs.values())
            for i, key in enumerate(new_docs.keys()):
                self.id_map[start_id + i] = key
            if self.id_type == "none":
                self.id_type = "custom"
        elif isinstance(new_docs, list):
            new_texts = new_docs
            for i in range(len(new_texts)):
                self.id_map[start_id + i] = start_id + i
            if self.id_type == "none":
                self.id_type = "sequential"
        else:
            raise ValueError("new_docs must be a List[str] or Dict[Any, str].")

        if not new_texts:
            return

        tokenized_new = parallel_preprocess(
            new_texts, self.preprocessor, SimpleTokenizer()
        )
        delta: dict[str, dict[int, int]] = {}
        new_doc_lengths: dict[int, int] = {}

        for i, tokens in enumerate(tokenized_new):
            doc_id = start_id + i
            new_doc_lengths[doc_id] = len(tokens)
            for token in tokens:
                postings = delta.setdefault(token, {})
                postings[doc_id] = postings.get(doc_id, 0) + 1

        for token, new_postings in delta.items():
            existing = self.index.get(token)
            if existing is None:
                self.index[token] = CompactPostings.from_dict(new_postings)
            else:
                merged = (
                    existing.to_dict()
                    if isinstance(existing, CompactPostings)
                    else dict(existing)
                )
                merged.update(new_postings)
                self.index[token] = CompactPostings.from_dict(merged)

        for doc_id, length in new_doc_lengths.items():
            self.doc_lengths[doc_id] = length

        self.total_docs += len(new_texts)

    def remove_documents(self, doc_ids: list[Any]) -> int:
        """Remove documents by original IDs via postings purge and tombstones."""
        if not doc_ids or not self.index:
            return 0

        self._ensure_mutable()
        target = {str(v) for v in doc_ids}
        remove_internal = {
            int(i)
            for i, ext in self.id_map.items()
            if ext is not None and str(ext) in target
        }
        if not remove_internal:
            return 0

        for token in list(self.index.keys()):
            postings = self.index[token]
            p_dict = (
                postings.to_dict()
                if isinstance(postings, CompactPostings)
                else dict(postings)
            )
            for rid in remove_internal:
                p_dict.pop(rid, None)

            if p_dict:
                self.index[token] = CompactPostings.from_dict(p_dict)
            else:
                del self.index[token]

        for rid in remove_internal:
            self.doc_lengths[rid] = 0
            self.id_map[rid] = None

        return len(remove_internal)

    def save_binary(self, path: str) -> None:
        """Serialize this engine to a `.yny` binary file (v2 format)."""
        save_yny(path, self)

    def load_mmap(self, path: str) -> None:
        """Load engine state from a `.yny` file using zero-copy mmap views."""
        self.close_mmap()
        handle = open_yny(path)
        self._yny_handle = handle
        self.index = handle.index
        self.doc_lengths = handle.doc_lengths
        self.total_docs = handle.total_docs
        self.id_type = handle.id_type
        # save_yny stores sequential id_map as type="none"; rebuild 0..N-1.
        self.id_map = (
            {i: i for i in range(handle.total_docs)}
            if handle.id_type == "sequential" and not handle.id_map
            else handle.id_map
        )

    def close_mmap(self) -> None:
        """Release the mmap handle and reset mmap-backed attributes."""
        if self._yny_handle is not None:
            self._yny_handle.close()
            self._yny_handle = None
            self.index = {}
            self.doc_lengths = None
            self.id_map = {}
