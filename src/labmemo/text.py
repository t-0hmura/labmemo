"""Text normalization, bilingual scientific tokenization for SQLite FTS5, snippets, and credential checks."""

from __future__ import annotations

import hashlib
import re

# Latin/Greek scientific and code identifiers (keeps hyphen/dot/slash inside tokens like D-MPNN, γ-lactam, mol-prep:D3)
_IDENT_TOK = re.compile(r"[A-Za-z0-9\u0370-\u03ff]+(?:[-_./:][A-Za-z0-9\u0370-\u03ff]+)*")
# Kanji + short okurigana Hiragana runs (e.g. "遅い", "高い", "壊れた")
_KANJI_OKU = re.compile(r"[\u4E00-\u9FFF][\u3040-\u309F]{1,3}")
# Contiguous Kanji or Katakana (including prolonged sound mark ー) for overlapping character 2-grams + unigrams
_CJK_RUN = re.compile(r"[\u30A0-\u30FF\u4E00-\u9FFF\u3400-\u4DBF]+")
# Contiguous Hiragana runs (>= 2 chars) for overlapping character 2-grams
_HIRA_RUN = re.compile(r"[\u3040-\u309F]{2,}")

_FTS_SAFE = re.compile(r"[^0-9a-z\u0370-\u03ff\u3040-\u30ff\u3400-\u9fff]+")

# Accented Latin and Greek letters; kana are outside these ranges, so their voicing marks stay
_ACCENTED = re.compile(r"[\u00c0-\u03ff\u1e00-\u1fff]")
_UNDECOMPOSED = {"ø": "o", "æ": "ae", "œ": "oe", "ł": "l", "đ": "d", "ß": "ss"}

_CRED_WORDS = "|".join(
    ("PASS" + "WORD", "PASS" + "WD", "SEC" + "RET", "API_" + "KEY", "ACCESS_" + "KEY", "AUTH_" + "TOKEN", "PRIVATE_" + "KEY", "TO" + "KEN")
)

# The name of an assigned credential: API_KEY, DB_PASSWORD, PGPASSWORD, clientSecret, accessToken
_CRED_NAME = (
    rf"(?:(?i:(?:[A-Z0-9_]*_|PG)?(?:{_CRED_WORDS}))"
    r"|(?:[a-z][A-Za-z0-9]*)?(?:[Aa]pi|[Aa]ccess|[Pp]rivate|[Ss]ecret|[Ss]igning|[Ee]ncryption)Key"
    r"|(?:[a-z][A-Za-z0-9]*)?(?:[Aa]pi|[Aa]ccess|[Aa]uth|[Bb]earer|[Ii]d|[Rr]efresh|[Ss]ecret|[Ss]ession)Token"
    r"|[a-z][A-Za-z0-9]*(?:Password|Passwd|Secret))"
)

# Credential patterns refused before writing to shared spaces or storing in records
SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("OpenAI/Anthropic key", re.compile(r"\bsk-(?:ant-|proj-|live-|test-)?[A-Za-z0-9_-]{20,}\b")),
    ("Hugging Face credential", re.compile(r"\bhf_[A-Za-z0-9]{20,}\b")),
    ("GitHub credential", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")),
    ("AWS access key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("Slack credential", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{20,}\b")),
    ("GitLab credential", re.compile(r"\bglpat-[A-Za-z0-9_.-]{20,}")),
    ("Slack webhook", re.compile(r"\bhooks\.slack\.com/(?:services|workflows|triggers)/[A-Za-z0-9/_-]{10,}")),
    ("npm credential", re.compile(r"\bnpm_[A-Za-z0-9]{20,}\b")),
    ("PyPI credential", re.compile(r"\bpypi-AgE[A-Za-z0-9_-]{16,}")),
    ("JSON Web Token", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("Bearer credential", re.compile(r"(?i)\bAuthorization\s*:\s*Bearer\s+[A-Za-z0-9._~+/=-]{16,}")),
    (
        # Base64 of "user:password"; a word such as "authentication" has no digit, sign or inner capital
        "Basic credential",
        re.compile(r"(?i:\bAuthorization['\"]?\s*[:=]\s*['\"]?Basic)\s+(?=\S*(?:[0-9=+/]|[a-z][A-Z]))[A-Za-z0-9+/=]{8,}"),
    ),
    ("URL password", re.compile(r"\b[A-Za-z][A-Za-z0-9+.-]*://[^\s/:@'\"<>]*:[^\s/@'\"<>]{3,}@")),
    (
        # The whole block, or everything after the opening line of a cut-off one, so that redaction covers the key body
        "Private key block",
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----|\Z)", re.S
        ),
    ),
    (
        "Credential assignment",
        re.compile(rf"\b{_CRED_NAME}['\"]?\s*[:=]\s*['\"]?[A-Za-z0-9._~+/=-]{{8,}}"),
    ),
)

# Values that look like placeholders or code expressions rather than literal credentials
_PLACEHOLDER_RHS = re.compile(
    r"(?i)^['\"]?(?:your[_-]|example|placeholder|dummy|redacted|none|null|true|false|<[^>]+>|\$\{?[A-Za-z_]|re\.|os\.|sys\.|config\.|args\.)"
)

