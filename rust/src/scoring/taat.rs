#![forbid(unsafe_code)]

use std::cell::RefCell;
use std::cmp::Ordering;
use std::collections::{BinaryHeap, HashMap};

const HEAP_THRESHOLD: usize = 256;
const DENSE_ALWAYS_MAX_DOCS: usize = 65_536;
const DENSE_SPARSE_MAX_DOCS: usize = 4_194_304;
const DENSE_SPARSITY_FACTOR: usize = 16;

/// Zero-copy view over a 1D native-endian 32-bit integer buffer.
#[derive(Copy, Clone)]
pub enum Int32Slice<'a> {
    I32(&'a [i32]),
    U32(&'a [u32]),
    UnalignedI32(&'a [u8]),
    UnalignedU32(&'a [u8]),
}

impl<'a> Int32Slice<'a> {
    #[inline]
    pub fn len(self) -> usize {
        match self {
            Self::I32(s) => s.len(),
            Self::U32(s) => s.len(),
            Self::UnalignedI32(b) | Self::UnalignedU32(b) => b.len() / 4,
        }
    }

    #[inline]
    pub fn get_u32_checked(self, idx: usize) -> Option<u32> {
        match self {
            Self::I32(s) => {
                let v = *s.get(idx)?;
                (v >= 0).then_some(v as u32)
            }
            Self::U32(s) => s.get(idx).copied(),
            Self::UnalignedI32(b) => {
                let start = idx.checked_mul(4)?;
                let chunk: [u8; 4] = b.get(start..start + 4)?.try_into().ok()?;
                let v = i32::from_ne_bytes(chunk);
                (v >= 0).then_some(v as u32)
            }
            Self::UnalignedU32(b) => {
                let start = idx.checked_mul(4)?;
                let chunk: [u8; 4] = b.get(start..start + 4)?.try_into().ok()?;
                Some(u32::from_ne_bytes(chunk))
            }
        }
    }

    #[inline]
    pub fn get_i64(self, idx: usize) -> i64 {
        match self {
            Self::I32(s) => s[idx] as i64,
            Self::U32(s) => s[idx] as i64,
            Self::UnalignedI32(b) => {
                let start = idx * 4;
                let chunk = [b[start], b[start + 1], b[start + 2], b[start + 3]];
                i32::from_ne_bytes(chunk) as i64
            }
            Self::UnalignedU32(b) => {
                let start = idx * 4;
                let chunk = [b[start], b[start + 1], b[start + 2], b[start + 3]];
                u32::from_ne_bytes(chunk) as i64
            }
        }
    }
}

/// Zero-copy view over a 1D native-endian float64 buffer.
#[derive(Copy, Clone)]
pub enum F64Slice<'a> {
    Aligned(&'a [f64]),
    Unaligned(&'a [u8]),
}

impl<'a> F64Slice<'a> {
    #[inline]
    pub fn len(self) -> usize {
        match self {
            Self::Aligned(s) => s.len(),
            Self::Unaligned(b) => b.len() / 8,
        }
    }

    #[inline]
    pub fn get(self, idx: usize) -> Option<f64> {
        match self {
            Self::Aligned(s) => s.get(idx).copied(),
            Self::Unaligned(b) => {
                let start = idx.checked_mul(8)?;
                let chunk: [u8; 8] = b.get(start..start + 8)?.try_into().ok()?;
                Some(f64::from_ne_bytes(chunk))
            }
        }
    }
}

/// Parallel posting arrays for one term.
#[derive(Copy, Clone)]
pub struct PostingList<'a> {
    pub doc_ids: Int32Slice<'a>,
    pub freqs: Int32Slice<'a>,
}

impl<'a> PostingList<'a> {
    #[inline]
    pub fn len(self) -> usize {
        self.doc_ids.len()
    }

    #[inline]
    fn for_each_positive<F>(self, total_docs: usize, mut f: F)
    where
        F: FnMut(usize, f64),
    {
        match (self.doc_ids, self.freqs) {
            (Int32Slice::I32(ids), Int32Slice::U32(frqs)) => {
                for (&id, &freq) in ids.iter().zip(frqs.iter()) {
                    if id >= 0 && freq > 0 {
                        let doc_id = id as usize;
                        if doc_id < total_docs {
                            f(doc_id, freq as f64);
                        }
                    }
                }
            }
            (Int32Slice::I32(ids), Int32Slice::I32(frqs)) => {
                for (&id, &freq) in ids.iter().zip(frqs.iter()) {
                    if id >= 0 && freq > 0 {
                        let doc_id = id as usize;
                        if doc_id < total_docs {
                            f(doc_id, freq as f64);
                        }
                    }
                }
            }
            (Int32Slice::UnalignedI32(ids), Int32Slice::UnalignedI32(frqs)) => {
                for (id_b, frq_b) in ids.chunks_exact(4).zip(frqs.chunks_exact(4)) {
                    let id = i32::from_ne_bytes([id_b[0], id_b[1], id_b[2], id_b[3]]);
                    let freq = i32::from_ne_bytes([frq_b[0], frq_b[1], frq_b[2], frq_b[3]]);
                    if id >= 0 && freq > 0 {
                        let doc_id = id as usize;
                        if doc_id < total_docs {
                            f(doc_id, freq as f64);
                        }
                    }
                }
            }
            (ids, frqs) => {
                let n = ids.len();
                for i in 0..n {
                    let id = ids.get_i64(i);
                    let freq = frqs.get_i64(i);
                    if id >= 0 && freq > 0 {
                        let doc_id = id as usize;
                        if doc_id < total_docs {
                            f(doc_id, freq as f64);
                        }
                    }
                }
            }
        }
    }
}

struct DenseScratch {
    scores: Vec<f64>,
    stamps: Vec<u32>,
    gen: u32,
    touched: Vec<u32>,
}

impl DenseScratch {
    fn new() -> Self {
        Self {
            scores: Vec::new(),
            stamps: Vec::new(),
            gen: 0,
            touched: Vec::new(),
        }
    }

    #[inline]
    fn should_use(&self, total_docs: usize, total_postings: usize) -> bool {
        if total_docs > u32::MAX as usize {
            return false;
        }
        self.scores.len() >= total_docs
            || total_docs <= DENSE_ALWAYS_MAX_DOCS
            || (total_docs <= DENSE_SPARSE_MAX_DOCS
                && total_postings.saturating_mul(DENSE_SPARSITY_FACTOR) >= total_docs)
    }

    #[inline]
    fn begin(&mut self, total_docs: usize) {
        if self.scores.len() < total_docs {
            self.scores.resize(total_docs, 0.0);
            self.stamps.resize(total_docs, 0);
        }
        self.gen = self.gen.wrapping_add(1);
        if self.gen == 0 {
            self.stamps.fill(0);
            self.gen = 1;
        }
        self.touched.clear();
    }

    #[inline]
    fn add(&mut self, doc_id: usize, contrib: f64) {
        if self.stamps[doc_id] != self.gen {
            self.stamps[doc_id] = self.gen;
            self.scores[doc_id] = contrib;
            self.touched.push(doc_id as u32);
        } else {
            self.scores[doc_id] += contrib;
        }
    }
}

thread_local! {
    static DENSE_SCRATCH: RefCell<DenseScratch> = RefCell::new(DenseScratch::new());
}

#[inline]
fn cmp_best_first(a: &(usize, f64), b: &(usize, f64)) -> Ordering {
    b.1.total_cmp(&a.1).then_with(|| a.0.cmp(&b.0))
}

#[derive(Copy, Clone)]
struct HeapItem {
    doc_id: usize,
    score: f64,
}

impl PartialEq for HeapItem {
    fn eq(&self, other: &Self) -> bool {
        self.doc_id == other.doc_id && self.score.to_bits() == other.score.to_bits()
    }
}

impl Eq for HeapItem {}

// Max-heap ordered so `peek()` returns the worst kept candidate
// (lowest score, or highest doc_id on ties).
impl Ord for HeapItem {
    fn cmp(&self, other: &Self) -> Ordering {
        other
            .score
            .total_cmp(&self.score)
            .then_with(|| self.doc_id.cmp(&other.doc_id))
    }
}

impl PartialOrd for HeapItem {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

enum TopKCollector {
    Heap {
        k: usize,
        heap: BinaryHeap<HeapItem>,
    },
    Vec {
        k: Option<usize>,
        items: Vec<(usize, f64)>,
    },
}

impl TopKCollector {
    fn new(top_k: Option<usize>) -> Self {
        match top_k {
            Some(k) if k <= HEAP_THRESHOLD => Self::Heap {
                k,
                heap: BinaryHeap::with_capacity(k),
            },
            k => Self::Vec {
                k,
                items: Vec::new(),
            },
        }
    }

    #[inline]
    fn push(&mut self, doc_id: usize, score: f64) {
        if !score.is_finite() || score <= 0.0 {
            return;
        }
        match self {
            Self::Heap { k, heap } => {
                if heap.len() < *k {
                    heap.push(HeapItem { doc_id, score });
                } else if let Some(mut worst) = heap.peek_mut() {
                    if score < worst.score || (score == worst.score && doc_id >= worst.doc_id) {
                        return;
                    }
                    *worst = HeapItem { doc_id, score };
                }
            }
            Self::Vec { items, .. } => items.push((doc_id, score)),
        }
    }

    fn finish(self) -> Vec<(usize, f64)> {
        match self {
            Self::Heap { heap, .. } => {
                let mut out: Vec<(usize, f64)> = heap
                    .into_vec()
                    .into_iter()
                    .map(|item| (item.doc_id, item.score))
                    .collect();
                out.sort_unstable_by(cmp_best_first);
                out
            }
            Self::Vec { k, mut items } => {
                if let Some(limit) = k {
                    if items.len() > limit {
                        items.select_nth_unstable_by(limit, cmp_best_first);
                        items.truncate(limit);
                    }
                }
                items.sort_unstable_by(cmp_best_first);
                items
            }
        }
    }
}

fn score_taat<F>(
    postings: &[PostingList<'_>],
    weights: &[f64],
    total_docs: usize,
    top_k: Option<usize>,
    finalize: F,
) -> Vec<(usize, f64)>
where
    F: Fn(usize, f64) -> Option<f64>,
{
    if matches!(top_k, Some(0)) || postings.is_empty() || total_docs == 0 {
        return Vec::new();
    }

    let mut collector = TopKCollector::new(top_k);

    if postings.len() == 1 {
        let weight = weights[0];
        if weight != 0.0 {
            postings[0].for_each_positive(total_docs, |doc_id, freq| {
                let raw = freq * weight;
                if raw > 0.0 && raw.is_finite() {
                    if let Some(score) = finalize(doc_id, raw) {
                        collector.push(doc_id, score);
                    }
                }
            });
        }
        return collector.finish();
    }

    let total_postings: usize = postings
        .iter()
        .fold(0usize, |acc, p| acc.saturating_add(p.len()));

    let used_dense = DENSE_SCRATCH.with(|cell| {
        let mut scratch = cell.borrow_mut();
        if !scratch.should_use(total_docs, total_postings) {
            return false;
        }
        scratch.begin(total_docs);
        for (list, &weight) in postings.iter().zip(weights.iter()) {
            if weight == 0.0 {
                continue;
            }
            list.for_each_positive(total_docs, |doc_id, freq| {
                scratch.add(doc_id, freq * weight);
            });
        }
        for &doc_id_u32 in &scratch.touched {
            let doc_id = doc_id_u32 as usize;
            let raw = scratch.scores[doc_id];
            if raw > 0.0 && raw.is_finite() {
                if let Some(score) = finalize(doc_id, raw) {
                    collector.push(doc_id, score);
                }
            }
        }
        true
    });

    if !used_dense {
        let mut accum: HashMap<usize, f64> = HashMap::with_capacity(postings[0].len());
        for (list, &weight) in postings.iter().zip(weights.iter()) {
            if weight == 0.0 {
                continue;
            }
            list.for_each_positive(total_docs, |doc_id, freq| {
                let contrib = freq * weight;
                accum
                    .entry(doc_id)
                    .and_modify(|v| *v += contrib)
                    .or_insert(contrib);
            });
        }
        for (doc_id, raw) in accum {
            if raw > 0.0 && raw.is_finite() {
                if let Some(score) = finalize(doc_id, raw) {
                    collector.push(doc_id, score);
                }
            }
        }
    }

    collector.finish()
}

/// Rank documents by raw weighted term-frequency sum.
pub fn score_count_taat_kernel(
    postings: &[PostingList<'_>],
    query_weights: &[f64],
    total_docs: usize,
    top_k: Option<usize>,
) -> Vec<(usize, f64)> {
    debug_assert_eq!(postings.len(), query_weights.len());
    score_taat(postings, query_weights, total_docs, top_k, |_doc_id, raw| {
        Some(raw)
    })
}

/// Rank documents by length-normalized weighted term frequency.
pub fn score_lite_taat_kernel(
    postings: &[PostingList<'_>],
    query_weights: &[f64],
    doc_lengths: Int32Slice<'_>,
    total_docs: usize,
    top_k: Option<usize>,
) -> Vec<(usize, f64)> {
    debug_assert_eq!(postings.len(), query_weights.len());
    let limit = total_docs.min(doc_lengths.len());
    score_taat(postings, query_weights, limit, top_k, |doc_id, raw| {
        let dl = doc_lengths.get_u32_checked(doc_id)?;
        if dl == 0 {
            return None;
        }
        Some(raw / (dl as f64))
    })
}

/// Rank documents by TF-IDF cosine similarity using precomputed term weights.
pub fn score_core_taat_kernel(
    postings: &[PostingList<'_>],
    term_weights: &[f64],
    doc_lengths: Int32Slice<'_>,
    doc_norms: F64Slice<'_>,
    total_docs: usize,
    top_k: Option<usize>,
) -> Vec<(usize, f64)> {
    debug_assert_eq!(postings.len(), term_weights.len());
    let limit = total_docs.min(doc_lengths.len()).min(doc_norms.len());
    score_taat(postings, term_weights, limit, top_k, |doc_id, raw| {
        let doc_norm = doc_norms.get(doc_id)?;
        if !(doc_norm > 0.0) {
            return None;
        }
        let dl = doc_lengths.get_u32_checked(doc_id)?;
        if dl == 0 {
            return None;
        }
        Some(raw / ((dl as f64) * doc_norm))
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn to_ne_bytes_i32(vals: &[i32]) -> Vec<u8> {
        let mut out = Vec::with_capacity(vals.len() * 4);
        for v in vals {
            out.extend_from_slice(&v.to_ne_bytes());
        }
        out
    }

    fn to_ne_bytes_u32(vals: &[u32]) -> Vec<u8> {
        let mut out = Vec::with_capacity(vals.len() * 4);
        for v in vals {
            out.extend_from_slice(&v.to_ne_bytes());
        }
        out
    }

    fn to_ne_bytes_f64(vals: &[f64]) -> Vec<u8> {
        let mut out = Vec::with_capacity(vals.len() * 8);
        for v in vals {
            out.extend_from_slice(&v.to_ne_bytes());
        }
        out
    }

    fn assert_results_close(actual: &[(usize, f64)], expected: &[(usize, f64)]) {
        assert_eq!(actual.len(), expected.len());
        for (&(ad, ascore), &(ed, escore)) in actual.iter().zip(expected.iter()) {
            assert_eq!(ad, ed);
            let diff = (ascore - escore).abs();
            let tol = 1e-12_f64.max(1e-9 * escore.abs());
            assert!(
                diff <= tol,
                "score mismatch for doc {ad}: actual={ascore}, expected={escore}, diff={diff}"
            );
        }
    }

    #[test]
    fn count_single_and_multi_term_tie_breaking() {
        let ids1 = [0i32, 1, 2, 3];
        let frq1 = [1u32, 2, 2, 0];
        let ids2 = [1i32, 2, 4];
        let frq2 = [1u32, 1, 3];

        let p1 = PostingList {
            doc_ids: Int32Slice::I32(&ids1),
            freqs: Int32Slice::U32(&frq1),
        };
        let p2 = PostingList {
            doc_ids: Int32Slice::I32(&ids2),
            freqs: Int32Slice::U32(&frq2),
        };

        let single = score_count_taat_kernel(&[p1], &[1.0], 5, Some(10));
        assert_results_close(&single, &[(1, 2.0), (2, 2.0), (0, 1.0)]);

        let single_k1 = score_count_taat_kernel(&[p1], &[1.0], 5, Some(1));
        assert_results_close(&single_k1, &[(1, 2.0)]);

        let multi = score_count_taat_kernel(&[p1, p2], &[1.0, 2.0], 5, Some(10));
        assert_results_close(&multi, &[(4, 6.0), (1, 4.0), (2, 4.0), (0, 1.0)]);

        assert!(score_count_taat_kernel(&[p1], &[1.0], 5, Some(0)).is_empty());
        assert!(score_count_taat_kernel(&[], &[], 5, Some(10)).is_empty());
        assert!(score_count_taat_kernel(&[p1], &[1.0], 0, Some(10)).is_empty());
    }

    #[test]
    fn signed_unsigned_and_unaligned_slices_match() {
        let ids_i32 = [0i32, 2, 3];
        let frq_i32 = [1i32, 3, 2];
        let ids_u32 = [0u32, 2, 3];
        let frq_u32 = [1u32, 3, 2];
        let dl_u32 = [2u32, 4, 6, 4];
        let norms = [1.0f64, 0.5, 2.0, 0.0];

        let ids_unaligned_i = to_ne_bytes_i32(&ids_i32);
        let frq_unaligned_i = to_ne_bytes_i32(&frq_i32);
        let ids_unaligned_u = to_ne_bytes_u32(&ids_u32);
        let frq_unaligned_u = to_ne_bytes_u32(&frq_u32);
        let dl_unaligned = to_ne_bytes_u32(&dl_u32);
        let norms_unaligned = to_ne_bytes_f64(&norms);

        let aligned_i = PostingList {
            doc_ids: Int32Slice::I32(&ids_i32),
            freqs: Int32Slice::U32(&frq_u32),
        };
        let aligned_u = PostingList {
            doc_ids: Int32Slice::U32(&ids_u32),
            freqs: Int32Slice::I32(&frq_i32),
        };
        let unaligned_i = PostingList {
            doc_ids: Int32Slice::UnalignedI32(&ids_unaligned_i),
            freqs: Int32Slice::UnalignedI32(&frq_unaligned_i),
        };
        let unaligned_u = PostingList {
            doc_ids: Int32Slice::UnalignedU32(&ids_unaligned_u),
            freqs: Int32Slice::UnalignedU32(&frq_unaligned_u),
        };

        let expected_lite = [(0, 0.5), (2, 0.5), (3, 0.5)];
        for (p, dl) in [
            (aligned_i, Int32Slice::U32(&dl_u32)),
            (aligned_u, Int32Slice::UnalignedU32(&dl_unaligned)),
            (unaligned_i, Int32Slice::U32(&dl_u32)),
            (unaligned_u, Int32Slice::UnalignedU32(&dl_unaligned)),
        ] {
            let actual = score_lite_taat_kernel(&[p], &[1.0], dl, 4, None);
            assert_results_close(&actual, &expected_lite);
        }

        // doc 3 has norm == 0.0 so it must be excluded.
        let expected_core = [(0, 0.5), (2, 0.25)];
        let actual_aligned = score_core_taat_kernel(
            &[aligned_i],
            &[1.0],
            Int32Slice::U32(&dl_u32),
            F64Slice::Aligned(&norms),
            4,
            Some(5),
        );
        let actual_unaligned = score_core_taat_kernel(
            &[unaligned_i],
            &[1.0],
            Int32Slice::UnalignedU32(&dl_unaligned),
            F64Slice::Unaligned(&norms_unaligned),
            4,
            Some(5),
        );
        assert_results_close(&actual_aligned, &expected_core);
        assert_results_close(&actual_unaligned, &expected_core);
    }

    #[test]
    fn filters_negative_ids_zero_dl_and_non_finite_norms() {
        let ids = [-1i32, 0, 1, 2, 3, 99];
        let frqs = [5i32, 2, 0, 3, 4, 7];
        let dl = [0i32, 2, 2, 2];
        let norms = [1.0f64, 1.0, f64::NAN, -2.0];

        let p = PostingList {
            doc_ids: Int32Slice::I32(&ids),
            freqs: Int32Slice::I32(&frqs),
        };
        let actual = score_core_taat_kernel(
            &[p],
            &[1.0],
            Int32Slice::I32(&dl),
            F64Slice::Aligned(&norms),
            4,
            Some(10),
        );
        assert!(actual.is_empty());

        let ids_ok = [0i32, 1];
        let frqs_ok = [1i32, 1];
        let dl_ok = [0i32, 2];
        let norms_ok = [1.0f64, 1.0];
        let p_ok = PostingList {
            doc_ids: Int32Slice::I32(&ids_ok),
            freqs: Int32Slice::I32(&frqs_ok),
        };
        let actual_ok = score_core_taat_kernel(
            &[p_ok],
            &[1.0],
            Int32Slice::I32(&dl_ok),
            F64Slice::Aligned(&norms_ok),
            2,
            Some(10),
        );
        assert_results_close(&actual_ok, &[(1, 0.5)]);
    }

    #[test]
    fn sparse_hashmap_path_matches_dense_scratch_and_generation_reuse() {
        let ids1 = [10i32, 1_000_000];
        let frq1 = [1u32, 2];
        let ids2 = [1_000_000i32, 2_000_000];
        let frq2 = [3u32, 5];

        let p1 = PostingList {
            doc_ids: Int32Slice::I32(&ids1),
            freqs: Int32Slice::U32(&frq1),
        };
        let p2 = PostingList {
            doc_ids: Int32Slice::I32(&ids2),
            freqs: Int32Slice::U32(&frq2),
        };

        // total_docs = 3_000_000 with only 4 postings triggers the sparse HashMap path.
        let sparse = score_count_taat_kernel(&[p1, p2], &[1.0, 1.0], 3_000_000, Some(10));
        assert_results_close(&sparse, &[(1_000_000, 5.0), (2_000_000, 5.0), (10, 1.0)]);

        // Reusing DenseScratch across queries must not leak stale scores.
        let a_ids = [0i32, 1, 2];
        let a_frq = [5u32, 5, 5];
        let b_ids = [1i32];
        let b_frq = [1u32];
        let pa = PostingList {
            doc_ids: Int32Slice::I32(&a_ids),
            freqs: Int32Slice::U32(&a_frq),
        };
        let pb = PostingList {
            doc_ids: Int32Slice::I32(&b_ids),
            freqs: Int32Slice::U32(&b_frq),
        };
        let first = score_count_taat_kernel(&[pa, pb], &[1.0, 1.0], 10, Some(10));
        assert_results_close(&first, &[(1, 6.0), (0, 5.0), (2, 5.0)]);

        let c_ids = [2i32, 3];
        let c_frq = [1u32, 1];
        let pc = PostingList {
            doc_ids: Int32Slice::I32(&c_ids),
            freqs: Int32Slice::U32(&c_frq),
        };
        let second = score_count_taat_kernel(&[pb, pc], &[1.0, 1.0], 10, Some(10));
        assert_results_close(&second, &[(1, 1.0), (2, 1.0), (3, 1.0)]);
    }

    #[test]
    fn large_top_k_uses_vec_selection_path() {
        let count = 300usize;
        let ids: Vec<i32> = (0..count as i32).collect();
        let frqs: Vec<u32> = (1..=count as u32).collect();
        let p = PostingList {
            doc_ids: Int32Slice::I32(&ids),
            freqs: Int32Slice::U32(&frqs),
        };

        let result = score_count_taat_kernel(&[p], &[1.0], count, Some(270));
        assert_eq!(result.len(), 270);
        assert_eq!(result[0], (299, 300.0));
        assert_eq!(result[269], (30, 31.0));
    }
}
