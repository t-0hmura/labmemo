"""Laboratory & personal bookshelf (6 standard categories + custom user categories) & stdlib text extraction.

Standard categories (`SHELF_TYPES`):
- ``paper``    : journal articles, preprints
- ``thesis``   : doctoral (PhD), master's, and bachelor's theses / dissertations
- ``slides``   : presentation and talk slide decks
- ``poster``   : conference posters (A0 `.pptx` / `.pdf`)
- ``document`` : reports, group-meeting / seminar handouts, short technical memos
- ``admin``    : administrative documents, lab SOPs, equipment manuals, fellowship & grant applications

Users and labs can also pass any custom category slug (e.g. ``--type grant``, ``--type protocol``, ``--type patent``)
or list custom categories under ``"shelf_types"`` in ``config.json``.
"""

from __future__ import annotations

import os
import re

from .config import ConfigError, atomic_write, expand, makedirs_for

SHELF_TYPES = ("paper", "thesis", "slides", "poster", "document", "admin")
SHELF_META_NAMES = ("SUMMARY.md", "ABSTRACT.md")
EXTRACTABLE_EXTS = (".pptx", ".docx", ".xlsx", ".html", ".htm", ".pdf")
CUSTOM_SHELF_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
RESERVED_NON_SHELF_KINDS = frozenset(
    {"decision", "rejection", "constraint", "status", "todo", "log", "incident", "note", "knowhow", "rule", "shelf"}
)

_FOLDER_TYPE_MAP = {
    "paper": "paper",
    "papers": "paper",
    "literature": "paper",
    "thesis": "thesis",
    "theses": "thesis",
    "dissertation": "thesis",
    "dissertations": "thesis",
    "phd": "thesis",
    "master": "thesis",
    "masters": "thesis",
    "bachelor": "thesis",
    "slide": "slides",
    "slides": "slides",
    "talk": "slides",
    "talks": "slides",
    "poster": "poster",
    "posters": "poster",
    "document": "document",
    "documents": "document",
    "doc": "document",
    "docs": "document",
    "report": "document",
    "reports": "document",
    "handout": "document",
    "handouts": "document",
    "seminar": "document",
    "seminars": "document",
    "admin": "admin",
    "sop": "admin",
    "sops": "admin",
    "manual": "admin",
    "manuals": "admin",
    "office": "admin",
    "application": "admin",
    "applications": "admin",
    "grant": "admin",
    "grants": "admin",
    "fellowship": "admin",
    "fellowships": "admin",
}


def normalize_shelf_type(raw: str) -> str:
    """Validate and normalize a standard or user-defined bookshelf category slug."""
    cleaned = re.sub(r"[\s/]+", "-", (raw or "").strip().lower()).strip("-")
    if not cleaned or not CUSTOM_SHELF_RE.match(cleaned):
        raise ConfigError(
            f"Invalid bookshelf category {raw!r}: use lowercase letters, digits, '-' or '_' (e.g. paper, poster, grant)"
        )
    if cleaned in RESERVED_NON_SHELF_KINDS:
        raise ConfigError(f"Bookshelf category {cleaned!r} is reserved for non-bookshelf records")
    return cleaned


def infer_shelf_type(meta: dict[str, str], rel_slug: str) -> str:
    """Resolve a standard or custom bookshelf category from front-matter metadata or folder path."""
    raw = re.sub(
        r"[\s/]+",
        "-",
        (meta.get("type") or meta.get("doc_type") or meta.get("category") or meta.get("kind") or "").strip().lower(),
    ).strip("-")
    if raw:
        if raw in SHELF_TYPES:
            return raw
        if CUSTOM_SHELF_RE.match(raw) and raw not in RESERVED_NON_SHELF_KINDS:
            return raw
        if raw in _FOLDER_TYPE_MAP:
            return _FOLDER_TYPE_MAP[raw]
    parts = [p.strip().lower() for p in rel_slug.replace("\\", "/").split("/") if p.strip()]
    for part in parts:
        if part in _FOLDER_TYPE_MAP:
            return _FOLDER_TYPE_MAP[part]
    if len(parts) >= 2 and CUSTOM_SHELF_RE.match(parts[0]) and parts[0] not in RESERVED_NON_SHELF_KINDS:
        return parts[0]
    return "paper"


