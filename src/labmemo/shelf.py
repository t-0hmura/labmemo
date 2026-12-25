"""Laboratory & personal bookshelf (6 standard categories + custom user categories) & stdlib text extraction.

Standard categories (`SHELF_TYPES`):
- ``paper``    : journal articles, preprints
- ``thesis``   : doctoral (PhD), master's, and bachelor's theses / dissertations
- ``slides``   : presentation and talk slide decks
- ``poster``   : conference posters (A0 `.pptx` / `.pdf`)
- ``document`` : reports, group-meeting / seminar handouts, short technical memos
- ``form``     : administrative documents, applications, fellowship & research-grant proposals, lab SOPs & manuals

Users and labs can also pass any custom category slug (e.g. ``--type grant``, ``--type protocol``, ``--type patent``)
or list custom categories under ``"shelf_types"`` in ``config.json``.
"""

from __future__ import annotations

import contextlib
import os
import re

TYPE_CHECKING = False
if TYPE_CHECKING:
    from typing import IO, Callable
    import zipfile

from .config import ConfigError, atomic_write, expand, is_within
from .text import split_lines

SHELF_TYPES = ("paper", "thesis", "slides", "poster", "document", "form")
SHELF_META_NAMES = ("SUMMARY.md", "ABSTRACT.md")
# Largest size of the unpacked text parts of one Office document
MAX_UNPACKED_BYTES = 64 * 1024 * 1024
OFFICE_EXTS = (".pptx", ".docx", ".xlsx")
EXTRACTABLE_EXTS = (".pptx", ".docx", ".xlsx", ".html", ".htm", ".pdf", ".md")
CUSTOM_SHELF_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
NO_PYPDF = "no text extracted, `pypdf` is not installed"
RESERVED_NON_SHELF_KINDS = frozenset(
    {"decision", "rejection", "constraint", "status", "todo", "log", "incident", "note", "knowhow", "rule", "shelf"}
)
# Directory names that record discovery never enters (`discover_candidate_files`)
UNINDEXED_DIR_NAMES = frozenset(
    {"synced", "__pycache__", "tracks_snapshot", "cache", "state", "sessions", "inbox", "node_modules", "venv", "pages"}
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
    "form": "form",
    "forms": "form",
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
    if cleaned in UNINDEXED_DIR_NAMES:
        raise ConfigError(f"Bookshelf category {cleaned!r} names a directory that is never indexed; choose another name")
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
            | {"ul", "ol", "dl", "dt", "dd", "table", "caption", "pre", "hr", "header", "footer", "main", "nav", "aside"}
            | {"address", "details", "summary", "figure", "form", "fieldset", "legend"}
        )
        # Separated by a space inside a line. Text of any other element joins its neighbours: CO<sub>2</sub>
        _SPACE_TAGS = frozenset({"td", "th", "br", "option", "button"})

        def __init__(self) -> None:
            super().__init__()
            self._skip_depth = 0
            self.chunks: list[str] = []
            self._cur: list[str] = []

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            t = tag.lower()
            if t in self._SKIP_TAGS:
                self._skip_depth += 1
            elif t in self._BLOCK_TAGS:
                self._flush()
            elif t in self._SPACE_TAGS:
                self._cur.append(" ")

        def handle_endtag(self, tag: str) -> None:
            t = tag.lower()
            if t in self._SKIP_TAGS and self._skip_depth > 0:
                self._skip_depth -= 1
            elif t in self._BLOCK_TAGS:
                self._flush()
            elif t in self._SPACE_TAGS:
                self._cur.append(" ")

        def handle_data(self, data: str) -> None:
            if self._skip_depth == 0:
                self._cur.append(data)

        def _flush(self) -> None:
            line = re.sub(r"\s+", " ", "".join(self._cur)).strip()
            if line:
                self.chunks.append(line)
            self._cur = []

        def get_text(self) -> str:
            self._flush()
            return "\n".join(self.chunks)

    return _CleanHTMLTextParser()


def _too_large(name: str) -> ConfigError:
    limit = f"{MAX_UNPACKED_BYTES / 1024 / 1024:g} MB"
    return ConfigError(f"{name}: the text of this Office document unpacks to more than {limit} and is not read")


