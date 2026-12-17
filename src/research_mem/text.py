"""Text units for search: ASCII words and character bigrams of everything else.

Japanese has no spaces, so a query such as 「角度拘束」 is matched through its bigrams
(角度, 度拘, 拘束). ASCII words are matched whole (``qsub``, ``D12``, ``deploy``).
A single kanji is a term of its own, used when a query has no longer one.
"""

from collections import Counter, defaultdict
from functools import lru_cache
import math
import re
import unicodedata

_ASCII = r"[A-Za-z0-9_][A-Za-z0-9_.\-]*[A-Za-z0-9_]|[A-Za-z0-9_]"
_KANJI = r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff々〆ヶ]+"
_KATAKANA = r"[\u30a1-\u30fa\u30fc\u31f0-\u31ff]+"
_KANA = r"[\u3041-\u3096]+"
_STOP = {"the", "a", "an", "of", "to", "in", "and", "or", "is", "for", "on", "with", "it", "be", "as", "at", "by"}


@lru_cache(maxsize=1)
def _unit_patterns():
    return tuple(re.compile(pattern) for pattern in (_ASCII, _KANJI, _KATAKANA, _KANA))


def normalize(s):
    return unicodedata.normalize("NFKC", s or "").lower()


def _bigrams(run):
    return [run[i:i + 2] for i in range(len(run) - 1)]


def _ascii_key(w):
    """Keep short all-capital words distinct without penalizing sentence-initial capitals."""
    return w if len(w) <= 4 and w.isalpha() and w.isupper() else w.lower()


def search_key(s):
    """Deduplicate keywords using the same case rules as search, including multi-word aliases."""
    return _unit_patterns()[0].sub(lambda m: _ascii_key(m[0]), unicodedata.normalize("NFKC", s))


def units(s, *, short_case=False):
    """The search units of a text, in order, with repeats.

    ASCII words whole; bigrams inside runs of kanji and inside runs of katakana, and a run of one or two
    characters as it stands, so that a one-character term such as 「層」 can be searched. Hiragana (particles and
    inflections) is used only when a text has nothing else, so 「文献の番号」 gives 文献 and 番号 but not 献の or の番.
    """
    s = unicodedata.normalize("NFKC", s or "") if short_case else normalize(s)
    ascii_word, kanji, katakana, kana = _unit_patterns()
    if short_case:
        out = [_ascii_key(w) for w in ascii_word.findall(s) if w.lower() not in _STOP]
    else:
        out = [w for w in ascii_word.findall(s) if w not in _STOP]
    for pattern in (kanji, katakana):
        for run in pattern.findall(s):
            if len(run) > 2:
                out.extend(_bigrams(run))
            else:
                out.append(run)                 # a run of one or two characters is a unit of its own
    if not out:
        for run in kana.findall(s):
            out.extend(_bigrams(run) if len(run) > 1 else [run])
        out.extend(c for c in s if not c.isspace() and not c.isascii() and not kana.match(c))
    return out


_SKILL_DOCUMENTS = (
    r"論文|原稿|\b(?:papers?|manuscripts?)\b",
    r"要旨|\babstracts?\b",
)
_SKILL_TOPICS = (
    r"文章|本文|執筆|書き直|\b(?:writing|drafting|prose)\b",
    r"スライド|\bslides?\b",
    r"ポスター|\bposters?\b",
    r"\b(?:pptx|powerpoint)\b",
    r"\bartifacts?\b",
    r"図解|作図|機構図|図の|図を|図[1-9]|\b(?:diagrams?|figures?|workflows?)\b",
    r"レイアウト|見た目|余白|幅を(?:広|狭)|横に(?:広|ひろ)|\b(?:layouts?|typography)\b",
    r"\b(?:intro|introduction|objective)\b",
)
_SKILL_STOP = {"skill", "skills", "use", "tool", "task", "file", "agent", "work", "model", "si",
               "使う", "作業", "必要", "確認", "説明", "最新", "記録", "コマ", "マン", "ンド"}


@lru_cache(maxsize=1)
def _skill_patterns():
    documents = tuple(re.compile(pattern, re.I | re.ASCII) for pattern in _SKILL_DOCUMENTS)
    topics = tuple(re.compile(pattern, re.I | re.ASCII) for pattern in _SKILL_TOPICS)
    return documents, topics


