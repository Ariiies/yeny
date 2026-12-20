"""Parity, validation, and dispatch tests for the fused Rust index builder."""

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
from yeny.utils.index.native import (
    NativeIndexBundle,
    build_fused_index_bundle,
    get_native_tokenizer_spec,
    hydrate_doc_lengths,
    hydrate_doc_norms,
    hydrate_postings,
)
from yeny.utils.nlp.tokenizers import (
    PyCharNgramTokenizer,
    PyNgramTokenizer,
    PySimpleTokenizer,
    PyWordTokenizer,
)

DICT_CORPUS: dict[str, str] = {
    "doc_0": "Python Rust search engine fast Python",
    "doc_1": "Árbol, Ñandú! Pingüino 2026 éxito",
    "doc_2": "",
    "doc_3": "   \t\n  ",
    "doc_4": "12345 python3 v2 snake_case",
    "doc_5": "Python Rust search engine fast Python",  # duplicate of doc_0
    "doc_6": "search ranking score tie alpha beta",
    "doc_7": "search ranking score tie alpha beta",  # duplicate of doc_6
}

LIST_CORPUS: list[str] = list(DICT_CORPUS.values())
ALL_EMPTY_CORPUS: list[str] = ["", "   ", "\t\n", "12345"]


class _CustomWordSubclass(PyWordTokenizer):
    """Subclass overriding __call__ to verify exact-class native dispatch."""

    def __call__(self, text: str) -> list[str]:
        return [f"sub_{tok}" for tok in super().__call__(text)]


def _custom_list_preprocessor(text: str) -> list[str]:
    return [tok.lower() for tok in text.split() if len(tok) >= 3]


def _custom_str_preprocessor(text: str) -> str:
    return text.lower().replace(",", " ").replace("!", " ")


def _run_with_native_state(monkeypatch: pytest.MonkeyPatch, enabled: bool, fn):
    with monkeypatch.context() as mp:
        if enabled:
            mp.delenv("YENY_DISABLE_NATIVE", raising=False)
        else:
            mp.setenv("YENY_DISABLE_NATIVE", "1")
        _native.refresh()
        return fn()


def _assert_index_parity(native_engine, py_engine, *, check_norms: bool) -> None:
    assert native_engine.total_docs == py_engine.total_docs
    assert native_engine.id_map == py_engine.id_map
    assert set(native_engine.index.keys()) == set(py_engine.index.keys())

    for term, py_postings in py_engine.index.items():
        nat_postings = native_engine.index[term]
        assert isinstance(nat_postings, CompactPostings)
        assert list(nat_postings._doc_ids) == list(py_postings._doc_ids), (
            f"doc_ids mismatch for term {term!r}"
        )
        assert list(nat_postings._freqs) == list(py_postings._freqs), (
            f"freqs mismatch for term {term!r}"
        )

    assert isinstance(native_engine.doc_lengths, CompactDocLengths)
    assert list(native_engine.doc_lengths._data) == list(py_engine.doc_lengths._data)

    if check_norms:
        assert isinstance(native_engine.doc_norms, CompactDocNorms)
        nat_norms = list(native_engine.doc_norms._data)
        py_norms = list(py_engine.doc_norms._data)
        assert len(nat_norms) == len(py_norms)
        for doc_id, (n_val, p_val) in enumerate(zip(nat_norms, py_norms)):
            assert math.isclose(n_val, p_val, rel_tol=1e-9, abs_tol=1e-12), (
                f"norm mismatch for doc_id={doc_id}: native={n_val}, python={p_val}"
            )


def _assert_search_parity(
    actual: list[tuple[object, float]],
    expected: list[tuple[object, float]],
) -> None:
    assert [doc_id for doc_id, _ in actual] == [doc_id for doc_id, _ in expected]
    for (doc_id, a_score), (_, e_score) in zip(actual, expected):
        assert math.isclose(a_score, e_score, rel_tol=1e-9, abs_tol=1e-12), (
            f"score mismatch for {doc_id}: native={a_score}, python={e_score}"
        )