def _refuse_large_package(zf: zipfile.ZipFile, name: str) -> None:
    if sum(i.file_size for i in zf.infolist() if i.filename.lower().endswith((".xml", ".rels"))) > MAX_UNPACKED_BYTES:
        raise _too_large(name)


def _part_relations(zf: zipfile.ZipFile, part: str) -> dict[str, tuple[str, str]]:
    """Return ``{relationship id: (type name, part name)}`` for an Office package part."""
    import posixpath
    import xml.etree.ElementTree as ET

    folder, name = posixpath.split(part)
    rels_name = f"{folder}/_rels/{name}.rels"
    if rels_name not in zf.namelist():
        return {}
    out: dict[str, tuple[str, str]] = {}
    for rel in ET.fromstring(zf.read(rels_name)):
        target = rel.attrib.get("Target", "")
        full = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join(folder, target))
        out[rel.attrib.get("Id", "")] = (rel.attrib.get("Type", "").rsplit("/", 1)[-1], full)
    return out


def _listed_parts(zf: zipfile.ZipFile, index_part: str, item_tag: str) -> list[tuple[str, str]]:
    """Return ``(name attribute, part name)`` for each ``item_tag`` of ``index_part``, in document order."""
    import xml.etree.ElementTree as ET

    names = set(zf.namelist())
    if index_part not in names:
        return []
    rels = _part_relations(zf, index_part)
    out: list[tuple[str, str]] = []
    for el in ET.fromstring(zf.read(index_part)).iter():
        if el.tag.rsplit("}", 1)[-1] != item_tag:
            continue
        rid = next((v for k, v in el.attrib.items() if k.endswith("/relationships}id")), "")
        part = rels.get(rid, ("", ""))[1]
        if part in names:
            out.append((el.attrib.get("name", ""), part))
    return out


def _numbered_parts(zf: zipfile.ZipFile, pattern: str) -> list[tuple[int, str]]:
    return sorted((int(m.group(1)), n) for n in zf.namelist() if (m := re.match(pattern, n)))


def _extract_pptx(path: str) -> str:
    import xml.etree.ElementTree as ET
    import zipfile

    def part_text(zf: zipfile.ZipFile, name: str) -> str:
        """Paragraphs separated by a space. The runs of one paragraph are joined as they are: CO + 2."""
        root = ET.fromstring(zf.read(name))
        in_paragraph: set[int] = set()
        texts: list[str] = []
        for el in root.iter():
            if el.tag.endswith("}p"):
                runs = [x for x in el.iter() if x.tag.endswith(("}t", "}br"))]
                in_paragraph.update(map(id, runs))
                texts.append("".join(" " if x.tag.endswith("}br") else x.text or "" for x in runs))
            elif el.tag.endswith("}t") and id(el) not in in_paragraph:
                texts.append(el.text or "")
        return re.sub(r"\s+", " ", " ".join(texts)).strip()

    out: list[str] = []
    with zipfile.ZipFile(path, "r") as zf:
        _refuse_large_package(zf, path)
        slides = list(enumerate((part for _, part in _listed_parts(zf, "ppt/presentation.xml", "sldId")), start=1))
        numbered_notes: dict[int, str] = {}
        if not slides:
            # Package without a readable slide list: fall back to the part numbers
            slides = _numbered_parts(zf, r"^ppt/slides/slide(\d+)\.xml$")
            numbered_notes = dict(_numbered_parts(zf, r"^ppt/notesSlides/notesSlide(\d+)\.xml$"))
        names = set(zf.namelist())
        for num, part in slides:
            body = part_text(zf, part)
            if body:
                out.append(f"[Slide {num}] {body}")
            linked = (target for kind, target in _part_relations(zf, part).values() if kind == "notesSlide")
            note = next(linked, "") or numbered_notes.get(num, "")
            nbody = part_text(zf, note) if note in names else ""
            if nbody:
                out.append(f"[Slide {num} notes] {nbody}")
    return "\n".join(out)


