"""Parity tests comparing pure-Python tokenizers against `yeny_native`."""

import copy
import importlib
import os
import pickle
import subprocess
import sys

import pytest
import yeny_native

import yeny.utils.nlp.tokenizers as tokenizers_mod
import yeny.utils.parallel as parallel_mod
from yeny.utils.nlp import BaseTokenizer, Tokenizer
from yeny.utils.nlp.tokenizers import (
    PyCharNgramTokenizer,
    PyNgramTokenizer,
    PySimpleTokenizer,
    PyWordTokenizer,
)
from yeny.utils.parallel import MIN_PROCESS_DOCS, _is_picklable, parallel_preprocess


def _strip_upper_preprocessor(text: str) -> str:
    return text.strip().upper()

EDGE_CASE_TEXTS = [
    pytest.param("", id="empty"),
    pytest.param("   ", id="spaces_only"),
    pytest.param("\t\n\r ", id="mixed_whitespace_only"),
    pytest.param("  leading and trailing  ", id="leading_trailing_spaces"),
    pytest.param("hello   world\tfoo\nbar\r\nbaz", id="multi_whitespace_tabs_newlines"),
    pytest.param("single", id="single_word"),
    pytest.param(
        "Árbol Ñandú Pingüino Éxito Ídolo Ópera Único",
        id="spanish_uppercase_accents",
    ),
    pytest.param(
        "árbol ñandú pingüino éxito ídolo ópera único",
        id="spanish_lowercase_accents",
    ),
    pytest.param("¡Hola! ¿Cómo estás, niño? 123", id="spanish_punctuation_numbers"),
    pytest.param("123 456 7890", id="standalone_numbers"),
    pytest.param("python3 v2 3d a1b version 3.14", id="alphanumeric_and_decimals"),
    pytest.param("snake_case _leading trailing_ __dunder__", id="underscores"),
    pytest.param("well-known co-op re-enter--now", id="hyphens"),
    pytest.param("hello!!! world??? foo...bar; baz:qux, (test)", id="punctuation"),
    pytest.param("façade naïve résumé", id="non_spanish_unicode_letters"),
    pytest.param("A", id="single_ascii_char"),
    pytest.param("Ñ", id="single_spanish_char"),
    pytest.param("a b", id="two_short_words"),
    pytest.param("Hello World Cruel Python", id="mixed_case_four_words"),
    pytest.param("a\u00a0b", id="unicode_nbsp"),
    pytest.param("a\x1cb\x1dc\x1ed\x1fe", id="ascii_control_separators"),
    pytest.param("a\x0bb\x0cc\x85d\u3000e", id="mixed_unicode_whitespace"),
    pytest.param("a\u200bb\ufeffc", id="non_whitespace_zero_width_and_bom"),
]

PYTHON_WHITESPACE_CODEPOINTS = [
    0x0009, 0x000A, 0x000B, 0x000C, 0x000D,
    0x001C, 0x001D, 0x001E, 0x001F, 0x0020,
    0x0085, 0x00A0, 0x1680,
    0x2000, 0x2001, 0x2002, 0x2003, 0x2004, 0x2005, 0x2006, 0x2007, 0x2008, 0x2009, 0x200A,
    0x2028, 0x2029, 0x202F, 0x205F, 0x3000,
]

NON_WHITESPACE_UNICODE_CODEPOINTS = [0x0000, 0x001B, 0x200B, 0xFEFF]

NGRAM_TEXTS = [
    pytest.param("", id="empty"),
    pytest.param("   \t\n", id="whitespace_only"),
    pytest.param("single", id="single_word"),
    pytest.param("a b", id="two_words"),
    pytest.param("Hello World Cruel Python", id="mixed_case_four_words"),
    pytest.param("hello   world\tfoo\nbar", id="multi_whitespace_tabs_newlines"),
    pytest.param("Árbol Ñandú Pingüino", id="spanish_accents"),
]

CHAR_NGRAM_TEXTS = [
    pytest.param("", id="empty"),
    pytest.param("A", id="single_ascii_char"),
    pytest.param("Ñ", id="single_spanish_char"),
    pytest.param("ab", id="two_chars"),
    pytest.param("abc", id="three_chars"),
    pytest.param("Árbol", id="arbol"),
    pytest.param("Ñandú", id="nandu"),
    pytest.param("Pingüino", id="pinguino"),
    pytest.param("Hello World", id="hello_world"),
    pytest.param("a!b", id="punctuation"),
]