_PLACEHOLDER_URL_PASSWORD = re.compile(r"(?i)^(?:pass(?:word|wd)?|pwd|pw|secret|x+|\*+|\$.*|\{.*|%.*%)$")


def normalize(text: str) -> str:
    """NFKC-normalized, lowercase string with collapsed horizontal whitespace."""
    if not text:
        return ""
    if text.isascii():
        return re.sub(r"[ \t]+", " ", text.lower()).strip()
    import unicodedata

    s = unicodedata.normalize("NFKC", text).lower()
    return re.sub(r"[ \t]+", " ", s).strip()


def split_lines(text: str) -> list[str]:
    """The lines of a file as an editor counts them: only ``\\n`` and ``\\r\\n`` end a line.

    ``str.splitlines`` also breaks at U+2028, U+2029, U+0085, vertical tabs and form feeds, which pasted text holds."""
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines[-1]:
        lines.pop()
    return lines


def fold_accents(text: str) -> str:
    """Lowercase ``text`` with accented Latin and Greek letters reduced to their base letter (``ö`` to ``o``)."""
    if text.isascii():
        return text
    import unicodedata

    def base(m: re.Match[str]) -> str:
        ch = m.group(0)
        if unicodedata.combining(ch):
            return ""
        return _UNDECOMPOSED.get(ch) or unicodedata.normalize("NFD", ch)[0]

    return _ACCENTED.sub(base, text)


def short_hash(text: str, length: int = 8) -> str:
    """Deterministic lowercase hex digest prefix."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:length]


def units(text: str, *, include_unigrams: bool = True) -> list[str]:
    """Extract search units covering English/chemical identifiers and Japanese 1/2-character compounds.

    A compound identifier gives itself and its parts of two or more characters: ``D-MPNN`` gives ``d_mpnn``, ``mpnn``.
    """
    norm = fold_accents(normalize(text))
    if not norm:
        return []
    out: list[str] = []
    for m in _IDENT_TOK.finditer(norm):
        whole = m.group(0)
        clean_whole = _FTS_SAFE.sub("_", whole).strip("_")
        if clean_whole:
            out.append(clean_whole)
        if any(ch in whole for ch in "-_./:"):
            for part in re.split(r"[-_./:]+", whole):
                if len(part) > 1 and part != clean_whole:
                    out.append(part)
        if not whole.isascii():
            out.extend(re.findall(r"[a-z0-9]{2,}", whole))
    for m in _KANJI_OKU.finditer(norm):
        out.append(m.group(0))
    for m in _CJK_RUN.finditer(norm):
        run = m.group(0)
        if len(run) == 1:
            out.append(run)
        else:
            for i in range(len(run) - 1):
                out.append(run[i : i + 2])
            if include_unigrams:
                for ch in run:
                    out.append(ch)
    for m in _HIRA_RUN.finditer(norm):
        # Always 2-grams, so that a term is found whatever particle follows it ("ひずみ" in "ひずみを")
        run = m.group(0)
        for i in range(len(run) - 1):
            out.append(run[i : i + 2])
    return list(dict.fromkeys(out))


def fts_tokens(text: str) -> str:
    """Space-joined search tokens ready for insertion into an FTS5 ``unicode61`` column."""
    return " ".join(units(text, include_unigrams=True))


def fts_query(query: str, *, require_all: bool = False) -> str:
    """Build a safe FTS5 MATCH expression from a user query string."""
    toks = units(query, include_unigrams=False)
    if not toks:
        return ""
    joiner = " AND " if require_all else " OR "
    return joiner.join('"' + t.replace('"', '""') + '"' for t in toks[:32])


def snippet(body: str, query: str = "", max_chars: int = 220) -> str:
    """Return a compact, single-line excerpt centered near the first query match."""
    if not body:
        return ""
    flat = re.sub(r"\s+", " ", body).strip()
    if len(flat) <= max_chars:
        return flat
    if query:
        q_norm = fold_accents(normalize(query))
        f_norm = fold_accents(normalize(flat))
        for cand in [q_norm] + [t for t in re.split(r"\s+", q_norm) if len(t) >= 1]:
            pos = f_norm.find(cand)
            if pos >= 0:
                start = max(0, pos - max_chars // 3)
                end = min(len(flat), start + max_chars)
                prefix = "…" if start > 0 else ""
                suffix = "…" if end < len(flat) else ""
                return prefix + flat[start:end].strip() + suffix
    return flat[: max_chars - 1].rstrip() + "…"


def detect_secret(text: str) -> str | None:
    """Return the name of the first credential pattern detected in ``text``, or None."""
    if not text:
        return None
    for label, pat in SECRET_PATTERNS:
        for m in pat.finditer(text):
            matched = m.group(0)
            if label == "Credential assignment":
                rhs = re.split(r"[:=]", matched, maxsplit=1)[-1].strip()
                after = text[m.end() : m.end() + 2].lstrip()
                if _PLACEHOLDER_RHS.match(rhs) or after.startswith("("):
                    continue
            elif label == "URL password":
                if _PLACEHOLDER_URL_PASSWORD.match(matched[:-1].rpartition(":")[2]):
                    continue
            return label
    return None
