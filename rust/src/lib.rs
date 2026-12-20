use pyo3::prelude::*;

mod buffer;
mod indexing;
mod scoring;
mod tokenizers;

use indexing::{build_index_from_texts, build_index_from_tokens};
use scoring::{score_core_taat, score_count_taat, score_lite_taat};
use tokenizers::{CharNgramTokenizer, NgramTokenizer, SimpleTokenizer, WordTokenizer};

/// Return the compiled `yeny-native` crate version.
#[pyfunction]
fn version() -> &'static str {
    env!("CARGO_PKG_VERSION")
}

/// Optional native Rust extension module for Yeny.
#[pymodule]
fn yeny_native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(version, m)?)?;
    m.add_function(wrap_pyfunction!(build_index_from_texts, m)?)?;
    m.add_function(wrap_pyfunction!(build_index_from_tokens, m)?)?;
    m.add_function(wrap_pyfunction!(score_count_taat, m)?)?;
    m.add_function(wrap_pyfunction!(score_lite_taat, m)?)?;
    m.add_function(wrap_pyfunction!(score_core_taat, m)?)?;
    m.add_class::<SimpleTokenizer>()?;
    m.add_class::<WordTokenizer>()?;
    m.add_class::<NgramTokenizer>()?;
    m.add_class::<CharNgramTokenizer>()?;
    Ok(())
}
