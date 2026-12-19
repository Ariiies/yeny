# Search engines

Yeny includes three search engines with different performance profiles. All three work in pure Python, with no external dependencies.

---

## CoreEngine — The heart of Yeny

`CoreEngine` is the main engine. It implements **Full TF-IDF with cosine similarity**, making it ideal when the accuracy of the results is most important.

```python
from yeny import Yeny

buscador = Yeny.from_dict(datos, name="preciso", engine="core")
```

### How does it work?

1. **Indexing**: Build a compact inverted index and pre-calculate the L2 norms of each document.
2. **Search**: Constructs a TF-IDF query vector on-the-fly, finds candidate documents and calculates cosine similarity.

### Default Tokenizer

`WordTokenizer` — Extracts only words (ignores numbers, converts to lowercase).

```python
from yeny.utils.nlp import WordTokenizer

WordTokenizer()("Python 3.11 es increíble!")
# → ["python", "es", "increíble"]
```

### When to use CoreEngine

- Searches where **precise relevance** matters
- Small to medium corpus
- When you don't need incremental indexing

> **📐 Mathematical Note — TF-IDF and Cosine Similarity**
>
> **Normalized Term Frequency:**
> ```
> tf(t, d) = count(t, d) / |d|
> ```
> Where `count(t,d)` is how many times the term `t` appears in the document `d`, and `|d|` is the total number of tokens in the document.
>
> **Inverse Document Frequency (smoothed):**
> ```
> idf(t) = log((N + 1) / (df(t) + 1)) + 1
> ```
> Where `N` is the total number of documents and `df(t)` is the number of documents containing `t`.
>
> **TF-IDF:**
> ```
> tfidf(t, d) = tf(t, d) × idf(t)
> ```
>
> **Cosine Similarity:**
> ```
> cos(A, B) = (A · B) / (||A|| × ||B||)
> ```
> The final score is the cosine of the angle between the query vector and the vector of each document. 1.0 = identical, 0.0 = unrelated.

---

## LiteEngine — Light and fast

`LiteEngine` is a minimalist engine that uses only **Normalized Term Frequency**. No IDF, no cosine similarity. This makes it significantly lighter on RAM and disk.

```python
from yeny import Yeny

buscador = Yeny.from_dict(datos, name="rapido", engine="lite")
```

### How does it work?

The score for each document is simply:

```
score(d, Q) = Σ tf(t, d) / |d|   para cada término t en la query Q
```

There are no vectors, there is no IDF. It only counts how many times the query terms appear in each document, normalized by the length of the document.

### Default Tokenizer

`CharNgramTokenizer(3)` with lowercase — Generates character trigrams, ideal for fuzzy search.

```python
from yeny.utils.nlp import CharNgramTokenizer

tokenizer = CharNgramTokenizer(3)
tokenizer("python")
# → ["pyt", "yth", "tho", "hon"]
```

This means that LiteEngine works well with typos and partial matches.

### When to use LiteEngine

- **Large volume** of documents where speed matters more than perfect accuracy
- **Limited RAM** — uses significantly less memory
- **Fuzzy search** — char n-grams tokenizer tolerates typos
- **Incremental indexing** — supports `add_documents()` and `remove_documents()`

> **📐 Mathematical Note — Normalized TF**
>
> ```
> score(d, Q) = Σ  tf(t, d) / |d|
> ```
>
> Where:
> - `tf(t, d)` = raw count of term `t` in document `d`
> - `|d|` = total tokens in document `d`
> - The sum is over all the `t` terms that appear in both the query `Q` and the document `d`

---

## CountEngine — Raw term frequency

`CountEngine` is an ultra-lightweight bag-of-words engine that scores documents by **raw term-frequency counts** over `CompactPostings`. No IDF, no vector norms, and no document-length normalization.

```python
from yeny import Yeny

searcher = Yeny.from_dict(data, name="counts", engine="count")
```

### How does it work?

The score for each matching document is simply the sum of raw term frequencies across query terms (including duplicate query terms):

```
score(d, Q) = Σ tf(t, d)   for each term t in query Q
```

Ties break deterministically by insertion order (internal `doc_id` ascending), independent of query term order. It also supports `.yny` binary persistence and zero-copy `mmap` loading via `YnyHandle`.

