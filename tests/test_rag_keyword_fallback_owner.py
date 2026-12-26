"""Regression: VectorRAG._keyword_search_fallback must not leak owner-less docs
across users.

The primary hybrid search filters with ChromaDB ``where={"owner": owner}``,
which returns only documents whose ``owner == owner`` (documents with no owner
are excluded). The keyword fallback used
``if doc_owner and doc_owner != owner: continue``, so a document with a
missing/empty owner fell through the guard and was returned to whichever user
issued the query — a cross-user leak whenever the primary path errored and fell
back to keyword search.
"""
import pytest

from src.rag_vector import VectorRAG


class _FakeCollection:
    def __init__(self, docs):
        # docs: list of (id, text, metadata)
        self._docs = docs

    def count(self):
        return len(self._docs)

    def get(self, include=None):
        return {
            "ids": [d[0] for d in self._docs],
            "documents": [d[1] for d in self._docs],
            "metadatas": [d[2] for d in self._docs],
        }


def _store(docs):
    store = VectorRAG.__new__(VectorRAG)
    store._collection = _FakeCollection(docs)
    return store


def test_ownerless_doc_not_leaked_to_user():
    store = _store([
        ("a", "alice secret project", {"owner": "alice"}),
        ("b", "bob secret project", {"owner": "bob"}),
        ("c", "ownerless secret project", {}),          # no owner key
    ])
    results = store._keyword_search_fallback("secret project", k=10, owner="alice")
    ids = {r["id"] for r in results}
    assert ids == {"a"}          # only alice's doc
    assert "b" not in ids        # another user's doc excluded (already was)
    assert "c" not in ids        # owner-less doc must NOT leak (the fix)


def test_no_owner_filter_returns_all():
    store = _store([
        ("a", "shared note", {"owner": "alice"}),
        ("c", "shared note", {}),
    ])
    results = store._keyword_search_fallback("shared note", k=10, owner=None)
    ids = {r["id"] for r in results}
    assert ids == {"a", "c"}     # no owner requested → no filtering


# The score is compared with the chat cut-off, so it has to be a 0-1 share of
# the query's meaningful words, not a count of hits (issue #134).


def _scores(query, **docs):
    store = _store([(doc_id, text, {}) for doc_id, text in docs.items()])
    return {r["id"]: r["similarity"] for r in store._keyword_search_fallback(query, k=10)}


def test_common_words_and_word_fragments_do_not_match():
    assert _scores(
        "what is the deadline in my contract",
        recipe="an unrelated recipe in the oven",
        cat="the cat sat",
        fragment="subcontractors were hired",
    ) == {}


def test_score_is_share_of_meaningful_words():
    assert _scores(
        "what is the deadline in my contract?",
        both="Contract: the deadline is Friday.",
        one="This contract covers the flat.",
    ) == {"both": 1.0, "one": 0.5}


def test_one_word_of_many_stays_below_the_chat_cutoff():
    from src.chat_processor import ChatProcessor

    scores = _scores("deadline for the kitchen renovation invoice", cat="the kitchen cat")
    assert scores["cat"] < ChatProcessor.RAG_SIMILARITY_THRESHOLD


def test_plurals_other_scripts_and_unspaced_text_still_match():
    assert _scores("invoice", a="Two invoices are overdue.") == {"a": 1.0}
    assert _scores("boxes", a="One box.") == {"a": 1.0}
    assert _scores("договор", a="Наш договор.") == {"a": 1.0}
    assert _scores("合同", a="这是合同的截止日期") == {"a": 1.0}


def test_query_of_only_common_words_finds_nothing():
    assert _scores("what is it", a="what is it") == {}


@pytest.mark.parametrize("query,hit,miss", [
    ("tell me about C", "C compiles to machine code.", "A cat and a cup."),
    ("how do I plot in R?", "R draws plots.", "Our roof report."),
    ("do you know C++", "Modern C++ templates.", "Plain C pointers."),
    ("C# generics", "Generics in C# are reified.", "Generics in C are macros."),
    (".NET and F#", "F# runs on .NET.", "The fishing net."),
    ("where is get_user_id", "def get_user_id(): pass", "def delete_account(): pass"),
    ("the IT policy", "Our IT policy covers laptops.", "Policy: keep it tidy."),
    ("US visa", "The US visa takes a month.", "Tell us about the trip."),
    ("GPT-4 and A4 paper", "GPT-4 notes, printed on A4 paper.", "Four apples."),
])
def test_languages_identifiers_and_abbreviations(query, hit, miss):
    scores = _scores(query, hit=hit, miss=miss)
    assert scores["hit"] == 1.0
    assert scores.get("miss", 0) < scores["hit"]


@pytest.mark.parametrize("query,hit", [
    ("договор аренды", "ДОГОВОР АРЕНДЫ квартиры."),
    ("Straße", "STRASSE 12"),
    ("résumé", "My re\u0301sume\u0301."),
    ("किताब", "मेरी किताब।"),
    ("ＡＰＩ", "The API reference."),
    ("截止日期", "这是合同的截止日期。"),
    ("合同的截止日期是什么", "合同的截止日期为周五。"),
    ("계약서", "계약서를 보냈다"),
    ("สัญญา", "นี่คือสัญญาเช่า"),
    ("python 入門", "Python入門ガイド"),
])
def test_other_languages(query, hit):
    assert _scores(query, hit=hit, miss="An unrelated note about कल and 天气.")["hit"] >= 0.6
    assert "miss" not in _scores(query, miss="An unrelated note about कल and 天气.")


def test_exact_names_outrank_partial_ones():
    scores = _scores("John Smith", full="John Smith signed.", part="John Doe signed.")
    assert scores == {"full": 1.0, "part": 0.5}


def test_quoted_phrase_has_to_appear_as_written():
    docs = {"exact": "Flights to New York.", "scattered": "York has a new museum."}
    assert _scores('"new york"', **docs) == {"exact": 1.0}
    assert _scores("\u201cNew York\u201d", **docs) == {"exact": 1.0}
    assert _scores('"to be or not to be"', a="To be, or not to be.", b="Be there.") == {"a": 1.0}
    # Quoting keeps a word that is otherwise too common to search for.
    assert _scores('"Go"', a="Go has goroutines.") == {"a": 1.0}


def test_a_minus_sign_does_not_exclude():
    # A chat message is not a search box: "-rf" is something to look up.
    scores = _scores("what does rm -rf do", a="rm -rf removes a folder.")
    assert scores == {"a": 1.0}
    assert "a" in _scores("apples -bananas", a="apples and bananas")
