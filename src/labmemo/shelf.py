"""OKF v0.3 bookshelf management and stdlib text extraction (PPTX/DOCX/XLSX/HTML/MD + optional pypdf)."""

from __future__ import annotations

import contextlib
import os
import re
import shutil
from pathlib import Path
from typing import Any

from .config import ConfigError, _default_file_mode, atomic_write, ensure_safe_bundle_path, locked_bundle
from .okf import RESERVED_STEMS, detect_bundle_language, is_bookshelf_asset_dir, write_concept
from .text import detect_secret, shelf_topic_slug, slugify

SHELF_TYPES = ("paper", "thesis", "slides", "poster", "document", "form")
MAX_UNPACKED_BYTES = 64 * 1024 * 1024
CUSTOM_SHELF_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
NO_PYPDF = "no text extracted, `pypdf` is not installed"


def normalize_shelf_type(raw: str) -> str:
    cleaned = re.sub(r"[\s/]+", "-", (raw or "document").strip().lower()).strip("-")
    if not cleaned or not CUSTOM_SHELF_RE.match(cleaned):
        raise ConfigError(f"Invalid bookshelf type {raw!r}: use lowercase letters, digits, '-' or '_'")
    return cleaned.capitalize() if cleaned in SHELF_TYPES else cleaned


def _make_clean_html_parser():
    from html.parser import HTMLParser

    class _CleanHTMLTextParser(HTMLParser):
        _SKIP = frozenset({"script", "style", "svg", "noscript", "template", "head"})
        _BLOCK = frozenset(
            {"p", "div", "section", "article", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "figcaption", "blockquote"}
            | {"ul", "ol", "dl", "dt", "dd", "table", "caption", "pre", "hr", "header", "footer", "main", "nav", "aside"}
        )
        _SPACE = frozenset({"td", "th", "br", "option", "button"})

        def __init__(self) -> None:
            super().__init__()
            self._skip = 0
            self.chunks: list[str] = []
            self._cur: list[str] = []

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            t = tag.lower()
            if t in self._SKIP:
                self._skip += 1
            elif t in self._BLOCK:
                self._flush()
            elif t in self._SPACE:
                self._cur.append(" ")

        def handle_endtag(self, tag: str) -> None:
            t = tag.lower()
            if t in self._SKIP and self._skip > 0:
                self._skip -= 1
            elif t in self._BLOCK:
                self._flush()
            elif t in self._SPACE:
                self._cur.append(" ")

        def handle_data(self, data: str) -> None:
            if self._skip == 0:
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


def _refuse_large_package(zf: Any, name: str) -> None:
    if sum(i.file_size for i in zf.infolist() if i.filename.lower().endswith((".xml", ".rels"))) > MAX_UNPACKED_BYTES:
        raise ConfigError(f"{name}: unpacked Office XML exceeds {MAX_UNPACKED_BYTES // (1024 * 1024)} MB")


def _part_relations(zf: Any, part: str) -> dict[str, tuple[str, str]]:
    import posixpath
    import xml.etree.ElementTree as ET

    folder, name = posixpath.split(part)
    rels = f"{folder}/_rels/{name}.rels"
    if rels not in zf.namelist():
        return {}
    out: dict[str, tuple[str, str]] = {}
    for rel in ET.fromstring(zf.read(rels)):
        target = rel.attrib.get("Target", "")
        full = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join(folder, target))
        out[rel.attrib.get("Id", "")] = (rel.attrib.get("Type", "").rsplit("/", 1)[-1], full)
    return out


def _listed_parts(zf: Any, index_part: str, item_tag: str) -> list[tuple[str, str]]:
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


def _numbered_parts(zf: Any, pattern: str) -> list[tuple[int, str]]:
    return sorted((int(m.group(1)), n) for n in zf.namelist() if (m := re.match(pattern, n)))