class TestSimpleTokenizerParity:
    @pytest.mark.parametrize("text", EDGE_CASE_TEXTS)
    def test_parity_on_corpus(self, text: str) -> None:
        py_tok = PySimpleTokenizer()
        rust_tok = yeny_native.SimpleTokenizer()
        assert rust_tok(text) == py_tok(text)

    def test_callable_reuse(self) -> None:
        py_tok = PySimpleTokenizer()
        rust_tok = yeny_native.SimpleTokenizer()
        for sample in ["hello   world", "", "\tfoo\nbar "]:
            assert rust_tok(sample) == py_tok(sample)

    @pytest.mark.parametrize("codepoint", PYTHON_WHITESPACE_CODEPOINTS)
    def test_all_python_whitespace_codepoints(self, codepoint: int) -> None:
        ch = chr(codepoint)
        assert ch.isspace()
        py_tok = PySimpleTokenizer()
        rust_tok = yeny_native.SimpleTokenizer()
        for sample in (ch, f"{ch}a{ch}{ch}b{ch}", f"left{ch}right"):
            assert rust_tok(sample) == py_tok(sample)
            assert rust_tok(sample) == sample.split()

    @pytest.mark.parametrize("codepoint", NON_WHITESPACE_UNICODE_CODEPOINTS)
    def test_non_whitespace_unicode_not_split(self, codepoint: int) -> None:
        ch = chr(codepoint)
        assert not ch.isspace()
        sample = f"left{ch}right"
        assert yeny_native.SimpleTokenizer()(sample) == sample.split() == [sample]


class TestWordTokenizerParity:
    @pytest.mark.parametrize("text", EDGE_CASE_TEXTS)
    def test_parity_on_corpus(self, text: str) -> None:
        py_tok = PyWordTokenizer()
        rust_tok = yeny_native.WordTokenizer()
        assert rust_tok(text) == py_tok(text)

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            pytest.param("python3 v2 3d a1b", [], id="alphanumeric"),
            pytest.param("snake_case _foo bar_", [], id="underscores"),
            pytest.param("well-known co-op", ["well", "known", "co", "op"], id="hyphens"),
            pytest.param(
                "Árbol, Ñandú y Pingüino 2026!",
                ["árbol", "ñandú", "y", "pingüino"],
                id="spanish_with_number_and_punct",
            ),
            pytest.param("123 45.67", [], id="numbers_and_decimals"),
            pytest.param("façade", [], id="cedilla_breaks_match"),
        ],
    )
    def test_word_boundary_semantics(self, text: str, expected: list[str]) -> None:
        py_tok = PyWordTokenizer()
        py_result = py_tok(text)
        assert py_result == expected
        rust_tok = yeny_native.WordTokenizer()
        assert rust_tok(text) == py_result


class TestNgramTokenizerParity:
    @pytest.mark.parametrize("text", EDGE_CASE_TEXTS)
    def test_default_n_parity(self, text: str) -> None:
        py_tok = PyNgramTokenizer()
        rust_tok = yeny_native.NgramTokenizer()
        assert rust_tok(text) == py_tok(text)

    @pytest.mark.parametrize("n", [1, 2, 3])
    @pytest.mark.parametrize("text", NGRAM_TEXTS)
    def test_custom_n_parity(self, n: int, text: str) -> None:
        py_tok = PyNgramTokenizer(n)
        rust_tok = yeny_native.NgramTokenizer(n)
        assert rust_tok(text) == py_tok(text)

    @pytest.mark.parametrize("n", [0, -1, -10])
    def test_invalid_n_raises_value_error(self, n: int) -> None:
        with pytest.raises(ValueError):
            PyNgramTokenizer(n)
        with pytest.raises(ValueError):
            yeny_native.NgramTokenizer(n)

    def test_default_repr_parity(self) -> None:
        py_repr = repr(PyNgramTokenizer())
        assert py_repr == "ngram_2_tokenizer"
        assert repr(yeny_native.NgramTokenizer()) == py_repr

    @pytest.mark.parametrize("n", [1, 2, 3, 5])
    def test_repr_parity(self, n: int) -> None:
        py_repr = repr(PyNgramTokenizer(n))
        assert py_repr == f"ngram_{n}_tokenizer"
        assert repr(yeny_native.NgramTokenizer(n)) == py_repr

    @pytest.mark.parametrize("codepoint", PYTHON_WHITESPACE_CODEPOINTS)
    def test_all_python_whitespace_codepoints(self, codepoint: int) -> None:
        ch = chr(codepoint)
        sample = f"one{ch}two{ch}{ch}three"
        assert yeny_native.NgramTokenizer(2)(sample) == PyNgramTokenizer(2)(sample)