class TestNativeIndexingBridge:
    def test_initial_flag_respects_environment(self) -> None:
        disabled = os.environ.get("YENY_DISABLE_NATIVE", "").lower() in (
            "1",
            "true",
            "yes",
        )
        assert _native.USING_NATIVE_INDEXING is (not disabled)

    @pytest.mark.parametrize("flag", ["1", "true", "TRUE", "yes"])
    def test_disable_native_env_turns_off_indexing(
        self, monkeypatch: pytest.MonkeyPatch, flag: str
    ) -> None:
        try:
            with monkeypatch.context() as mp:
                mp.setenv("YENY_DISABLE_NATIVE", flag)
                _native.refresh()
                assert _native.USING_NATIVE_INDEXING is False
        finally:
            _native.refresh()

    def test_missing_module_turns_off_indexing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        try:
            with monkeypatch.context() as mp:
                mp.delenv("YENY_DISABLE_NATIVE", raising=False)
                mp.setitem(sys.modules, "yeny_native", None)
                _native.refresh()
                assert _native.USING_NATIVE_INDEXING is False
        finally:
            _native.refresh()

    def test_partial_capability_detection(self, monkeypatch: pytest.MonkeyPatch) -> None:
        indexing_only = types.SimpleNamespace(
            version=lambda: "0.0.3-idx",
            build_index_from_texts=lambda *a, **k: ([], b"", None),
            build_index_from_tokens=lambda *a, **k: ([], b"", None),
        )
        scoring_only = types.SimpleNamespace(
            version=lambda: "0.0.2-score",
            score_count_taat=lambda *a, **k: [],
            score_lite_taat=lambda *a, **k: [],
            score_core_taat=lambda *a, **k: [],
        )
        try:
            with monkeypatch.context() as mp:
                mp.delenv("YENY_DISABLE_NATIVE", raising=False)
                mp.setitem(sys.modules, "yeny_native", indexing_only)
                _native.refresh()
                assert _native.USING_NATIVE_INDEXING is True
                assert _native.USING_NATIVE_SCORING is False
                assert _native.USING_NATIVE_TOKENIZERS is False

                mp.setitem(sys.modules, "yeny_native", scoring_only)
                _native.refresh()
                assert _native.USING_NATIVE_INDEXING is False
                assert _native.USING_NATIVE_SCORING is True
                assert _native.USING_NATIVE_TOKENIZERS is False
        finally:
            _native.refresh()


class TestNativeIndexingDirectAPI:
    def test_invalid_tokenizer_kind_and_n(self) -> None:
        with pytest.raises(ValueError):
            yeny_native.build_index_from_texts(["hello"], "unknown", None, False)
        with pytest.raises(ValueError):
            yeny_native.build_index_from_texts(["hello world"], "ngram", 0, False)
        with pytest.raises(ValueError):
            yeny_native.build_index_from_texts(["hello world"], "ngram", -2, False)
        with pytest.raises(ValueError):
            yeny_native.build_index_from_texts(["hello"], "char_ngram", 0, False)
        with pytest.raises(ValueError):
            yeny_native.build_index_from_texts(["hello"], "char_ngram", -3, False)

    def test_rejects_bare_strings(self) -> None:
        with pytest.raises(TypeError):
            yeny_native.build_index_from_texts("hello world", "word", None, False)
        with pytest.raises(TypeError):
            yeny_native.build_index_from_tokens("hello", False)
        with pytest.raises(TypeError):
            yeny_native.build_index_from_tokens(["hello"], False)

    def test_empty_inputs_and_generators(self) -> None:
        assert yeny_native.build_index_from_texts([], "word", None, False) == ([], b"", None)
        assert yeny_native.build_index_from_texts([], "word", None, True) == ([], b"", b"")
        assert yeny_native.build_index_from_tokens([], False) == ([], b"", None)
        assert yeny_native.build_index_from_tokens([], True) == ([], b"", b"")

        postings_gen, dl_gen, norms_gen = yeny_native.build_index_from_texts(
            (t for t in ("alpha beta", "beta gamma")),
            "word",
            None,
            True,
        )
        postings_tup, dl_tup, norms_tup = yeny_native.build_index_from_tokens(
            (("alpha", "beta"), ("beta", "gamma")),
            True,
        )
        assert postings_gen == postings_tup
        assert dl_gen == dl_tup
        assert norms_gen == norms_tup
        assert list(array.array("I", dl_gen)) == [2, 2]
        assert len(array.array("d", norms_gen)) == 2


