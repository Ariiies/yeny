# Motores de búsqueda

Yeny incluye tres motores de búsqueda con diferentes perfiles de rendimiento. Los tres funcionan en Python puro, sin dependencias externas.

---

## CoreEngine — El corazón de Yeny

`CoreEngine` es el motor principal. Implementa **TF-IDF completo con similitud coseno**, lo que lo hace ideal cuando la precisión de los resultados es lo más importante.

```python
from yeny import Yeny

buscador = Yeny.from_dict(datos, name="preciso", engine="core")
```

### ¿Cómo funciona?

1. **Indexación**: Construye un índice invertido compacto y pre-calcula las normas L2 de cada documento.
2. **Búsqueda**: Construye un vector de query TF-IDF on-the-fly, encuentra documentos candidatos y calcula la similitud coseno.

### Tokenizer por defecto

`WordTokenizer` — Extrae solo palabras (ignora números, convierte a minúsculas).

```python
from yeny.utils.nlp import WordTokenizer

WordTokenizer()("Python 3.11 es increíble!")
# → ["python", "es", "increíble"]
```

### Cuándo usar CoreEngine

- Búsquedas donde la **relevancia precisa** importa
- Corpus pequeños a medianos
- Cuando no necesitas indexación incremental

> **📐 Nota Matemática — TF-IDF y Similitud Coseno**
>
> **Term Frequency normalizado:**
> ```
> tf(t, d) = count(t, d) / |d|
> ```
> Donde `count(t,d)` es cuántas veces aparece el término `t` en el documento `d`, y `|d|` es el total de tokens del documento.
>
> **Inverse Document Frequency (smoothed):**
> ```
> idf(t) = log((N + 1) / (df(t) + 1)) + 1
> ```
> Donde `N` es el total de documentos y `df(t)` es el número de documentos que contienen `t`.
>
> **TF-IDF:**
> ```
> tfidf(t, d) = tf(t, d) × idf(t)
> ```
>
> **Similitud Coseno:**
> ```
> cos(A, B) = (A · B) / (||A|| × ||B||)
> ```
> El score final es el coseno del ángulo entre el vector de query y el vector de cada documento. 1.0 = idénticos, 0.0 = sin relación.

---

## LiteEngine — Ligero y rápido

`LiteEngine` es un motor minimalista que usa solo **Term Frequency normalizado**. Sin IDF, sin similitud coseno. Esto lo hace significativamente más ligero en RAM y disco.

```python
from yeny import Yeny

buscador = Yeny.from_dict(datos, name="rapido", engine="lite")
```

### ¿Cómo funciona?

La puntuación de cada documento es simplemente:

```
score(d, Q) = Σ tf(t, d) / |d|   para cada término t en la query Q
```

No hay vectores, no hay IDF. Solo cuenta cuántas veces aparecen los términos de la query en cada documento, normalizado por la longitud del documento.

### Tokenizer por defecto

`CharNgramTokenizer(3)` con lowercase — Genera trigramas de caracteres, ideal para búsqueda fuzzy.

```python
from yeny.utils.nlp import CharNgramTokenizer

tokenizer = CharNgramTokenizer(3)
tokenizer("python")
# → ["pyt", "yth", "tho", "hon"]
```

Esto significa que LiteEngine funciona bien con errores tipográficos y coincidencias parciales.

### Cuándo usar LiteEngine

- **Gran volumen** de documentos donde la velocidad importa más que la precisión perfecta
- **RAM limitada** — usa significativamente menos memoria
- **Búsqueda fuzzy** — el tokenizer de char n-grams tolera typos
- **Indexación incremental** — soporta `add_documents()` y `remove_documents()`

> **📐 Nota Matemática — TF normalizado**
>
> ```
> score(d, Q) = Σ  tf(t, d) / |d|
> ```
>
> Donde:
> - `tf(t, d)` = conteo raw del término `t` en el documento `d`
> - `|d|` = total de tokens en el documento `d`
> - La suma es sobre todos los términos `t` que aparecen tanto en la query `Q` como en el documento `d`

---

## CountEngine — Frecuencia de términos bruta

`CountEngine` es un motor ultraligero de tipo *bag-of-words* que puntúa los documentos por **conteo bruto de frecuencia de términos** sobre `CompactPostings`. Sin IDF, sin normas vectoriales y sin normalización por longitud de documento.