class TestCharNgramTokenizerParity:
    @pytest.mark.parametrize("text", EDGE_CASE_TEXTS)
    def test_default_n_parity(self, text: str) -> None:
        py_tok = PyCharNgramTokenizer()
        rust_tok = yeny_native.CharNgramTokenizer()
        assert rust_tok(text) == py_tok(text)

    @pytest.mark.parametrize("n", [1, 2, 3, 5])
    @pytest.mark.parametrize("text", CHAR_NGRAM_TEXTS)
    def test_custom_n_parity(self, n: int, text: str) -> None:
        py_tok = PyCharNgramTokenizer(n)
        rust_tok = yeny_native.CharNgramTokenizer(n)
        assert rust_tok(text) == py_tok(text)

    @pytest.mark.parametrize("n", [0, -1, -10])
    def test_invalid_n_raises_value_error(self, n: int) -> None:
        with pytest.raises(ValueError):
            PyCharNgramTokenizer(n)
        with pytest.raises(ValueError):
            yeny_native.CharNgramTokenizer(n)

    def test_default_repr_parity(self) -> None:
        py_repr = repr(PyCharNgramTokenizer())
        assert py_repr == "char_3gram_tokenizer"
        assert repr(yeny_native.CharNgramTokenizer()) == py_repr

    @pytest.mark.parametrize("n", [1, 2, 3, 5])
    def test_repr_parity(self, n: int) -> None:
        py_repr = repr(PyCharNgramTokenizer(n))
        assert py_repr == f"char_{n}gram_tokenizer"
        assert repr(yeny_native.CharNgramTokenizer(n)) == py_repr


