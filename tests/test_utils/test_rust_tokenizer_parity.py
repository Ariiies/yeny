"""Parity tests comparing pure-Python tokenizers against `yeny_native`."""

import importlib
import os
import sys

import pytest
import yeny_native

import yeny.utils.nlp.tokenizers as tokenizers_mod
from yeny.utils.nlp.tokenizers import (
    PyCharNgramTokenizer,
    PyNgramTokenizer,
    PySimpleTokenizer,
    PyWordTokenizer,
)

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
]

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