```python
from yeny import Yeny

buscador = Yeny.from_dict(datos, name="conteos", engine="count")
```

### ¿Cómo funciona?

La puntuación de cada documento coincidente es la suma de las frecuencias brutas de cada término de la query (incluyendo términos duplicados):

```
score(d, Q) = Σ tf(t, d)   para cada término t en la query Q
```

Los empates se resuelven de forma determinista por orden de inserción (`doc_id` interno ascendente), sin depender del orden de los términos en la query. También soporta persistencia binaria `.yny` y carga `mmap` de copia cero mediante `YnyHandle`.

### Tokenizer por defecto

`WordTokenizer` — Extrae solo palabras (ignora números, convierte a minúsculas).

```python
from yeny.utils.nlp import WordTokenizer

WordTokenizer()("Python 3.11 es increíble!")
# → ["python", "es", "increíble"]
```

### Cuándo usar CountEngine

- **Conteo exacto de palabras clave** donde importan las ocurrencias brutas más que la normalización por longitud o IDF
- **Máximo rendimiento con baja RAM** — evita divisiones, logaritmos y cálculo de normas L2
- **Indexación incremental** — soporta `add_documents()` y `remove_documents()`
- **Orden de empates predecible** — los empates siempre respetan el orden de inserción del corpus

> **📐 Nota Matemática — Term Frequency bruto**
>
> ```
> score(d, Q) = Σ tf(t, d)
> ```
>
> Donde:
> - `tf(t, d)` = conteo bruto del término `t` en el documento `d`
> - Los términos duplicados en la query `Q` acumulan sus conteos
> - **Escala de score:** A diferencia de la similitud coseno de `CoreEngine` (`0.0–1.0`) o el TF normalizado de `LiteEngine`, `CountEngine` devuelve **valores `float` brutos y sin cota superior que pueden superar `1.0`** (por ejemplo, `3.0` si un término aparece tres veces en un documento).

---

## Tabla comparativa

| Característica | CoreEngine | LiteEngine | CountEngine |
|---|---|---|---|
| **Algoritmo** | TF-IDF + Similitud Coseno | TF normalizado | TF bruto (Conteo) |
| **Escala de score** | `0.0 – 1.0` (coseno) | Normalizado por `|d|` | `float` sin cota (`> 1.0`) |
| **Precisión** | ⭐⭐⭐ Alta | ⭐⭐ Buena | ⭐ Básica (conteos exactos) |
| **Uso de RAM** | Moderado | Bajo | Bajo |
| **Velocidad** | Rápida | Muy rápida | La más rápida |
| **Dependencias** | Ninguna | Ninguna | Ninguna |
| **Tokenizador default** | `WordTokenizer` | `CharNgramTokenizer(3)` | `WordTokenizer` |
| **`.yny` / `mmap`** | Sí (v3) | Sí (v2) | Sí (v2) |
| **`add_documents()`** | No | Sí | Sí |
| **`remove_documents()`** | No | Sí | Sí |
| **Mejor para** | Precisión | Volumen + Fuzzy | Conteos brutos + Máxima velocidad |

---

## Uso standalone del engine

Los motores son componentes independientes. Puedes importarlos y usarlos directamente sin la clase `Yeny`, si solo necesitas las primitivas de búsqueda:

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

# Los scores son floats sin cota superior (conteo bruto de frecuencia)
resultados = engine.search("python search", top_k=2)
for doc_id, score in resultados:
    print(f"  {doc_id}: {score:.1f}")
# → doc2: 4.0
# → doc1: 3.0
```

Esto es útil cuando quieres integrar solo la lógica de búsqueda en tu propia aplicación, sin persistencia ni orquestación.

---

<!-- 
## 🔮 Próximamente — Motores optimizados (Plus)

En futuras versiones, Yeny incluirá motores optimizados que aprovecharán
NumPy para operaciones vectorizadas SIMD y Polars para procesamiento 
paralelo de grandes corpus:

- **NumpyEngine**: batch_cosine_similarity, TF-IDF matricial
- **PolarsEngine**: build_index paralelo para corpus masivos

Instalar con: `pip install yeny[plus]`
-->

## Siguiente paso

- [Preprocesadores](05-preprocesadores.md) — Personalizar tokenización y limpieza de texto
- [Funciones útiles](07-funciones-utiles.md) — Usar las primitivas de búsqueda como toolkit standalone
