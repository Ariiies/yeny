use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::pybacked::PyBackedStr;
use pyo3::types::{PyList, PyString, PyTuple, PyType};

#[inline]
pub(crate) fn is_py_whitespace_byte(b: u8) -> bool {
    matches!(b, b' ' | 0x09..=0x0d | 0x1c..=0x1f)
}

#[inline]
pub(crate) fn is_py_whitespace_char(c: char) -> bool {
    if c.is_ascii() {
        is_py_whitespace_byte(c as u8)
    } else {
        c.is_whitespace()
    }
}

#[inline]
fn is_spanish_word_char(c: char) -> bool {
    matches!(c, 'a'..='z' | 'á' | 'é' | 'í' | 'ó' | 'ú' | 'ü' | 'ñ')
}

#[inline]
fn is_spanish_word_byte(b: u8) -> bool {
    b.is_ascii_lowercase()
}

#[inline]
fn is_py_word_char(c: char) -> bool {
    c.is_alphanumeric() || c == '_'
}

#[inline]
fn is_py_word_byte(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b == b'_'
}

/// Emit whitespace-delimited tokens matching Python `str.split()` without intermediate vectors.
pub(crate) fn for_each_simple_token(text: &str, mut f: impl FnMut(&str)) {
    if text.is_ascii() {
        let bytes = text.as_bytes();
        let len = bytes.len();
        let mut i = 0;
        while i < len {
            while i < len && is_py_whitespace_byte(bytes[i]) {
                i += 1;
            }
            let start = i;
            while i < len && !is_py_whitespace_byte(bytes[i]) {
                i += 1;
            }
            if start < i {
                f(&text[start..i]);
            }
        }
        return;
    }

    for token in text.split(is_py_whitespace_char).filter(|s| !s.is_empty()) {
        f(token);
    }
}

#[inline]
fn scan_ascii_lower_words(lower: &str, mut f: impl FnMut(&str)) {
    let bytes = lower.as_bytes();
    let mut in_run = false;
    let mut run_start = 0;
    let mut run_valid = false;

    for (idx, &b) in bytes.iter().enumerate() {
        if is_py_word_byte(b) {
            if !in_run {
                in_run = true;
                run_start = idx;
                run_valid = is_spanish_word_byte(b);
            } else if run_valid && !is_spanish_word_byte(b) {
                run_valid = false;
            }
        } else if in_run {
            if run_valid {
                f(&lower[run_start..idx]);
            }
            in_run = false;
        }
    }

    if in_run && run_valid {
        f(&lower[run_start..]);
    }
}

/// Emit lowercase Spanish/ASCII word tokens matching `\b[a-záéíóúüñ]+\b`.
pub(crate) fn for_each_word_token(
    text: &str,
    lower_buf: &mut String,
    mut f: impl FnMut(&str),
) {
    if text.is_empty() {
        return;
    }
    if text.is_ascii() {
        if !text.bytes().any(|b| b.is_ascii_uppercase()) {
            scan_ascii_lower_words(text, f);
            return;
        }
        lower_buf.clear();
        lower_buf.push_str(text);
        lower_buf.make_ascii_lowercase();
        scan_ascii_lower_words(lower_buf, f);
        return;
    }

    let lower = text.to_lowercase();
    let mut in_run = false;
    let mut run_start = 0;
    let mut run_valid = false;

    for (idx, ch) in lower.char_indices() {
        if is_py_word_char(ch) {
            if !in_run {
                in_run = true;
                run_start = idx;
                run_valid = is_spanish_word_char(ch);
            } else if run_valid && !is_spanish_word_char(ch) {
                run_valid = false;
            }
        } else if in_run {
            if run_valid {
                f(&lower[run_start..idx]);
            }
            in_run = false;
        }
    }

    if in_run && run_valid {
        f(&lower[run_start..]);
    }
}

