use std::collections::HashMap;
use std::hash::{BuildHasherDefault, Hasher};

use crate::tokenizers::{
    for_each_char_ngram_token, for_each_ngram_token, for_each_simple_token, for_each_word_token,
};

const FX_SEED: u64 = 0x517c_c1b7_2722_0a95;

/// Deterministic, non-cryptographic hasher chosen to avoid SipHash overhead without adding
/// external crate dependencies.
///
/// Not HashDoS-resistant against adversarial untrusted inputs.
#[derive(Default)]
struct FxHasher {
    hash: u64,
}

impl FxHasher {
    #[inline]
    fn add(&mut self, word: u64) {
        self.hash = (self.hash.rotate_left(5) ^ word).wrapping_mul(FX_SEED);
    }
}

impl Hasher for FxHasher {
    #[inline]
    fn write(&mut self, mut bytes: &[u8]) {
        while bytes.len() >= 8 {
            let chunk = u64::from_ne_bytes(bytes[..8].try_into().unwrap());
            self.add(chunk);
            bytes = &bytes[8..];
        }
        if bytes.len() >= 4 {
            let chunk = u32::from_ne_bytes(bytes[..4].try_into().unwrap()) as u64;
            self.add(chunk);
            bytes = &bytes[4..];
        }
        if bytes.len() >= 2 {
            let chunk = u16::from_ne_bytes(bytes[..2].try_into().unwrap()) as u64;
            self.add(chunk);
            bytes = &bytes[2..];
        }
        if let Some(&b) = bytes.first() {
            self.add(b as u64);
        }
    }

    #[inline]
    fn write_usize(&mut self, i: usize) {
        self.add(i as u64);
    }

    #[inline]
    fn finish(&self) -> u64 {
        self.hash
    }
}

type FxHashMap<K, V> = HashMap<K, V, BuildHasherDefault<FxHasher>>;

/// Built-in tokenizer configurations supported by the fused index builder.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub(crate) enum TokenizerSpec {
    Simple,
    Word,
    Ngram(usize),
    CharNgram(usize),
}

/// Sorted parallel postings arrays for a single vocabulary term.
#[derive(Debug, PartialEq)]
pub(crate) struct TermPostings {
    pub(crate) doc_ids: Vec<i32>,
    pub(crate) freqs: Vec<u32>,
}

/// Output of the pure-Rust inverted index builder.
#[derive(Debug, PartialEq)]
pub(crate) struct BuiltIndex {
    pub(crate) terms: Vec<String>,
    pub(crate) postings: Vec<TermPostings>,
    pub(crate) doc_lengths: Vec<u32>,
    pub(crate) doc_norms: Option<Vec<f64>>,
}

struct IndexAccumulator {
    vocab: FxHashMap<String, usize>,
    postings: Vec<TermPostings>,
    doc_lengths: Vec<u32>,
}

impl IndexAccumulator {
    fn new(num_docs: usize) -> Self {
        let cap = if num_docs > 0 {
            (num_docs / 4).clamp(64, 4096)
        } else {
            0
        };
        Self {
            vocab: FxHashMap::with_capacity_and_hasher(cap, BuildHasherDefault::default()),
            postings: Vec::with_capacity(cap),
            doc_lengths: vec![0; num_docs],
        }
    }

    /// Record one token occurrence for `doc_id`. Caller must visit `doc_id` in ascending order.
    #[inline]
    fn add_token(&mut self, doc_id: i32, token: &str) {
        if let Some(&term_id) = self.vocab.get(token) {
            let p = &mut self.postings[term_id];
            if p.doc_ids.last() == Some(&doc_id) {
                *p.freqs.last_mut().unwrap() += 1;
            } else {
                p.doc_ids.push(doc_id);
                p.freqs.push(1);
            }
            return;
        }
        let term_id = self.postings.len();
        self.vocab.insert(token.to_owned(), term_id);
        self.postings.push(TermPostings {
            doc_ids: vec![doc_id],
            freqs: vec![1],
        });
    }

