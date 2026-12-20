import json

import pytest

import yeny
import yeny.engines
from yeny import MetadataStorage, SearchResponse, Yeny
from yeny._internals import _ENGINE_REGISTRY
from yeny.config import YenyOptions
from yeny.engines.base import BaseEngine
from yeny.engines.core import CoreEngine
from yeny.engines.lite import LiteEngine
from yeny.exceptions import YenyEmptyCorpusError
from yeny.storage.memory_storage import MemoryStorage
from yeny.utils.compact import CompactPostings
from yeny.utils.mmap_storage import MAGIC, LazyIndex, MmapDocLengths
from yeny.utils.nlp import WordTokenizer


def _make_engine(storage=None, preprocessor=None):
    from yeny.engines.count import CountEngine

    return CountEngine(storage=storage, preprocessor=preprocessor)


@pytest.mark.unit
class TestCountEngineContract:
    def test_count_engine_is_exported_and_registered(self):
        from yeny.engines import CountEngine as ExportedCountEngine
        from yeny.engines.count import CountEngine

        assert CountEngine is ExportedCountEngine
        assert issubclass(CountEngine, BaseEngine)
        assert CountEngine().name == "CountEngine"
        assert _ENGINE_REGISTRY["count"] is CountEngine


@pytest.mark.unit
class TestCountEngineScoring:
    def test_build_index_populates_compact_postings(self):
        engine = _make_engine(preprocessor=WordTokenizer())

        engine.build_index([
            "Python Python is versatile",
            "JavaScript dominates the frontend",
        ])

        assert engine.total_docs == 2
        assert "python" in engine.index
        assert isinstance(engine.index["python"], CompactPostings)
        assert engine.index["python"].get(0) == 2
        assert engine.doc_lengths.get(0) == 4

    def test_search_ranks_by_raw_term_frequency_count_list_corpus(self):
        engine = _make_engine(preprocessor=WordTokenizer())
        engine.build_index([
            "python",
            "python python python",
            "java only",
            "python python",
        ])

        results = engine.search("python", top_k=10)

        assert results == [(1, 3.0), (3, 2.0), (0, 1.0)]

    def test_search_ranks_by_raw_term_frequency_count_dict_corpus(self):
        engine = _make_engine(preprocessor=WordTokenizer())
        engine.build_index({
            "d_low": "python",
            "d_high": "python python python",
            "d_mid": "python python",
        })

        results = engine.search("python", top_k=10)

        assert results == [("d_high", 3.0), ("d_mid", 2.0), ("d_low", 1.0)]

    def test_raw_count_does_not_normalize_by_document_length(self):
        engine = _make_engine(preprocessor=WordTokenizer())
        engine.build_index({
            "short": "python",
            "long": "python alpha beta gamma delta python epsilon zeta eta python",
        })

        results = engine.search("python", top_k=10)

        assert results == [("long", 3.0), ("short", 1.0)]

    def test_multi_term_query_accumulates_counts_across_tokens(self):
        engine = _make_engine(preprocessor=WordTokenizer())
        engine.build_index({
            "doc1": "python python search",
            "doc2": "python search search search",
            "doc3": "java database",
            "doc4": "search",
        })

        results = engine.search("python search", top_k=10)

        assert results == [("doc2", 4.0), ("doc1", 3.0), ("doc4", 1.0)]

    def test_pretokenized_list_query_matches_string_query(self):
        engine = _make_engine(preprocessor=WordTokenizer())
        engine.build_index({
            "doc1": "python python search",
            "doc2": "python search search search",
            "doc3": "java database",
            "doc4": "search",
        })

        assert engine.search(["python", "search"], top_k=5) == engine.search("python search", top_k=5)