/// Emit whitespace-delimited word n-grams using reusable scratch buffers.
pub(crate) fn for_each_ngram_token(
    text: &str,
    n: usize,
    ranges_buf: &mut Vec<(usize, usize)>,
    ngram_buf: &mut String,
    mut f: impl FnMut(&str),
) {
    ranges_buf.clear();
    let base = text.as_ptr() as usize;
    for_each_simple_token(text, |word| {
        let start = word.as_ptr() as usize - base;
        ranges_buf.push((start, start + word.len()));
    });
    if ranges_buf.len() < n {
        return;
    }
    for win in ranges_buf.windows(n) {
        ngram_buf.clear();
        for (i, &(start, end)) in win.iter().enumerate() {
            if i > 0 {
                ngram_buf.push(' ');
            }
            ngram_buf.push_str(&text[start..end]);
        }
        f(ngram_buf.as_str());
    }
}

#[inline]
fn emit_ascii_char_ngrams(lower: &str, n: usize, mut f: impl FnMut(&str)) {
    let end = lower.len() - n;
    for i in 0..=end {
        f(&lower[i..i + n]);
    }
}

/// Emit lowercased sliding-window character n-grams using reusable scratch buffers.
pub(crate) fn for_each_char_ngram_token(
    text: &str,
    n: usize,
    lower_buf: &mut String,
    offsets_buf: &mut Vec<usize>,
    mut f: impl FnMut(&str),
) {
    if text.is_ascii() {
        if text.len() < n {
            return;
        }
        if !text.bytes().any(|b| b.is_ascii_uppercase()) {
            emit_ascii_char_ngrams(text, n, f);
            return;
        }
        lower_buf.clear();
        lower_buf.push_str(text);
        lower_buf.make_ascii_lowercase();
        emit_ascii_char_ngrams(lower_buf, n, f);
        return;
    }

    let lower = text.to_lowercase();
    offsets_buf.clear();
    offsets_buf.extend(lower.char_indices().map(|(i, _)| i));
    let char_count = offsets_buf.len();
    if char_count < n {
        return;
    }
    offsets_buf.push(lower.len());

    let end = char_count - n;
    for i in 0..=end {
        f(&lower[offsets_buf[i]..offsets_buf[i + n]]);
    }
}

/// Extract a sequence of Python strings into zero-copy `PyBackedStr` views.
pub(crate) fn extract_py_strings(seq: &Bound<'_, PyAny>) -> PyResult<Vec<PyBackedStr>> {
    if seq.is_instance_of::<PyString>() {
        return Err(PyTypeError::new_err(
            "expected a sequence of strings, got str",
        ));
    }
    if let Ok(list) = seq.cast::<PyList>() {
        let mut out = Vec::with_capacity(list.len());
        for item in list.iter() {
            out.push(item.extract::<PyBackedStr>()?);
        }
        return Ok(out);
    }
    let mut out = Vec::new();
    for item in seq.try_iter()? {
        out.push(item?.extract::<PyBackedStr>()?);
    }
    Ok(out)
}

/// Contiguous token arena for batch tokenizers that transform or combine characters.
pub(crate) struct FlatTokenBatch {
    pub(crate) arena: String,
    pub(crate) token_offsets: Vec<usize>,
    pub(crate) doc_offsets: Vec<usize>,
}

impl FlatTokenBatch {
    fn new(num_docs: usize) -> Self {
        let mut doc_offsets = Vec::with_capacity(num_docs + 1);
        doc_offsets.push(0);
        let mut token_offsets = Vec::with_capacity(num_docs.saturating_mul(4) + 1);
        token_offsets.push(0);
        Self {
            arena: String::new(),
            token_offsets,
            doc_offsets,
        }
    }

    #[inline]
    fn push_token(&mut self, token: &str) {
        self.arena.push_str(token);
        self.token_offsets.push(self.arena.len());
    }

    #[inline]
    fn end_doc(&mut self) {
        self.doc_offsets.push(self.token_offsets.len() - 1);
    }

