# Backend Nativo Opcional en Rust (`yeny_native`)

Yeny incluye un crate opcional en Rust (`yeny-native`, ubicado en `rust/` y expuesto a Python como `yeny_native`) compilado con [PyO3](https://pyo3.rs/) `0.29` y [`maturin`](https://www.maturin.rs/). Acelera la tokenización, la construcción de índices invertidos y el scoring Term-at-a-Time (TAAT), manteniendo cero dependencias obligatorias y un fallback 100% transparente a Python puro.

---

## Filosofía de Diseño

- **Cero dependencias obligatorias:** El paquete principal declara `dependencies = []` en `pyproject.toml`. Todo funciona en Python 3.10+ puro usando únicamente la biblioteca estándar.
- **Fallback transparente a Python puro:** Si `yeny_native` no está instalado o si `YENY_DISABLE_NATIVE` está activa, Yeny ejecuta automáticamente las implementaciones equivalentes en Python puro sin cambios en la API.
- **Paridad numérica y funcional estricta:** Los tokenizadores, constructores de índice y kernels TAAT nativos se validan contra sus equivalentes en Python puro (`rel_tol=1e-9`, `abs_tol=1e-12` en scores y normas de punto flotante).
- **Mínima superficie de dependencias nativas:** `rust/Cargo.toml` depende exclusivamente de `pyo3 = { version = "0.29", features = ["extension-module"] }` y la biblioteca estándar de Rust (`std`) — cero crates externos adicionales.

---

## Qué se Acelera (Fases 1 y 2)

| Fase | Área | Exportaciones de `yeny_native` | Integración en Python | Fallback |
|---|---|---|---|---|
| Fase 1 | Tokenizadores integrados | `SimpleTokenizer`, `WordTokenizer`, `NgramTokenizer`, `CharNgramTokenizer` | `yeny.utils.nlp.tokenizers` enlaza los nombres públicos cuando `USING_NATIVE_TOKENIZERS` es `True` | `PySimpleTokenizer`, `PyWordTokenizer`, `PyNgramTokenizer`, `PyCharNgramTokenizer` |
| Fase 2 | Scoring TAAT zero-copy + Top-K | `score_count_taat`, `score_lite_taat`, `score_core_taat` | `CountEngine.search`, `LiteEngine.search`, `CoreEngine.search` (arrays compactos en memoria y vistas `mmap` `.yny`) | TAAT lineal en Python puro + `heapq` / `sorted` |
| Fase 2 | Constructor fusionado de índice invertido | `build_index_from_texts`, `build_index_from_tokens` | `yeny.utils.index.native.build_fused_index_bundle` invocado por `CoreEngine`, `LiteEngine` y `CountEngine` | `parallel_preprocess` + `build_index_from_tokens` (preprocesadores personalizados) o pipeline completo en Python puro |

### Fase 1 — Tokenizadores Integrados

Implementados en `rust/src/tokenizers.rs` y conectados en `src/yeny/utils/nlp/tokenizers.py`:

- **Clases PyO3 inmutables (`#[pyclass(frozen)]`):** `SimpleTokenizer`, `WordTokenizer`, `NgramTokenizer(n=2)` y `CharNgramTokenizer(n=3)`.
- **Equivalentes en Python puro intactos:** `PySimpleTokenizer`, `PyWordTokenizer`, `PyNgramTokenizer` y `PyCharNgramTokenizer` permanecen disponibles para importación directa. Cuando `_native.USING_NATIVE_TOKENIZERS` es `True`, los nombres públicos (`SimpleTokenizer`, `WordTokenizer`, `NgramTokenizer`, `CharNgramTokenizer`) apuntan a `yeny_native.*`; en caso contrario apuntan a `Py*`.
- **Hook de despacho `_native_spec()`:** Tanto los tokenizadores nativos como los integrados en Python puro exponen `_native_spec()`, que retorna:
  - `("simple", None)` para `SimpleTokenizer`
  - `("word", None)` para `WordTokenizer`
  - `("ngram", n)` para `NgramTokenizer(n)`
  - `("char_ngram", n)` para `CharNgramTokenizer(n)`
- **Manejo seguro de subclases:** En las clases `Py*`, `_native_spec()` verifica `type(self).__call__ is <Class>.__call__` y retorna `None` si una subclase sobrescribe `__call__`, evitando omitir lógica personalizada.
- **Helpers streaming sin asignaciones intermedias:** Las funciones puras en Rust `pub(crate)` (`for_each_simple_token`, `for_each_word_token`, `for_each_ngram_token`, `for_each_char_ngram_token`) evitan crear vectores intermedios de tokens y son reutilizadas directamente por el constructor fusionado de índices.

### Fase 2 — Kernels de Scoring TAAT Zero-Copy + Top-K

Implementados en `rust/src/buffer.rs`, `rust/src/scoring/mod.rs` y `rust/src/scoring/taat.rs`:

- **Funciones exportadas:**
  - `score_count_taat(postings_list, query_weights, total_docs, top_k=None)` — suma ponderada de frecuencia bruta de términos (`CountEngine`).
  - `score_lite_taat(postings_list, query_weights, doc_lengths, total_docs, top_k=None)` — frecuencia de términos normalizada por longitud (`LiteEngine`).
  - `score_core_taat(postings_list, term_weights, doc_lengths, doc_norms, total_docs, top_k=None)` — similitud coseno TF-IDF usando pesos de término precalculados (`CoreEngine`).
- **Soporte en memoria y `mmap`:** Los motores pasan los buffers directamente tanto desde `CompactPostings` / `CompactDocLengths` / `CompactDocNorms` como desde vistas `mmap` `.yny` (`MmapPostings` / `MmapDocLengths` / `MmapDocNorms`).
- **Buffers PEP 3118 zero-copy:** `Int32Buffer` valida buffers 1D C-contiguos de enteros de 4 bytes en endianness nativo `"i"`/`"I"` (aceptando también `"l"`/`"L"` cuando `itemsize == 4`), y `F64Buffer` valida buffers 1D C-contiguos de flotantes de 8 bytes en endianness nativo `"d"`. Las vistas `mmap` `.yny` no alineadas hacen fallback seguro a lectura por slices de bytes sin copiar.
- **Liberación del GIL:** Las tres funciones de scoring liberan el GIL de Python mediante `py.detach` mientras se ejecuta el kernel en Rust.
- **Acumulación adaptativa y selección Top-K:**
  - Ruta rápida dedicada para consultas de un solo término (sin asignar acumulador).
  - Buffer denso thread-local con marcas de generación (`DenseScratch`) cuando `total_docs <= 65_536`, o hasta `4_194_304` documentos cuando `total_postings * 16 >= total_docs` (o si ya está dimensionado para `total_docs`).
  - Fallback automático a `HashMap` disperso para corpus muy grandes/dispersos (o cuando `total_docs > u32::MAX`).
  - Colector `BinaryHeap` acotado para `top_k <= 256`; `Vec` con `select_nth_unstable_by` + ordenamiento para `top_k` mayor o sin límite.
- **Semántica determinista:** Los resultados se ordenan de forma descendente por score (`f64::total_cmp`) y desempate ascendente por `doc_id` interno. Se filtran `doc_id` negativos, frecuencias en cero, `doc_lengths` en cero y `doc_norms` no positivas o no finitas.

### Fase 2 — Constructor Fusionado de Índice Invertido

Implementado en `rust/src/indexing/mod.rs`, `rust/src/indexing/builder.rs` y `src/yeny/utils/index/native.py`:

- **Funciones exportadas:**
  - `build_index_from_texts(texts, tokenizer_kind, n=None, compute_norms=False)`
  - `build_index_from_tokens(tokenized_docs, compute_norms=False)`
- **Un solo cruce FFI:** `build_fused_index_bundle(texts, preprocessor, *, compute_norms=False)` retorna un `NativeIndexBundle(index, doc_lengths, doc_norms)`. La tokenización, construcción de postings, `doc_lengths` y normas L2 TF-IDF opcionales (`compute_norms=True` en `CoreEngine`; `False` en `LiteEngine` y `CountEngine`) se ejecutan dentro de una única llamada con `py.detach`.
- **Hidratación de buffers compactos:** Rust retorna buffers `PyBytes` en endianness nativo que Python envuelve directamente mediante `hydrate_postings` (`CompactPostings`), `hydrate_doc_lengths` (`CompactDocLengths`) y `hydrate_doc_norms` (`CompactDocNorms`).
- **Mapeo por defecto de `LiteEngine`:** `_default_lite_preprocessor` en `LiteEngine` se mapea automáticamente a `CharNgramTokenizer(3)` para aprovechar la ruta fusionada de texto.
- **Fallback automático para preprocesadores Python personalizados:**
  - `get_native_tokenizer_spec(preprocessor)` inspecciona `_native_spec()`.
  - Cuando retorna `None` (callables personalizados, pipelines de spaCy/NLTK o subclases de tokenizador que sobrescriben `__call__`), `build_fused_index_bundle` preprocesa los documentos mediante `parallel_preprocess` en Python y envía las secuencias de tokens a `build_index_from_tokens`, acelerando igualmente la construcción de postings, `doc_lengths` y `doc_norms` en Rust.
  - Cuando `_native.USING_NATIVE_INDEXING` es `False`, todos los motores usan de forma transparente el pipeline de indexación en Python puro.

---

## Inspección y Control en Tiempo de Ejecución

Todas las banderas de capacidad nativa están centralizadas en `yeny._native`:

```python
from yeny import _native

print("version:", _native.NATIVE_VERSION)
print("tokenizers:", _native.USING_NATIVE_TOKENIZERS)
print("scoring:", _native.USING_NATIVE_SCORING)
print("indexing:", _native.USING_NATIVE_INDEXING)
```

| Símbolo | Tipo | Significado |
|---|---|---|
| `NATIVE_VERSION` | `str \| None` | Versión devuelta por `yeny_native.version()`, o `None` si no está disponible/deshabilitada |
| `USING_NATIVE_TOKENIZERS` | `bool` | `True` cuando las cuatro clases de tokenizadores existen en `yeny_native` |
| `USING_NATIVE_SCORING` | `bool` | `True` cuando existen `score_count_taat`, `score_lite_taat` y `score_core_taat` |
| `USING_NATIVE_INDEXING` | `bool` | `True` cuando existen `build_index_from_texts` y `build_index_from_tokens` |
| `refresh()` | `() -> None` | Reevalúa `YENY_DISABLE_NATIVE` y actualiza todas las banderas de `yeny._native` |

### Deshabilitar la Aceleración Nativa

Define `YENY_DISABLE_NATIVE` en el entorno para forzar ejecución en Python puro (valores aceptados, sin distinguir mayúsculas: `"1"`, `"true"`, `"yes"`):

```bash
YENY_DISABLE_NATIVE=1 python tu_script.py
```

Define `YENY_DISABLE_NATIVE` **antes** de importar `yeny` para que los enlaces en tiempo de importación dentro de `yeny.utils.nlp.tokenizers` también resuelvan a las clases `Py*`.

---

## Compilación Local y Verificación

### Instalación

Instala el extra opcional desde PyPI:

```bash
pip install yeny[rust]
```

O compila localmente desde el código fuente (requiere el toolchain de Rust):

```bash
# Instalación de desarrollo en el venv activo usando maturin
maturin develop --release -m rust/Cargo.toml

# Instalación en un venv independiente vía backend PEP 517 (rust/pyproject.toml)
pip install ./rust
```

### Pruebas

Ejecuta los tests unitarios en Rust puro (no requieren enlace con Python para los kernels):

```bash
cargo test --manifest-path rust/Cargo.toml
```

Ejecuta la verificación dual con `pytest` (nativo habilitado vs. Python puro forzado):

```bash
uv run --no-sync pytest -q
YENY_DISABLE_NATIVE=1 uv run --no-sync pytest -q
```

Las suites específicas de paridad están en `tests/test_utils/`:

- `tests/test_utils/test_rust_tokenizer_parity.py`
- `tests/test_utils/test_rust_scoring_parity.py`
- `tests/test_utils/test_rust_indexing_parity.py`

### Benchmarks A/B Deterministas

Compara Python puro frente a `yeny_native` con exactamente el mismo corpus congelado, consultas y tokenizador:

```bash
uv run --no-sync python -m benchmarks run --profile medium --no-native
uv run --no-sync python -m benchmarks run --profile medium --native
```

- **Por defecto (sin flag):** autodetecta `yeny_native` respetando `YENY_DISABLE_NATIVE`.
- **`--no-native`:** define `YENY_DISABLE_NATIVE=1` en cada subproceso worker aislado.
- **`--native`:** elimina `YENY_DISABLE_NATIVE` y falla rápido (código de salida `1`) si `yeny_native` no puede importarse.

Consulta [Benchmarks](17-benchmarks.md) para la metodología completa, métricas y campos de metadatos JSON.

---

## Notas de Arquitectura y Seguridad

### Kernels en Rust Puro vs. Frontera PyO3 Validada

El crate separa los kernels de cómputo de la capa FFI:

- **Kernels en Rust puro (`pub(crate)` / independientes):**
  - `rust/src/tokenizers.rs` — tokenizadores streaming de caracteres, palabras y n-gramas.
  - `rust/src/scoring/taat.rs` — marcado con `#![forbid(unsafe_code)]`; acumulación TAAT, cambio denso/disperso y selección Top-K.
  - `rust/src/indexing/builder.rs` — acumulador de índice invertido en una sola pasada, `doc_lengths` y normas L2 TF-IDF (`doc_norms`).
  - Todos los kernels operan sobre slices y tipos nativos de Rust y se prueban directamente con `cargo test`.
- **Frontera PyO3 validada:**
  - `rust/src/lib.rs`, `rust/src/buffer.rs`, `rust/src/scoring/mod.rs` y `rust/src/indexing/mod.rs`.
  - Valida layout 1D C-contiguo, ausencia de suboffsets, endianness nativo, ancho y código de formato de cada elemento, alineación con fallback a slices de bytes, límite de `i32::MAX` documentos, rechazo de `str` simples donde se esperan secuencias, liberación del GIL con `py.detach` y liberación explícita de buffers.
  - Los bloques `unsafe` mínimos quedan estrictamente confinados a vistas de slices validadas en `rust/src/buffer.rs` y reinterpretación de bytes de primitivos sin padding `NativeBytes` (`i32`, `u32`, `f64`) en `rust/src/indexing/mod.rs`.

### Nota de Seguridad sobre `FxHasher`

`rust/src/indexing/builder.rs` utiliza un `FxHasher` interno y determinista (`FX_SEED = 0x517c_c1b7_2722_0a95`) para el `HashMap` de vocabulario durante la construcción del índice.

- **Motivo:** Evita la sobrecarga de SipHash para acelerar la indexación sin agregar crates externos.
- **Limitación:** `FxHasher` no es criptográfico y **no es resistente a HashDoS** frente a entradas adversarias no confiables diseñadas para provocar colisiones de hash.
- **Mitigación:** Al indexar texto externo no confiable, aplica límites de tamaño/tokens y rate limiting en la frontera de tu aplicación, o ejecuta con `YENY_DISABLE_NATIVE=1` si requieres resistencia a HashDoS.

---

## Siguiente paso

- [Cómo funciona](11-como-funciona.md) — Estructura del índice invertido, formato `.yny` y matemáticas de ranking
- [Pruebas](16-pruebas.md) — Ejecución de la suite completa y pruebas de paridad
- [Benchmarks](17-benchmarks.md) — Mediciones A/B deterministas y limitaciones