@pytest.mark.parametrize("engine_cls", [CoreEngine, LiteEngine, CountEngine])
@pytest.mark.parametrize(
    ("tokenizer_factory", "query"),
    [
        pytest.param(PySimpleTokenizer, "Python search", id="simple"),
        pytest.param(PyWordTokenizer, "python árbol search", id="word"),
        pytest.param(lambda: PyNgramTokenizer(2), "Python Rust", id="ngram_2"),
        pytest.param(lambda: PyCharNgramTokenizer(3), "árbol", id="char_ngram_3"),
        pytest.param(lambda: _custom_list_preprocessor, "python search", id="custom_list"),
        pytest.param(lambda: _custom_str_preprocessor, "python árbol", id="custom_str"),
        pytest.param(_CustomWordSubclass, "python search", id="word_subclass"),
    ],
)
class TestEngineIndexingParity:
    def test_dict_and_list_corpus_parity_and_mmap_roundtrip(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        engine_cls,
        tokenizer_factory,
        query: str,
    ) -> None:
        check_norms = engine_cls is CoreEngine
        try:
            for label, corpus in (("dict", DICT_CORPUS), ("list", LIST_CORPUS)):
                native_eng = engine_cls(preprocessor=tokenizer_factory())
                py_eng = engine_cls(preprocessor=tokenizer_factory())

                _run_with_native_state(
                    monkeypatch, True, lambda: native_eng.build_index(corpus)
                )
                _run_with_native_state(
                    monkeypatch, False, lambda: py_eng.build_index(corpus)
                )
                _assert_index_parity(native_eng, py_eng, check_norms=check_norms)

                nat_res = _run_with_native_state(
                    monkeypatch, True, lambda: native_eng.search(query, top_k=5)
                )
                py_res = _run_with_native_state(
                    monkeypatch, False, lambda: py_eng.search(query, top_k=5)
                )
                _assert_search_parity(nat_res, py_res)

                if label == "dict":
                    yny_path = str(tmp_path / f"{engine_cls.__name__}.yny")
                    native_eng.save_binary(yny_path)
                    mmap_eng = engine_cls(preprocessor=tokenizer_factory())
                    try:
                        mmap_eng.load_mmap(yny_path)
                        mmap_res = mmap_eng.search(query, top_k=5)
                        _assert_search_parity(mmap_res, py_res)
                    finally:
                        mmap_eng.close_mmap()
        finally:
            _native.refresh()