    pub(crate) fn doc_tokens(&self, doc_idx: usize) -> impl ExactSizeIterator<Item = &str> + '_ {
        let start = self.doc_offsets[doc_idx];
        let end = self.doc_offsets[doc_idx + 1];
        (start..end).map(move |i| &self.arena[self.token_offsets[i]..self.token_offsets[i + 1]])
    }
}

/// Tokenize a batch of strings into lowercase Spanish/ASCII words in a flat arena.
pub(crate) fn tokenize_word_batch_kernel<S: AsRef<str>>(texts: &[S]) -> FlatTokenBatch {
    let mut batch = FlatTokenBatch::new(texts.len());
    let mut lower_buf = String::new();

    for text_ref in texts {
        for_each_word_token(text_ref.as_ref(), &mut lower_buf, |tok| {
            batch.push_token(tok);
        });
        batch.end_doc();
    }

    batch
}

/// Tokenize a batch of strings into whitespace-delimited word n-grams in a flat arena.
pub(crate) fn tokenize_ngram_batch_kernel<S: AsRef<str>>(texts: &[S], n: usize) -> FlatTokenBatch {
    let mut batch = FlatTokenBatch::new(texts.len());
    let mut ranges_buf = Vec::new();
    let mut ngram_buf = String::new();

    for text_ref in texts {
        for_each_ngram_token(text_ref.as_ref(), n, &mut ranges_buf, &mut ngram_buf, |tok| {
            batch.push_token(tok);
        });
        batch.end_doc();
    }

    batch
}

/// Tokenize a batch of strings into lowercased character n-grams in a flat arena.
pub(crate) fn tokenize_char_ngram_batch_kernel<S: AsRef<str>>(
    texts: &[S],
    n: usize,
) -> FlatTokenBatch {
    let mut batch = FlatTokenBatch::new(texts.len());
    let mut lower_buf = String::new();
    let mut offsets_buf = Vec::new();

    for text_ref in texts {
        for_each_char_ngram_token(
            text_ref.as_ref(),
            n,
            &mut lower_buf,
            &mut offsets_buf,
            |tok| {
                batch.push_token(tok);
            },
        );
        batch.end_doc();
    }

    batch
}

#[inline]
fn py_unicode_split<'py>(
    py: Python<'py>,
    text: &Bound<'py, PyString>,
) -> PyResult<Bound<'py, PyList>> {
    // SAFETY: `text` is a valid Python `str`; passing `null_mut()` and `-1` invokes
    // CPython's `str.split()` and returns a new owned `PyList` reference (or null on error).
    let ptr = unsafe { pyo3::ffi::PyUnicode_Split(text.as_ptr(), std::ptr::null_mut(), -1) };
    let obj = unsafe { Bound::from_owned_ptr_or_err(py, ptr)? };
    Ok(unsafe { obj.cast_into_unchecked::<PyList>() })
}

fn flat_batch_to_py<'py>(py: Python<'py>, batch: &FlatTokenBatch) -> PyResult<Bound<'py, PyList>> {
    let num_docs = batch.doc_offsets.len().saturating_sub(1);
    let mut py_docs = Vec::with_capacity(num_docs);
    for doc_idx in 0..num_docs {
        py_docs.push(PyList::new(py, batch.doc_tokens(doc_idx))?);
    }
    PyList::new(py, py_docs)
}

/// Simple tokenizer: splits text on Python Unicode whitespace.
#[pyclass(frozen, module = "yeny_native")]
pub struct SimpleTokenizer;

#[pymethods]
impl SimpleTokenizer {
    #[new]
    fn new() -> Self {
        Self
    }

