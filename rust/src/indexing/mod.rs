use core::slice;

use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::pybacked::PyBackedStr;
use pyo3::types::{PyBytes, PyList, PyString};

pub(crate) mod builder;

use builder::{
    build_index_from_flat_tokens_kernel, build_index_from_texts_kernel, BuiltIndex, TokenizerSpec,
};

/// Marker trait restricting raw byte reinterpretation to padding-free numeric primitives.
trait NativeBytes: Copy {}
impl NativeBytes for i32 {}
impl NativeBytes for u32 {}
impl NativeBytes for f64 {}

#[inline]
fn as_native_bytes<T: NativeBytes>(data: &[T]) -> &[u8] {
    if data.is_empty() {
        return &[];
    }
    let byte_len = std::mem::size_of_val(data);
    // SAFETY: `T` is restricted to `i32`/`u32`/`f64` (no padding, initialized slice).
    unsafe { slice::from_raw_parts(data.as_ptr().cast::<u8>(), byte_len) }
}

fn parse_tokenizer_spec(tokenizer_kind: &str, n: Option<isize>) -> PyResult<TokenizerSpec> {
    match tokenizer_kind {
        "simple" => Ok(TokenizerSpec::Simple),
        "word" => Ok(TokenizerSpec::Word),
        "ngram" => {
            let width = n.unwrap_or(2);
            if width <= 0 {
                return Err(PyValueError::new_err("n must be greater than 0"));
            }
            Ok(TokenizerSpec::Ngram(width as usize))
        }
        "char_ngram" => {
            let width = n.unwrap_or(3);
            if width <= 0 {
                return Err(PyValueError::new_err("n must be greater than 0"));
            }
            Ok(TokenizerSpec::CharNgram(width as usize))
        }
        other => Err(PyValueError::new_err(format!(
            "unsupported tokenizer_kind: {other:?}"
        ))),
    }
}

fn ensure_doc_count(num_docs: usize) -> PyResult<()> {
    if num_docs > i32::MAX as usize {
        return Err(PyValueError::new_err(format!(
            "document count {num_docs} exceeds i32::MAX"
        )));
    }
    Ok(())
}

fn extract_py_strings(seq: &Bound<'_, PyAny>) -> PyResult<Vec<PyBackedStr>> {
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

fn extract_tokenized_docs(docs: &Bound<'_, PyAny>) -> PyResult<(Vec<PyBackedStr>, Vec<usize>)> {
    if docs.is_instance_of::<PyString>() {
        return Err(PyTypeError::new_err(
            "expected a sequence of token sequences, got str",
        ));
    }
    let mut flat = Vec::new();
    let mut offsets = Vec::new();
    offsets.push(0);

    if let Ok(doc_list) = docs.cast::<PyList>() {
        offsets.reserve(doc_list.len());
        for doc in doc_list.iter() {
            push_tokenized_doc(&doc, &mut flat, &mut offsets)?;
        }
    } else {
        for doc in docs.try_iter()? {
            push_tokenized_doc(&doc?, &mut flat, &mut offsets)?;
        }
    }

    ensure_doc_count(offsets.len().saturating_sub(1))?;
    Ok((flat, offsets))
}

fn push_tokenized_doc(
    doc: &Bound<'_, PyAny>,
    flat: &mut Vec<PyBackedStr>,
    offsets: &mut Vec<usize>,
) -> PyResult<()> {
    if doc.is_instance_of::<PyString>() {
        return Err(PyTypeError::new_err(
            "expected a token sequence per document, got str",
        ));
    }
    if let Ok(tok_list) = doc.cast::<PyList>() {
        flat.reserve(tok_list.len());
        for tok in tok_list.iter() {
            flat.push(tok.extract::<PyBackedStr>()?);
        }
    } else {
        for tok in doc.try_iter()? {
            flat.push(tok?.extract::<PyBackedStr>()?);
        }
    }
    offsets.push(flat.len());
    Ok(())
}

type BuiltIndexPy<'py> = (
    Bound<'py, PyList>,
    Bound<'py, PyBytes>,
    Option<Bound<'py, PyBytes>>,
);

fn built_to_py<'py>(py: Python<'py>, built: BuiltIndex) -> PyResult<BuiltIndexPy<'py>> {
    let entries = built
        .terms
        .into_iter()
        .zip(built.postings)
        .map(|(term, posting)| {
            let py_term = PyString::new(py, &term);
            let py_ids = PyBytes::new(py, as_native_bytes(&posting.doc_ids));
            let py_freqs = PyBytes::new(py, as_native_bytes(&posting.freqs));
            (py_term, py_ids, py_freqs)
        });
    let py_postings = PyList::new(py, entries)?;
    let py_doc_lengths = PyBytes::new(py, as_native_bytes(&built.doc_lengths));
    let py_doc_norms = built
        .doc_norms
        .as_deref()
        .map(|norms| PyBytes::new(py, as_native_bytes(norms)));
    Ok((py_postings, py_doc_lengths, py_doc_norms))
}

/// Tokenize raw texts and construct inverted postings, doc lengths, and optional L2 norms.
#[pyfunction]
#[pyo3(signature = (texts, tokenizer_kind, n=None, compute_norms=false))]
pub fn build_index_from_texts<'py>(
    py: Python<'py>,
    texts: &Bound<'py, PyAny>,
    tokenizer_kind: &str,
    n: Option<isize>,
    compute_norms: bool,
) -> PyResult<BuiltIndexPy<'py>> {
    let spec = parse_tokenizer_spec(tokenizer_kind, n)?;
    let texts_owned = extract_py_strings(texts)?;
    ensure_doc_count(texts_owned.len())?;

    let built = py.detach(|| build_index_from_texts_kernel(&texts_owned, spec, compute_norms));
    drop(texts_owned);

    built_to_py(py, built)
}

/// Construct inverted postings, doc lengths, and optional L2 norms from pre-tokenized documents.
#[pyfunction]
#[pyo3(signature = (tokenized_docs, compute_norms=false))]
pub fn build_index_from_tokens<'py>(
    py: Python<'py>,
    tokenized_docs: &Bound<'py, PyAny>,
    compute_norms: bool,
) -> PyResult<BuiltIndexPy<'py>> {
    let (tokens_owned, doc_offsets) = extract_tokenized_docs(tokenized_docs)?;

    let built = py.detach(|| {
        build_index_from_flat_tokens_kernel(&tokens_owned, &doc_offsets, compute_norms)
    });
    drop(tokens_owned);
    drop(doc_offsets);

    built_to_py(py, built)
}