def rank_skills(task, records):
    """Rank skill summaries using their names and stated purposes."""
    query = normalize(task)
    terms = {u for u in units(query) if len(u) > 1 and not u[0].isdigit()} - _SKILL_STOP
    if not terms:
        return []
    document_patterns, topic_patterns = _skill_patterns()
    topics = {p for p in topic_patterns if p.search(query)}
    documents = {p for p in document_patterns if p.search(query)}
    index = Index(common=0.3)
    candidates = {}
    for r in records:
        if r["id"] in candidates:
            continue
        name = normalize(r["title"])
        description = normalize(r["text"])
        sentences = re.split(r"。|(?<=[.!?])\s+", description, maxsplit=2)
        lead = " ".join(sentences[:2]) if len(sentences[0]) < 100 else sentences[0]
        direct = bool(re.search(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", query, re.ASCII))
        name_topics = sum(bool(p.search(name)) for p in topics)
        main_topics = sum(bool(p.search(lead)) for p in topics)
        other_topics = (sum(bool(p.search(description) and not p.search(lead)) for p in topics)
                        + sum(bool(p.search(lead)) for p in documents))
        first_terms = set(units(lead))
        candidates[r["id"]] = (r, direct, name_topics, main_topics, other_topics, first_terms)
        index.add(r["id"], name + "\n" + lead)
    scores = {rid: (score, hits) for score, rid, hits in index.search(" ".join(sorted(terms)), min_units=1)}
    ranked = []
    for rid, (r, direct, name, main, other, first_terms) in candidates.items():
        score, matched = scores.get(rid, (0.0, []))
        # Two overlapping bigrams are weaker evidence than two separate matches.
        strong = score >= 4.0 and any(a[-1] != b[0] and b[-1] != a[0]
                                      for a in matched for b in matched if a != b and a in first_terms and b in first_terms)
        if direct or name or main or strong:
            value = 6 * direct + 6 * name + 4 * main + other + min(score, 6.0)
            ranked.append((value, r, matched))
    return sorted(ranked, key=lambda hit: (-hit[0], hit[1]["id"]))


def term_counts(text):
    return Counter(units(text, short_case=True))


def _has_primary_terms(counts):
    _, kanji, katakana, _ = _unit_patterns()
    return any(u.isascii() or katakana.fullmatch(u) or (len(u) == 2 and kanji.fullmatch(u)) for u in counts)


def merge_term_counts(base, extra):
    """Combine newline-separated text counts with the same fallback as units()."""
    base_primary = _has_primary_terms(base)
    if base_primary != _has_primary_terms(extra):
        return base if base_primary else extra
    return Counter(base) + extra


def snippet(text, hits, width=160, *, short_case=False):
    """A window of ``text`` around the first place any of ``hits`` (search units) occurs."""
    flat = " ".join(text.split())
    if len(flat) <= width:
        return flat
    normalized = search_key(flat) if short_case else normalize(flat)
    positions = (normalized.find(h) for h in hits)
    at = min((i for i in positions if i >= 0), default=0)
    start = max(0, at - width // 3)
    piece = flat[start:start + width]
    return ("…" if start else "") + piece + ("…" if start + width < len(flat) else "")


class Index:
    """An in-memory inverted index of search units with BM25-like scoring.

    ``add(key, text)`` then ``search(query)`` -> [(score, key, matched_units)], best first.
    Units in more than ``common`` of the documents are ignored (they say nothing).
    """

    def __init__(self, common=0.2, *, short_case=False, lazy=False):
        self.common = common
        self.short_case = short_case
        self.lazy = lazy
        self.docs = {}          # key -> {unit: count}
        self.lengths = {}
        self.postings = defaultdict(set)    # unit -> set(keys)

    def add(self, key, text):
        self._store_counts(key, Counter(units(text, short_case=self.short_case)))

    def add_counts(self, key, counts):
        if not self.short_case:  # other consumers, including related records, still ignore case
            folded = Counter()
            for word, n in counts.items():
                folded[word.lower()] += n
            counts = folded
        self._store_counts(key, counts)

    def _store_counts(self, key, counts):
        self.lengths[key] = sum(c for u, c in counts.items() if len(u) > 1) or 1
        self.docs[key] = counts
        if self.lazy:
            self.postings.clear()
        else:
            for u in counts:
                self.postings[u].add(key)

    @staticmethod
    def _alternatives(query):
        """Query units that also match another case form. The index keeps a short all-capital ASCII word (SCP, HIS) apart from
        the lower-case one, so an all-lower query word (scp) does not match an acronym; a short word written with a capital
        (His, HIS) matches both forms, so that a name written in capitals (the residue HIS) is still found."""
        out = {}
        for w in _unit_patterns()[0].findall(unicodedata.normalize("NFKC", query or "")):
            if len(w) <= 4 and w.isalpha() and not w.islower() and w.lower() not in _STOP:
                out[_ascii_key(w)] = (w.lower(), w.upper())
        return out

    def search(self, query, keys=None, min_units=2):
        """Score the documents (only ``keys`` if given) that share query units.

        A document needs ``min_units`` distinct matching units (1 when the query has only one).
        """
        q = list(dict.fromkeys(units(query, short_case=self.short_case)))
        if not q or not self.docs:
            return []
        alts = self._alternatives(query) if self.short_case else {}
        n = len(self.docs)
        avg = sum(self.lengths.values()) / n
        cut = max(5, self.common * n)
        weights = {}
        words = [u for u in q if len(u) > 1] or q   # a single character carries a query of its own, not one with words
        # A command-line search usually needs just a few of the corpus's many distinct units.
        forms = {u: alts.get(u, (u,)) for u in words}   # the document units each query unit matches
        if self.lazy:
            for u in {a for f in forms.values() for a in f}:
                if u not in self.postings:
                    self.postings[u] = {k for k, counts in self.docs.items() if u in counts}
        posts = {u: set().union(*(self.postings.get(a, ()) for a in f)) for u, f in forms.items()}
        for u in words:
            df = len(posts[u])
            if 0 < df <= cut:
                weights[u] = math.log(1 + (n - df + 0.5) / (df + 0.5))
        if not weights:                 # every unit is common (a small store, or the store's main subject): use them all
            weights = {u: math.log(1 + (n - df + 0.5) / (df + 0.5))
                       for u in words for df in [len(posts[u])] if df}
        need = 1 if len(words) == 1 or len(weights) == 1 else min(min_units, len(weights))
        scores = {}
        for u, w in weights.items():
            for key in posts[u]:
                if keys is not None and key not in keys:
                    continue
                counts = self.docs[key]
                tf = sum(counts.get(a, 0) for a in forms[u])
                norm = tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * self.lengths[key] / avg))
                s = scores.setdefault(key, [0.0, []])
                s[0] += w * norm
                s[1].append(max(forms[u], key=lambda a: counts.get(a, 0)))   # the form the document uses, for the snippet
        hits = [(round(s, 6), k, m) for k, (s, m) in scores.items() if len(m) >= need]
        hits.sort(key=lambda h: (-h[0], h[1]))
        return hits
