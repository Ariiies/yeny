use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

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

/// Emit whitespace-delimited tokens without allocating intermediate vectors.
pub(crate) fn for_each_simple_token(text: &str, mut f: impl FnMut(&str)) {
    for token in text.split_whitespace() {
        f(token);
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
        lower_buf.clear();
        lower_buf.push_str(text);
        lower_buf.make_ascii_lowercase();
        let bytes = lower_buf.as_bytes();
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
                    f(&lower_buf[run_start..idx]);
                }
                in_run = false;
            }
        }

        if in_run && run_valid {
            f(&lower_buf[run_start..]);
        }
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
    for word in text.split_whitespace() {
        let start = word.as_ptr() as usize - base;
        ranges_buf.push((start, start + word.len()));
    }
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
        lower_buf.clear();
        lower_buf.push_str(text);
        lower_buf.make_ascii_lowercase();
        let end = lower_buf.len() - n;
        for i in 0..=end {
            f(&lower_buf[i..i + n]);
        }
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

/// Simple tokenizer: splits text on Unicode whitespace.
#[pyclass(frozen)]
pub struct SimpleTokenizer;

#[pymethods]
impl SimpleTokenizer {
    #[new]
    fn new() -> Self {
        Self
    }

    fn _native_spec(&self) -> (&'static str, Option<usize>) {
        ("simple", None)
    }

    fn __call__(&self, text: &str) -> Vec<String> {
        let mut out = Vec::new();
        for_each_simple_token(text, |tok| out.push(tok.to_owned()));
        out
    }
}

/// Word tokenizer matching Python's `re.findall(r'\b[a-záéíóúüñ]+\b', text.lower())`.
#[pyclass(frozen)]
pub struct WordTokenizer;

#[pymethods]
impl WordTokenizer {
    #[new]
    fn new() -> Self {
        Self
    }

    fn _native_spec(&self) -> (&'static str, Option<usize>) {
        ("word", None)
    }

    fn __call__(&self, text: &str) -> Vec<String> {
        let mut lower_buf = String::new();
        let mut out = Vec::new();
        for_each_word_token(text, &mut lower_buf, |tok| out.push(tok.to_owned()));
        out
    }
}

/// Word n-gram tokenizer over whitespace-delimited tokens.
#[pyclass(frozen)]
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

    fn _native_spec(&self) -> (&'static str, Option<usize>) {
        ("ngram", Some(self.n))
    }

    fn __repr__(&self) -> String {
        format!("ngram_{}_tokenizer", self.n)
    }

    fn __call__(&self, text: &str) -> Vec<String> {
        let mut ranges_buf = Vec::new();
        let mut ngram_buf = String::new();
        let mut out = Vec::new();
        for_each_ngram_token(text, self.n, &mut ranges_buf, &mut ngram_buf, |tok| {
            out.push(tok.to_owned());
        });
        out
    }
}

/// Lowercased sliding-window character n-gram tokenizer.
#[pyclass(frozen)]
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

    fn _native_spec(&self) -> (&'static str, Option<usize>) {
        ("char_ngram", Some(self.n))
    }

    fn __repr__(&self) -> String {
        format!("char_{}gram_tokenizer", self.n)
    }

    fn __call__(&self, text: &str) -> Vec<String> {
        let mut lower_buf = String::new();
        let mut offsets_buf = Vec::new();
        let mut out = Vec::new();
        for_each_char_ngram_token(text, self.n, &mut lower_buf, &mut offsets_buf, |tok| {
            out.push(tok.to_owned());
        });
        out
    }
}
