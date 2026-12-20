
import pytest

from yeny.engines.core import CoreEngine
from yeny.engines.lite import LiteEngine
from yeny.utils.compact import CompactDocNorms
from yeny.utils.math.core import sort_results
from yeny.utils.nlp import WordTokenizer

@pytest.mark.unit
class TestCoreEngine:

    def test_build_index_creates_inverted_index(self):
        engine = CoreEngine(preprocessor=WordTokenizer())

        engine.build_index([
            "Python Python is versatile",
            "JavaScript dominates the frontend",
        ])

        assert engine.total_docs == 2
        assert "python" in engine.index
        assert engine.index["python"].get(0) == 2
        assert engine.doc_lengths.get(0) == 4
        assert engine.doc_norms[0] > 0

    def test_search_returns_ranked_results(self):
        engine = CoreEngine(preprocessor=WordTokenizer())
        engine.build_index([
            "Python for testing",
            "JavaScript for frontend",
        ])

        results = engine.search("Python", top_k=5)

        assert len(results) == 1
        assert results[0][0] == 0
        assert results[0][1] > 0

    def test_search_emptand_querand_returns_emptand_list(self):
        engine = CoreEngine(preprocessor=WordTokenizer())
        engine.build_index(["Python for testing"])

        assert engine.search([], top_k=5) == []

    def test_build_index_uses_compact_doc_norms_and_handles_duplicate_terms(self):
        engine = CoreEngine(preprocessor=WordTokenizer())
        engine.build_index([
            "alpha alpha beta",
            "alpha gamma",
            "delta epsilon",
        ])

        assert isinstance(engine.doc_norms, CompactDocNorms)
        single = engine.search("alpha", top_k=5)
        dup = engine.search("alpha alpha", top_k=5)
        assert [d for d, _ in dup] == [d for d, _ in single]
        for (_, s1), (_, s2) in zip(single, dup):
            assert s2 == pytest.approx(s1, rel=1e-12, abs=1e-12)

    def test_add_and_remove_documents_promote_compact_norms(self):
        engine = CoreEngine(preprocessor=WordTokenizer())
        engine.build_index({"d1": "python search", "d2": "java index"})

        engine.add_documents({"d3": "python python rust"})
        assert engine.total_docs == 3
        results = engine.search("python", top_k=5)
        assert results[0][0] == "d3"

        removed = engine.remove_documents(["d3"])
        assert removed == 1
        assert [d for d, _ in engine.search("python", top_k=5)] == ["d1"]

    def test_lite_duplicate_query_terms_and_tie_breaking(self):
        engine = LiteEngine(preprocessor=WordTokenizer())
        engine.build_index([
            "alpha beta",
            "alpha beta",
            "alpha alpha beta",
        ])

        results = engine.search("alpha alpha beta", top_k=2)
        assert len(results) == 2
        assert results[0][0] == 2
        assert results[1][0] == 0
        # Duplicate alpha weight = 2: doc 0 = (2*1 + 1*1) / 2 = 1.5
        assert results[1][1] == pytest.approx(1.5, rel=1e-12)

    def test_sort_results_nlargest_and_tie_breaking(self):
        scores = {5: 1.0, 2: 2.0, 1: 2.0, 4: 1.0, 3: 3.0}
        assert sort_results(scores, limit=3) == [(3, 3.0), (1, 2.0), (2, 2.0)]
        assert sort_results(scores, limit=10) == [
            (3, 3.0), (1, 2.0), (2, 2.0), (4, 1.0), (5, 1.0)
        ]
        assert sort_results(scores, limit=0) == []
        assert sort_results({}, limit=5) == []