"""Parity, buffer validation, and bridge tests for native Rust TAAT scoring."""

from __future__ import annotations

import array
import math
import os
import sys
import types
from pathlib import Path

import pytest
import yeny_native

from yeny import _native
from yeny.engines.core import CoreEngine
from yeny.engines.count import CountEngine
from yeny.engines.lite import LiteEngine
from yeny.utils.compact import CompactDocLengths, CompactDocNorms, CompactPostings
from yeny.utils.mmap_storage import MmapDocLengths, MmapDocNorms, MmapPostings
from yeny.utils.nlp import WordTokenizer

DICT_CORPUS: dict[str, str] = {
    "doc_alpha": "python rust search engine fast zero copy",
    "doc_beta": "python python search index mmap binary",
    "doc_gamma": "search engine ranking score tie",
    "doc_delta": "search engine ranking score tie",
    "doc_epsilon": "rareterm unique token only here",
    "doc_zeta": "alpha beta gamma delta epsilon python search",
    "doc_eta": "rust rust scoring kernel taat python",
    "doc_theta": "database sqlite wal metadata persistence",
}

LIST_CORPUS: list[str] = [
    "python rust search engine",
    "python python search",
    "search ranking tie",
    "search ranking tie",
    "rareterm standalone",
    "rust scoring kernel rust",
]

TEST_QUERIES: list[str | list[str]] = [
    "",
    "   ",
    [],
    "nonexistenttoken",
    "rareterm",
    "python",
    "search",
    "python search",
    "python python search",
    "rust search engine ranking",
    ["search", "ranking", "tie"],
    "search nonexistenttoken",
]


def _assert_results_parity(
    actual: list[tuple[object, float]],
    expected: list[tuple[object, float]],
) -> None:
    assert [doc_id for doc_id, _ in actual] == [doc_id for doc_id, _ in expected]
    for (doc_id, a_score), (_, e_score) in zip(actual, expected):
        assert math.isclose(a_score, e_score, rel_tol=1e-9, abs_tol=1e-12), (
            f"Score mismatch for {doc_id}: native={a_score}, python={e_score}"
        )


def _run_with_native_state(
    monkeypatch: pytest.MonkeyPatch,
    enabled: bool,
    fn,
):
    with monkeypatch.context() as mp:
        if enabled:
            mp.delenv("YENY_DISABLE_NATIVE", raising=False)
        else:
            mp.setenv("YENY_DISABLE_NATIVE", "1")
        _native.refresh()
        return fn()


def _unaligned_view(raw_array: array.array, fmt: str, offset: int = 1) -> tuple[bytearray, memoryview]:
    payload = raw_array.tobytes()
    buf = bytearray(b"\xaa" * offset + payload + b"\xbb")
    view = memoryview(buf)[offset : offset + len(payload)].cast(fmt)
    return buf, view