def _extract_docx(path: str) -> str:
    import xml.etree.ElementTree as ET
    import zipfile

    out: list[str] = []
    with zipfile.ZipFile(path, "r") as zf:
        _refuse_large_package(zf, path)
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
        _refuse_large_package(zf, path)
        names = set(zf.namelist())
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in sroot.iter():
                if si.tag.endswith("}si"):
                    txt = "".join(t.text for t in si.iter() if t.tag.endswith("}t") and t.text)
                    shared.append(re.sub(r"\s+", " ", txt).strip())

        sheets = _listed_parts(zf, "xl/workbook.xml", "sheet")
        if not sheets:
            # Workbook without relationships: pair the sheet names with the part numbers
            titles: list[str] = []
            if "xl/workbook.xml" in names:
                wroot = ET.fromstring(zf.read("xl/workbook.xml"))
                titles = [sh.attrib.get("name", "") for sh in wroot.iter() if sh.tag.endswith("}sheet")]
            for s_num, part in _numbered_parts(zf, r"^xl/worksheets/sheet(\d+)\.xml$"):
                title = titles[s_num - 1] if 0 < s_num <= len(titles) else ""
                sheets.append((title or f"Sheet{s_num}", part))
        for label, s_file in sheets:
            root = ET.fromstring(zf.read(s_file))
            rows: list[list[str]] = [[]]
            for cell in root.iter():
                if cell.tag.endswith("}row"):
                    rows.append([])
                if not cell.tag.endswith("}c"):
                    continue
                vals = rows[-1]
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
            lines = [" | ".join(vals) for vals in rows if vals]
            if lines:
                out.append(f"[Sheet: {label}] " + "\n".join(lines))
    return "\n".join(out)


def _extract_html(path: str) -> str:
    with open(path, encoding="utf-8", errors="replace") as fh:
        raw = fh.read()
    parser = _make_clean_html_parser()
    parser.feed(raw)
    return parser.get_text()


def _extract_pdf(path: str) -> str:
    from pypdf import PdfReader  # type: ignore

    reader = PdfReader(path)
    out: list[str] = []
    for idx, pg in enumerate(reader.pages, start=1):
        txt = re.sub(r"\s+", " ", (pg.extract_text() or "")).strip()
        if txt:
            out.append(f"[Page {idx}] {txt}")
    return "\n".join(out)


def office_package_text(path: str) -> str:
    """Return every text of an Office package, for the checks of a shared write.

    Unlike the page text it covers all parts: headers, footnotes, comments, hidden or unlisted slides and sheets, every
    cell, names, link targets, document properties, and embedded packages. Each text stands on its own line, and each
    paragraph also in one piece, because an editor may split a word into several runs. Raises ``ConfigError`` when the
    text parts unpack to more than ``MAX_UNPACKED_BYTES``.
    """
    out: dict[str, None] = {}
    _collect_package_text(path, out, path, [MAX_UNPACKED_BYTES], 0)
    return "\n".join(out)


def _collect_package_text(source: str | IO[bytes], out: dict[str, None], name: str, left: list[int], depth: int) -> None:
    """Add the texts of a package to ``out``; ``left`` holds the number of bytes that may still be unpacked."""
    import io
    import xml.etree.ElementTree as ET
    import zipfile

    with zipfile.ZipFile(source, "r") as zf:
        for info in zf.infolist():
            try:
                with zf.open(info) as fh:
                    head = fh.read(4096)
                    package = head.startswith(b"PK")
                    if b"\0" in head and not package and not head.startswith((b"\xff\xfe", b"\xfe\xff")):
                        continue
                    left[0] -= info.file_size
                    if left[0] < 0:
                        raise _too_large(name)
                    data = head + fh.read()
            except ConfigError:
                raise
            except Exception:  # a damaged or encrypted part
                continue
            if package:
                if depth < 3:
                    with contextlib.suppress(zipfile.BadZipFile):
                        _collect_package_text(io.BytesIO(data), out, name, left, depth + 1)
                continue
            try:
                root = ET.fromstring(data)
            except ET.ParseError:
                out[data.decode("utf-8", errors="replace")] = None
                continue
            for el in root.iter():
                for key, value in el.attrib.items():
                    if key.rsplit("}", 1)[-1] in ("name", "title", "descr", "Target"):
                        out[value] = None
                for text in (el.text, el.tail):
                    if text and text.strip():
                        out[text] = None
                if el.tag.rsplit("}", 1)[-1] in ("p", "si", "is"):
                    out["".join(el.itertext())] = None