### Default Tokenizer

`WordTokenizer` — Extracts words only (ignores numbers, converts to lowercase).

```python
from yeny.utils.nlp import WordTokenizer

WordTokenizer()("Python 3.11 is awesome!")
# → ["python", "is", "awesome"]
```

### When to use CountEngine

- **Exact keyword counting** where raw occurrences matter more than length normalization or IDF
- **Maximum throughput with low RAM** — avoids division, logarithms, and L2 norm computation
- **Incremental indexing** — supports `add_documents()` and `remove_documents()`
- **Predictable tie ordering** — ties always follow corpus insertion order

> **📐 Mathematical Note — Raw Term Frequency**
>
> ```
> score(d, Q) = Σ tf(t, d)
> ```
>
> Where:
> - `tf(t, d)` = raw count of term `t` in document `d`
> - Duplicate terms in query `Q` accumulate their counts
> - **Score scale:** Unlike `CoreEngine` cosine similarity (`0.0–1.0`) or `LiteEngine` length-normalized TF, `CountEngine` returns raw, **unbounded `float` scores that can exceed `1.0`** (for example, `3.0` when a query term appears three times in a document).

---

## Comparative table

| Feature | CoreEngine | LiteEngine | CountEngine |
|---|---|---|---|
| **Algorithm** | TF-IDF + Cosine Similarity | Normalized TF | Raw TF (Count) |
| **Score scale** | `0.0 – 1.0` (cosine) | Normalized by `|d|` | Unbounded `float` (`> 1.0`) |
| **Precision** | ⭐⭐⭐ High | ⭐⭐ Good | ⭐ Basic (exact counts) |
| **RAM Usage** | Moderate | Low | Low |
| **Speed** | Quick | Very fast | Fastest |
| **Dependencies** | None | None | None |
| **Default tokenizer** | `WordTokenizer` | `CharNgramTokenizer(3)` | `WordTokenizer` |
| **`.yny` / `mmap`** | Yes (v3) | Yes (v2) | Yes (v2) |
| **`add_documents()`** | No | Yes | Yes |
| **`remove_documents()`** | No | Yes | Yes |
| **Best for** | Precision | Volume + Fuzzy | Raw counts + Max speed |

---

## Standalone use of the engine

The motors are independent components. You can import and use them directly without the `Yeny` class, if you only need the search primitives:

```python
from yeny.engines import CoreEngine

# Crear engine directamente
engine = CoreEngine()

# Indexar
engine.build_index({
    "doc1": "Python es versátil",
    "doc2": "JavaScript domina el frontend",
    "doc3": "Python y JS son populares"
})

# Buscar (retorna lista de tuplas)
resultados = engine.search("python frontend", top_k=2)
for doc_id, score in resultados:
    print(f"  {doc_id}: {score:.4f}")
```

```python
from yeny.engines import LiteEngine

engine = LiteEngine()
engine.build_index(["documento uno", "documento dos", "documento tres"])

resultados = engine.search("uno tres", top_k=2)
for doc_id, score in resultados:
    print(f"  {doc_id}: {score:.4f}")
```

```python
from yeny.engines import CountEngine

engine = CountEngine()
engine.build_index({
    "doc1": "python python search",
    "doc2": "python search search search",
    "doc3": "java database",
})

# Scores are unbounded floats (raw term-frequency counts)
results = engine.search("python search", top_k=2)
for doc_id, score in results:
    print(f"  {doc_id}: {score:.1f}")
# → doc2: 4.0
# → doc1: 3.0
```

This is useful when you want to integrate just the search logic into your own application, without persistence or orchestration.

---

<!-- 
## 🔮 Coming soon — Optimized engines (Plus)

In future versions, Yeny will include optimized engines that will take advantage
NumPy for SIMD vectorized operations and Polars for processing 
parallel of large corpora:

- **NumpyEngine**: batch_cosine_similarity, TF-IDF array
- **PolarsEngine**: parallel build_index for massive corpora

Install with: `pip install yeny[plus]`
-->

## Next step

- [Preprocessors](05-preprocessors.md) — Customize tokenization and text cleansing
- [Useful Functions](07-utility-functions.md) — Use search primitives as a standalone toolkit