class TestNativeBridge:
    def test_initial_flags_respect_environment(self) -> None:
        disabled = os.environ.get("YENY_DISABLE_NATIVE", "").lower() in (
            "1",
            "true",
            "yes",
        )
        assert _native.USING_NATIVE_TOKENIZERS is (not disabled)
        assert _native.USING_NATIVE_SCORING is (not disabled)
        if disabled:
            assert _native.native_module is None
            assert _native.NATIVE_VERSION is None
        else:
            assert _native.native_module is yeny_native
            assert _native.NATIVE_VERSION == yeny_native.version()

    @pytest.mark.parametrize("flag", ["1", "true", "TRUE", "yes"])
    def test_disable_native_env_turns_off_all_capabilities(
        self, monkeypatch: pytest.MonkeyPatch, flag: str
    ) -> None:
        try:
            with monkeypatch.context() as mp:
                mp.setenv("YENY_DISABLE_NATIVE", flag)
                _native.refresh()
                assert _native.native_module is None
                assert _native.NATIVE_VERSION is None
                assert _native.USING_NATIVE_TOKENIZERS is False
                assert _native.USING_NATIVE_SCORING is False
        finally:
            _native.refresh()

    def test_missing_module_turns_off_all_capabilities(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        try:
            with monkeypatch.context() as mp:
                mp.delenv("YENY_DISABLE_NATIVE", raising=False)
                mp.setitem(sys.modules, "yeny_native", None)
                _native.refresh()
                assert _native.native_module is None
                assert _native.NATIVE_VERSION is None
                assert _native.USING_NATIVE_TOKENIZERS is False
                assert _native.USING_NATIVE_SCORING is False
        finally:
            _native.refresh()

    def test_partial_capability_detection(self, monkeypatch: pytest.MonkeyPatch) -> None:
        tok_only = types.SimpleNamespace(
            version=lambda: "0.0.1-tok",
            SimpleTokenizer=object,
            WordTokenizer=object,
            NgramTokenizer=object,
            CharNgramTokenizer=object,
        )
        score_only = types.SimpleNamespace(
            version=lambda: "0.0.2-score",
            score_count_taat=lambda *a, **k: [],
            score_lite_taat=lambda *a, **k: [],
            score_core_taat=lambda *a, **k: [],
        )
        try:
            with monkeypatch.context() as mp:
                mp.delenv("YENY_DISABLE_NATIVE", raising=False)
                mp.setitem(sys.modules, "yeny_native", tok_only)
                _native.refresh()
                assert _native.NATIVE_VERSION == "0.0.1-tok"
                assert _native.USING_NATIVE_TOKENIZERS is True
                assert _native.USING_NATIVE_SCORING is False

                mp.setitem(sys.modules, "yeny_native", score_only)
                _native.refresh()
                assert _native.NATIVE_VERSION == "0.0.2-score"
                assert _native.USING_NATIVE_TOKENIZERS is False
                assert _native.USING_NATIVE_SCORING is True
        finally:
            _native.refresh()


class TestNativeBufferValidation:
    def test_accepts_signed_unsigned_and_unaligned_buffers(self) -> None:
        ids_i = array.array("i", [0, 1, 2])
        ids_u = array.array("I", [0, 1, 2])
        frq_i = array.array("i", [2, 1, 3])
        frq_u = array.array("I", [2, 1, 3])
        dl_i = array.array("i", [4, 2, 6])
        dl_u = array.array("I", [4, 2, 6])
        norms = array.array("d", [1.0, 2.0, 0.5])

        _b1, ids_ua = _unaligned_view(ids_i, "i", offset=1)
        _b2, frq_ua = _unaligned_view(frq_u, "I", offset=3)
        _b3, dl_ua = _unaligned_view(dl_u, "I", offset=1)
        _b4, norms_ua = _unaligned_view(norms, "d", offset=3)

        expected_count = [(2, 3.0), (0, 2.0), (1, 1.0)]
        assert yeny_native.score_count_taat([(ids_i, frq_u)], [1.0], 3, 10) == expected_count
        assert yeny_native.score_count_taat([(ids_u, frq_i)], [1.0], 3, 10) == expected_count
        assert yeny_native.score_count_taat([(ids_ua, frq_ua)], [1.0], 3, 10) == expected_count

        expected_lite = [(0, 0.5), (1, 0.5), (2, 0.5)]
        assert yeny_native.score_lite_taat([(ids_i, frq_u)], [1.0], dl_u, 3, None) == expected_lite
        assert yeny_native.score_lite_taat([(ids_u, frq_i)], [1.0], dl_i, 3, None) == expected_lite
        assert yeny_native.score_lite_taat([(ids_ua, frq_ua)], [1.0], dl_ua, 3, None) == expected_lite

        expected_core = [(2, 1.0), (0, 0.5), (1, 0.25)]
        assert yeny_native.score_core_taat([(ids_i, frq_u)], [1.0], dl_u, norms, 3, 10) == expected_core
        assert yeny_native.score_core_taat([(ids_ua, frq_ua)], [1.0], dl_ua, norms_ua, 3, 10) == expected_core

    def test_rejects_malformed_and_non_contiguous_buffers(self) -> None:
        ids = array.array("i", [0, 1, 2])
        frqs = array.array("I", [1, 2, 3])
        dl = array.array("I", [2, 2, 2])
        norms = array.array("d", [1.0, 1.0, 1.0])

        # Strided (non-contiguous) memoryview
        strided = memoryview(ids)[::2]
        with pytest.raises((ValueError, BufferError)):
            yeny_native.score_count_taat([(strided, frqs)], [1.0], 3, 5)

        # Wrong element formats
        wrong_short = array.array("h", [0, 1, 2])
        wrong_float = array.array("f", [1.0, 1.0, 1.0])
        with pytest.raises((ValueError, BufferError)):
            yeny_native.score_count_taat([(wrong_short, frqs)], [1.0], 3, 5)
        with pytest.raises((ValueError, BufferError)):
            yeny_native.score_lite_taat([(ids, frqs)], [1.0], wrong_short, 3, 5)
        with pytest.raises((ValueError, BufferError)):
            yeny_native.score_core_taat([(ids, frqs)], [1.0], dl, wrong_float, 3, 5)

        # Mismatched sequence / buffer lengths
        with pytest.raises(ValueError):
            yeny_native.score_count_taat([(ids, frqs)], [1.0, 2.0], 3, 5)
        with pytest.raises(ValueError):
            yeny_native.score_count_taat([(ids, array.array("I", [1, 2]))], [1.0], 3, 5)

        # Empty / zero top_k / negative top_k edge cases
        assert yeny_native.score_count_taat([], [], 3, 5) == []
        assert yeny_native.score_count_taat([(ids, frqs)], [1.0], 0, 5) == []
        assert yeny_native.score_count_taat([(ids, frqs)], [1.0], 3, 0) == []
        assert yeny_native.score_count_taat([(ids, frqs)], [1.0], 3, -3) == []


@pytest.mark.parametrize("engine_cls", [CoreEngine, LiteEngine, CountEngine])
@pytest.mark.parametrize("corpus", [DICT_CORPUS, LIST_CORPUS], ids=["dict_ids", "list_ids"])
class TestEngineNativeParity:
    def test_ram_compact_parity_and_top_k(
        self,
        monkeypatch: pytest.MonkeyPatch,
        engine_cls,
        corpus,
    ) -> None:
        engine = engine_cls(preprocessor=WordTokenizer())
        engine.build_index(corpus)
        assert isinstance(next(iter(engine.index.values())), CompactPostings)
        assert isinstance(engine.doc_lengths, CompactDocLengths)
        if engine_cls is CoreEngine:
            assert isinstance(engine.doc_norms, CompactDocNorms)

        top_k_values = [0, 1, 2, 3, 50]
        if engine_cls is not CountEngine:
            top_k_values.append(None)

        try:
            for query in TEST_QUERIES:
                for top_k in top_k_values:
                    native_res = _run_with_native_state(
                        monkeypatch, True, lambda: engine.search(query, top_k=top_k)
                    )
                    py_res = _run_with_native_state(
                        monkeypatch, False, lambda: engine.search(query, top_k=top_k)
                    )
                    _assert_results_parity(native_res, py_res)
        finally:
            _native.refresh()

    def test_mmap_parity_and_top_k(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        engine_cls,
        corpus,
    ) -> None:
        yny_path = str(tmp_path / f"{engine_cls.__name__}.yny")
        builder = engine_cls(preprocessor=WordTokenizer())
        builder.build_index(corpus)
        builder.save_binary(yny_path)

        mmap_engine = engine_cls(preprocessor=WordTokenizer())
        try:
            mmap_engine.load_mmap(yny_path)
            assert isinstance(next(iter(mmap_engine.index.values())), MmapPostings)
            assert isinstance(mmap_engine.doc_lengths, MmapDocLengths)
            if engine_cls is CoreEngine:
                assert isinstance(mmap_engine.doc_norms, MmapDocNorms)

            top_k_values = [0, 1, 2, 3, 50]
            if engine_cls is not CountEngine:
                top_k_values.append(None)

            for query in TEST_QUERIES:
                for top_k in top_k_values:
                    native_res = _run_with_native_state(
                        monkeypatch, True, lambda: mmap_engine.search(query, top_k=top_k)
                    )
                    py_res = _run_with_native_state(
                        monkeypatch, False, lambda: mmap_engine.search(query, top_k=top_k)
                    )
                    _assert_results_parity(native_res, py_res)
        finally:
            mmap_engine.close_mmap()
            _native.refresh()


class TestNativeDispatchAndFallback:
    @pytest.mark.parametrize(
        ("engine_cls", "fn_name"),
        [
            (CountEngine, "score_count_taat"),
            (LiteEngine, "score_lite_taat"),
            (CoreEngine, "score_core_taat"),
        ],
    )
    def test_native_kernel_called_when_enabled_and_skipped_when_disabled(
        self,
        monkeypatch: pytest.MonkeyPatch,
        engine_cls,
        fn_name: str,
    ) -> None:
        engine = engine_cls(preprocessor=WordTokenizer())
        engine.build_index(DICT_CORPUS)

        calls = 0
        real_fn = getattr(yeny_native, fn_name)

        def counting_wrapper(*args, **kwargs):
            nonlocal calls
            calls += 1
            return real_fn(*args, **kwargs)

        try:
            with monkeypatch.context() as mp:
                mp.delenv("YENY_DISABLE_NATIVE", raising=False)
                _native.refresh()
                proxy = types.SimpleNamespace(
                    version=yeny_native.version,
                    SimpleTokenizer=yeny_native.SimpleTokenizer,
                    WordTokenizer=yeny_native.WordTokenizer,
                    NgramTokenizer=yeny_native.NgramTokenizer,
                    CharNgramTokenizer=yeny_native.CharNgramTokenizer,
                    score_count_taat=yeny_native.score_count_taat,
                    score_lite_taat=yeny_native.score_lite_taat,
                    score_core_taat=yeny_native.score_core_taat,
                )
                setattr(proxy, fn_name, counting_wrapper)
                mp.setattr(_native, "native_module", proxy)
                mp.setattr(_native, "USING_NATIVE_SCORING", True)

                res_native = engine.search("python search", top_k=5)
                assert calls == 1

                mp.setattr(_native, "USING_NATIVE_SCORING", False)
                res_py = engine.search("python search", top_k=5)
                assert calls == 1
                _assert_results_parity(res_native, res_py)
        finally:
            _native.refresh()

    @pytest.mark.parametrize("engine_cls", [CountEngine, LiteEngine, CoreEngine])
    def test_dict_backed_structures_fall_back_transparently(
        self,
        monkeypatch: pytest.MonkeyPatch,
        engine_cls,
    ) -> None:
        engine = engine_cls(preprocessor=WordTokenizer())
        engine.build_index(DICT_CORPUS)
        # Convert internal containers to plain Python dicts.
        engine.index = {tok: p.to_dict() for tok, p in engine.index.items()}
        engine.doc_lengths = engine.doc_lengths.to_dict()
        if engine_cls is CoreEngine:
            engine.doc_norms = engine.doc_norms.to_dict()

        try:
            native_res = _run_with_native_state(
                monkeypatch, True, lambda: engine.search("python search", top_k=5)
            )
            py_res = _run_with_native_state(
                monkeypatch, False, lambda: engine.search("python search", top_k=5)
            )
            _assert_results_parity(native_res, py_res)
        finally:
            _native.refresh()

    def test_count_engine_tombstone_backfill_parity(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        engine = CountEngine(preprocessor=WordTokenizer())
        engine.build_index(
            {
                "d0": "python python python python",
                "d1": "python python python",
                "d2": "python python",
                "d3": "python",
            }
        )
        # Manually tombstone d0 while leaving its posting in place to exercise backfill.
        engine.id_map[0] = None
        try:
            native_res = _run_with_native_state(
                monkeypatch, True, lambda: engine.search("python", top_k=2)
            )
            py_res = _run_with_native_state(
                monkeypatch, False, lambda: engine.search("python", top_k=2)
            )
            assert native_res == [("d1", 3.0), ("d2", 2.0)]
            assert native_res == py_res
        finally:
            _native.refresh()
