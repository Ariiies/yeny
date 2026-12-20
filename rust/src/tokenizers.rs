use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

#[inline]
fn is_spanish_word_char(c: char) -> bool {
    matches!(c, 'a'..='z' | 'á' | 'é' | 'í' | 'ó' | 'ú' | 'ü' | 'ñ')
}

#[inline]
fn is_py_word_char(c: char) -> bool {
    c.is_alphanumeric() || c == '_'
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

    fn __call__(&self, text: &str) -> Vec<String> {
        text.split_whitespace().map(str::to_string).collect()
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

    fn __call__(&self, text: &str) -> Vec<String> {
        if text.is_empty() {
            return Vec::new();
        }
        let lower = text.to_lowercase();
        let mut tokens = Vec::new();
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
                    tokens.push(lower[run_start..idx].to_owned());
                }
                in_run = false;
            }
        }

        if in_run && run_valid {
            tokens.push(lower[run_start..].to_owned());
        }

        tokens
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

    fn __repr__(&self) -> String {
        format!("ngram_{}_tokenizer", self.n)
    }

    fn __call__(&self, text: &str) -> Vec<String> {
        let words: Vec<&str> = text.split_whitespace().collect();
        if words.len() < self.n {
            return Vec::new();
        }
        words.windows(self.n).map(|w| w.join(" ")).collect()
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

    fn __repr__(&self) -> String {
        format!("char_{}gram_tokenizer", self.n)
    }

    fn __call__(&self, text: &str) -> Vec<String> {
        let lower = text.to_lowercase();
        let mut offsets: Vec<usize> = lower.char_indices().map(|(i, _)| i).collect();
        let char_count = offsets.len();
        if char_count < self.n {
            return Vec::new();
        }
        offsets.push(lower.len());

        let count = char_count - self.n + 1;
        let mut out = Vec::with_capacity(count);
        for i in 0..count {
            out.push(lower[offsets[i]..offsets[i + self.n]].to_owned());
        }
        out
    }
}
