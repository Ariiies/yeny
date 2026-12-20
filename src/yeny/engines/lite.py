import heapq
from typing import Any, Callable, List, Dict, Tuple, Optional, Union
from .base import BaseEngine, DocId

from ..utils.index.core import build_index as build_idx_func
from ..utils.index.native import build_fused_index_bundle
from ..utils.index.stats import get_doc_len
from ..utils.math.core import sort_results
from ..utils.nlp import SimpleTokenizer, CharNgramTokenizer
from ..utils.compact import (
    CompactPostings,
    CompactDocLengths,
    freeze_index,
    thaw_index,
    freeze_doc_lengths,
)
from .. import _native
from ..utils.mmap_storage import (
    save_yny, open_yny, YnyHandle,
    MmapIdMap, MmapDocLengths, MmapPostings, LazyIndex,
)
from ..utils.parallel import parallel_preprocess
from ..exceptions import YenyEmptyCorpusError


def _default_lite_preprocessor(text: str) -> list[str]:
    """Default preprocessor for LiteEngine: lowercase + char 3-grams."""
    return CharNgramTokenizer(3)(text.lower())


class LiteEngine(BaseEngine):
    """
    Lightweight search engine based on normalized Term Frequency.

    Uses only the inverted index and document lengths — no TF-IDF vectors,
    no cosine similarity, no IDF.  This makes it significantly lighter
    on both disk and RAM compared to CoreEngine and is a powerful solution for
    some specific cases.

    Scoring formula:
        score(d, Q) = Σ  tf(t, d) / |d|   for each query term t
    
    Where:
        tf(t, d) = raw count of term t in document d
        |d|      = total number of tokens in document d

    Best suited for:
        - Small to medium corpora where speed matters more than precision.
        - Environments with limited RAM.
        - Use cases where IDF weighting is unnecessary.
    """

    # LiteEngine defaults to char 3-gram tokenizer with lowercase
    _default_preprocessor: Callable = staticmethod(_default_lite_preprocessor)

    def __init__(self, storage: Optional[Any] = None, preprocessor: Optional[Any] = None):
        super().__init__(storage=storage, preprocessor=preprocessor)
        # mmap lifecycle handle (non-None when loaded via load_mmap)
        self._yny_handle: Optional[YnyHandle] = None

    @property
    def name(self) -> str:
        return "LiteEngine"

    def build_index(self, corpus: Union[List[str], Dict[str, str]]) -> None:
        """
        Builds the inverted index and document lengths.

        After building with fast ``defaultdict``s, the structures are
        *frozen* into compact ``array.array``-backed objects that use
        ~12× less RAM per posting entry.
        """
        texts, self.id_map = self._normalize_corpus(corpus)

        if not texts:
            raise YenyEmptyCorpusError("Cannot index data: the corpus is empty.")

        self.total_docs = len(texts)
        if self.total_docs == 0:
            return

        if _native.USING_NATIVE_INDEXING and _native.native_module is not None:
            effective_preprocessor = (
                CharNgramTokenizer(3)
                if self.preprocessor is _default_lite_preprocessor
                else self.preprocessor
            )
            bundle = build_fused_index_bundle(
                texts, effective_preprocessor, compute_norms=False,
            )
            self.index = bundle.index
            self.doc_lengths = bundle.doc_lengths
            return

        # 1. Preprocess with the configured preprocessor.
        tokenized = parallel_preprocess(
            texts, self.preprocessor, SimpleTokenizer(),
        )

        # 2. Build compact inverted index directly
        self.index = build_idx_func(tokenized)

        # 3. Calculate document lengths
        raw_doc_lengths = get_doc_len(self.index, self.total_docs)

        # 4. Freeze doc_lengths to compact structure
        self.doc_lengths = freeze_doc_lengths(raw_doc_lengths, self.total_docs)
        del tokenized, raw_doc_lengths

    def search(self, query: Union[str, List[str]], top_k: int = 10) -> List[Tuple[DocId, float]]:
        """Rank documents by normalized term frequency using linear TAAT."""
        if isinstance(query, str):
            query = self.preprocessor(query)
            if isinstance(query, str):
                query = SimpleTokenizer()(query)

        if (top_k is not None and top_k <= 0) or not query or not self.index:
            return []

        # 1. Aggregate duplicate query terms and fetch each postings list once
        term_weights: Dict[str, int] = {}
        for token in query:
            term_weights[token] = term_weights.get(token, 0) + 1

        index_get = self.index.get
        term_postings: List[Tuple[Any, int]] = []
        for token, weight in term_weights.items():
            postings = index_get(token)
            if postings is not None and len(postings) > 0:
                term_postings.append((postings, weight))

        if not term_postings:
            return []

        # 2. Extract contiguous doc_lengths buffer for native or fast Python reads
        dl_obj = self.doc_lengths
        dl_type = type(dl_obj)
        dl_buf = None
        is_native_dl = False
        if dl_type is CompactDocLengths:
            dl_buf = dl_obj._data
            is_native_dl = True
        elif dl_type is MmapDocLengths:
            dl_buf = dl_obj._view
            is_native_dl = True
        else:
            dl_buf = getattr(dl_obj, "_data", None)
            if dl_buf is None:
                dl_buf = getattr(dl_obj, "_view", None)

        native_mod = _native.native_module
        if is_native_dl and _native.USING_NATIVE_SCORING and native_mod is not None and dl_buf is not None:
            total_docs = self.total_docs
            limit = total_docs if total_docs < len(dl_buf) else len(dl_buf)
            if limit > 0:
                native_postings: List[Tuple[Any, Any]] = []
                native_weights: List[float] = []
                can_native = True
                for postings, weight in term_postings:
                    p_type = type(postings)
                    if p_type is CompactPostings:
                        ids_buf = postings._doc_ids
                        frq_buf = postings._freqs
                    elif p_type is MmapPostings:
                        ids_buf = postings._ids_view
                        frq_buf = postings._frq_view
                    else:
                        can_native = False
                        break
                    if ids_buf[0] < 0 or ids_buf[-1] >= limit:
                        can_native = False
                        break
                    native_postings.append((ids_buf, frq_buf))
                    native_weights.append(float(weight))
                if can_native:
                    ranked = native_mod.score_lite_taat(
                        native_postings, native_weights, dl_buf, total_docs, top_k
                    )
                    id_get = self.id_map.get
                    mapped: List[Tuple[DocId, float]] = []
                    for doc_id, score in ranked:
                        ext_id = id_get(doc_id)
                        if ext_id is None:
                            continue
                        mapped.append((ext_id, score))
                    return mapped

        use_fast_dl = False
        if dl_buf is not None:
            dl_len = len(dl_buf)
            use_fast_dl = True
            for postings, _ in term_postings:
                ids = getattr(postings, "_doc_ids", None)
                if ids is None:
                    ids = getattr(postings, "_ids_view", None)
                if ids is None or ids[0] < 0 or ids[-1] >= dl_len:
                    use_fast_dl = False
                    break

        # 3. Linear Term-at-a-Time scoring + bounded heapq.nlargest selection
        if len(term_postings) == 1:
            postings, weight = term_postings[0]
            if use_fast_dl:
                if weight == 1:
                    scored_iter = (
                        (freq / dl, -doc_id)
                        for doc_id, freq in postings.items()
                        if freq > 0 and (dl := dl_buf[doc_id]) > 0
                    )
                else:
                    scored_iter = (
                        ((freq * weight) / dl, -doc_id)
                        for doc_id, freq in postings.items()
                        if freq > 0 and (dl := dl_buf[doc_id]) > 0
                    )
            else:
                dl_get = self.doc_lengths.get
                scored_iter = (
                    ((freq * weight) / dl, -doc_id)
                    for doc_id, freq in postings.items()
                    if freq > 0 and (dl := dl_get(doc_id, 0)) > 0
                )
            candidate_count = len(postings)
        else:
            first_postings, first_weight = term_postings[0]
            if first_weight == 1:
                accum: Dict[int, int] = {
                    doc_id: freq
                    for doc_id, freq in first_postings.items()
                    if freq > 0
                }
            else:
                accum = {
                    doc_id: freq * first_weight
                    for doc_id, freq in first_postings.items()
                    if freq > 0
                }
            accum_get = accum.get
            for postings, weight in term_postings[1:]:
                if weight == 1:
                    for doc_id, freq in postings.items():
                        if freq > 0:
                            accum[doc_id] = accum_get(doc_id, 0) + freq
                else:
                    for doc_id, freq in postings.items():
                        if freq > 0:
                            accum[doc_id] = accum_get(doc_id, 0) + freq * weight

            if not accum:
                return []

            if use_fast_dl:
                scored_iter = (
                    (raw_tf / dl, -doc_id)
                    for doc_id, raw_tf in accum.items()
                    if raw_tf > 0 and (dl := dl_buf[doc_id]) > 0
                )
            else:
                dl_get = self.doc_lengths.get
                scored_iter = (
                    (raw_tf / dl, -doc_id)
                    for doc_id, raw_tf in accum.items()
                    if raw_tf > 0 and (dl := dl_get(doc_id, 0)) > 0
                )
            candidate_count = len(accum)

        if top_k is not None and top_k < candidate_count:
            top = heapq.nlargest(top_k, scored_iter)
        else:
            top = sorted(scored_iter, reverse=True)

        # 4. Map internal indices back to original IDs (skip tombstones)
        id_get = self.id_map.get
        mapped: List[Tuple[DocId, float]] = []
        for score, neg_doc_id in top:
            ext_id = id_get(-neg_doc_id)
            if ext_id is None:
                continue
            mapped.append((ext_id, score))
        return mapped

    def persist(self, name: str) -> None:
        """
        Packages the current state and sends it to storage.

        When the storage backend is :class:`MetadataStorage`, only
        lightweight metadata (total_docs, id_type, engine_name) is
        written — heavy index data is skipped because it lives in
        ``.yny`` files.

        Otherwise, compact structures are *thawed* back to regular
        dicts for JSON serialization.  The in-memory engine keeps the
        compact versions — only the serialization copy is inflated.
        """
        if not self.storage:
            raise ValueError("No storage adapter configured in the engine.")

        from ..storage.metadata_storage import MetadataStorage
        if isinstance(self.storage, MetadataStorage):
            # Metadata-only persist: skip heavy index serialization
            state = {
                "total_docs": self.total_docs,
                "id_type": self.id_type,
                "engine_name": self.name,
            }
            self.storage.save(state, name)
            return

        # Thaw compact structures → regular dicts for storage
        from ..utils.mmap_storage import MmapPostings, LazyIndex
        if self.index:
            sample = next(iter(self.index.values()))
            if isinstance(sample, CompactPostings):
                serializable_index = thaw_index(self.index)
            elif isinstance(sample, MmapPostings) or isinstance(self.index, LazyIndex):
                serializable_index = {
                    tok: p.to_dict() for tok, p in self.index.items()
                }
            else:
                serializable_index = self.index
        else:
            serializable_index = self.index
        from ..utils.mmap_storage import MmapDocLengths, MmapIdMap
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
        """
        Loads a saved state and reconstructs the engine.

        Raw dicts from storage are immediately frozen into compact
        structures to minimise steady-state RAM.
        """
        if not self.storage:
            raise ValueError("No storage adapter configured in the engine.")

        state = self.storage.load(name)

        raw_index = state["index"]
        self.total_docs = state["total_docs"]
        raw_doc_lengths = state["doc_lengths"]
        raw_id_map = state.get("id_map", {i: i for i in range(self.total_docs)})
        self.id_type = state.get("id_type", "none")

        # Normalize id_map keys to int (JSON deserializes keys as str)
        self.id_map = {int(k): v for k, v in raw_id_map.items()}

        # Freeze to compact structures
        self.index = freeze_index(raw_index)
        self.doc_lengths = freeze_doc_lengths(raw_doc_lengths, self.total_docs)
        del raw_index, raw_doc_lengths

    # Mmap => mutable promotion

    def _ensure_mutable(self) -> None:
        """Promote mmap-backed read-only structures to mutable containers.

        After ``load_mmap()`` the engine's ``id_map``, ``doc_lengths``
        and ``index`` are backed by read-only memoryviews.  This method
        materialises them into regular Python dicts so that
        ``add_documents()`` can mutate them safely.

        The underlying mmap handle (if any) is closed afterwards — the
        engine is fully self-contained in the Python heap.
        """
        if isinstance(self.id_map, MmapIdMap):
            self.id_map = self.id_map.to_dict()
        if isinstance(self.doc_lengths, MmapDocLengths):
            self.doc_lengths = self.doc_lengths.to_dict()
        if isinstance(self.index, LazyIndex):
            self.index = dict(self.index.items())
        # Release the mmap file descriptor — data is now in Python heap
        if self._yny_handle is not None:
            self._yny_handle.close()
            self._yny_handle = None

    # Incremental indexing

    def add_documents(self, new_docs: Union[List[str], Dict[Any, str]]) -> None:
        """
        Incrementally add new documents to the existing index.

        Builds a temporary dict-based delta, merges it into the
        existing compact postings, and re-freezes.  Because deltas
        are typically small (<1 % of the corpus), the temporary RAM
        spike is negligible.

        Args:
            new_docs: New documents to add. Supports the same formats
                as ``build_index``:

                - ``List[str]``: IDs continue from ``self.total_docs``.
                - ``Dict[Any, str]``: Preserves original keys.

        Note:
            Call ``persist()`` or ``Yeny.save()`` afterwards to
            persist the updated index to storage.
        """
        # Promote mmap read-only structures to mutable dicts if needed
        self._ensure_mutable()

        # Determine the starting internal id for new documents
        start_id = self.total_docs

        # Normalize new documents
        if isinstance(new_docs, dict):
            new_texts = list(new_docs.values())
            new_keys = list(new_docs.keys())
            for i, key in enumerate(new_keys):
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

        # Preprocess new documents (parallel when large enough)
        tokenized_new = parallel_preprocess(
            new_texts, self.preprocessor, SimpleTokenizer(),
        )

        # Build a small delta index (regular dicts — fast for mutation)
        delta: Dict[str, Dict[int, int]] = {}
        new_doc_lengths: Dict[int, int] = {}

        for i, tokens in enumerate(tokenized_new):
            doc_id = start_id + i
            new_doc_lengths[doc_id] = len(tokens)
            for token in tokens:
                if token not in delta:
                    delta[token] = {}
                delta[token][doc_id] = delta[token].get(doc_id, 0) + 1

        # Merge delta into existing compact index
        for token, new_postings in delta.items():
            existing = self.index.get(token)
            if existing is None:
                # Brand-new token — freeze directly
                self.index[token] = CompactPostings.from_dict(new_postings)
            else:
                # Merge: thaw existing → update → re-freeze
                merged = existing.to_dict() if isinstance(existing, CompactPostings) else dict(existing)
                merged.update(new_postings)
                self.index[token] = CompactPostings.from_dict(merged)

        # Extend compact doc_lengths
        for doc_id, length in new_doc_lengths.items():
            self.doc_lengths[doc_id] = length

        self.total_docs += len(new_texts)

    def remove_documents(self, doc_ids: List[Any]) -> int:
        """Remove documents by original IDs (tombstone + postings purge).

        This operation is designed for occasional maintenance deletes.
        It avoids reindexing the full shard while keeping compatibility
        with mmap persistence.

        Args:
            doc_ids: Original document IDs to remove.

        Returns:
            Number of documents removed.
        """
        if not doc_ids or not self.index:
            return 0

        # Promote mmap-backed structures to mutable dicts if needed.
        self._ensure_mutable()

        target = {str(v) for v in doc_ids}
        remove_internal = {
            int(i)
            for i, ext in self.id_map.items()
            if ext is not None and str(ext) in target
        }
        if not remove_internal:
            return 0

        # Remove doc IDs from every token postings list.
        for token in list(self.index.keys()):
            postings = self.index[token]
            if isinstance(postings, CompactPostings):
                p_dict = postings.to_dict()
            else:
                p_dict = dict(postings)

            for rid in remove_internal:
                p_dict.pop(rid, None)

            if p_dict:
                self.index[token] = CompactPostings.from_dict(p_dict)
            else:
                del self.index[token]

        # Tombstone metadata entries (keep internal ID space stable).
        for rid in remove_internal:
            self.doc_lengths[rid] = 0
            self.id_map[rid] = None

        return len(remove_internal)

    # Binary / mmap interface

    def save_binary(self, path: str) -> None:
        """Serialise this engine to a ``.yny`` (Yeny Compact Shard) file.

        The resulting file is designed for subsequent ``load_mmap()``
        calls — the OS page-cache replaces the Python heap for all
        heavy arrays (postings + doc-lengths).

        Args:
            path: Absolute path for the output file (should end in
                ``.yny``).  Parent directories are created automatically.
        """
        save_yny(path, self)

    def load_mmap(self, path: str) -> None:
        """Load engine state from a ``.yny`` file using memory-mapped I/O.

        After this call the engine is ready to search.  The inverted
        index and doc-length arrays live in the OS page-cache, not on
        the Python heap — RAM usage is near-zero (only the vocabulary
        keys and ``id_map`` remain in Python memory).

        Call :meth:`close_mmap` (or let the engine be garbage-collected)
        to release the underlying file handle and mmap.

        Args:
            path: Path to a ``.yny`` file previously created by
                :meth:`save_binary`.
        """
        # If there is an existing mmap handle, close it first
        self.close_mmap()

        handle = open_yny(path)
        self._yny_handle = handle

        # Transfer state into the engine's public attributes
        self.index = handle.index
        self.doc_lengths = handle.doc_lengths
        self.total_docs = handle.total_docs
        self.id_map = handle.id_map
        self.id_type = handle.id_type

    def close_mmap(self) -> None:
        """Release the mmap handle and OS file descriptor.

        After this call the engine's ``index`` and ``doc_lengths`` are
        set to empty containers — the engine is no longer searchable
        until a new ``load_mmap()`` or ``load_engine()`` is called.

        Safe to call multiple times or when no mmap is active.
        """
        if self._yny_handle is not None:
            self._yny_handle.close()
            self._yny_handle = None
            self.index = {}
            self.doc_lengths = None
            self.id_map = {}