    fn __reduce__<'py>(slf: &Bound<'py, Self>) -> (Bound<'py, PyType>, Bound<'py, PyTuple>) {
        (slf.get_type(), PyTuple::empty(slf.py()))
    }

    fn _native_spec(&self) -> (&'static str, Option<usize>) {
        ("simple", None)
    }

    fn __call__<'py>(
        &self,
        py: Python<'py>,
        text: &Bound<'py, PyString>,
    ) -> PyResult<Bound<'py, PyList>> {
        py_unicode_split(py, text)
    }

    fn tokenize_batch<'py>(
        &self,
        py: Python<'py>,
        texts: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyList>> {
        if texts.is_instance_of::<PyString>() {
            return Err(PyTypeError::new_err(
                "expected a sequence of strings, got str",
            ));
        }
        if let Ok(list) = texts.cast::<PyList>() {
            let mut py_docs = Vec::with_capacity(list.len());
            for item in list.iter() {
                let text = item.cast::<PyString>()?;
                py_docs.push(py_unicode_split(py, text)?);
            }
            return PyList::new(py, py_docs);
        }
        let out = PyList::empty(py);
        for item in texts.try_iter()? {
            let item = item?;
            let text = item.cast::<PyString>()?;
            out.append(py_unicode_split(py, text)?)?;
        }
        Ok(out)
    }
}

/// Word tokenizer matching Python's `re.findall(r'\b[a-záéíóúüñ]+\b', text.lower())`.
#[pyclass(frozen, module = "yeny_native")]
pub struct WordTokenizer;

#[pymethods]
impl WordTokenizer {
    #[new]
    fn new() -> Self {
        Self
    }

    fn __reduce__<'py>(slf: &Bound<'py, Self>) -> (Bound<'py, PyType>, Bound<'py, PyTuple>) {
        (slf.get_type(), PyTuple::empty(slf.py()))
    }

    fn _native_spec(&self) -> (&'static str, Option<usize>) {
        ("word", None)
    }

    fn __call__<'py>(&self, py: Python<'py>, text: &str) -> PyResult<Bound<'py, PyList>> {
        let mut lower_buf = String::new();
        let list = PyList::empty(py);
        let mut err: Option<PyErr> = None;
        for_each_word_token(text, &mut lower_buf, |tok| {
            if err.is_none() {
                if let Err(e) = list.append(PyString::new(py, tok)) {
                    err = Some(e);
                }
            }
        });
        if let Some(e) = err {
            return Err(e);
        }
        Ok(list)
    }

    fn tokenize_batch<'py>(
        &self,
        py: Python<'py>,
        texts: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyList>> {
        let texts_owned = extract_py_strings(texts)?;
        if texts_owned.is_empty() {
            return Ok(PyList::empty(py));
        }
        let batch = py.detach(|| tokenize_word_batch_kernel(&texts_owned));
        drop(texts_owned);
        flat_batch_to_py(py, &batch)
    }
}

/// Word n-gram tokenizer over whitespace-delimited tokens.
#[pyclass(frozen, module = "yeny_native")]
pub struct NgramTokenizer {
    #[pyo3(get)]
    n: usize,
}

#[pymethods]
impl NgramTokenizer {
    #[new]
    #[pyo3(signature = (n=2))]
    fn new(n: isize) -> PyResult<Self> {
        if n <= 0 {
            return Err(PyValueError::new_err("n must be greater than 0"));
        }
        Ok(Self { n: n as usize })
    }

    fn __reduce__<'py>(slf: &Bound<'py, Self>) -> (Bound<'py, PyType>, (usize,)) {
        (slf.get_type(), (slf.get().n,))
    }

    fn _native_spec(&self) -> (&'static str, Option<usize>) {
        ("ngram", Some(self.n))
    }

    fn __repr__(&self) -> String {
        format!("ngram_{}_tokenizer", self.n)
    }

    fn __call__<'py>(&self, py: Python<'py>, text: &str) -> PyResult<Bound<'py, PyList>> {
        let mut ranges_buf = Vec::new();
        let mut ngram_buf = String::new();
        let list = PyList::empty(py);
        let mut err: Option<PyErr> = None;
        for_each_ngram_token(text, self.n, &mut ranges_buf, &mut ngram_buf, |tok| {
            if err.is_none() {
                if let Err(e) = list.append(PyString::new(py, tok)) {
                    err = Some(e);
                }
            }
        });
        if let Some(e) = err {
            return Err(e);
        }
        Ok(list)
    }

    fn tokenize_batch<'py>(
        &self,
        py: Python<'py>,
        texts: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyList>> {
        let texts_owned = extract_py_strings(texts)?;
        if texts_owned.is_empty() {
            return Ok(PyList::empty(py));
        }
        let n = self.n;
        let batch = py.detach(|| tokenize_ngram_batch_kernel(&texts_owned, n));
        drop(texts_owned);
        flat_batch_to_py(py, &batch)
    }
}

