"""Word matching for library search while vector search is down.

The score is the share (0-1) of the query's terms that a passage contains, so
it can be compared with the same cut-off as a similarity. A term is a
meaningful word, a quoted phrase, or a capitalised abbreviation that would
otherwise read as a common word ("IT", "US").
"""

import re
import unicodedata
from typing import List, Set, Tuple

from src.text_helpers import STOPWORDS

Term = Tuple[str, str]

# Vowel signs and accents that are part of a word but that ``\w`` leaves out.
_MARKS = (
    "\u0300-\u036f\u0591-\u05c7\u0610-\u061a\u064b-\u065f\u0670"
    "\u0900-\u0963\u0966-\u0dff\u0e00-\u0e4e\u0e50-\u0eff"
    "\u1000-\u103f\u1050-\u109f\u1780-\u17d3\u3099\u309a"
)
# A word, with the suffix that tells C++, C# and F# apart from C and F.
_WORD = re.compile(rf"(?:[^\W_]|[{_MARKS}])+(?:\+\+|#)?")
# Scripts written without spaces, or with particles joined to words (Thai,
# Lao, Burmese, Khmer, Japanese, Chinese, Korean). They are matched on
# overlapping pairs of characters.
_UNSPACED = re.compile(
    "([\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u4dbf"
    "\u4e00-\u9fff\uac00-\ud7af\U00020000-\U0002fa1f]+)"
)
_CONTRACTION = re.compile(r"(?<=\w)['\u2019](?:s|t|re|ve|ll|d|m)(?![^\W_])")
_LATIN_ASIDE = re.compile(r"\b(?:e\.g|i\.e)\.")
_QUOTED = re.compile(r'"([^"\n]+)"|\u201c([^\u201d\n]+)\u201d')
_ABBREVIATION = re.compile(r"\b[A-Z]{2,}\b")


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def _tokens(text: str) -> List[str]:
    text = _CONTRACTION.sub("", _LATIN_ASIDE.sub(" ", _fold(text)))
    tokens: List[str] = []
    for word in _WORD.findall(text):
        for position, part in enumerate(_UNSPACED.split(word)):
            if not part:
                continue
            if position % 2 and len(part) > 1:
                tokens.extend(part[i:i + 2] for i in range(len(part) - 1))
            else:
                tokens.append(part)
    return tokens


def query_terms(query: str) -> Set[Term]:
    terms: Set[Term] = set()

    def take_quoted(match: "re.Match") -> str:
        # Quoted text is wanted as written, common words included.
        words = _tokens(match.group(1) or match.group(2))
        if words:
            terms.add(("phrase", " ".join(words)))
        return " "

    rest = _QUOTED.sub(take_quoted, query)
    # In an all-capitals message, capitals say nothing about abbreviations.
    if rest != rest.upper():
        for word in _ABBREVIATION.findall(rest):
            if word.lower() in STOPWORDS:
                terms.add(("abbreviation", word))
    terms.update(("word", word) for word in _tokens(rest) if word not in STOPWORDS)
    return terms


def _has_word(word: str, words: Set[str], folded: str) -> bool:
    if word in words:
        return True
    if len(word) == 1:
        # A lone character of an unspaced script sits inside a pair.
        return bool(_UNSPACED.fullmatch(word)) and word in folded
    if len(word) < 3 or not word.isalpha():
        return False
    forms = {f"{word}s", f"{word}es"}
    if word.endswith("s"):
        forms.add(word[:-1])
    if word.endswith("es"):
        forms.add(word[:-2])
    return bool(forms & words)


def match_score(terms: Set[Term], text: str) -> float:
    """Share (0-1) of ``terms`` that ``text`` contains."""
    if not terms:
        return 0.0
    tokens = _tokens(text)
    words = set(tokens)
    joined = f" {' '.join(tokens)} "
    folded = _fold(text)
    matched = 0
    for kind, value in terms:
        if kind == "phrase":
            matched += f" {value} " in joined
        elif kind == "abbreviation":
            matched += re.search(rf"\b{value}\b", text) is not None
        else:
            matched += _has_word(value, words, folded)
    return matched / len(terms)