@pytest.mark.unit
class TestCountEngineEdgeCases:
    def test_empty_corpus_raises_empty_corpus_error(self):
        engine = _make_engine(preprocessor=WordTokenizer())

        with pytest.raises(YenyEmptyCorpusError):
            engine.build_index([])
        with pytest.raises(YenyEmptyCorpusError):
            engine.build_index({})

    def test_search_unindexed_engine_returns_empty_list(self):
        engine = _make_engine(preprocessor=WordTokenizer())

        assert engine.search("python") == []

    def test_empty_query_returns_empty_list(self):
        engine = _make_engine(preprocessor=WordTokenizer())
        engine.build_index(["python search engine"])

        assert engine.search("") == []
        assert engine.search("   ") == []
        assert engine.search([]) == []

    def test_out_of_vocabulary_query_returns_empty_list(self):
        engine = _make_engine(preprocessor=WordTokenizer())
        engine.build_index(["python search engine"])

        assert engine.search("nonexistent") == []
        assert engine.search(["missing", "tokens"]) == []

    def test_single_document_corpus(self):
        list_engine = _make_engine(preprocessor=WordTokenizer())
        list_engine.build_index(["python python rocks"])
        assert list_engine.total_docs == 1
        assert list_engine.search("python") == [(0, 2.0)]

        dict_engine = _make_engine(preprocessor=WordTokenizer())
        dict_engine.build_index({"only": "python python rocks"})
        assert dict_engine.total_docs == 1
        assert dict_engine.search("python") == [("only", 2.0)]

    def test_duplicate_terms_in_query_accumulate_counts(self):
        """Matches LiteEngine contract: score(d, Q) = sum(tf(t, d) for t in Q)."""
        engine = _make_engine(preprocessor=WordTokenizer())
        engine.build_index({
            "d1": "python",
            "d2": "python python",
        })

        results = engine.search("python python", top_k=10)

        assert results == [("d2", 4.0), ("d1", 2.0)]

    def test_top_k_limits_results(self):
        engine = _make_engine(preprocessor=WordTokenizer())
        engine.build_index([
            "python",
            "python python",
            "python python python",
            "python python python python",
        ])

        assert engine.search("python", top_k=0) == []
        assert engine.search("python", top_k=2) == [(3, 4.0), (2, 3.0)]
        assert engine.search("python", top_k=10) == [(3, 4.0), (2, 3.0), (1, 2.0), (0, 1.0)]

    def test_tied_scores_order_deterministically_by_insertion_order(self):
        engine = _make_engine(preprocessor=WordTokenizer())
        engine.build_index({
            "doc_a": "beta common",
            "doc_b": "alpha common",
            "doc_c": "alpha beta",
        })

        expected_common = [("doc_a", 1.0), ("doc_b", 1.0)]
        assert engine.search("common", top_k=10) == expected_common
        assert engine.search("common", top_k=10) == expected_common

        expected_pair = [("doc_c", 2.0), ("doc_a", 1.0), ("doc_b", 1.0)]
        assert engine.search("alpha beta", top_k=10) == expected_pair
        assert engine.search("beta alpha", top_k=10) == expected_pair


