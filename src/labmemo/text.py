"""Text normalization, bilingual scientific tokenization for SQLite FTS5, slugs, snippets, and secret checks."""

from __future__ import annotations

import hashlib
import re
import unicodedata

_IDENT_TOK = re.compile(r"[A-Za-z0-9\u0370-\u03ff]+(?:[-_./:][A-Za-z0-9\u0370-\u03ff]+)*")
_KANJI_OKU = re.compile(r"[\u4E00-\u9FFF][\u3040-\u309F]{1,3}")
_CJK_RUN = re.compile(r"[\u30A0-\u30FF\u4E00-\u9FFF\u3400-\u4DBF]+")
_HIRA_RUN = re.compile(r"[\u3040-\u309F]{2,}")
_FTS_SAFE = re.compile(r"[^0-9a-z\u0370-\u03ff\u3040-\u30ff\u3400-\u9fff]+")
_ACCENTED = re.compile(r"[\u00c0-\u03ff\u1e00-\u1fff]")
_UNDECOMPOSED = {"ø": "o", "æ": "ae", "œ": "oe", "ł": "l", "đ": "d", "ß": "ss"}

SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "OpenAI/Anthropic key",
        re.compile(
            r"(?<![A-Za-z0-9_-])(?:sk-(?:ant-|proj-|live-|test-|svcacct-)[A-Za-z0-9_-]{20,}|sk-[A-Za-z0-9]{20,})(?![A-Za-z0-9_-])"
        ),
    ),
    ("Hugging Face credential", re.compile(r"(?<![A-Za-z0-9_])hf_[A-Za-z0-9]{20,}(?![A-Za-z0-9_])")),
    (
        "GitHub credential",
        re.compile(r"(?<![A-Za-z0-9_])(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})(?![A-Za-z0-9_])"),
    ),
    ("AWS access key", re.compile(r"(?<![A-Za-z0-9_])(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Za-z0-9_])")),
    ("Slack credential", re.compile(r"(?<![A-Za-z0-9_])xox[baprs]-[A-Za-z0-9-]{20,}(?![A-Za-z0-9_-])")),
    ("Google API key", re.compile(r"(?<![A-Za-z0-9_])AIza[0-9A-Za-z_-]{35}(?![A-Za-z0-9_-])")),
    (
        "Private key block",
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----|\Z)",
            re.DOTALL,
        ),
    ),
)

DOI_RE = re.compile(r"(?<![A-Za-z0-9_])10\.\d{4,9}/[-._;()/:A-Za-z0-9]+(?![A-Za-z0-9_])")
ARXIV_RE = re.compile(r"(?<![A-Za-z0-9_])arXiv:(\d{4}\.\d{4,5}(?:v\d+)?)(?![A-Za-z0-9_])", re.I)


def normalize(text: str) -> str:
    if not text:
        return ""
    if text.isascii():
        return re.sub(r"[ \t]+", " ", text.lower()).strip()
    return re.sub(r"[ \t]+", " ", unicodedata.normalize("NFKC", text).lower()).strip()


def fold_accents(text: str) -> str:
    if text.isascii():
        return text

    def _base(m: re.Match[str]) -> str:
        ch = m.group(0)
        if unicodedata.combining(ch):
            return ""
        return _UNDECOMPOSED.get(ch) or unicodedata.normalize("NFD", ch)[0]

    return _ACCENTED.sub(_base, text)


def split_lines(text: str) -> list[str]:
    lines = text.replace("\r\n", "\n").split("\n")
    if lines and not lines[-1]:
        lines.pop()
    return lines


def short_hash(text: str, length: int = 8) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:length]