def _make_clean_html_parser():
    from html.parser import HTMLParser

    class _CleanHTMLTextParser(HTMLParser):
        _SKIP_TAGS = frozenset({"script", "style", "svg", "noscript", "template", "head"})
        _BLOCK_TAGS = frozenset(
            {"p", "div", "section", "article", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "figcaption", "blockquote"}
        )

        def __init__(self) -> None:
            super().__init__()
            self._skip_depth = 0
            self.chunks: list[str] = []
            self._cur: list[str] = []

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            t = tag.lower()
            if t in self._SKIP_TAGS:
                self._skip_depth += 1
            elif t in self._BLOCK_TAGS and self._cur:
                self._flush()

        def handle_endtag(self, tag: str) -> None:
            t = tag.lower()
            if t in self._SKIP_TAGS and self._skip_depth > 0:
                self._skip_depth -= 1
            elif t in self._BLOCK_TAGS and self._cur:
                self._flush()

        def handle_data(self, data: str) -> None:
            if self._skip_depth == 0:
                s = re.sub(r"\s+", " ", data).strip()
                if s:
                    self._cur.append(s)

        def _flush(self) -> None:
            line = " ".join(self._cur).strip()
            if line:
                self.chunks.append(line)
            self._cur = []

        def get_text(self) -> str:
            self._flush()
            return "\n".join(self.chunks)

    return _CleanHTMLTextParser()


def _extract_pptx(path: str) -> str:
    import xml.etree.ElementTree as ET
    import zipfile

    slide_re = re.compile(r"^ppt/slides/slide(\d+)\.xml$")
    note_re = re.compile(r"^ppt/notesSlides/notesSlide(\d+)\.xml$")
    slides: dict[int, list[str]] = {}
    notes: dict[int, list[str]] = {}
    with zipfile.ZipFile(path, "r") as zf:
        for name in zf.namelist():
            ms = slide_re.match(name)
            mn = note_re.match(name)
            if not ms and not mn:
                continue
            root = ET.fromstring(zf.read(name))
            texts = [
                re.sub(r"\s+", " ", (el.text or "")).strip()
                for el in root.iter()
                if el.tag.endswith("}t") and (el.text or "").strip()
            ]
            if not texts:
                continue
            if ms:
                slides[int(ms.group(1))] = texts
            elif mn:
                notes[int(mn.group(1))] = texts

    out: list[str] = []
    for num in sorted(set(slides) | set(notes)):
        body = " ".join(slides.get(num, ()))
        if body:
            out.append(f"[Slide {num}] {body}")
        nbody = " ".join(notes.get(num, ()))
        if nbody:
            out.append(f"[Slide {num} notes] {nbody}")
    return "\n".join(out)


def _extract_docx(path: str) -> str:
    import xml.etree.ElementTree as ET
    import zipfile

    out: list[str] = []
    with zipfile.ZipFile(path, "r") as zf:
        if "word/document.xml" not in zf.namelist():
            return ""
        root = ET.fromstring(zf.read("word/document.xml"))
        for elem in root.iter():
            if elem.tag.endswith("}p"):
                runs = [t.text for t in elem.iter() if t.tag.endswith("}t") and t.text]
                para = re.sub(r"\s+", " ", "".join(runs)).strip()
                if para:
                    out.append(para)
    return "\n".join(out)


def _extract_xlsx(path: str) -> str:
    import xml.etree.ElementTree as ET
    import zipfile

    out: list[str] = []
    with zipfile.ZipFile(path, "r") as zf:
        names = set(zf.namelist())
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in sroot.iter():
                if si.tag.endswith("}si"):
                    txt = "".join(t.text for t in si.iter() if t.tag.endswith("}t") and t.text)
                    shared.append(re.sub(r"\s+", " ", txt).strip())

        sheet_titles: dict[int, str] = {}
        if "xl/workbook.xml" in names:
            wroot = ET.fromstring(zf.read("xl/workbook.xml"))
            idx = 0
            for sh in wroot.iter():
                if sh.tag.endswith("}sheet"):
                    idx += 1
                    sheet_titles[idx] = sh.attrib.get("name") or f"Sheet{idx}"

        sheet_re = re.compile(r"^xl/worksheets/sheet(\d+)\.xml$")
        sheet_files = sorted(
            ((int(m.group(1)), n) for n in names if (m := sheet_re.match(n))),
            key=lambda item: item[0],
        )
        for s_num, s_file in sheet_files:
            root = ET.fromstring(zf.read(s_file))
            vals: list[str] = []
            for cell in root.iter():
                if not cell.tag.endswith("}c"):
                    continue
                ctype = cell.attrib.get("t", "")
                if ctype == "inlineStr":
                    txt = "".join(t.text for t in cell.iter() if t.tag.endswith("}t") and t.text).strip()
                    if txt:
                        vals.append(txt)
                else:
                    v_el = next((ch for ch in cell if ch.tag.endswith("}v") and ch.text), None)
                    if v_el is not None and v_el.text is not None:
                        raw_v = v_el.text.strip()
                        if ctype == "s" and raw_v.isdigit() and int(raw_v) < len(shared):
                            sv = shared[int(raw_v)]
                            if sv:
                                vals.append(sv)
                        elif raw_v:
                            vals.append(raw_v)
            if vals:
                label = sheet_titles.get(s_num, f"Sheet{s_num}")
                out.append(f"[Sheet: {label}] " + " | ".join(vals[:400]))
    return "\n".join(out)