/// Lowercased sliding-window character n-gram tokenizer.
#[pyclass(frozen, module = "yeny_native")]
pub struct CharNgramTokenizer {
    #[pyo3(get)]
    n: usize,
}

#[pymethods]
impl CharNgramTokenizer {
    #[new]
    #[pyo3(signature = (n=3))]
    fn new(n: isize) -> PyResult<Self> {
        if n <= 0 {
            return Err(PyValueError::new_err("n must be greater than 0"));
        }
        Ok(Self { n: n as usize })
    }

    fn __reduce__<'py>(slf: &Bound<'py, Self>) -> (Bound<'py, PyType>, (usize,)) {
        (slf.get_type(), (slf.get().n,))
    }

    fn _native_spec(&self) -> (&'static str, Option<usize>) {
        ("char_ngram", Some(self.n))
    }

    fn __repr__(&self) -> String {
        format!("char_{}gram_tokenizer", self.n)
    }

    fn __call__<'py>(&self, py: Python<'py>, text: &str) -> PyResult<Bound<'py, PyList>> {
        let mut lower_buf = String::new();
        let mut offsets_buf = Vec::new();
        let list = PyList::empty(py);
        let mut err: Option<PyErr> = None;
        for_each_char_ngram_token(text, self.n, &mut lower_buf, &mut offsets_buf, |tok| {
            if err.is_none() {
                if let Err(e) = list.append(PyString::new(py, tok)) {
                    err = Some(e);
                }
            }
        });
        if let Some(e) = err {
            return Err(e);
        }
        Ok(list)
    }

    fn tokenize_batch<'py>(
        &self,
        py: Python<'py>,
        texts: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyList>> {
        let texts_owned = extract_py_strings(texts)?;
        if texts_owned.is_empty() {
            return Ok(PyList::empty(py));
        }
        let n = self.n;
        let batch = py.detach(|| tokenize_char_ngram_batch_kernel(&texts_owned, n));
        drop(texts_owned);
        flat_batch_to_py(py, &batch)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const PY_WHITESPACE: [char; 29] = [
        '\u{0009}', '\u{000a}', '\u{000b}', '\u{000c}', '\u{000d}', '\u{001c}', '\u{001d}',
        '\u{001e}', '\u{001f}', '\u{0020}', '\u{0085}', '\u{00a0}', '\u{1680}', '\u{2000}',
        '\u{2001}', '\u{2002}', '\u{2003}', '\u{2004}', '\u{2005}', '\u{2006}', '\u{2007}',
        '\u{2008}', '\u{2009}', '\u{200a}', '\u{2028}', '\u{2029}', '\u{202f}', '\u{205f}',
        '\u{3000}',
    ];

    fn collect_simple_tokens(texts: &[&str]) -> Vec<Vec<String>> {
        texts
            .iter()
            .map(|text| {
                let mut tokens = Vec::new();
                for_each_simple_token(text, |tok| tokens.push(tok.to_owned()));
                tokens
            })
            .collect()
    }

    fn collect_flat_batch(batch: &FlatTokenBatch) -> Vec<Vec<String>> {
        let num_docs = batch.doc_offsets.len().saturating_sub(1);
        (0..num_docs)
            .map(|i| batch.doc_tokens(i).map(str::to_owned).collect())
            .collect()
    }

    #[test]
    fn py_whitespace_classification_matches_python() {
        for ch in PY_WHITESPACE {
            assert!(is_py_whitespace_char(ch), "expected whitespace for {ch:?}");
            if ch.is_ascii() {
                assert!(
                    is_py_whitespace_byte(ch as u8),
                    "expected ascii whitespace byte for {ch:?}"
                );
            }
        }
        for ch in ['\0', '\x1b', '\u{200b}', '\u{feff}', 'a', '0', '_'] {
            assert!(
                !is_py_whitespace_char(ch),
                "unexpected whitespace for {ch:?}"
            );
            if ch.is_ascii() {
                assert!(
                    !is_py_whitespace_byte(ch as u8),
                    "unexpected ascii whitespace byte for {ch:?}"
                );
            }
        }
    }

    fn as_owned(rows: &[&[&str]]) -> Vec<Vec<String>> {
        rows.iter()
            .map(|r| r.iter().map(|s| (*s).to_owned()).collect())
            .collect()
    }

    #[test]
    fn simple_tokens_handle_empty_ascii_and_unicode_whitespace() {
        let empty: [&str; 0] = [];
        assert!(collect_simple_tokens(&empty).is_empty());

        let sep_doc = format!("a{}b{}c", '\x1c', '\u{3000}');
        let texts = [
            "",
            "   \t\n\x1c\x1d\x1e\x1f  ",
            "hello   world\x1cfoo\x1dbar\x1ebaz\x1fqux",
            sep_doc.as_str(),
            "a\u{200b}b\u{feff}c",
        ];
        assert_eq!(
            collect_simple_tokens(&texts),
            as_owned(&[
                &[],
                &[],
                &["hello", "world", "foo", "bar", "baz", "qux"],
                &["a", "b", "c"],
                &["a\u{200b}b\u{feff}c"],
            ])
        );
    }

    #[test]
    fn word_batch_handles_ascii_fast_path_and_spanish_unicode() {
        let empty: [&str; 0] = [];
        assert!(collect_flat_batch(&tokenize_word_batch_kernel(&empty)).is_empty());

        let texts = [
            "",
            "lowercase ascii words only",
            "Mixed CASE Python3 2026 well-known",
            "Árbol, Ñandú y Pingüino!",
        ];
        assert_eq!(
            collect_flat_batch(&tokenize_word_batch_kernel(&texts)),
            as_owned(&[
                &[],
                &["lowercase", "ascii", "words", "only"],
                &["mixed", "case", "well", "known"],
                &["árbol", "ñandú", "y", "pingüino"],
            ])
        );
    }

    #[test]
    fn ngram_batch_uses_python_whitespace_and_skips_short_docs() {
        let empty: [&str; 0] = [];
        assert!(collect_flat_batch(&tokenize_ngram_batch_kernel(&empty, 2)).is_empty());

        let texts = ["", "single", "a\x1cb\x1dc", "uno\u{00a0}dos   tres"];
        assert_eq!(
            collect_flat_batch(&tokenize_ngram_batch_kernel(&texts, 2)),
            as_owned(&[
                &[],
                &[],
                &["a b", "b c"],
                &["uno dos", "dos tres"],
            ])
        );
    }

    #[test]
    fn char_ngram_batch_handles_ascii_fast_path_unicode_and_short_docs() {
        let empty: [&str; 0] = [];
        assert!(collect_flat_batch(&tokenize_char_ngram_batch_kernel(&empty, 3)).is_empty());

        let texts = ["", "ab", "abcd", "AbCd", "Árbol"];
        assert_eq!(
            collect_flat_batch(&tokenize_char_ngram_batch_kernel(&texts, 3)),
            as_owned(&[
                &[],
                &[],
                &["abc", "bcd"],
                &["abc", "bcd"],
                &["árb", "rbo", "bol"],
            ])
        );
    }
}