def _extract_pptx(path: str) -> str:
    import xml.etree.ElementTree as ET
    import zipfile

    def part_text(zf: zipfile.ZipFile, name: str) -> str:
        root = ET.fromstring(zf.read(name))
        in_p: set[int] = set()
        texts: list[str] = []
        for el in root.iter():
            if el.tag.endswith("}p"):
                runs = [x for x in el.iter() if x.tag.endswith(("}t", "}br"))]
                in_p.update(map(id, runs))
                texts.append("".join(" " if x.tag.endswith("}br") else x.text or "" for x in runs))
            elif el.tag.endswith("}t") and id(el) not in in_p:
                texts.append(el.text or "")
        return re.sub(r"\s+", " ", " ".join(texts)).strip()

    out: list[str] = []
    with zipfile.ZipFile(path, "r") as zf:
        _refuse_large_package(zf, path)
        slides = list(enumerate((p for _, p in _listed_parts(zf, "ppt/presentation.xml", "sldId")), start=1))
        numbered_notes: dict[int, str] = {}
        if not slides:
            slides = _numbered_parts(zf, r"^ppt/slides/slide(\d+)\.xml$")
            numbered_notes = dict(_numbered_parts(zf, r"^ppt/notesSlides/notesSlide(\d+)\.xml$"))
        names = set(zf.namelist())
        for num, part in slides:
            if body := part_text(zf, part):
                out.append(f"[Slide {num}] {body}")
            note = next((t for k, t in _part_relations(zf, part).values() if k == "notesSlide"), "") or numbered_notes.get(num, "")
            if note in names and (nbody := part_text(zf, note)):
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
        for elem in ET.fromstring(zf.read("word/document.xml")).iter():
            if elem.tag.endswith("}p"):
                chunks: list[str] = []
                for node in elem.iter():
                    if node.tag.endswith("}t") and node.text:
                        chunks.append(node.text)
                    elif node.tag.endswith(("}tab", "}br", "}cr")):
                        chunks.append(" ")
                para = re.sub(r"\s+", " ", "".join(chunks)).strip()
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
            for si in ET.fromstring(zf.read("xl/sharedStrings.xml")).iter():
                if si.tag.endswith("}si"):
                    shared.append(re.sub(r"\s+", " ", "".join(t.text for t in si.iter() if t.tag.endswith("}t") and t.text)).strip())
        sheets = _listed_parts(zf, "xl/workbook.xml", "sheet")
        if not sheets:
            titles = (
                [sh.attrib.get("name", "") for sh in ET.fromstring(zf.read("xl/workbook.xml")).iter() if sh.tag.endswith("}sheet")]
                if "xl/workbook.xml" in names
                else []
            )
            sheets = [(titles[n - 1] if 0 < n <= len(titles) else f"Sheet{n}", p) for n, p in _numbered_parts(zf, r"^xl/worksheets/sheet(\d+)\.xml$")]
        for label, s_file in sheets:
            rows: list[list[str]] = [[]]
            for cell in ET.fromstring(zf.read(s_file)).iter():
                if cell.tag.endswith("}row"):
                    rows.append([])
                elif cell.tag.endswith("}c"):
                    ctype = cell.attrib.get("t", "")
                    if ctype == "inlineStr":
                        if txt := "".join(t.text for t in cell.iter() if t.tag.endswith("}t") and t.text).strip():
                            rows[-1].append(txt)
                    else:
                        v_el = next((ch for ch in cell if ch.tag.endswith("}v") and ch.text), None)
                        if v_el is not None and v_el.text:
                            raw_v = v_el.text.strip()
                            if ctype == "s" and raw_v.isdigit() and int(raw_v) < len(shared):
                                if shared[int(raw_v)]:
                                    rows[-1].append(shared[int(raw_v)])
                            elif raw_v:
                                rows[-1].append(raw_v)
            lines = [" | ".join(r) for r in rows if r]
            if lines:
                out.append(f"[Sheet: {label}] " + "\n".join(lines))
    return "\n".join(out)


def _extract_html(path: str) -> str:
    parser = _make_clean_html_parser()
    parser.feed(Path(path).read_text(encoding="utf-8", errors="replace"))
    return parser.get_text()


def _extract_pdf(path: str) -> str:
    from pypdf import PdfReader  # type: ignore

    out: list[str] = []
    for idx, pg in enumerate(PdfReader(path).pages, start=1):
        if txt := re.sub(r"\s+", " ", (pg.extract_text() or "")).strip():
            out.append(f"[Page {idx}] {txt}")
    return "\n".join(out)


