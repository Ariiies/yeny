import array
import heapq
from math import log, sqrt
from typing import Any, List, Dict, Tuple, Optional, Union
from .base import BaseEngine, DocId

# import utils functions 
from ..utils.index.core import build_index as build_idx_func
from ..utils.index.native import build_fused_index_bundle
from ..utils.index.stats import get_doc_len, compute_idf
from ..utils.math.core import sort_results
from ..utils.nlp import SimpleTokenizer
from ..utils.compact import (
    CompactPostings,
    CompactDocLengths,
    CompactDocNorms,
    freeze_index,
    thaw_index,
    freeze_doc_lengths,
    freeze_doc_norms,
)
from ..utils.mmap_storage import (
    save_yny, open_yny, YnyHandle,
    MmapIdMap, MmapDocLengths, MmapDocNorms, LazyIndex, MmapPostings,
)
from .. import _native
from ..utils.parallel import parallel_preprocess
from ..exceptions import YenyEmptyCorpusError

class CoreEngine(BaseEngine):
    """
    The heart of Yeny.
    Uses pure Python dictionaries and math for reliable, dependency-free searching.
    """

    # CoreEngine defaults to WordTokenizer (inherited from BaseEngine fallback)
    _default_preprocessor = None  # → falls through to WordTokenizer in BaseEngine

    def __init__(self, storage: Optional[Any] = None, preprocessor: Optional[Any] = None):
        super().__init__(storage=storage, preprocessor=preprocessor)
        # Store only scalar L2 norms in a contiguous float64 buffer
        self.doc_norms: Union[CompactDocNorms, MmapDocNorms, Dict[int, float]] = {}
        self._yny_handle: Optional[YnyHandle] = None

    @property
    def name(self) -> str:
        return "CoreEngine"

    def build_index(self, corpus: Union[List[str], Dict[str, str]]) -> None:
        """
        Builds the inverted index and pre-calculates all document vectors.
        
        Accepts two input formats:
        - List[str]: Simple list of documents
        - Dict[str, str]: Dictionary with {id: text} for custom IDs
        
        When using Dict input, search results will return the original keys
        instead of sequential integers.
        """
        # Normalize input: separate texts from IDs
        texts, self.id_map = self._normalize_corpus(corpus)

        if not texts:
           raise YenyEmptyCorpusError("Cannot index data: the corpus is empty.")
        
        self.total_docs = len(texts)
        if self.total_docs == 0:
            return

        if _native.USING_NATIVE_INDEXING and _native.native_module is not None:
            bundle = build_fused_index_bundle(
                texts, self.preprocessor, compute_norms=True,
            )
            assert bundle.doc_norms is not None
            self.index = bundle.index
            self.doc_lengths = bundle.doc_lengths
            self.doc_norms = bundle.doc_norms
            return

        # 1. Preprocess with the configured preprocessor.
        tokenized = parallel_preprocess(
            texts, self.preprocessor, SimpleTokenizer(),
        )

        # 2. Build compact inverted index directly
        self.index = build_idx_func(tokenized)

        # 3. Calculate and freeze document lengths before norm computation
        raw_doc_lengths = get_doc_len(self.index, self.total_docs)
        self.doc_lengths = freeze_doc_lengths(raw_doc_lengths, self.total_docs)
        del raw_doc_lengths

        # 4. Pre-calculate L2 norms of TF-IDF vectors into CompactDocNorms
        self._precompute_norms()

    def _precompute_norms(self, start_id: int = 0) -> None:
        """Compute L2 norms of TF-IDF vectors in O(sum(|postings|)).

        Args:
            start_id: Only compute norms for doc_ids >= start_id
                (used by incremental ``add_documents``).
        """
        total_docs = self.total_docs
        dl_buf = getattr(self.doc_lengths, "_data", None)
        if dl_buf is None:
            dl_buf = getattr(self.doc_lengths, "_view", None)
        dl_get = self.doc_lengths.get

        if start_id == 0:
            norms = array.array("d", bytes(8 * total_docs))
            dl_len = len(dl_buf) if dl_buf is not None else 0
            for postings in self.index.values():
                df = len(postings)
                idf = log((total_docs + 1) / (df + 1)) + 1.0
                for doc_id, freq in postings.items():
                    dl = (
                        dl_buf[doc_id]
                        if dl_buf is not None and 0 <= doc_id < dl_len
                        else dl_get(doc_id, 0)
                    )
                    if dl == 0:
                        continue
                    score = (freq / dl) * idf
                    norms[doc_id] += score * score
            for i, sq in enumerate(norms):
                if sq > 0.0:
                    norms[i] = sqrt(sq)
            self.doc_norms = CompactDocNorms(norms)
            return

        norm_sq: Dict[int, float] = {}
        for postings in self.index.values():
            df = len(postings)
            idf = log((total_docs + 1) / (df + 1)) + 1.0
            for doc_id, freq in postings.items():
                if doc_id < start_id:
                    continue
                dl = dl_get(doc_id, 0)
                if dl == 0:
                    continue
                score = (freq / dl) * idf
                norm_sq[doc_id] = norm_sq.get(doc_id, 0.0) + score * score
        for doc_id, sq in norm_sq.items():
            self.doc_norms[doc_id] = sqrt(sq)

    def search(self, query: Union[str, List[str]], top_k: int = 10) -> List[Tuple[DocId, float]]:
        """Rank documents by TF-IDF cosine similarity using linear TAAT."""
        if isinstance(query, str):
            query = self.preprocessor(query)
            if isinstance(query, str):
                query = SimpleTokenizer()(query)

        if (top_k is not None and top_k <= 0) or not query or not self.index:
            return []

        # 1. Count query tokens and hoist postings + IDF weights once per query
        q_len = len(query)
        counts: Dict[str, int] = {}
        for token in query:
            counts[token] = counts.get(token, 0) + 1

        index_get = self.index.get
        total_docs_plus_1 = self.total_docs + 1
        raw_terms: List[Tuple[Any, float]] = []
        query_norm_sq = 0.0
        for token, count in counts.items():
            postings = index_get(token)
            if postings is None:
                continue
            df = len(postings)
            if df == 0:
                continue
            idf = log(total_docs_plus_1 / (df + 1)) + 1.0
            q_score = (count / q_len) * idf
            query_norm_sq += q_score * q_score
            raw_terms.append((postings, q_score * idf))

        if not raw_terms or query_norm_sq == 0.0:
            return []

        query_norm = sqrt(query_norm_sq)
        term_postings = [(p, w / query_norm) for p, w in raw_terms]

        # 2. Extract contiguous buffers for native or O(1) unchecked inner-loop reads
        dl_obj = self.doc_lengths
        dl_type = type(dl_obj)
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

        norms_obj = self.doc_norms
        norms_type = type(norms_obj)
        is_native_norms = False
        if norms_type is CompactDocNorms:
            norms_buf = norms_obj._data
            is_native_norms = True
        elif norms_type is MmapDocNorms:
            norms_buf = norms_obj._view
            is_native_norms = True
        else:
            norms_buf = getattr(norms_obj, "_data", None)
            if norms_buf is None:
                norms_buf = getattr(norms_obj, "_view", None)

        native_mod = _native.native_module
        if (
            is_native_dl
            and is_native_norms
            and _native.USING_NATIVE_SCORING
            and native_mod is not None
            and dl_buf is not None
            and norms_buf is not None
        ):
            total_docs = self.total_docs
            limit = min(total_docs, len(dl_buf), len(norms_buf))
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
                    native_weights.append(weight)
                if can_native:
                    ranked = native_mod.score_core_taat(
                        native_postings,
                        native_weights,
                        dl_buf,
                        norms_buf,
                        total_docs,
                        top_k,
                    )
                    id_get = self.id_map.get
                    mapped: List[Tuple[DocId, float]] = []
                    for doc_id, score in ranked:
                        ext_id = id_get(doc_id)
                        if ext_id is None:
                            continue
                        mapped.append((ext_id, score))
                    return mapped

        use_fast_buf = False
        if dl_buf is not None and norms_buf is not None:
            dl_len = len(dl_buf)
            norms_len = len(norms_buf)
            use_fast_buf = True
            for postings, _ in term_postings:
                ids = getattr(postings, "_doc_ids", None)
                if ids is None:
                    ids = getattr(postings, "_ids_view", None)
                if ids is None or ids[0] < 0 or ids[-1] >= dl_len or ids[-1] >= norms_len:
                    use_fast_buf = False
                    break

        # 3. Linear Term-at-a-Time scoring + bounded heapq.nlargest selection
        if len(term_postings) == 1:
            postings, weight = term_postings[0]
            if use_fast_buf:
                scored_iter = (
                    ((freq * weight) / (dl * doc_norm), -doc_id)
                    for doc_id, freq in postings.items()
                    if freq > 0 and (doc_norm := norms_buf[doc_id]) > 0.0 and (dl := dl_buf[doc_id]) > 0
                )
            else:
                dl_get = self.doc_lengths.get
                norms_get = self.doc_norms.get
                scored_iter = (
                    ((freq * weight) / (dl * doc_norm), -doc_id)
                    for doc_id, freq in postings.items()
                    if freq > 0 and (doc_norm := norms_get(doc_id, 0.0)) > 0.0 and (dl := dl_get(doc_id, 0)) > 0
                )
            candidate_count = len(postings)
        else:
            first_postings, first_weight = term_postings[0]
            accum = {
                doc_id: freq * first_weight
                for doc_id, freq in first_postings.items()
                if freq > 0
            }
            accum_get = accum.get
            for postings, weight in term_postings[1:]:
                for doc_id, freq in postings.items():
                    if freq > 0:
                        accum[doc_id] = accum_get(doc_id, 0.0) + freq * weight

            if not accum:
                return []

            if use_fast_buf:
                scored_iter = (
                    (raw_dot / (dl * doc_norm), -doc_id)
                    for doc_id, raw_dot in accum.items()
                    if raw_dot > 0.0 and (doc_norm := norms_buf[doc_id]) > 0.0 and (dl := dl_buf[doc_id]) > 0
                )
            else:
                dl_get = self.doc_lengths.get
                norms_get = self.doc_norms.get
                scored_iter = (
                    (raw_dot / (dl * doc_norm), -doc_id)
                    for doc_id, raw_dot in accum.items()
                    if raw_dot > 0.0 and (doc_norm := norms_get(doc_id, 0.0)) > 0.0 and (dl := dl_get(doc_id, 0)) > 0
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

    def _build_query_vector(self, query_tokens: List[str]) -> Dict[str, float]:
        """Creates a TF-IDF sparse vector for the query."""
        query_vec = {}
        q_len = len(query_tokens)
        
        # Count terms in the query
        counts = {}
        for t in query_tokens:
            counts[t] = counts.get(t, 0) + 1
            
        for token, count in counts.items():
            if token in self.index:
                # TF of the query / length of the query
                tf = count / q_len
                # compute_idf imported at top of file
                idf = compute_idf(token, self.index, self.total_docs)
                query_vec[token] = tf * idf
                
        return query_vec
    
    def persist(self, name: str) -> None:
        """Packages the current state and sends it to storage.

        When the storage backend is :class:`MetadataStorage`, only
        lightweight metadata (total_docs, id_type, engine_name) is
        written — heavy index data is skipped because it lives in
        ``.yny`` files.

        Otherwise, compact structures are *thawed* back to regular dicts for
        serialization.  The in-memory engine keeps the compact
        versions — only the serialization copy is inflated.
        """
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

        # Thaw compact / mmap structures → regular dicts for storage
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
        serializable_doc_lengths = (
            self.doc_lengths.to_dict()
            if isinstance(self.doc_lengths, (CompactDocLengths, MmapDocLengths))
            else self.doc_lengths
        )
        serializable_doc_norms = (
            self.doc_norms.to_dict()
            if isinstance(self.doc_norms, (CompactDocNorms, MmapDocNorms))
            else self.doc_norms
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
            "doc_norms": serializable_doc_norms,
            "id_map": serializable_id_map,
            "id_type": self.id_type,
            "engine_name": self.name,
        }
        self.storage.save(state, name)

    def load_engine(self, name: str) -> None:
        """Loads a saved state and reconstructs the engine.

        Raw dicts from storage are frozen into compact structures
        to minimise steady-state RAM.
        """
        if not self.storage:
            raise ValueError("No storage adapter configured in the engine.")

        state = self.storage.load(name)

        raw_index = state["index"]
        self.total_docs = state["total_docs"]
        raw_doc_lengths = state["doc_lengths"]
        raw_id_map = state.get("id_map", {i: i for i in range(self.total_docs)})
        self.id_type = state.get("id_type", "none")

        # Normalize keys to int (JSON deserializes dict keys as str)
        self.id_map = {int(k): v for k, v in raw_id_map.items()}

        # Freeze to compact structures
        self.index = freeze_index(raw_index)
        self.doc_lengths = freeze_doc_lengths(raw_doc_lengths, self.total_docs)
        del raw_index, raw_doc_lengths

        # Load norms (new format) or recompute from old doc_vectors
        raw_norms = state.get("doc_norms")
        if raw_norms:
            self.doc_norms = freeze_doc_norms(raw_norms, self.total_docs)
        else:
            raw_vecs = state.get("doc_vectors", {})
            if raw_vecs:
                legacy_norms = {
                    int(k): sqrt(sum(s * s for s in v.values()))
                    for k, v in raw_vecs.items()
                }
                self.doc_norms = freeze_doc_norms(legacy_norms, self.total_docs)
            else:
                self._precompute_norms()

    # Mmap-backed structures promotion

    def _ensure_mutable(self) -> None:
        """Promote mmap-backed read-only structures to mutable containers.

        After ``load_mmap()`` the engine's ``id_map``, ``doc_lengths``,
        ``doc_norms``, and ``index`` are backed by read-only memoryviews.
        This method materialises them into regular Python dicts so that
        ``add_documents()`` / ``remove_documents()`` can mutate safely.
        """
        if isinstance(self.id_map, MmapIdMap):
            self.id_map = self.id_map.to_dict()
        if isinstance(self.doc_lengths, (MmapDocLengths, CompactDocLengths)):
            self.doc_lengths = (
                self.doc_lengths.to_dict()
                if hasattr(self.doc_lengths, 'to_dict')
                else dict(self.doc_lengths.items())
            )
        if isinstance(self.doc_norms, (MmapDocNorms, CompactDocNorms)):
            self.doc_norms = self.doc_norms.to_dict()
        if isinstance(self.index, LazyIndex):
            # Materialise AND convert MmapPostings → CompactPostings
            # so the mmap file can be fully released (critical on Windows).
            raw = dict(self.index.items())
            self.index = {
                token: (CompactPostings.from_dict(dict(p.items()))
                        if isinstance(p, MmapPostings) else p)
                for token, p in raw.items()
            }
        if self._yny_handle is not None:
            self._yny_handle.close()
            self._yny_handle = None

    # Incremental indexing

    def add_documents(self, new_docs: Union[List[str], Dict[Any, str]]) -> None:
        """Incrementally add new documents to the existing index.

        Builds a delta, merges it into the compact index, and
        recomputes TF-IDF vectors **only** for the new documents.
        Existing vectors are kept as-is — their IDF component becomes
        slightly stale but remains a good approximation until the next
        full rebuild.

        Args:
            new_docs: New documents to add (same formats as
                ``build_index``).
        """
        self._ensure_mutable()

        start_id = self.total_docs

        # Normalize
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

        tokenized_new = parallel_preprocess(
            new_texts, self.preprocessor, SimpleTokenizer(),
        )

        # Build delta index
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
                self.index[token] = CompactPostings.from_dict(new_postings)
            else:
                merged = existing.to_dict() if isinstance(existing, CompactPostings) else dict(existing)
                merged.update(new_postings)
                self.index[token] = CompactPostings.from_dict(merged)

        # Extend doc_lengths
        for doc_id, length in new_doc_lengths.items():
            self.doc_lengths[doc_id] = length

        self.total_docs += len(new_texts)

        # Compute L2 norms ONLY for new documents
        self._precompute_norms(start_id=start_id)

    def remove_documents(self, doc_ids: List[Any]) -> int:
        """Remove documents by original IDs (tombstone + postings purge).

        Purges postings, deletes TF-IDF vectors, and tombstones
        id_map entries.

        Args:
            doc_ids: Original document IDs to remove.

        Returns:
            Number of documents removed.
        """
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

        # Purge from postings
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

        # Tombstone metadata + remove norms
        for rid in remove_internal:
            self.doc_lengths[rid] = 0
            self.id_map[rid] = None
            self.doc_norms.pop(rid, None)

        return len(remove_internal)

    # Binary persistence (.yny) 

    def save_binary(self, path: str) -> None:
        """Serialise this engine to a ``.yny`` file (including doc_norms)."""
        save_yny(path, self)

    def load_mmap(self, path: str) -> None:
        """Load engine state from a ``.yny`` file using memory-mapped I/O.

        The inverted index, doc_lengths, and id_map are backed by
        zero-copy mmap views.  ``doc_norms`` are loaded from the
        .yny header or recomputed from the index.
        """
        self.close_mmap()
        handle = open_yny(path)
        self._yny_handle = handle
        self.index = handle.index
        self.doc_lengths = handle.doc_lengths
        self.total_docs = handle.total_docs
        self.id_map = handle.id_map
        self.id_type = handle.id_type

        # Load doc_norms from .yny if stored, otherwise recompute
        stored_norms = getattr(handle, "doc_norms", None)
        if stored_norms:
            self.doc_norms = stored_norms
        else:
            self._ensure_mutable()
            self._precompute_norms()

    def close_mmap(self) -> None:
        """Release the mmap handle and OS file descriptor."""
        if self._yny_handle is not None:
            self._yny_handle.close()
            self._yny_handle = None
            self.index = {}
            self.doc_lengths = None
            self.id_map = {}
            self.doc_norms = {}