def slugify(text: str, fallback: str = "item", max_len: int = 48) -> str:
    norm = fold_accents(normalize(text))
    tokens = [t for t in re.split(r"[^a-z0-9]+", norm) if t]
    out: list[str] = []
    for tok in tokens:
        cand = "-".join(out + [tok])
        if len(cand) > max_len:
            if out:
                break
            suffix = short_hash(text or fallback, 6)
            head = tok[: max(1, max_len - len(suffix) - 1)].rstrip("-")
            return f"{head}-{suffix}"
        out.append(tok)
    has_non_ascii = any(ord(ch) > 127 for ch in norm)
    if out:
        slug = "-".join(out)
        if has_non_ascii:
            if all(t.isdigit() for t in out):
                return f"{fallback}-{short_hash(text or fallback, 6)}"
            non_ws = sum(1 for ch in norm if not ch.isspace())
            ascii_alnum = sum(len(t) for t in out)
            if ascii_alnum * 2 < non_ws and len(slug) < 12:
                suffix = short_hash(text or fallback, 6)
                prefix = slug[: max(1, max_len - len(suffix) - 1)].rstrip("-")
                return f"{prefix}-{suffix}"
        return slug
    return f"{fallback}-{short_hash(text or fallback, 6)}"


def shelf_topic_slug(topic: str) -> str:
    raw = (topic or "").strip()
    if "/" not in raw:
        return slugify(raw or "general", fallback="general", max_len=36)
    segs = [
        slugify(s, fallback="general", max_len=36)
        for s in raw.split("/")
        if s.strip() and s.strip() not in (".", "..")
    ]
    return "/".join(segs[:3]) if segs else "general"


def units(text: str, *, include_unigrams: bool = True, deduplicate: bool = True) -> list[str]:
    norm = fold_accents(normalize(text))
    if not norm:
        return []
    out: list[str] = []
    for m in _IDENT_TOK.finditer(norm):
        whole = m.group(0)
        clean_whole = _FTS_SAFE.sub("_", whole).strip("_")
        if clean_whole:
            out.append(clean_whole)
        if "/" in whole or ":" in whole:
            for seg in re.split(r"[/:]+", whole):
                clean_seg = _FTS_SAFE.sub("_", seg).strip("_")
                if len(clean_seg) > 1 and clean_seg != clean_whole:
                    out.append(clean_seg)
        if any(ch in whole for ch in "-_./:"):
            for part in re.split(r"[-_./:]+", whole):
                if len(part) > 1 and part != clean_whole:
                    out.append(part)
    for m in _KANJI_OKU.finditer(norm):
        tok = m.group(0)
        if include_unigrams:
            for k in range(2, len(tok) + 1):
                out.append(tok[:k])
        else:
            out.append(tok)
            if len(tok) > 2:
                out.append(tok[:2])
    for m in _CJK_RUN.finditer(norm):
        run = m.group(0)
        if len(run) == 1:
            out.append(run)
        else:
            for i in range(len(run) - 1):
                out.append(run[i : i + 2])
            if include_unigrams:
                out.extend(run)
    for m in _HIRA_RUN.finditer(norm):
        run = m.group(0)
        for i in range(len(run) - 1):
            out.append(run[i : i + 2])
    return list(dict.fromkeys(out)) if deduplicate else out


def fts_tokens(text: str) -> str:
    return " ".join(units(text, include_unigrams=True, deduplicate=False))


def fts_query(query: str, *, require_all: bool = False) -> str:
    toks = units(query, include_unigrams=False)
    if not toks:
        return ""
    joiner = " AND " if require_all else " OR "
    return joiner.join('"' + t.replace('"', '""') + '"' for t in toks[:32])


def snippet(body: str, query: str = "", max_chars: int = 220) -> str:
    if not body:
        return ""
    flat = re.sub(r"\s+", " ", body).strip()
    if len(flat) <= max_chars:
        return flat
    if query:
        q_norm = fold_accents(normalize(query))
        f_norm = fold_accents(normalize(flat))
        for cand in [q_norm] + [t for t in re.split(r"\s+", q_norm) if t]:
            pos = f_norm.find(cand)
            if pos >= 0:
                start = max(0, pos - max_chars // 3)
                end = min(len(flat), start + max_chars)
                prefix = "…" if start > 0 else ""
                suffix = "…" if end < len(flat) else ""
                return prefix + flat[start:end].strip() + suffix
    return flat[: max_chars - 1].rstrip() + "…"


def detect_secret(text: str) -> str | None:
    for label, pat in SECRET_PATTERNS:
        if pat.search(text or ""):
            return label
    return None