class TestNativeTokenizerFallback:
    def test_initial_import_respects_environment(self) -> None:
        disabled = os.environ.get("YENY_DISABLE_NATIVE", "").lower() in (
            "1",
            "true",
            "yes",
        )
        assert tokenizers_mod.USING_NATIVE_TOKENIZERS is (not disabled)

    def test_native_enabled_when_env_unset(self, monkeypatch: pytest.MonkeyPatch) -> None:
        try:
            with monkeypatch.context() as mp:
                mp.delenv("YENY_DISABLE_NATIVE", raising=False)
                reloaded = importlib.reload(tokenizers_mod)
                assert reloaded.USING_NATIVE_TOKENIZERS is True
                assert reloaded.SimpleTokenizer is yeny_native.SimpleTokenizer
                assert reloaded.WordTokenizer is yeny_native.WordTokenizer
                assert reloaded.NgramTokenizer is yeny_native.NgramTokenizer
                assert reloaded.CharNgramTokenizer is yeny_native.CharNgramTokenizer
        finally:
            importlib.reload(tokenizers_mod)

    @pytest.mark.parametrize("flag", ["1", "true", "TRUE", "yes"])
    def test_disable_native_env_falls_back_to_python(
        self, monkeypatch: pytest.MonkeyPatch, flag: str
    ) -> None:
        try:
            with monkeypatch.context() as mp:
                mp.setenv("YENY_DISABLE_NATIVE", flag)
                reloaded = importlib.reload(tokenizers_mod)
                assert reloaded.USING_NATIVE_TOKENIZERS is False
                assert reloaded.SimpleTokenizer is reloaded.PySimpleTokenizer
                assert reloaded.WordTokenizer is reloaded.PyWordTokenizer
                assert reloaded.NgramTokenizer is reloaded.PyNgramTokenizer
                assert reloaded.CharNgramTokenizer is reloaded.PyCharNgramTokenizer
        finally:
            importlib.reload(tokenizers_mod)

    def test_missing_yeny_native_falls_back_to_python(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        try:
            with monkeypatch.context() as mp:
                mp.delenv("YENY_DISABLE_NATIVE", raising=False)
                mp.setitem(sys.modules, "yeny_native", None)
                reloaded = importlib.reload(tokenizers_mod)
                assert reloaded.USING_NATIVE_TOKENIZERS is False
                assert reloaded.SimpleTokenizer is reloaded.PySimpleTokenizer
                assert reloaded.WordTokenizer is reloaded.PyWordTokenizer
                assert reloaded.NgramTokenizer is reloaded.PyNgramTokenizer
                assert reloaded.CharNgramTokenizer is reloaded.PyCharNgramTokenizer
        finally:
            importlib.reload(tokenizers_mod)


PICKLE_CASES = [
    pytest.param(yeny_native.SimpleTokenizer, (), id="simple"),
    pytest.param(yeny_native.WordTokenizer, (), id="word"),
    pytest.param(yeny_native.NgramTokenizer, (1,), id="ngram_1"),
    pytest.param(yeny_native.NgramTokenizer, (2,), id="ngram_2"),
    pytest.param(yeny_native.NgramTokenizer, (4,), id="ngram_4"),
    pytest.param(yeny_native.CharNgramTokenizer, (1,), id="char_ngram_1"),
    pytest.param(yeny_native.CharNgramTokenizer, (3,), id="char_ngram_3"),
    pytest.param(yeny_native.CharNgramTokenizer, (5,), id="char_ngram_5"),
]

SAMPLE_PICKLE_TEXT = "Árbol, Ñandú y Pingüino! hello\x1cworld   2026"


class TestNativeTokenizerPickleAndCopy:
    @pytest.mark.parametrize(("cls", "args"), PICKLE_CASES)
    def test_module_and_reduce(self, cls: type, args: tuple[int, ...]) -> None:
        tok = cls(*args)
        assert type(tok).__module__ == "yeny_native"
        assert tok.__reduce__() == (cls, args)

    @pytest.mark.parametrize("protocol", list(range(pickle.HIGHEST_PROTOCOL + 1)))
    @pytest.mark.parametrize(("cls", "args"), PICKLE_CASES)
    def test_pickle_roundtrip_all_protocols(
        self, cls: type, args: tuple[int, ...], protocol: int
    ) -> None:
        tok = cls(*args)
        payload = pickle.dumps(tok, protocol=protocol)
        restored = pickle.loads(payload)
        assert type(restored) is cls
        assert restored._native_spec() == tok._native_spec()
        assert repr(restored) == repr(tok) or cls in (
            yeny_native.SimpleTokenizer,
            yeny_native.WordTokenizer,
        )
        if args:
            assert restored.n == tok.n
        assert restored(SAMPLE_PICKLE_TEXT) == tok(SAMPLE_PICKLE_TEXT)

    @pytest.mark.parametrize(("cls", "args"), PICKLE_CASES)
    def test_unpickle_in_fresh_process(self, cls: type, args: tuple[int, ...]) -> None:
        tok = cls(*args)
        payload = pickle.dumps(tok, protocol=pickle.HIGHEST_PROTOCOL)
        expected_tokens = tok(SAMPLE_PICKLE_TEXT)
        expected_spec = tok._native_spec()
        script = (
            "import pickle, sys; "
            "data = bytes.fromhex(sys.argv[1]); "
            "tok = pickle.loads(data); "
            "print(repr((type(tok).__module__, type(tok).__name__, tok._native_spec(), tok(sys.argv[2]))))"
        )
        proc = subprocess.run(
            [sys.executable, "-c", script, payload.hex(), SAMPLE_PICKLE_TEXT],
            check=True,
            capture_output=True,
            text=True,
        )
        expected = repr(
            (cls.__module__, cls.__name__, expected_spec, expected_tokens)
        )
        assert proc.stdout.strip() == expected

    @pytest.mark.parametrize(("cls", "args"), PICKLE_CASES)
    def test_copy_and_deepcopy(self, cls: type, args: tuple[int, ...]) -> None:
        tok = cls(*args)
        for cloned in (copy.copy(tok), copy.deepcopy(tok)):
            assert type(cloned) is cls
            assert cloned._native_spec() == tok._native_spec()
            if args:
                assert cloned.n == tok.n
            assert cloned(SAMPLE_PICKLE_TEXT) == tok(SAMPLE_PICKLE_TEXT)


BATCH_CASES = [
    pytest.param(yeny_native.SimpleTokenizer, PySimpleTokenizer, (), id="simple"),
    pytest.param(yeny_native.WordTokenizer, PyWordTokenizer, (), id="word"),
    pytest.param(yeny_native.NgramTokenizer, PyNgramTokenizer, (2,), id="ngram_2"),
    pytest.param(yeny_native.NgramTokenizer, PyNgramTokenizer, (3,), id="ngram_3"),
    pytest.param(yeny_native.CharNgramTokenizer, PyCharNgramTokenizer, (3,), id="char_ngram_3"),
    pytest.param(yeny_native.CharNgramTokenizer, PyCharNgramTokenizer, (4,), id="char_ngram_4"),
]


class TestBatchTokenizationParity:
    @pytest.mark.parametrize(("rust_cls", "py_cls", "args"), BATCH_CASES)
    def test_batch_matches_python_on_edge_cases(
        self, rust_cls: type, py_cls: type, args: tuple[int, ...]
    ) -> None:
        texts = [param.values[0] for param in EDGE_CASE_TEXTS]
        assert rust_cls(*args).tokenize_batch(texts) == py_cls(*args).tokenize_batch(texts)

    @pytest.mark.parametrize(("rust_cls", "py_cls", "args"), BATCH_CASES)
    def test_batch_empty_and_generator(
        self, rust_cls: type, py_cls: type, args: tuple[int, ...]
    ) -> None:
        rust_tok = rust_cls(*args)
        py_tok = py_cls(*args)
        assert rust_tok.tokenize_batch([]) == []
        assert py_tok.tokenize_batch([]) == []
        samples = ["hello world", "Árbol Ñandú", "", "a\x1cb\x1dc"]
        assert rust_tok.tokenize_batch(s for s in samples) == py_tok.tokenize_batch(
            s for s in samples
        )

    @pytest.mark.parametrize(("rust_cls", "py_cls", "args"), BATCH_CASES)
    def test_batch_rejects_bare_string(
        self, rust_cls: type, py_cls: type, args: tuple[int, ...]
    ) -> None:
        with pytest.raises(TypeError):
            rust_cls(*args).tokenize_batch("hello world")
        with pytest.raises(TypeError):
            py_cls(*args).tokenize_batch("hello world")


class TestParallelPreprocessNativeIntegration:
    @pytest.mark.parametrize(("cls", "args"), PICKLE_CASES)
    def test_native_tokenizers_are_picklable(self, cls: type, args: tuple[int, ...]) -> None:
        assert _is_picklable(cls(*args)) is True

    @pytest.mark.parametrize(("rust_cls", "py_cls", "args"), BATCH_CASES)
    def test_parallel_preprocess_dispatches_native_without_pool(
        self,
        monkeypatch: pytest.MonkeyPatch,
        rust_cls: type,
        py_cls: type,
        args: tuple[int, ...],
    ) -> None:
        def fail_pool(*_args: object, **_kwargs: object) -> None:
            raise AssertionError("ProcessPoolExecutor must not be spawned for native tokenizers")

        monkeypatch.setattr(parallel_mod, "ProcessPoolExecutor", fail_pool)
        texts = [
            "Árbol Ñandú Pingüino" if i % 3 == 0 else f"hello world doc {i}"
            for i in range(MIN_PROCESS_DOCS + 50)
        ]
        result = parallel_preprocess(
            texts,
            preprocessor=rust_cls(*args),
            tokenizer=yeny_native.SimpleTokenizer(),
            workers=2,
            min_docs=1,
        )
        assert result == py_cls(*args).tokenize_batch(texts)

    def test_parallel_preprocess_with_picklable_preprocessor_and_native_tokenizer(self) -> None:
        texts = [f"  doc {i} alpha beta  " for i in range(MIN_PROCESS_DOCS + 50)]
        result = parallel_preprocess(
            texts,
            preprocessor=_strip_upper_preprocessor,
            tokenizer=yeny_native.SimpleTokenizer(),
            workers=2,
            min_docs=1,
        )
        expected = [t.strip().upper().split() for t in texts]
        assert result == expected


class TestTokenizerContracts:
    @pytest.mark.parametrize(("rust_cls", "py_cls", "args"), BATCH_CASES)
    def test_native_and_python_implement_tokenizer_protocol(
        self, rust_cls: type, py_cls: type, args: tuple[int, ...]
    ) -> None:
        rust_tok = rust_cls(*args)
        py_tok = py_cls(*args)
        assert isinstance(rust_tok, Tokenizer)
        assert isinstance(py_tok, Tokenizer)
        assert isinstance(py_tok, BaseTokenizer)

    def test_exported_tokenizers_implement_protocol(self) -> None:
        for tok in (
            tokenizers_mod.SimpleTokenizer(),
            tokenizers_mod.WordTokenizer(),
            tokenizers_mod.NgramTokenizer(2),
            tokenizers_mod.CharNgramTokenizer(3),
        ):
            assert isinstance(tok, Tokenizer)

    def test_base_tokenizer_is_abstract(self) -> None:
        with pytest.raises(TypeError):
            BaseTokenizer()  # type: ignore[abstract]

    def test_custom_base_tokenizer_inherits_batch_behavior(self) -> None:
        class LowerSplitTokenizer(BaseTokenizer):
            def __call__(self, text: str) -> list[str]:
                return text.lower().split()

        custom = LowerSplitTokenizer()
        assert isinstance(custom, BaseTokenizer)
        assert isinstance(custom, Tokenizer)
        assert custom.tokenize_batch(["Hello World", "", "Foo  Bar"]) == [
            ["hello", "world"],
            [],
            ["foo", "bar"],
        ]
        assert custom.tokenize_batch([]) == []
        assert custom.tokenize_batch(s for s in ["One Two", "THREE"]) == [
            ["one", "two"],
            ["three"],
        ]
        with pytest.raises(TypeError):
            custom.tokenize_batch("hello world")