    fn finish(self, compute_norms: bool) -> BuiltIndex {
        let Self {
            vocab,
            postings,
            doc_lengths,
        } = self;

        let mut terms = vec![String::new(); vocab.len()];
        for (term, term_id) in vocab {
            terms[term_id] = term;
        }

        let doc_norms = if compute_norms {
            let total_docs = doc_lengths.len();
            let mut norms = vec![0.0_f64; total_docs];
            let total_docs_plus_1 = (total_docs as f64) + 1.0;
            for p in &postings {
                let df = p.doc_ids.len();
                if df == 0 {
                    continue;
                }
                let idf = (total_docs_plus_1 / ((df as f64) + 1.0)).ln() + 1.0;
                for (&doc_id, &freq) in p.doc_ids.iter().zip(p.freqs.iter()) {
                    let d = doc_id as usize;
                    let dl = doc_lengths[d];
                    if dl == 0 {
                        continue;
                    }
                    let score = ((freq as f64) / (dl as f64)) * idf;
                    norms[d] += score * score;
                }
            }
            for sq in &mut norms {
                if *sq > 0.0 {
                    *sq = sq.sqrt();
                }
            }
            Some(norms)
        } else {
            None
        };

        BuiltIndex {
            terms,
            postings,
            doc_lengths,
            doc_norms,
        }
    }
}

/// Tokenize raw texts and build the inverted index, doc lengths, and optional L2 norms in Rust.
pub(crate) fn build_index_from_texts_kernel<S: AsRef<str>>(
    texts: &[S],
    spec: TokenizerSpec,
    compute_norms: bool,
) -> BuiltIndex {
    let mut acc = IndexAccumulator::new(texts.len());
    let mut lower_buf = String::new();
    let mut ranges_buf = Vec::new();
    let mut ngram_buf = String::new();
    let mut offsets_buf = Vec::new();

    for (doc_idx, text_ref) in texts.iter().enumerate() {
        let doc_id = doc_idx as i32;
        let text = text_ref.as_ref();
        let mut doc_len = 0_u32;

        match spec {
            TokenizerSpec::Simple => {
                for_each_simple_token(text, |tok| {
                    acc.add_token(doc_id, tok);
                    doc_len += 1;
                });
            }
            TokenizerSpec::Word => {
                for_each_word_token(text, &mut lower_buf, |tok| {
                    acc.add_token(doc_id, tok);
                    doc_len += 1;
                });
            }
            TokenizerSpec::Ngram(n) => {
                for_each_ngram_token(text, n, &mut ranges_buf, &mut ngram_buf, |tok| {
                    acc.add_token(doc_id, tok);
                    doc_len += 1;
                });
            }
            TokenizerSpec::CharNgram(n) => {
                for_each_char_ngram_token(text, n, &mut lower_buf, &mut offsets_buf, |tok| {
                    acc.add_token(doc_id, tok);
                    doc_len += 1;
                });
            }
        }

        acc.doc_lengths[doc_idx] = doc_len;
    }

    acc.finish(compute_norms)
}

/// Build the inverted index from a flattened token slice and document boundary offsets.
///
/// `doc_offsets` has length `num_docs + 1` (or `0` for an empty corpus), and document `i`
/// spans `tokens[doc_offsets[i]..doc_offsets[i + 1]]`.
pub(crate) fn build_index_from_flat_tokens_kernel<S: AsRef<str>>(
    tokens: &[S],
    doc_offsets: &[usize],
    compute_norms: bool,
) -> BuiltIndex {
    debug_assert!(
        doc_offsets.is_empty() || doc_offsets[0] == 0,
        "doc_offsets must be empty or start at 0"
    );
    debug_assert!(
        doc_offsets.windows(2).all(|w| w[0] <= w[1]),
        "doc_offsets must be monotonically non-decreasing"
    );
    debug_assert!(
        doc_offsets.last().copied().unwrap_or(0) <= tokens.len(),
        "final doc_offset must not exceed tokens.len()"
    );

    let num_docs = doc_offsets.len().saturating_sub(1);
    let mut acc = IndexAccumulator::new(num_docs);

    for doc_idx in 0..num_docs {
        let doc_id = doc_idx as i32;
        let start = doc_offsets[doc_idx];
        let end = doc_offsets[doc_idx + 1];
        let doc_tokens = &tokens[start..end];
        for token in doc_tokens {
            acc.add_token(doc_id, token.as_ref());
        }
        acc.doc_lengths[doc_idx] = doc_tokens.len() as u32;
    }

    acc.finish(compute_norms)
}