def extract_document_text(path: str | Path, warnings: list[str] | None = None) -> str:
    p = str(path)
    ext = os.path.splitext(p)[1].lower()
    try:
        if ext == ".pptx":
            return _extract_pptx(p)
        if ext == ".docx":
            return _extract_docx(p)
        if ext == ".xlsx":
            return _extract_xlsx(p)
        if ext in (".html", ".htm"):
            return _extract_html(p)
        if ext == ".pdf":
            return _extract_pdf(p)
        if ext in (".md", ".txt"):
            return Path(p).read_text(encoding="utf-8", errors="replace").strip()
    except ImportError:
        if warnings is not None:
            warnings.append(f"{p}: {NO_PYPDF}")
    except Exception as exc:
        if warnings is not None:
            warnings.append(f"{p}: text extraction failed ({type(exc).__name__}: {exc})")
    return ""


def format_shelf_body(
    summary: str,
    *,
    relevance: str = "",
    caveats: str = "",
    citations: str = "",
    language: str = "en",
) -> str:
    is_ja = language.startswith("ja")
    if is_ja:
        return (
            f"# 要約\n\n{summary.strip()}\n\n"
            f"# プロジェクトとの関わり\n\n{relevance.strip() or '- （未記入）'}\n\n"
            f"# 注意・特筆すべき点\n\n{caveats.strip() or '- （未記入）'}\n\n"
            f"# 使った数値・記述と出典\n\n{citations.strip() or '- （未記入）'}"
        )
    return (
        f"# Summary\n\n{summary.strip()}\n\n"
        f"# Project Relevance\n\n{relevance.strip() or '- (none recorded yet)'}\n\n"
        f"# Caveats and Notes\n\n{caveats.strip() or '- (none recorded yet)'}\n\n"
        f"# Numbers and Citations Used\n\n{citations.strip() or '- (none recorded yet)'}"
    )


def ensure_no_shelf_asset_collision(bundle_root: Path, topic_dir: Path, topic_label: str = "") -> None:
    """Reject bookshelf topic paths that traverse or equal an existing item's asset folder."""
    shelf_root = bundle_root / "bookshelf"
    try:
        rel_parts = topic_dir.relative_to(shelf_root).parts
    except ValueError:
        return
    cur = shelf_root
    for part in rel_parts:
        cur = cur / part
        if is_bookshelf_asset_dir(bundle_root, cur) or cur.with_suffix(".md").is_file():
            rel_s = cur.relative_to(bundle_root).as_posix()
            raise ConfigError(
                f"Bookshelf topic {topic_label or '/'.join(rel_parts)!r} collides with existing item asset directory {rel_s!r}"
            )