class TestEngineDefaultAndEdgeParity:
    def test_lite_default_preprocessor_parity(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        native_eng = LiteEngine()
        py_eng = LiteEngine()
        try:
            _run_with_native_state(
                monkeypatch, True, lambda: native_eng.build_index(DICT_CORPUS)
            )
            _run_with_native_state(
                monkeypatch, False, lambda: py_eng.build_index(DICT_CORPUS)
            )
            _assert_index_parity(native_eng, py_eng, check_norms=False)
            _assert_search_parity(
                native_eng.search("árbol", top_k=5),
                py_eng.search("árbol", top_k=5),
            )
        finally:
            _native.refresh()

    @pytest.mark.parametrize("engine_cls", [CoreEngine, LiteEngine, CountEngine])
    def test_all_empty_documents_parity(
        self, monkeypatch: pytest.MonkeyPatch, engine_cls
    ) -> None:
        native_eng = engine_cls(preprocessor=PyWordTokenizer())
        py_eng = engine_cls(preprocessor=PyWordTokenizer())
        try:
            _run_with_native_state(
                monkeypatch, True, lambda: native_eng.build_index(ALL_EMPTY_CORPUS)
            )
            _run_with_native_state(
                monkeypatch, False, lambda: py_eng.build_index(ALL_EMPTY_CORPUS)
            )
            _assert_index_parity(
                native_eng, py_eng, check_norms=engine_cls is CoreEngine
            )
        finally:
            _native.refresh()


class TestNativeIndexingDispatch:
    def _make_spy_proxy(self):
        counts = {"texts": 0, "tokens": 0}

        def spy_texts(*args, **kwargs):
            counts["texts"] += 1
            return yeny_native.build_index_from_texts(*args, **kwargs)

        def spy_tokens(*args, **kwargs):
            counts["tokens"] += 1
            return yeny_native.build_index_from_tokens(*args, **kwargs)

        proxy = types.SimpleNamespace(
            version=yeny_native.version,
            SimpleTokenizer=yeny_native.SimpleTokenizer,
            WordTokenizer=yeny_native.WordTokenizer,
            NgramTokenizer=yeny_native.NgramTokenizer,
            CharNgramTokenizer=yeny_native.CharNgramTokenizer,
            score_count_taat=yeny_native.score_count_taat,
            score_lite_taat=yeny_native.score_lite_taat,
            score_core_taat=yeny_native.score_core_taat,
            build_index_from_texts=spy_texts,
            build_index_from_tokens=spy_tokens,
        )
        return proxy, counts

    @pytest.mark.parametrize(
        ("engine_cls", "preprocessor_factory"),
        [
            (CoreEngine, yeny_native.WordTokenizer),
            (LiteEngine, lambda: None),
            (CountEngine, yeny_native.SimpleTokenizer),
            (CoreEngine, lambda: yeny_native.NgramTokenizer(2)),
            (LiteEngine, lambda: yeny_native.CharNgramTokenizer(3)),
            (CountEngine, PyWordTokenizer),
        ],
    )
    def test_builtin_tokenizers_dispatch_to_from_texts(
        self,
        monkeypatch: pytest.MonkeyPatch,
        engine_cls,
        preprocessor_factory,
    ) -> None:
        proxy, counts = self._make_spy_proxy()
        try:
            with monkeypatch.context() as mp:
                mp.delenv("YENY_DISABLE_NATIVE", raising=False)
                _native.refresh()
                mp.setattr(_native, "native_module", proxy)
                mp.setattr(_native, "USING_NATIVE_INDEXING", True)

                eng = engine_cls(preprocessor=preprocessor_factory())
                eng.build_index(DICT_CORPUS)
                assert counts == {"texts": 1, "tokens": 0}
        finally:
            _native.refresh()

    @pytest.mark.parametrize(
        "preprocessor_factory",
        [
            lambda: _custom_list_preprocessor,
            lambda: _custom_str_preprocessor,
            _CustomWordSubclass,
        ],
    )
    def test_custom_preprocessors_dispatch_to_from_tokens(
        self,
        monkeypatch: pytest.MonkeyPatch,
        preprocessor_factory,
    ) -> None:
        proxy, counts = self._make_spy_proxy()
        try:
            with monkeypatch.context() as mp:
                mp.delenv("YENY_DISABLE_NATIVE", raising=False)
                _native.refresh()
                mp.setattr(_native, "native_module", proxy)
                mp.setattr(_native, "USING_NATIVE_INDEXING", True)

                eng = CoreEngine(preprocessor=preprocessor_factory())
                eng.build_index(DICT_CORPUS)
                assert counts == {"texts": 0, "tokens": 1}
        finally:
            _native.refresh()

    def test_disabled_native_skips_both_builders(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        proxy, counts = self._make_spy_proxy()
        try:
            with monkeypatch.context() as mp:
                mp.setenv("YENY_DISABLE_NATIVE", "1")
                _native.refresh()
                mp.setattr(_native, "native_module", proxy)
                mp.setattr(_native, "USING_NATIVE_INDEXING", False)

                eng = CoreEngine(preprocessor=PyWordTokenizer())
                eng.build_index(DICT_CORPUS)
                assert counts == {"texts": 0, "tokens": 0}
        finally:
            _native.refresh()


class TestNativeSpecAndHydration:
    def test_builtin_python_and_rust_native_spec(self) -> None:
        cases = [
            (PySimpleTokenizer(), ("simple", None)),
            (yeny_native.SimpleTokenizer(), ("simple", None)),
            (PyWordTokenizer(), ("word", None)),
            (yeny_native.WordTokenizer(), ("word", None)),
            (PyNgramTokenizer(2), ("ngram", 2)),
            (yeny_native.NgramTokenizer(4), ("ngram", 4)),
            (PyCharNgramTokenizer(3), ("char_ngram", 3)),
            (yeny_native.CharNgramTokenizer(5), ("char_ngram", 5)),
        ]
        for tokenizer, expected in cases:
            assert tokenizer._native_spec() == expected
            assert get_native_tokenizer_spec(tokenizer) == expected

    def test_get_native_tokenizer_spec_extensibility_and_guards(self) -> None:
        class _ThirdPartyNativeTokenizer:
            def _native_spec(self) -> tuple[str, int | None]:
                return ("ngram", 3)

            def __call__(self, text: str) -> list[str]:
                return text.split()

        class _NonCallableSpecAttr:
            _native_spec = ("word", None)

            def __call__(self, text: str) -> list[str]:
                return text.split()

        assert get_native_tokenizer_spec(_ThirdPartyNativeTokenizer()) == ("ngram", 3)
        assert get_native_tokenizer_spec(_CustomWordSubclass()) is None
        assert get_native_tokenizer_spec(_custom_list_preprocessor) is None
        assert get_native_tokenizer_spec(_NonCallableSpecAttr()) is None

    def test_atomic_hydration_helpers(self) -> None:
        assert hydrate_postings([]) == {}
        empty_dl = hydrate_doc_lengths(b"")
        assert isinstance(empty_dl, CompactDocLengths)
        assert list(empty_dl._data) == []
        empty_norms = hydrate_doc_norms(b"")
        assert isinstance(empty_norms, CompactDocNorms)
        assert list(empty_norms._data) == []

        ids_b = array.array("i", [0, 2]).tobytes()
        frq_b = array.array("I", [3, 1]).tobytes()
        dl_b = array.array("I", [4, 0, 2]).tobytes()
        norms_b = array.array("d", [1.5, 0.0, 0.75]).tobytes()

        idx = hydrate_postings([("alpha", ids_b, frq_b)])
        assert set(idx.keys()) == {"alpha"}
        assert isinstance(idx["alpha"], CompactPostings)
        assert list(idx["alpha"]._doc_ids) == [0, 2]
        assert list(idx["alpha"]._freqs) == [3, 1]

        dl = hydrate_doc_lengths(dl_b)
        assert isinstance(dl, CompactDocLengths)
        assert list(dl._data) == [4, 0, 2]

        norms = hydrate_doc_norms(norms_b)
        assert isinstance(norms, CompactDocNorms)
        assert list(norms._data) == [1.5, 0.0, 0.75]

    def test_build_fused_index_bundle_returns_named_bundle(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        try:
            bundle_no_norms = _run_with_native_state(
                monkeypatch,
                True,
                lambda: build_fused_index_bundle(
                    LIST_CORPUS, PyWordTokenizer(), compute_norms=False
                ),
            )
            assert isinstance(bundle_no_norms, NativeIndexBundle)
            assert isinstance(bundle_no_norms.doc_lengths, CompactDocLengths)
            assert bundle_no_norms.doc_norms is None

            bundle_with_norms = _run_with_native_state(
                monkeypatch,
                True,
                lambda: build_fused_index_bundle(
                    LIST_CORPUS, _custom_list_preprocessor, compute_norms=True
                ),
            )
            assert isinstance(bundle_with_norms, NativeIndexBundle)
            assert isinstance(bundle_with_norms.doc_lengths, CompactDocLengths)
            assert isinstance(bundle_with_norms.doc_norms, CompactDocNorms)
            assert len(bundle_with_norms.doc_norms) == len(LIST_CORPUS)
        finally:
            _native.refresh()