def extract_document_text(path: str, failures: list[str] | None = None) -> str:
    """Extract searchable plain text from ``.pptx``, ``.docx``, ``.xlsx``, ``.html``, ``.md``, or ``.pdf``.

    Returns ``""`` when the document has no text or cannot be read; the reason for the latter is added to ``failures``.
    """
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
    except ImportError:
        if failures is not None:
            failures.append(f"{path}: {NO_PYPDF}")
    except Exception as exc:
        if failures is not None:
            failures.append(f"{path}: text extraction failed ({type(exc).__name__}: {exc})")
    return ""


def extract_shelf_directory(
    shelf_root: str,
    *,
    shared: bool = False,
    allow: Callable[[str], bool] | None = None,
    failures: list[str] | None = None,
) -> list[str]:
    """Walk ``shelf_root`` and extract text into ``.pages/<stem>.txt`` for every item containing ``SUMMARY.md`` or ``ABSTRACT.md``.

    ``allow`` decides which files may be read or written (`Workspace.may_index`); without it, a shared shelf is
    limited to files that resolve inside ``shelf_root``. A page text is removed when its changed original has no text
    left, and kept when the extraction fails; the reason goes to ``failures``.
    """
    from .parse import _parse_front_matter

    if not os.path.isdir(shelf_root):
        return []
    if allow is None and shared:
        allow = lambda p: is_within(p, shelf_root)  # noqa: E731
    problems: list[str] = failures if failures is not None else []
    extracted: list[str] = []
    pdfs_skipped = 0
    for root_d, dirs, files in os.walk(shelf_root):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        meta_fn = next((m for m in SHELF_META_NAMES if m in files), None)
        if meta_fn is None:
            continue

        candidates: list[str] = [
            os.path.join(root_d, fn)
            for fn in sorted(files)
            if os.path.splitext(fn)[1].lower() in EXTRACTABLE_EXTS and fn not in SHELF_META_NAMES
        ]
        # Check optional external source_path in front-matter (for Git-tracked shelves offloading heavy binaries)
        meta_path = os.path.join(root_d, meta_fn)
        try:
            with open(meta_path, encoding="utf-8", errors="replace") as fh:
                meta, _ = _parse_front_matter(split_lines(fh.read()))
        except OSError:
            meta = {}
        if meta.get("source_path"):
            ext_p = expand(meta["source_path"], root_d)
            if os.path.isfile(ext_p) and ext_p not in candidates:
                candidates.append(ext_p)

        used_stems: set[str] = set()
        for src_p in candidates:
            name = os.path.basename(src_p)
            stem = os.path.splitext(name)[0]
            out_p = os.path.join(root_d, ".pages", f"{name if stem in used_stems else stem}.txt")
            used_stems.add(stem)
            if allow is not None and not (allow(src_p) and allow(out_p)):
                continue
            try:
                if os.path.isfile(out_p) and os.path.getmtime(out_p) >= os.path.getmtime(src_p):
                    continue
                errors: list[str] = []
                txt = extract_document_text(src_p, errors)
                if errors and errors[0].endswith(NO_PYPDF):
                    pdfs_skipped += 1
                elif errors:
                    kept = f"; {out_p} keeps the earlier text" if os.path.isfile(out_p) else ""
                    problems.append(errors[0] + kept)
                if txt:
                    atomic_write(out_p, txt.rstrip() + "\n", shared=shared)
                    extracted.append(out_p)
                elif not errors and os.path.isfile(out_p):
                    os.unlink(out_p)
            except (OSError, ConfigError) as exc:
                problems.append(f"{src_p}: page text not updated ({exc})")
    if pdfs_skipped:
        problems.append(f"{shelf_root}: {pdfs_skipped} new or changed PDF file(s): {NO_PYPDF}")
    return extracted