@pytest.mark.integration
class TestCountEngineFacadeAndPersistence:
    def test_yeny_facade_from_dict_in_memory(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        corpus = {
            "doc1": "python python search",
            "doc2": "python search search search",
            "doc3": "java database",
        }
        yn = Yeny.from_dict(
            corpus,
            name="count_dict",
            engine="count",
            persist=False,
            preprocessor=WordTokenizer(),
        )
        try:
            assert yn.is_in_memory is True
            assert yn.is_indexed is True
            assert yn.engine.name == "CountEngine"

            response = yn.search("python search", top_k=5)
            assert isinstance(response, SearchResponse)
            assert response.engine == "CountEngine"
            assert [(r.doc_id, r.score, r.rank) for r in response.results] == [
                ("doc2", 4.0, 1),
                ("doc1", 3.0, 2),
            ]
        finally:
            yn.close()

        assert list(tmp_path.iterdir()) == []

    def test_yeny_facade_from_list_in_memory(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        yn = Yeny.from_list(
            ["python", "python python"],
            name="count_list",
            engine="count",
            persist=False,
        )
        try:
            response = yn.search("python", top_k=5)
            assert isinstance(response, SearchResponse)
            assert response.engine == "CountEngine"
            assert [r.doc_id for r in response.results] == [1, 0]
            assert [r.score for r in response.results] == [2.0, 1.0]
        finally:
            yn.close()

        assert list(tmp_path.iterdir()) == []

    def test_yeny_facade_explicit_memory_storage(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        corpus = {"a": "python", "b": "python python"}
        yn = Yeny(
            name="count_mem",
            engine="count",
            storage=MemoryStorage(),
            autoload=False,
            preprocessor=WordTokenizer(),
        )
        try:
            yn.index(corpus)
            response = yn.search("python", top_k=5)
            assert [(r.doc_id, r.score) for r in response.results] == [("b", 2.0), ("a", 1.0)]
        finally:
            yn.close()

        assert list(tmp_path.iterdir()) == []

    def test_facade_yny_persistence_roundtrip(self, tmp_path):
        options = YenyOptions(storage_dir=str(tmp_path), binary_dir="auto")
        corpus = {
            "doc1": "python python search",
            "doc2": "python search search search",
            "doc3": "java database",
        }
        yn = Yeny.from_dict(
            corpus,
            name="count_persist",
            engine="count",
            options=options,
            preprocessor=WordTokenizer(),
        )
        try:
            assert isinstance(yn.storage, MetadataStorage)
            yny_dir = tmp_path / "yny"
            assert (yny_dir / "yeny_meta.db").exists()
            assert len(list(yny_dir.glob("count_persist__v*.yny"))) >= 1
            expected = [(r.doc_id, r.score) for r in yn.search("python search", top_k=5).results]
        finally:
            yn.close()

        reloaded = Yeny(
            name="count_persist",
            engine="count",
            options=options,
            preprocessor=WordTokenizer(),
        )
        try:
            assert reloaded.is_indexed is True
            assert reloaded.engine.name == "CountEngine"
            actual = [(r.doc_id, r.score) for r in reloaded.search("python search", top_k=5).results]
            assert actual == expected
        finally:
            reloaded.close()

    def test_engine_save_binary_and_load_mmap_roundtrip(self, tmp_path):
        yny_path = str(tmp_path / "count_direct.yny")
        engine = _make_engine(preprocessor=WordTokenizer())
        engine.build_index({
            "doc1": "python python search",
            "doc2": "python search search search",
            "doc3": "java database",
        })
        engine.save_binary(yny_path)

        reloaded = _make_engine(preprocessor=WordTokenizer())
        try:
            reloaded.load_mmap(yny_path)
            assert reloaded.total_docs == engine.total_docs
            assert reloaded.search("python search", top_k=5) == engine.search("python search", top_k=5)
        finally:
            reloaded.close_mmap()

    def test_engine_persist_and_load_memory_storage_roundtrip(self):
        storage = MemoryStorage()
        engine = _make_engine(storage=storage, preprocessor=WordTokenizer())
        engine.build_index({
            "doc1": "python python search",
            "doc2": "python search search search",
        })
        engine.persist("count_mem_rt")

        loaded = _make_engine(storage=storage, preprocessor=WordTokenizer())
        loaded.load_engine("count_mem_rt")

        assert loaded.search("python search", top_k=5) == engine.search("python search", top_k=5)
        assert isinstance(loaded.index["python"], CompactPostings)

    def test_default_yeny_engine_remains_core_engine(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        default_inst = Yeny(name="guard", autoload=False, storage=MemoryStorage())
        dict_inst = Yeny.from_dict({"d1": "python"}, name="guard_dict", persist=False)
        list_inst = Yeny.from_list(["python"], name="guard_list", persist=False)
        try:
            for inst in (default_inst, dict_inst, list_inst):
                assert isinstance(inst.engine, CoreEngine)
                assert inst.engine.name == "CoreEngine"
            assert _ENGINE_REGISTRY["core"] is CoreEngine
            assert _ENGINE_REGISTRY["lite"] is LiteEngine
        finally:
            default_inst.close()
            dict_inst.close()
            list_inst.close()

        assert list(tmp_path.iterdir()) == []


def _read_yny_header(path):
    with open(path, "rb") as fh:
        magic = fh.read(4)
        header_len = int.from_bytes(fh.read(4), "little")
        header = json.loads(fh.read(header_len).decode("utf-8"))
    return magic, header


@pytest.mark.integration
class TestCountEnginePersistenceAndCompatibility:
    def test_facade_yny_mmap_roundtrip_preserves_unbounded_scores_and_tie_order(self, tmp_path):
        options = YenyOptions(storage_dir=str(tmp_path), binary_dir="auto")
        corpus = {
            "doc_high": "alpha alpha beta beta",
            "doc_tie_a": "alpha gamma",
            "doc_tie_b": "beta delta",
            "doc_mid": "alpha beta",
        }
        yn = Yeny.from_dict(
            corpus,
            name="count_mmap_unbounded",
            engine="count",
            options=options,
            preprocessor=WordTokenizer(),
        )
        try:
            ab_mem = yn.search("alpha beta", top_k=10)
            ba_mem = yn.search("beta alpha", top_k=10)
            mem_ab = [(r.doc_id, r.score, r.rank) for r in ab_mem.results]
            mem_ba = [(r.doc_id, r.score, r.rank) for r in ba_mem.results]

            assert mem_ab == mem_ba == [
                ("doc_high", 4.0, 1),
                ("doc_mid", 2.0, 2),
                ("doc_tie_a", 1.0, 3),
                ("doc_tie_b", 1.0, 4),
            ]
            assert all(isinstance(r.score, float) for r in ab_mem.results)
            assert [r.doc_id for r in ab_mem.results if r.score >= 2.0] == [
                "doc_high",
                "doc_mid",
            ]
        finally:
            yn.close()

        reloaded = Yeny(
            name="count_mmap_unbounded",
            engine="count",
            options=options,
            preprocessor=WordTokenizer(),
        )
        try:
            assert isinstance(reloaded.engine.index, LazyIndex)
            assert isinstance(reloaded.engine.doc_lengths, MmapDocLengths)

            ab_reloaded = reloaded.search("alpha beta", top_k=10)
            ba_reloaded = reloaded.search("beta alpha", top_k=10)
            assert [(r.doc_id, r.score, r.rank) for r in ab_reloaded.results] == mem_ab
            assert [(r.doc_id, r.score, r.rank) for r in ba_reloaded.results] == mem_ba
            assert all(isinstance(r.score, float) for r in ab_reloaded.results)
            assert [r.doc_id for r in ab_reloaded.results if r.score >= 2.0] == [
                "doc_high",
                "doc_mid",
            ]
        finally:
            reloaded.close()

    def test_facade_yny_mmap_roundtrip_sequential_list_corpus(self, tmp_path):
        options = YenyOptions(storage_dir=str(tmp_path), binary_dir="auto")
        yn = Yeny.from_list(
            ["python", "python python python", "python python"],
            name="count_seq",
            engine="count",
            options=options,
            preprocessor=WordTokenizer(),
        )
        try:
            expected = [(r.doc_id, r.score, r.rank) for r in yn.search("python", top_k=10).results]
            assert expected == [(1, 3.0, 1), (2, 2.0, 2), (0, 1.0, 3)]
        finally:
            yn.close()

        reloaded = Yeny(
            name="count_seq",
            engine="count",
            options=options,
            preprocessor=WordTokenizer(),
        )
        try:
            assert isinstance(reloaded.engine.index, LazyIndex)
            actual = [(r.doc_id, r.score, r.rank) for r in reloaded.search("python", top_k=10).results]
            assert actual == expected
            assert all(isinstance(r.score, float) for r in reloaded.search("python", top_k=10).results)
        finally:
            reloaded.close()

    def test_yny_binary_layout_unchanged_for_core_lite_and_count(self, tmp_path):
        corpus = {
            "d1": "python python search",
            "d2": "python search search search",
            "d3": "java database",
        }
        core_path = tmp_path / "core.yny"
        lite_path = tmp_path / "lite.yny"
        count_path = tmp_path / "count.yny"

        core = CoreEngine(preprocessor=WordTokenizer())
        lite = LiteEngine(preprocessor=WordTokenizer())
        count = _make_engine(preprocessor=WordTokenizer())

        for eng, path in ((core, core_path), (lite, lite_path), (count, count_path)):
            eng.build_index(corpus)
            eng.save_binary(str(path))

        core_magic, core_header = _read_yny_header(core_path)
        lite_magic, lite_header = _read_yny_header(lite_path)
        count_magic, count_header = _read_yny_header(count_path)

        for magic, header in (
            (core_magic, core_header),
            (lite_magic, lite_header),
            (count_magic, count_header),
        ):
            assert magic == MAGIC
            assert header["payload_offset"] % 4096 == 0

        assert core_header["version"] == 3
        assert "doc_norms" in core_header
        assert lite_header["version"] == 2
        assert "doc_norms" not in lite_header
        assert count_header["version"] == 2
        assert "doc_norms" not in count_header
        assert count_header.keys() == lite_header.keys()

        core_mmap = CoreEngine(preprocessor=WordTokenizer())
        lite_mmap = LiteEngine(preprocessor=WordTokenizer())
        count_mmap = _make_engine(preprocessor=WordTokenizer())
        try:
            core_mmap.load_mmap(str(core_path))
            lite_mmap.load_mmap(str(lite_path))
            count_mmap.load_mmap(str(count_path))
            assert core_mmap.search("python search", top_k=5) == core.search("python search", top_k=5)
            assert lite_mmap.search("python search", top_k=5) == lite.search("python search", top_k=5)
            assert count_mmap.search("python search", top_k=5) == count.search("python search", top_k=5)
        finally:
            core_mmap.close_mmap()
            lite_mmap.close_mmap()
            count_mmap.close_mmap()

    def test_public_api_exports_remain_backward_compatible(self):
        expected_top_level = {
            "Yeny",
            "SearchResult",
            "SearchResponse",
            "SQLiteStorage",
            "MetadataStorage",
            "JSONStorage",
            "MemoryStorage",
            "AlchemyStorage",
            "YenyError",
            "YenyEmptyCorpusError",
            "YenyInvalidDocumentError",
            "YenyEngineError",
            "YenySearchError",
            "IndexWorker",
            "SourceSpec",
            "HealthReport",
            "HealthMonitor",
            "health_check",
            "get_engine",
        }
        top_level_exports = set(yeny.__all__)
        assert expected_top_level.issubset(top_level_exports)
        for engine_cls_name in ("CoreEngine", "LiteEngine", "CountEngine"):
            assert engine_cls_name not in top_level_exports
        assert set(yeny.engines.__all__) == {"CoreEngine", "LiteEngine", "CountEngine"}