def _extract_html(path: str) -> str:
    with open(path, encoding="utf-8", errors="replace") as fh:
        raw = fh.read()
    parser = _make_clean_html_parser()
    parser.feed(raw)
    return parser.get_text()


def _extract_pdf(path: str) -> str:
    try:
        from pypdf import PdfReader  # type: ignore
    except ImportError:
        return ""
    reader = PdfReader(path)
    out: list[str] = []
    for idx, pg in enumerate(reader.pages, start=1):
        txt = re.sub(r"\s+", " ", (pg.extract_text() or "")).strip()
        if txt:
            out.append(f"[Page {idx}] {txt}")
    return "\n".join(out)


def extract_document_text(path: str) -> str:
    """Extract searchable plain text from ``.pptx``, ``.docx``, ``.xlsx``, ``.html``, ``.md``, or ``.pdf``."""
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext == ".pptx":
            return _extract_pptx(path)
        if ext == ".docx":
            return _extract_docx(path)
        if ext == ".xlsx":
            return _extract_xlsx(path)
        if ext in (".html", ".htm"):
            return _extract_html(path)
        if ext == ".pdf":
            return _extract_pdf(path)
        if ext in (".md", ".txt"):
            with open(path, encoding="utf-8", errors="replace") as fh:
                return fh.read().strip()
    except Exception:
        return ""
    return ""


def extract_shelf_directory(shelf_root: str, *, shared: bool = False) -> list[str]:
    """Walk ``shelf_root`` and extract text into ``.pages/<stem>.txt`` for every item containing ``SUMMARY.md`` or ``ABSTRACT.md``."""
    if not os.path.isdir(shelf_root):
        return []
    extracted: list[str] = []
    for root_d, dirs, files in os.walk(shelf_root):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        meta_fn = next((m for m in SHELF_META_NAMES if m in files), None)
        if meta_fn is None:
            continue

        candidates: list[str] = [
            os.path.join(root_d, fn)
            for fn in sorted(files)
            if os.path.splitext(fn)[1].lower() in EXTRACTABLE_EXTS
        ]
        # Check optional external source_path in front-matter (for Git-tracked shelves offloading heavy binaries)
        meta_path = os.path.join(root_d, meta_fn)
        try:
            with open(meta_path, encoding="utf-8", errors="replace") as fh:
                head_lines = [fh.readline() for _ in range(30)]
        except OSError:
            head_lines = []
        for ln in head_lines:
            m_src = re.match(r"^\s*source_path\s*:\s*(.+?)\s*$", ln)
            if m_src:
                ext_p = expand(m_src.group(1).strip().strip("\"'"), root_d)
                if os.path.isfile(ext_p) and ext_p not in candidates:
                    candidates.append(ext_p)

        pdir = os.path.join(root_d, ".pages")
        for src_p in candidates:
            stem = os.path.splitext(os.path.basename(src_p))[0]
            out_p = os.path.join(pdir, f"{stem}.txt")
            try:
                if os.path.isfile(out_p) and os.path.getmtime(out_p) >= os.path.getmtime(src_p):
                    continue
            except OSError:
                pass
            txt = extract_document_text(src_p)
            if txt:
                makedirs_for(pdir, shared=shared)
                atomic_write(out_p, txt.rstrip() + "\n", shared=shared)
                extracted.append(out_p)
    return extracted
