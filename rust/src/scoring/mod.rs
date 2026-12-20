use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PySequence;

use crate::buffer::{F64Buffer, Int32Buffer};

pub mod taat;

use taat::{
    score_core_taat_kernel, score_count_taat_kernel, score_lite_taat_kernel, PostingList,
};

struct PostingBuffers {
    ids: Int32Buffer,
    freqs: Int32Buffer,
}

impl PostingBuffers {
    fn as_posting_list(&self) -> PostingList<'_> {
        PostingList {
            doc_ids: self.ids.as_slice(),
            freqs: self.freqs.as_slice(),
        }
    }

    fn release(self, py: Python<'_>) {
        self.ids.release(py);
        self.freqs.release(py);
    }
}

fn acquire_postings(
    postings_list: &Bound<'_, PySequence>,
    weights_len: usize,
) -> PyResult<Vec<PostingBuffers>> {
    let n = postings_list.len()?;
    if n != weights_len {
        return Err(PyValueError::new_err(format!(
            "postings_list length ({n}) must match weights length ({weights_len})"
        )));
    }
    let mut out: Vec<PostingBuffers> = Vec::with_capacity(n);
    for i in 0..n {
        let item = postings_list.get_item(i)?;
        let (ids_obj, freqs_obj): (Bound<'_, PyAny>, Bound<'_, PyAny>) = item.extract()?;
        let ids = Int32Buffer::from_py(&ids_obj, "doc_ids")?;
        let freqs = Int32Buffer::from_py(&freqs_obj, "freqs")?;
        if ids.len() != freqs.len() {
            let py = item.py();
            let ids_len = ids.len();
            let freqs_len = freqs.len();
            ids.release(py);
            freqs.release(py);
            for buf in out {
                buf.release(py);
            }
            return Err(PyValueError::new_err(format!(
                "doc_ids length ({ids_len}) must match freqs length ({freqs_len})"
            )));
        }
        out.push(PostingBuffers { ids, freqs });
    }
    Ok(out)
}

fn release_postings(py: Python<'_>, buffers: Vec<PostingBuffers>) {
    for buf in buffers {
        buf.release(py);
    }
}

fn normalize_top_k(top_k: Option<isize>) -> Option<usize> {
    match top_k {
        None => None,
        Some(k) if k <= 0 => Some(0),
        Some(k) => Some(k as usize),
    }
}

/// Score documents by raw weighted term-frequency sum using zero-copy TAAT.
#[pyfunction]
#[pyo3(signature = (postings_list, query_weights, total_docs, top_k=None))]
pub fn score_count_taat(
    py: Python<'_>,
    postings_list: &Bound<'_, PySequence>,
    query_weights: Vec<f64>,
    total_docs: usize,
    top_k: Option<isize>,
) -> PyResult<Vec<(usize, f64)>> {
    let buffers = acquire_postings(postings_list, query_weights.len())?;
    let limit = normalize_top_k(top_k);
    if matches!(limit, Some(0)) || buffers.is_empty() || total_docs == 0 {
        release_postings(py, buffers);
        return Ok(Vec::new());
    }

    let result = py.detach(|| {
        let views: Vec<PostingList<'_>> =
            buffers.iter().map(PostingBuffers::as_posting_list).collect();
        score_count_taat_kernel(&views, &query_weights, total_docs, limit)
    });
    release_postings(py, buffers);
    Ok(result)
}

/// Score documents by length-normalized term frequency using zero-copy TAAT.
#[pyfunction]
#[pyo3(signature = (postings_list, query_weights, doc_lengths, total_docs, top_k=None))]
pub fn score_lite_taat(
    py: Python<'_>,
    postings_list: &Bound<'_, PySequence>,
    query_weights: Vec<f64>,
    doc_lengths: &Bound<'_, PyAny>,
    total_docs: usize,
    top_k: Option<isize>,
) -> PyResult<Vec<(usize, f64)>> {
    let buffers = acquire_postings(postings_list, query_weights.len())?;
    let dl_buf = match Int32Buffer::from_py(doc_lengths, "doc_lengths") {
        Ok(b) => b,
        Err(err) => {
            release_postings(py, buffers);
            return Err(err);
        }
    };
    let limit = normalize_top_k(top_k);
    if matches!(limit, Some(0)) || buffers.is_empty() || total_docs == 0 {
        dl_buf.release(py);
        release_postings(py, buffers);
        return Ok(Vec::new());
    }

    let result = py.detach(|| {
        let views: Vec<PostingList<'_>> =
            buffers.iter().map(PostingBuffers::as_posting_list).collect();
        score_lite_taat_kernel(&views, &query_weights, dl_buf.as_slice(), total_docs, limit)
    });
    dl_buf.release(py);
    release_postings(py, buffers);
    Ok(result)
}

/// Score documents by TF-IDF cosine similarity using zero-copy TAAT.
#[pyfunction]
#[pyo3(signature = (postings_list, term_weights, doc_lengths, doc_norms, total_docs, top_k=None))]
pub fn score_core_taat(
    py: Python<'_>,
    postings_list: &Bound<'_, PySequence>,
    term_weights: Vec<f64>,
    doc_lengths: &Bound<'_, PyAny>,
    doc_norms: &Bound<'_, PyAny>,
    total_docs: usize,
    top_k: Option<isize>,
) -> PyResult<Vec<(usize, f64)>> {
    let buffers = acquire_postings(postings_list, term_weights.len())?;
    let dl_buf = match Int32Buffer::from_py(doc_lengths, "doc_lengths") {
        Ok(b) => b,
        Err(err) => {
            release_postings(py, buffers);
            return Err(err);
        }
    };
    let norms_buf = match F64Buffer::from_py(doc_norms, "doc_norms") {
        Ok(b) => b,
        Err(err) => {
            dl_buf.release(py);
            release_postings(py, buffers);
            return Err(err);
        }
    };
    let limit = normalize_top_k(top_k);
    if matches!(limit, Some(0)) || buffers.is_empty() || total_docs == 0 {
        norms_buf.release(py);
        dl_buf.release(py);
        release_postings(py, buffers);
        return Ok(Vec::new());
    }

    let result = py.detach(|| {
        let views: Vec<PostingList<'_>> =
            buffers.iter().map(PostingBuffers::as_posting_list).collect();
        score_core_taat_kernel(
            &views,
            &term_weights,
            dl_buf.as_slice(),
            norms_buf.as_slice(),
            total_docs,
            limit,
        )
    });
    norms_buf.release(py);
    dl_buf.release(py);
    release_postings(py, buffers);
    Ok(result)
}