/// Build the inverted index from a slice of pre-tokenized documents.
#[cfg(test)]
pub(crate) fn build_index_from_tokens_kernel<D: AsRef<[S]>, S: AsRef<str>>(
    docs: &[D],
    compute_norms: bool,
) -> BuiltIndex {
    let mut acc = IndexAccumulator::new(docs.len());

    for (doc_idx, doc_ref) in docs.iter().enumerate() {
        let doc_id = doc_idx as i32;
        let doc_tokens = doc_ref.as_ref();
        for token in doc_tokens {
            acc.add_token(doc_id, token.as_ref());
        }
        acc.doc_lengths[doc_idx] = doc_tokens.len() as u32;
    }

    acc.finish(compute_norms)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::BTreeMap;

    fn to_map(built: &BuiltIndex) -> BTreeMap<&str, (&[i32], &[u32])> {
        built
            .terms
            .iter()
            .zip(built.postings.iter())
            .map(|(t, p)| (t.as_str(), (p.doc_ids.as_slice(), p.freqs.as_slice())))
            .collect()
    }

    fn assert_close(a: f64, b: f64) {
        let diff = (a - b).abs();
        let tol = 1e-12_f64.max(1e-9 * b.abs());
        assert!(diff <= tol, "expected {b}, got {a} (diff={diff})");
    }

    #[test]
    fn empty_corpus_and_all_empty_docs() {
        let empty: [&str; 0] = [];
        let built = build_index_from_texts_kernel(&empty, TokenizerSpec::Word, true);
        assert!(built.terms.is_empty());
        assert!(built.postings.is_empty());
        assert!(built.doc_lengths.is_empty());
        assert_eq!(built.doc_norms, Some(vec![]));

        let blanks = ["", "   \t\n", "12345 python3"];
        let built_blanks = build_index_from_texts_kernel(&blanks, TokenizerSpec::Word, true);
        assert!(built_blanks.terms.is_empty());
        assert!(built_blanks.postings.is_empty());
        assert_eq!(built_blanks.doc_lengths, vec![0, 0, 0]);
        assert_eq!(built_blanks.doc_norms, Some(vec![0.0, 0.0, 0.0]));
    }

    #[test]
    fn all_four_tokenizer_specs() {
        let texts = [
            "Hello   World hello",
            "Árbol, Ñandú! 2026 pingüino",
            "alpha beta gamma",
        ];

        // Simple
        let simple = build_index_from_texts_kernel(&texts, TokenizerSpec::Simple, false);
        assert_eq!(simple.doc_lengths, vec![3, 4, 3]);
        assert!(simple.doc_norms.is_none());
        let sm = to_map(&simple);
        assert_eq!(sm["Hello"], (&[0][..], &[1][..]));
        assert_eq!(sm["hello"], (&[0][..], &[1][..]));
        assert_eq!(sm["2026"], (&[1][..], &[1][..]));

        // Word
        let word = build_index_from_texts_kernel(&texts, TokenizerSpec::Word, false);
        assert_eq!(word.doc_lengths, vec![3, 3, 3]);
        let wm = to_map(&word);
        assert_eq!(wm["hello"], (&[0][..], &[2][..]));
        assert_eq!(wm["world"], (&[0][..], &[1][..]));
        assert_eq!(wm["árbol"], (&[1][..], &[1][..]));
        assert_eq!(wm["ñandú"], (&[1][..], &[1][..]));
        assert_eq!(wm["pingüino"], (&[1][..], &[1][..]));
        assert!(!wm.contains_key("2026"));

        // Word 2-grams
        let ngram = build_index_from_texts_kernel(&texts, TokenizerSpec::Ngram(2), false);
        assert_eq!(ngram.doc_lengths, vec![2, 3, 2]);
        let nm = to_map(&ngram);
        assert_eq!(nm["Hello World"], (&[0][..], &[1][..]));
        assert_eq!(nm["World hello"], (&[0][..], &[1][..]));
        assert_eq!(nm["alpha beta"], (&[2][..], &[1][..]));
        assert_eq!(nm["beta gamma"], (&[2][..], &[1][..]));

        // Char 3-grams (including Spanish multibyte characters)
        let char_texts = ["Hola", "Árbol", "ab"];
        let cng = build_index_from_texts_kernel(&char_texts, TokenizerSpec::CharNgram(3), false);
        assert_eq!(cng.doc_lengths, vec![2, 3, 0]);
        let cm = to_map(&cng);
        assert_eq!(cm["hol"], (&[0][..], &[1][..]));
        assert_eq!(cm["ola"], (&[0][..], &[1][..]));
        assert_eq!(cm["árb"], (&[1][..], &[1][..]));
        assert_eq!(cm["rbo"], (&[1][..], &[1][..]));
        assert_eq!(cm["bol"], (&[1][..], &[1][..]));
    }

    #[test]
    fn duplicate_terms_duplicate_docs_and_exact_norms() {
        let texts = [
            "python rust python",
            "python rust python",
            "",
            "rust search",
        ];
        let built = build_index_from_texts_kernel(&texts, TokenizerSpec::Word, true);
        assert_eq!(built.doc_lengths, vec![3, 3, 0, 2]);

        let m = to_map(&built);
        assert_eq!(m["python"], (&[0, 1][..], &[2, 2][..]));
        assert_eq!(m["rust"], (&[0, 1, 3][..], &[1, 1, 1][..]));
        assert_eq!(m["search"], (&[3][..], &[1][..]));

        let n = 4.0_f64;
        let idf_py = ((n + 1.0) / (2.0 + 1.0)).ln() + 1.0;
        let idf_ru = ((n + 1.0) / (3.0 + 1.0)).ln() + 1.0;
        let idf_se = ((n + 1.0) / (1.0 + 1.0)).ln() + 1.0;

        let expected_d0 = (((2.0 / 3.0) * idf_py).powi(2) + ((1.0 / 3.0) * idf_ru).powi(2)).sqrt();
        let expected_d3 = (((1.0 / 2.0) * idf_ru).powi(2) + ((1.0 / 2.0) * idf_se).powi(2)).sqrt();

        let norms = built.doc_norms.as_ref().unwrap();
        assert_eq!(norms.len(), 4);
        assert_close(norms[0], expected_d0);
        assert_close(norms[1], expected_d0);
        assert_eq!(norms[2], 0.0);
        assert_close(norms[3], expected_d3);
    }

    #[test]
    fn flat_and_nested_tokens_match_text_builder() {
        let docs: Vec<Vec<&str>> = vec![
            vec!["alpha", "beta", "alpha"],
            vec![],
            vec!["beta", "gamma"],
        ];
        let flat: Vec<&str> = docs.iter().flat_map(|d| d.iter().copied()).collect();
        let offsets = vec![0, 3, 3, 5];

        let nested = build_index_from_tokens_kernel(&docs, true);
        let from_flat = build_index_from_flat_tokens_kernel(&flat, &offsets, true);
        assert_eq!(nested, from_flat);
        assert_eq!(nested.terms, vec!["alpha", "beta", "gamma"]);
        assert_eq!(nested.doc_lengths, vec![3, 0, 2]);
        assert_eq!(to_map(&nested)["alpha"], (&[0][..], &[2][..]));
        assert_eq!(to_map(&nested)["beta"], (&[0, 2][..], &[1, 1][..]));
    }
}