def add_shelf_item(
    bundle_root: Path,
    *,
    topic: str,
    title: str = "",
    summary: str = "",
    shelf_type: str = "document",
    file_path: str | Path | None = None,
    doi: str = "",
    slug: str = "",
    tags: list[str] | None = None,
    relevance: str = "",
    caveats: str = "",
    citations: str = "",
    external_only: bool = False,
    no_pages: bool = False,
    verified_by: str = "",
    actor: str = "agent/labmemo",
    language: str = "en",
) -> dict[str, Any]:
    """Add a document to bookshelf/<topic>/<slug>.md with optional extracted <slug>/pages.txt."""
    stype = normalize_shelf_type(shelf_type)
    src_file = Path(file_path).expanduser().resolve() if file_path else None
    if src_file is not None and not src_file.is_file():
        raise ConfigError(f"Source document not found: {src_file}")

    item_title = title.strip() or (src_file.stem if src_file else doi.strip())
    if not item_title:
        raise ConfigError("Provide a file path, --doi, or --title for the bookshelf item")

    for val in (item_title, summary, relevance, caveats, citations, doi, *(tags or [])):
        if sec := detect_secret(val):
            raise ConfigError(f"Refused to store potential secret ({sec})")

    base_slug = slugify(slug or item_title, fallback=stype.lower(), max_len=48)
    topic_slug = shelf_topic_slug(topic)
    warnings: list[str] = []
    extracted_text = "" if no_pages else (extract_document_text(src_file, warnings) if src_file else "")
    eff_lang = detect_bundle_language(bundle_root, fallback=language)

    sources: list[dict[str, Any]] = []
    resource = ""
    if doi.strip():
        clean_doi = doi.strip().removeprefix("https://doi.org/").removeprefix("http://doi.org/")
        resource = f"https://doi.org/{clean_doi}"
        sources.append({"id": "doi", "resource": resource, "title": f"DOI {clean_doi}"})

    pages_path: Path | None = None
    copied_path: Path | None = None

    with locked_bundle(bundle_root):
        topic_dir = bundle_root / "bookshelf" / topic_slug
        ensure_safe_bundle_path(topic_dir, bundle_root, label="bookshelf topic")
        ensure_no_shelf_asset_collision(bundle_root, topic_dir, topic_slug)
        raw_topic = (topic or "").strip()
        if raw_topic and topic_slug != raw_topic.lower() and not (topic_dir / "index.md").exists():
            topic_idx = ensure_safe_bundle_path(topic_dir / "index.md", bundle_root, label="bookshelf topic index")
            topic_dir.mkdir(parents=True, exist_ok=True)
            atomic_write(topic_idx, f"# {raw_topic}\n")
        item_slug = base_slug
        i = 2
        while (
            item_slug.lower() in RESERVED_STEMS
            or (topic_dir / f"{item_slug}.md").exists()
            or (topic_dir / item_slug).exists()
        ):
            item_slug = f"{base_slug}-{i}"
            i += 1
        asset_dir = ensure_safe_bundle_path(topic_dir / item_slug, bundle_root, label="bookshelf asset dir")

        if src_file:
            if external_only:
                src_uri = src_file.as_uri()
                if not resource:
                    resource = src_uri
                sources.append({"id": "source", "resource": src_uri, "title": src_file.name})
            else:
                asset_dir.mkdir(parents=True, exist_ok=True)
                copy_name = f"source_{src_file.name}" if src_file.name.lower() == "pages.txt" else src_file.name
                copied_path = ensure_safe_bundle_path(asset_dir / copy_name, bundle_root, label="bookshelf copied file")
                shutil.copyfile(src_file, copied_path)
                if os.name != "nt":
                    with contextlib.suppress(OSError):
                        os.chmod(copied_path, _default_file_mode())
                rel_copy = f"./{item_slug}/{copy_name}"
                if not resource:
                    resource = rel_copy
                sources.append({"id": "file", "resource": rel_copy, "title": src_file.name})

        if extracted_text:
            asset_dir.mkdir(parents=True, exist_ok=True)
            pages_path = ensure_safe_bundle_path(asset_dir / "pages.txt", bundle_root, label="bookshelf extracted text")
            atomic_write(pages_path, extracted_text.rstrip() + "\n")
            sources.append({"id": "pages", "resource": f"./{item_slug}/pages.txt", "title": "Extracted text"})

        eff_summary = summary.strip() or (
            extracted_text[:300].replace("\n", " ").strip() + ("…" if len(extracted_text) > 300 else "")
            if extracted_text
            else item_title
        )
        body = format_shelf_body(eff_summary, relevance=relevance, caveats=caveats, citations=citations, language=eff_lang)
        all_tags = list(dict.fromkeys([stype.lower(), topic_slug, *(tags or [])]))
        md_path = write_concept(
            bundle_root,
            concept_type=stype,
            title=item_title,
            description=summary.strip() or item_title,
            body=body,
            topic=topic_slug,
            slug=item_slug,
            tags=all_tags,
            resource=resource,
            sources=sources,
            actor=actor,
            verified_by=verified_by,
            shelf=True,
            language=eff_lang,
        )
    return {
        "concept_path": str(md_path),
        "pages_path": str(pages_path) if pages_path else None,
        "copied_path": str(copied_path) if copied_path else None,
        "extracted_chars": len(extracted_text),
        "verified": bool(verified_by),
        "warnings": warnings,
    }
