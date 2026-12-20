# Optional Rust Native Backend (`yeny_native`)

Yeny ships an optional Rust extension crate (`yeny-native`, located under `rust/` and exposed to Python as `yeny_native`) built with [PyO3](https://pyo3.rs/) `0.29` and [`maturin`](https://www.maturin.rs/). It accelerates tokenization, inverted index construction, and Term-at-a-Time (TAAT) scoring while preserving zero mandatory dependencies and a 100% transparent pure-Python fallback.

---

## Design Philosophy

- **Zero mandatory dependencies:** Yeny's core package declares `dependencies = []` in `pyproject.toml`. Everything runs on pure Python 3.10+ using only the standard library.
- **Transparent pure-Python fallback:** If `yeny_native` is not installed, or if `YENY_DISABLE_NATIVE` is enabled, Yeny automatically runs the equivalent pure-Python implementations with no API changes required.
- **Strict numerical and behavioral parity:** Native tokenizers, index builders, and TAAT scoring kernels are verified against their pure-Python counterparts (`rel_tol=1e-9`, `abs_tol=1e-12` for floating-point scores and norms).
- **Minimal native dependency footprint:** `rust/Cargo.toml` depends exclusively on `pyo3 = { version = "0.29", features = ["extension-module"] }` and the Rust standard library (`std`) — zero extra third-party crates.

---

## What is Accelerated (Phases 1 & 2)

| Phase | Area | `yeny_native` Exports | Python Integration | Fallback Behavior |
|---|---|---|---|---|
| Phase 1 | Built-in tokenizers | `SimpleTokenizer`, `WordTokenizer`, `NgramTokenizer`, `CharNgramTokenizer` | `yeny.utils.nlp.tokenizers` binds public names when `USING_NATIVE_TOKENIZERS` is `True` | `PySimpleTokenizer`, `PyWordTokenizer`, `PyNgramTokenizer`, `PyCharNgramTokenizer` |
| Phase 2 | Zero-copy TAAT scoring + Top-K | `score_count_taat`, `score_lite_taat`, `score_core_taat` | `CountEngine.search`, `LiteEngine.search`, `CoreEngine.search` (in-memory compact arrays & `.yny` `mmap` views) | Pure-Python linear TAAT + `heapq` / `sorted` |
| Phase 2 | Fused inverted index builder | `build_index_from_texts`, `build_index_from_tokens` | `yeny.utils.index.native.build_fused_index_bundle` called by `CoreEngine`, `LiteEngine`, and `CountEngine` | `parallel_preprocess` + `build_index_from_tokens` (custom preprocessors) or full pure-Python pipeline |

### Phase 1 — Built-in Tokenizers

Implemented in `rust/src/tokenizers.rs` and wired through `src/yeny/utils/nlp/tokenizers.py`:

- **Frozen PyO3 classes (`#[pyclass(frozen)]`):** `SimpleTokenizer`, `WordTokenizer`, `NgramTokenizer(n=2)`, and `CharNgramTokenizer(n=3)`.
- **Pure-Python counterparts retained:** `PySimpleTokenizer`, `PyWordTokenizer`, `PyNgramTokenizer`, and `PyCharNgramTokenizer` remain intact and directly importable. When `_native.USING_NATIVE_TOKENIZERS` is `True`, the public names (`SimpleTokenizer`, `WordTokenizer`, `NgramTokenizer`, `CharNgramTokenizer`) bind to `yeny_native.*`; otherwise they bind to `Py*`.
- **`_native_spec()` dispatch hook:** Both native and pure-Python built-in tokenizers expose `_native_spec()` returning:
  - `("simple", None)` for `SimpleTokenizer`
  - `("word", None)` for `WordTokenizer`
  - `("ngram", n)` for `NgramTokenizer(n)`
  - `("char_ngram", n)` for `CharNgramTokenizer(n)`
- **Safe subclass handling:** On the `Py*` classes, `_native_spec()` checks `type(self).__call__ is <Class>.__call__` and returns `None` if a subclass overrides `__call__`, ensuring custom subclass logic is never bypassed.
- **Shared zero-allocation helpers:** Pure-Rust `pub(crate)` streaming functions (`for_each_simple_token`, `for_each_word_token`, `for_each_ngram_token`, `for_each_char_ngram_token`) avoid allocating intermediate token vectors and are reused directly by the fused index builder.

### Phase 2 — Zero-Copy TAAT Scoring + Top-K Kernels

Implemented in `rust/src/buffer.rs`, `rust/src/scoring/mod.rs`, and `rust/src/scoring/taat.rs`:

- **Exported functions:**
  - `score_count_taat(postings_list, query_weights, total_docs, top_k=None)` — raw weighted term-frequency sum (`CountEngine`).
  - `score_lite_taat(postings_list, query_weights, doc_lengths, total_docs, top_k=None)` — length-normalized term frequency (`LiteEngine`).
  - `score_core_taat(postings_list, term_weights, doc_lengths, doc_norms, total_docs, top_k=None)` — TF-IDF cosine similarity using precomputed term weights (`CoreEngine`).
- **In-memory and `mmap` support:** Engines pass buffers directly from both `CompactPostings` / `CompactDocLengths` / `CompactDocNorms` and `.yny` `mmap` views (`MmapPostings` / `MmapDocLengths` / `MmapDocNorms`).
- **Zero-copy PEP 3118 buffers:** `Int32Buffer` validates 1D C-contiguous 4-byte native-endian `"i"`/`"I"` buffers (also accepting `"l"`/`"L"` when `itemsize == 4`), and `F64Buffer` validates 1D C-contiguous 8-byte native-endian `"d"` buffers. Unaligned `.yny` `mmap` views safely fall back to byte-slice reads without copying.
- **GIL release:** All three scoring functions release the Python GIL via `py.detach` while executing the Rust kernel.
- **Adaptive accumulation & Top-K selection:**
  - Dedicated fast path for single-term queries (no accumulator allocation).
  - Thread-local, generation-stamped dense scratch buffer (`DenseScratch`) used when `total_docs <= 65_536`, or up to `4_194_304` documents when `total_postings * 16 >= total_docs` (or already sized for `total_docs`).
  - Automatic fallback to sparse `HashMap` accumulation for very large/sparse corpora (or when `total_docs > u32::MAX`).
  - Bounded `BinaryHeap` collector for `top_k <= 256`; `Vec` with `select_nth_unstable_by` + sort for larger or unbounded `top_k`.
- **Deterministic semantics:** Results sort descending by score (`f64::total_cmp`) with ascending internal `doc_id` tie-breaking. Negative `doc_id`, zero frequencies, zero `doc_lengths`, and non-positive or non-finite `doc_norms` are filtered out.

### Phase 2 — Fused Inverted Index Builder

Implemented in `rust/src/indexing/mod.rs`, `rust/src/indexing/builder.rs`, and `src/yeny/utils/index/native.py`:

- **Exported functions:**
  - `build_index_from_texts(texts, tokenizer_kind, n=None, compute_norms=False)`
  - `build_index_from_tokens(tokenized_docs, compute_norms=False)`
- **Single FFI crossing:** `build_fused_index_bundle(texts, preprocessor, *, compute_norms=False)` returns a `NativeIndexBundle(index, doc_lengths, doc_norms)`. Tokenization, inverted postings construction, `doc_lengths`, and optional TF-IDF L2 `doc_norms` (`compute_norms=True` in `CoreEngine`; `False` in `LiteEngine` and `CountEngine`) execute inside one `py.detach` call.
- **Compact buffer hydration:** Rust returns native-endian `PyBytes` buffers wrapped directly in Python via `hydrate_postings` (`CompactPostings`), `hydrate_doc_lengths` (`CompactDocLengths`), and `hydrate_doc_norms` (`CompactDocNorms`).
- **`LiteEngine` default mapping:** `LiteEngine`'s default `_default_lite_preprocessor` is mapped to `CharNgramTokenizer(3)` so it automatically uses the fused text path.
- **Custom Python preprocessor fallback:**
  - `get_native_tokenizer_spec(preprocessor)` inspects `_native_spec()`.
  - When it returns `None` (custom callables, spaCy/NLTK pipelines, or tokenizer subclasses overriding `__call__`), `build_fused_index_bundle` preprocesses documents via `parallel_preprocess` in Python and passes the token sequences to `build_index_from_tokens` — still accelerating postings, `doc_lengths`, and `doc_norms` construction in Rust.
  - When `_native.USING_NATIVE_INDEXING` is `False`, all engines transparently run the pure-Python indexing pipeline.

---

## Runtime Inspection & Control

All native capability flags are centralized in `yeny._native`:

```python
from yeny import _native

print("version:", _native.NATIVE_VERSION)
print("tokenizers:", _native.USING_NATIVE_TOKENIZERS)
print("scoring:", _native.USING_NATIVE_SCORING)
print("indexing:", _native.USING_NATIVE_INDEXING)
```

| Symbol | Type | Meaning |
|---|---|---|
| `NATIVE_VERSION` | `str \| None` | Version returned by `yeny_native.version()`, or `None` if unavailable/disabled |
| `USING_NATIVE_TOKENIZERS` | `bool` | `True` when all four tokenizer classes exist on `yeny_native` |
| `USING_NATIVE_SCORING` | `bool` | `True` when `score_count_taat`, `score_lite_taat`, and `score_core_taat` exist |
| `USING_NATIVE_INDEXING` | `bool` | `True` when `build_index_from_texts` and `build_index_from_tokens` exist |
| `refresh()` | `() -> None` | Re-evaluates `YENY_DISABLE_NATIVE` and updates all flags in `yeny._native` |

### Disabling Native Acceleration

Set `YENY_DISABLE_NATIVE` in the environment to force pure-Python execution (accepted values, case-insensitive: `"1"`, `"true"`, `"yes"`):

```bash
YENY_DISABLE_NATIVE=1 python your_script.py
```

Set `YENY_DISABLE_NATIVE` **before** importing `yeny` so import-time tokenizer bindings in `yeny.utils.nlp.tokenizers` also resolve to the `Py*` classes.

---

## Local Build & Verification

### Installation

Install the optional PyPI extra:

```bash
pip install yeny[rust]
```

Or compile locally from source (requires the Rust toolchain):

```bash
# Development install inside the active venv using maturin
maturin develop --release -m rust/Cargo.toml

# Standalone venv install via PEP 517 backend (rust/pyproject.toml)
pip install ./rust
```

### Tests

Run the pure-Rust unit tests (no Python linkage required for the kernels):

```bash
cargo test --manifest-path rust/Cargo.toml
```

Run the dual Python test gate (native enabled vs. pure-Python forced):

```bash
uv run --no-sync pytest -q
YENY_DISABLE_NATIVE=1 uv run --no-sync pytest -q
```

Targeted parity test suites live under `tests/test_utils/`:

- `tests/test_utils/test_rust_tokenizer_parity.py`
- `tests/test_utils/test_rust_scoring_parity.py`
- `tests/test_utils/test_rust_indexing_parity.py`

### Deterministic A/B Benchmarks

Compare pure Python against `yeny_native` on the exact same frozen corpus, queries, and tokenizer:

```bash
uv run --no-sync python -m benchmarks run --profile medium --no-native
uv run --no-sync python -m benchmarks run --profile medium --native
```

- **Default (no flag):** auto-detects `yeny_native` while respecting `YENY_DISABLE_NATIVE`.
- **`--no-native`:** sets `YENY_DISABLE_NATIVE=1` in every isolated worker subprocess.
- **`--native`:** clears `YENY_DISABLE_NATIVE` and fails fast (exit code `1`) if `yeny_native` cannot be imported.

See [Benchmarks](17-benchmarks.md) for full methodology, metrics, and JSON metadata fields.

---

## Architecture & Security Notes

### Pure-Rust Kernels vs. Validated PyO3 Boundary

The crate separates computational kernels from FFI glue:

- **Pure-Rust kernels (`pub(crate)` / standalone):**
  - `rust/src/tokenizers.rs` — streaming character/word/n-gram tokenizers.
  - `rust/src/scoring/taat.rs` — marked `#![forbid(unsafe_code)]`; TAAT accumulation, dense/sparse switching, and Top-K selection.
  - `rust/src/indexing/builder.rs` — single-pass inverted index accumulator, `doc_lengths`, and TF-IDF L2 `doc_norms`.
  - All kernels operate on plain Rust slices and types and are unit-tested directly with `cargo test`.
- **Validated PyO3 boundary:**
  - `rust/src/lib.rs`, `rust/src/buffer.rs`, `rust/src/scoring/mod.rs`, and `rust/src/indexing/mod.rs`.
  - Enforces 1D C-contiguous layout, absence of suboffsets, native endianness, element width and format codes, alignment checks with byte-slice fallback, `i32::MAX` document count limit, rejection of bare `str` where sequences are expected, `py.detach` GIL release, and explicit buffer release.
  - Minimal `unsafe` blocks are strictly confined to validated raw slice views in `rust/src/buffer.rs` and padding-free `NativeBytes` (`i32`, `u32`, `f64`) byte reinterpretation in `rust/src/indexing/mod.rs`.

### Hasher Security Note (`FxHasher`)

`rust/src/indexing/builder.rs` uses an internal deterministic `FxHasher` (`FX_SEED = 0x517c_c1b7_2722_0a95`) for the vocabulary `HashMap` during index construction.

- **Why:** Avoids SipHash overhead for faster indexing while keeping zero external crate dependencies.
- **Limitation:** `FxHasher` is non-cryptographic and **not HashDoS-resistant** against adversarial, untrusted inputs crafted to trigger hash collisions.
- **Mitigation:** When indexing untrusted external text, enforce input-size/token limits and rate limiting at the application boundary, or run with `YENY_DISABLE_NATIVE=1` if HashDoS resistance is required.

---

## Next step

- [How it works](11-how-it-works.md) — Inverted index layout, `.yny` format, and ranking math
- [Tests](16-tests.md) — Running the full test suite and parity checks
- [Benchmarks](17-benchmarks.md) — Deterministic A/B measurements and caveats
