"""Canonical bilingual Markdown, bookshelf, keywords, and scene-rule parsers."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
import re
from typing import Iterable, Iterator

from .config import ProjectSpec, Space, Workspace, expand, is_within
from .shelf import SHELF_META_NAMES, infer_shelf_type
from .text import normalize, short_hash, split_lines

DATE_DIR_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})(?:[_-].*)?$")
H1_RE = re.compile(r"^#\s+(.+?)\s*$")
H2_RE = re.compile(r"^##\s+(.+?)\s*$")
H3_RE = re.compile(r"^###\s+(.+?)\s*$")

# Heading classifiers (language-independent: both EN and JA always recognized)
PURPOSE_HEAD_RE = re.compile(r"^(?:purpose(?:\s+and\s+conclusions?)?|objective|目的(?:と結論)?|概要)\b", re.I)
STATE_HEAD_RE = re.compile(r"^(?:state|status|current\s+state|progress|現状)\b", re.I)
TODO_HEAD_RE = re.compile(r"^(?:open\s+work|to-?dos?|next\s+steps?|future\s+work|今後の作業|課題)\b", re.I)
CONSTR_HEAD_RE = re.compile(r"^(?:constraints?|project\s+constraints?|rules?|本\s*project\s*固有の制約|固有の制約|制約)\b", re.I)
REJECT_HEAD_RE = re.compile(r"^(?:rejected|rejections?|却下)\b", re.I)
MUST_HEAD_RE = re.compile(r"^(?:required|must|必須)\b", re.I)

# Decision line: supports sequential D12 and distributed Git IDs D-20261225-sato-1 (or bullet prefix "- D12 ...")
# A date may be the start of a range ("2026-07-19〜22")
_LINE_DATE = r"(\d{4}-\d{2}-\d{2})(?:\s*[〜～~–—]\s*\d[\d-]*)?"
DECISION_LINE_RE = re.compile(rf"^(?:-\s+)?(D(?:\d+|-\d{{8}}-[A-Za-z0-9_-]+))\s+{_LINE_DATE}\s*(?:[·・:：]\s*|\s+)(.+)$")
REJECT_LINE_RE = re.compile(rf"^(?:-\s+)?[×xX]\s+{_LINE_DATE}\s*(?:[·・:：]\s*|\s+)(.+)$")
# What labmemo 0.1 hashes for the ID of a rejection: the line after its date
REJECT_ID_TEXT_RE = re.compile(r"^(?:- )?× \d{4}-\d{2}-\d{2}\s*(?:·\s*)?(.*)$")
# A heading of the labmemo 0.1 archive: the decisions directly below it were retracted
ARCHIVE_RETRACTED_RE = re.compile(r"^##\s+\d{4}-\d{2}-\d{2}\s+(?:(?i:retracted):|撤回[：:])")
CONSTR_LINE_RE = re.compile(r"^(?:-\s+)?(S\d+)\b[:：.\s]+(.+)$")
# "## 2026-12-25 title", also "## 2026-12-25：title"; group 2 is all text after the date, group 3 the title
LOG_H2_RE = re.compile(r"^##\s+(\d{4}-\d{2}-\d{2})\s*([:：]?\s*(.*?))\s*$")
IND_ATTR_RE = re.compile(r"^[ \t]{2,}[-*]\s+([A-Za-z_\u3040-\u9FFF ]+?)\s*[:：]\s*(.+?)\s*$")
RULE_BULLET_RE = re.compile(r"^\s*[-*]\s*(?:Rule|指示)\s*[:：]\s*(.*?)\s*$", re.I)
ON_BULLET_RE = re.compile(r"^\s*[-*]\s*(?:On|対象)\s*[:：]\s*(.*?)\s*$", re.I)
# The description in a project's first heading: "# mol-prep — Standardized SMILES desalting"
H1_DESCRIPTION_RE = re.compile(r"^.+?(?:\s*[—―]\s*|\s+[–-]{1,2}\s+)(.+)$")
PURPOSE_PLACEHOLDER = "Describe the project objective."

# Legacy inline markers inside a decision line. A relation counts only in a delimited position before the user's words:
# the leading clause ("replaces D1: ..." / "D1 を置き換え：...", also after the title), a whole "·" field, and in
# Japanese a closed noun clause ("...。D1 を置き換え · 「...」", "（D1 を置き換え）"). Running text gives no relation.
TITLE_BRACKET_RE = re.compile(r"^(?:【([^】]+)】|\[((?:[^\[\]]|\[[^\[\]]*\])+)\])\s*[:：]?\s*")
QUOTE_FIELD_RE = re.compile(r"·\s*[\"“「『]")
_DID = r"D(?:\d+|-\d{8}-[A-Za-z0-9_-]+)"
_DIDS = rf"{_DID}(?:[\s,、・/&]+{_DID})*"
_REL_EN = rf"(?P<en>(?i:replaces|corrects))\s+(?P<en_ids>{_DIDS})"
_REL_JA = rf"(?P<ja_ids>{_DIDS})\s*を(?P<ja>置き換え|訂正)"
LEGACY_LEAD_RE = re.compile(rf"(?:{_REL_EN}|{_REL_JA})\s*(?:[:：。]\s*|(?=·)|$)")
LEGACY_CLAUSE_RE = re.compile(rf"·\s*{_REL_EN}\s*(?=·|$)|(?<=[·。（(】])\s*{_REL_JA}\s*(?=[:：。）)·]|$)")
# "D1 の一部", "D1 の (2)", "part of D1": the relation names a part of the decision, which stays in force
PART_OF_RE = re.compile(rf"{_DID}\s*の|一部|(?<![\w-])(?i:part|parts|partly|partial|partially)(?![\w:/-])")
REF_TOKEN_RE = re.compile(rf"(?:[^\s:]+:)?(?:{_DID}|S\d+)")
# A reference whose project name may hold spaces ("My Project:D1"), with or without a remark after it
SPACED_REF_RE = re.compile(rf"(?:[^:()（）]+:)?(?:{_DID}|S\d+)(?=$|[\s(（])")
RESTS_INLINE_RE = re.compile(r"[（(]\s*(?:rests\s+on|depends\s+on|前提)\s*[:：]?\s*([^)）]+)[)）]", re.I)
DETAILS_INLINE_RE = re.compile(
    r"[（(]\s*((?:recorded\s+by|記録者|evidence|根拠|reopen\s+when|見直す条件|再検討条件)\s*[:：][^()（）]+)[)）]",
    re.I,
)
# A status mark opens a field of the decision's own text or closes the line. A held decision is "pending".
_STATUS_MARK = (
    r"(?:\[((?i:retracted|replaced|superseded|corrected|pending|on[ -]hold))"
    r"(?:\s+\d{4}-\d{2}-\d{2}(?:[^\[\]]|\[[^\[\]]*\])*)?\]"
    r"|〔(撤回|保留|置き換え|置換済み|訂正)[^〕]*〕|【(撤回|保留)(?:\s*\d{4}-\d{2}-\d{2}[^】]*)?】)"
)
STATUS_FIELD_RE = re.compile(rf"(?:^|·\s*){_STATUS_MARK}")
STATUS_END_RE = re.compile(rf"{_STATUS_MARK}\s*$")
STATUS_WORDS = {
    "retracted": "retracted",
    "撤回": "retracted",
    "pending": "pending",
    "on hold": "pending",
    "on-hold": "pending",
    "保留": "pending",
}

# Cross-reference extractors with scientific false-positive exclusion (e.g. DFT-D3, D3(BJ), vitamin D3, S1 state)
_REF_NAME = r"[A-Za-z0-9_][A-Za-z0-9_.&-]*"
QUALIFIED_REF_RE = re.compile(rf"(?<![A-Za-z0-9_.&-])(?:({_REF_NAME})/)?({_REF_NAME}):({_DID}|S\d+)\b")
BARE_DEC_REF_RE = re.compile(r"(?<![A-Za-z0-9_.-])(D(?:\d+|-\d{8}-[A-Za-z0-9_-]+))\b(?!\s*\(BJ\))")
CHEM_BEFORE_RE = re.compile(r"(?:DFT-|B3LYP-|PBE0?-|ωB97[A-Za-z0-9-]*-|M06-|vitamin\s+|ビタミン)\s*$", re.I)
CHEM_AFTER_RE = re.compile(r"^\s*(?:\(BJ\)|分散|dispersion|補正|-BJ\b)", re.I)
GRADE_AFTER_RE = re.compile(r"^\s*(?:在籍|進学|修了|課程|学年)")
# "Table S1", "Figures S1 and S2", "補足図S2"
LABEL_BEFORE_RE = re.compile(
    r"(?:\b(?:tables?|tabs?\.|fig(?:ure)?s?\.?|schemes?|charts?|eqs?\.|equations?|movies?|videos?|datasets?|appendix"
    r"|(?:supplementary|supporting)(?:\s+\w+)?)|(?<![発代公])表|(?<![意地])図|スキーム|補足|付録)"
    r"\s*(?:S\d+[A-Za-z]?\s*(?:,|、|・|/|–|〜|and\b|to\b|と|から)\s*)*$",
    re.I,
)
# "cyclin D1", "dopamine D2 receptor", "D1/D2 agonists", "the S1' pocket", "subsite S1"
BIO_BEFORE_RE = re.compile(r"(?:\b(?:cyclins?|dopamine|dopaminergic)|サイクリン|ドー?パミン)\s*$", re.I)
SITE_BEFORE_RE = re.compile(r"(?:\b(?:subsites?|pockets?|sites?)|サブサイト|ポケット|部位)\s*$", re.I)
BIO_AFTER_RE = re.compile(
    r"^['′]?(?:\s*[/,]\s*[DS]\d+['′]?)*\s*(?:(?:receptors?|agonists?|antagonists?|subsites?|pockets?|sites?)\b"
    r"|受容体|作動薬|拮抗薬|サブサイト|ポケット|サイト|部位)",
    re.I,
)
# "S1 state", "S1→S2": electronic states share only the letter S with record IDs
STATE_BEFORE_RE = re.compile(r"(?:\b(?:excited|singlet)(?:\s+state)?|一重項|励起状態|→|->)\s*$", re.I)
STATE_AFTER_RE = re.compile(r"^\s*(?:(?:excited\s+)?state\b|状態|励起|→|->)", re.I)

# Directory names never searched for records; a bookshelf entry of its own (holding SUMMARY.md) may still use one
SKIP_DIRS = frozenset(
    {"synced", "__pycache__", "tracks_snapshot", "cache", "state", "sessions", "inbox", "node_modules", "venv"}
)
SHELF_SKIP_DIRS = SKIP_DIRS | {"pages"}

# Extracted text is indexed in pieces of at most this many characters
PAGE_CHUNK_CHARS = 4000
PAGE_MARK_RE = re.compile(r"^\[(Page \d+|Slide \d+(?: notes)?|Sheet: [^\]]+)\]")
RULE_TEXT_CHARS = 400
# A longer note keeps this much as its body; the text after it is indexed in pieces like page text
NOTE_BODY_CHARS = 12000

DOI_RE = re.compile(r"\b(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)")
ARXIV_RE = re.compile(r"\barxiv\s*[:/]\s*(\d{4}\.\d{4,5}(?:v\d+)?)\b", re.I)


def id_rank(status: str) -> int:
    """Which of two entries with one ID is used: an active one before a held one before any other."""
    return {"active": 2, "pending": 1}.get(status, 0)


@dataclass
class EdgeRow:
    src_id: str
    rel: str  # replaces | corrects | depends | mentions | cites_doi | rule_on
    dst_id: str


@dataclass
class RuleRow:
    rec_id: str
    space: str
    project: str
    rel_path: str
    abs_path: str
    is_dir: bool
    rule_text: str


@dataclass
class NameRow:
    norm_key: str
    kind: str  # project | decision | paper | doi | arxiv | knowledge
    target_id: str
    space: str
    label: str
    path: str


@dataclass
class RecordRow:
    id: str
    space: str
    project: str
    kind: str  # decision | rejection | constraint | status | todo | log | incident | note | knowhow | rule | paper
    status: str  # active | pending | superseded | retracted | candidate | retired
    date: str
    author: str
    title: str
    body: str
    evidence: str = ""
    reopen_when: str = ""
    path: str = ""
    line: int = 1
    end_line: int = 1


@dataclass
class PageRow:
    """A bounded piece of a bookshelf document's extracted text or of a long note."""

    rec_id: str
    label: str  # "Page 12", "Slide 3 notes", "Sheet: assay", the text file's stem, or the heading above the piece
    path: str
    line: int
    body: str


@dataclass
class ParsedFile:
    space: str
    project: str
    role: str
    path: str
    records: list[RecordRow] = field(default_factory=list)
    edges: list[EdgeRow] = field(default_factory=list)
    rules: list[RuleRow] = field(default_factory=list)
    names: list[NameRow] = field(default_factory=list)
    keywords: list[tuple[str, str, str]] = field(default_factory=list)  # (rec_id, kw_norm, kw_raw)
    scenes: list[dict[str, str]] = field(default_factory=list)
    pages: list[PageRow] = field(default_factory=list)
    duplicates: list[tuple[str, int]] = field(default_factory=list)  # (rec_id, line) of entries left out of ``records``
    undecodable: bool = False  # the file is not valid UTF-8
    original: str = ""  # the document outside its folder that a bookshelf entry was made from

    def claim_id(self, seen: dict[str, RecordRow], rid: str, status: str, line: int) -> bool:
        """Whether the entry at ``line`` may use ``rid``. A repeated ID goes to the first entry of the highest
        :func:`id_rank`; the other entry is listed in ``duplicates`` and gives no record, edge or name."""
        prev = seen.get(rid)
        if prev is None:
            return True
        if id_rank(prev.status) >= id_rank(status):
            self.duplicates.append((rid, line))
            return False
        self.duplicates.append((rid, prev.line))
        self.records.remove(prev)
        self.edges = [e for e in self.edges if e.src_id != rid]
        self.names = [n for n in self.names if n.target_id != rid]
        return True


def _read_lines(path: str, pf: ParsedFile | None = None) -> list[str] | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        if pf is not None and "\ufffd" in text:
            with open(path, "rb") as fh:
                fh.read().decode("utf-8")
    except UnicodeDecodeError:
        pf.undecodable = True
    except OSError:
        return None
    return split_lines(text)


def _indent(line: str) -> int:
    line = line.expandtabs(4)
    return len(line) - len(line.lstrip())


def _join_wrapped(parts: list[str]) -> str:
    """One line from the pieces of wrapped text; pieces that meet in Japanese text are joined without a space."""
    out = parts[0]
    for part in parts[1:]:
        cjk = out and part and not out[-1].isascii() and not part[0].isascii()
        out += part if cjk or not out else f" {part}"
    return out


def fenced_lines(lines: list[str]) -> set[int]:
    """Indices of the lines of closed code fences (``` or ~~~), whose headings and labels are text.

    A fence that is never closed counts as plain text."""
    fenced: set[int] = set()
    i = 0
    while i < len(lines):
        end = i
        if m := re.match(r"\s*(`{3,}(?=[^`]*$)|~{3,})", lines[i]):
            closing = re.compile(rf"\s*{m.group(1)[0]}{{{len(m.group(1))},}}\s*")
            end = next((k for k in range(i + 1, len(lines)) if closing.fullmatch(lines[k])), i)
            if end > i:
                fenced.update(range(i, end + 1))
        i = end + 1
    return fenced


def _shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _qualify_id(space: str, project: str, local_id: str) -> str:
    prefix = f"{space}/{project}" if space != "personal" and project else project
    return f"{prefix}:{local_id}" if prefix else local_id


def _nth_id(rid: str, counts: dict[str, int]) -> str:
    """``rid`` for its first use in a file, ``rid~2`` for the second, and so on."""
    n = counts[rid] = counts.get(rid, 0) + 1
    return rid if n == 1 else f"{rid}~{n}"


def _resolve_ref_target(
    raw_ref: str,
    default_space: str,
    default_project: str,
    decisions_project: str = "",
) -> str:
    s = raw_ref.strip()
    if ":" in s:
        lhs, _, rhs = s.partition(":")
        if "/" in lhs:
            return f"{lhs}:{rhs}"
        if default_space != "personal":
            return f"{default_space}/{lhs}:{rhs}"
        return f"{lhs}:{rhs}"
    proj = default_project or decisions_project
    if not proj:
        return s
    return _qualify_id(default_space, proj, s)


def is_chem_or_grade_token(text: str, start: int, end: int) -> bool:
    """Whether ``text[start:end]`` (``D3``, ``S1``) belongs to a scientific name or label, not to a record ID:
    a method or compound (``DFT-D3``), a table or figure, a receptor, cyclin or binding site, an electronic state,
    or a school grade."""
    before, after = text[max(0, start - 40) : start], text[end : end + 40]
    if CHEM_BEFORE_RE.search(before) or CHEM_AFTER_RE.match(after) or GRADE_AFTER_RE.match(after):
        return True
    if LABEL_BEFORE_RE.search(before):
        return True
    if text[start] == "D":
        # Dopamine receptors and cyclins end at D5; a higher number is a decision
        return text[start:end] in ("D1", "D2", "D3", "D4", "D5") and bool(BIO_BEFORE_RE.search(before) or BIO_AFTER_RE.match(after))
    return any(rx.search(before) for rx in (SITE_BEFORE_RE, STATE_BEFORE_RE)) or any(
        rx.match(after) for rx in (BIO_AFTER_RE, STATE_AFTER_RE)
    )


def extract_text_edges(
    src_id: str,
    text: str,
    space: str,
    project: str,
    decisions_project: str = "",
) -> list[EdgeRow]:
    """Extract outgoing record mentions, DOIs, and arXiv citations while filtering chemical/grade tokens."""
    edges: list[EdgeRow] = []
    seen: set[tuple[str, str]] = set()

    def add(rel: str, dst: str) -> None:
        if dst and dst != src_id and (rel, dst) not in seen:
            seen.add((rel, dst))
            edges.append(EdgeRow(src_id, rel, dst))

    for m in QUALIFIED_REF_RE.finditer(text):
        sp_part, pr_part, item_part = m.group(1), m.group(2), m.group(3)
        if pr_part.lower() in ("http", "https", "arxiv", "doi", "file"):
            continue
        target = f"{sp_part}/{pr_part}:{item_part}" if sp_part else _resolve_ref_target(
            f"{pr_part}:{item_part}", space, project, decisions_project
        )
        add("mentions", target)

    proj_for_bare = project or decisions_project
    if proj_for_bare:
        for m in BARE_DEC_REF_RE.finditer(text):
            start, end = m.span(1)
            if start > 0 and text[start - 1] == ":":
                continue
            if is_chem_or_grade_token(text, start, end):
                continue
            add("mentions", _qualify_id(space, proj_for_bare, m.group(1)))

    for m in DOI_RE.finditer(text):
        doi = m.group(1).rstrip(".,;:)]}>\"'")
        add("cites_doi", doi.lower())
    for m in ARXIV_RE.finditer(text):
        add("cites_doi", f"arxiv:{m.group(1).lower()}")
    return edges


def _rel_inside(path: str, root: str) -> str | None:
    """``path`` relative to ``root``, as written or else with links resolved; None when it lies outside."""
    if not root:
        return None
    for p, r in ((path, root), (os.path.realpath(path), os.path.realpath(root))):
        if _is_under(p, r):
            rel = os.path.relpath(p, r).replace(os.sep, "/")
            return "" if rel == "." else rel
    return None


def normalize_rule_target(raw_target: str, project_root: str, space_root: str) -> tuple[str, str, bool]:
    """Return ``(rel_path, abs_path, is_dir)`` for a rule ``On:`` target, preferring project-relative paths."""
    t = raw_target.strip()
    base = project_root or space_root
    abs_p = expand(t, base) if base else expand(t)
    rel_p = _rel_inside(abs_p, project_root)
    if rel_p is None:
        in_space = _rel_inside(abs_p, space_root)
        rel_p = t.replace(os.sep, "/") if in_space is None else in_space or "."
    is_dir = os.path.isdir(abs_p) or raw_target.endswith("/") or rel_p == ""
    return rel_p, os.path.realpath(abs_p), is_dir


def _project_label(title: str, sections: list[tuple[str, int, int, list[str]]]) -> str:
    """What a project is about: the description in its first heading, else the first bullet of its purpose section."""
    if m := H1_DESCRIPTION_RE.match(title):
        return _shorten(m.group(1).strip(), 120)
    for head, _, _, body in sections:
        if PURPOSE_HEAD_RE.match(head):
            for parts in _bullets(body):
                text = _join_wrapped([parts[0].strip()[2:].strip(), *parts[1:]])
                return "" if text == PURPOSE_PLACEHOLDER else _shorten(text, 120)
    return ""


def _bullets(lines: list[str]) -> Iterator[list[str]]:
    """Each bullet line with the stripped lines indented below it: wrapped text and nested bullets.

    A ``Rule:`` or ``On:`` line always starts a bullet of its own."""
    cur: list[str] = []
    depth = 0
    for line in lines:
        labelled = RULE_BULLET_RE.match(line) or ON_BULLET_RE.match(line)
        if cur and line.strip() and _indent(line) > depth and not labelled:
            cur.append(line.strip())
            continue
        if cur:
            yield cur
        cur = [line] if labelled or line.strip().startswith(("- ", "* ")) else []
        depth = _indent(line)
    if cur:
        yield cur


def parse_track_file(space: str, proj: ProjectSpec, path: str, decisions_project: str = "") -> ParsedFile:
    pf = ParsedFile(space=space, project=proj.name, role="track", path=path)
    lines = _read_lines(path, pf)
    if not lines:
        return pf

    title = proj.name
    sections: list[tuple[str, int, int, list[str]]] = []
    cur_head = ""
    cur_start = 1
    cur_lines: list[str] = []

    for idx, line in enumerate(lines, start=1):
        m1 = H1_RE.match(line)
        if m1 and idx <= 3:
            title = m1.group(1).strip()
            continue
        m2 = H2_RE.match(line)
        if m2:
            if cur_head:
                sections.append((cur_head, cur_start, idx - 1, cur_lines))
            cur_head = m2.group(1).strip()
            cur_start = idx
            cur_lines = []
        elif cur_head:
            cur_lines.append(line)
    if cur_head:
        sections.append((cur_head, cur_start, len(lines), cur_lines))

    label = _project_label(title, sections) or proj.name
    for word in (proj.name, *proj.aliases):
        if key := normalize(word):
            pf.names.append(NameRow(key, "project", proj.qualified, space, label, path))

    summary_parts: list[str] = []
    todo_parts: list[tuple[str, int, int, str]] = []
    seen: dict[str, RecordRow] = {}
    c_idx = 0
    for head, s_line, e_line, body in sections:
        text_body = "\n".join(l for l in body if l.strip()).strip()
        if not text_body:
            continue
        if CONSTR_HEAD_RE.match(head):
            # (local ID, text with its deeper-indented continuation lines, first line, last line)
            found: list[tuple[str, list[str], int, int]] = []
            depth = -1
            for lno, bline in enumerate(body, start=s_line + 1):
                stripped = bline.strip()
                if not stripped:
                    continue
                mc = CONSTR_LINE_RE.match(stripped)
                if mc:
                    found.append((mc.group(1), [mc.group(2).strip()], lno, lno))
                elif depth >= 0 and _indent(bline) > depth:
                    cid, parts, first, _ = found[-1]
                    found[-1] = (cid, [*parts, stripped], first, lno)
                    continue
                elif stripped.startswith(("- ", "* ")):
                    c_idx += 1
                    found.append((f"C{c_idx}", [stripped[2:].strip()], lno, lno))
                else:
                    depth = -1
                    continue
                depth = _indent(bline)
            for cid_local, parts, first, last in found:
                rid = _qualify_id(space, proj.name, cid_local)
                if not pf.claim_id(seen, rid, "active", first):
                    continue
                ctext = _join_wrapped(parts)
                seen[rid] = RecordRow(
                    id=rid,
                    space=space,
                    project=proj.name,
                    kind="constraint",
                    status="active",
                    date="",
                    author="",
                    title=f"{proj.name} {cid_local}",
                    body=ctext,
                    path=path,
                    line=first,
                    end_line=last,
                )
                pf.records.append(seen[rid])
                pf.edges.extend(extract_text_edges(rid, ctext, space, proj.name, decisions_project))
        elif TODO_HEAD_RE.match(head):
            todo_parts.append((head, s_line, e_line, text_body))
        elif PURPOSE_HEAD_RE.match(head) or STATE_HEAD_RE.match(head):
            summary_parts.append(f"## {head}\n{text_body}")

    if todo_parts:
        rid = _qualify_id(space, proj.name, "todo")
        single = len(todo_parts) == 1
        joined = "\n\n".join(text if single else f"## {head}\n{text}" for head, _, _, text in todo_parts)
        pf.records.append(
            RecordRow(
                id=rid,
                space=space,
                project=proj.name,
                kind="todo",
                status="active",
                date="",
                author="",
                title=f"{proj.name}: {' / '.join(head for head, _, _, _ in todo_parts)}",
                body=joined,
                path=path,
                line=todo_parts[0][1],
                end_line=todo_parts[-1][2],
            )
        )
        pf.edges.extend(extract_text_edges(rid, joined, space, proj.name, decisions_project))

    if summary_parts:
        rid = _qualify_id(space, proj.name, "status")
        joined = "\n\n".join(summary_parts)
        pf.records.append(
            RecordRow(
                id=rid,
                space=space,
                project=proj.name,
                kind="status",
                status="active",
                date="",
                author="",
                title=title,
                body=joined,
                path=path,
                line=1,
                end_line=len(lines),
            )
        )
        pf.edges.extend(extract_text_edges(rid, joined, space, proj.name, decisions_project))
    return pf


def _split_id_list(raw: str) -> list[str]:
    """The IDs of a comma-separated list. A project name may hold spaces and ``&`` (``My Project:D1``); IDs that only
    spaces, ``&`` or ``・`` separate are read as well, and a remark after an ID is left out."""
    out: list[str] = []
    for item in (x.strip() for x in re.split(r"[,、;；]+", raw)):
        words = [w for w in re.split(r"[・&\s]+", item) if w]
        if words and REF_TOKEN_RE.fullmatch(words[0]):
            out.extend(w for w in words if REF_TOKEN_RE.fullmatch(w))
        elif m := SPACED_REF_RE.match(item):
            out.append(m.group(0))
        elif item:
            out.append(item)
    return out


def _entry_end(lines: list[str], start: int) -> int:
    """The index after the entry that begins at ``lines[start]``: its indented attributes and continuation lines."""
    end = start + 1
    while end < len(lines) and lines[end].strip():
        nxt = lines[end]
        if not IND_ATTR_RE.match(nxt):
            text = nxt.strip()
            if not nxt.startswith(("  ", "\t")) or DECISION_LINE_RE.match(text) or REJECT_LINE_RE.match(text):
                break
            # A list that is indented as a whole has its next bullet at the same depth
            if text.startswith(("- ", "* ")) and _indent(nxt) <= _indent(lines[start]):
                break
        end += 1
    return end


def _with_wrapped_attributes(lines: list[str]) -> list[str]:
    """The lines of an entry, with an attribute that is wrapped over several lines joined into one."""
    out: list[str] = []
    for line in lines:
        if out and IND_ATTR_RE.match(out[-1]) and not IND_ATTR_RE.match(line) and _indent(line) > _indent(out[-1]):
            out[-1] = _join_wrapped([out[-1].rstrip(), line.strip()])
        else:
            out.append(line)
    return out


def _split_relation(raw: str) -> tuple[list[str], list[str]]:
    """``(decisions named whole, decisions named in part)`` of a ``replaces`` / ``corrects`` attribute."""
    whole: list[str] = []
    in_part: list[str] = []
    for item in re.split(r"[,、・;；&]+", raw):
        if PART_OF_RE.search(item):
            in_part.extend(re.findall(rf"(?:[^\s:]+:)?{_DID}", item))
        else:
            whole.extend(_split_id_list(item))
    return whole, in_part


def _own_text(rest: str) -> str:
    """The recorder's part of a decision line, without the quoted user's words."""
    m = QUOTE_FIELD_RE.search(rest)
    return rest[: m.start()] if m else rest


def _take_legacy_relations(own: str) -> tuple[str, list[str], list[str]]:
    """Return ``(text without its leading relation, replaced IDs, corrected IDs)`` of the recorder's text."""
    replaced: list[str] = []
    corrected: list[str] = []

    def add(m: re.Match[str]) -> None:
        word = (m["en"] or m["ja"]).lower()
        (replaced if word in ("replaces", "置き換え") else corrected).extend(re.findall(_DID, m["en_ids"] or m["ja_ids"]))

    while m := LEGACY_LEAD_RE.match(own):
        add(m)
        own = own[m.end() :].lstrip("· ")
    if (mt := TITLE_BRACKET_RE.match(own)) and (m := LEGACY_LEAD_RE.match(own, mt.end())) and m["en"]:
        add(m)
    for m in LEGACY_CLAUSE_RE.finditer(own):
        add(m)
    return own, replaced, corrected


def _mark_after_title(own: str) -> re.Match[str] | None:
    """A status mark directly after the bracketed title ("[Scaffold split] [Pending] ...")."""
    titled = TITLE_BRACKET_RE.match(own)
    return STATUS_FIELD_RE.match(own[titled.end() :]) if titled else None


def entry_status(text: str) -> str:
    """The status a decision line gives itself (``text``: the line after its date): ``active`` without a mark."""
    own, _, _ = _take_legacy_relations(_own_text(text))
    mark = STATUS_END_RE.search(text) or STATUS_FIELD_RE.search(own) or _mark_after_title(own)
    return STATUS_WORDS.get(next(g for g in mark.groups() if g).lower(), "superseded") if mark else "active"


def parse_decisions_file(
    space: str,
    project: str,
    path: str,
    *,
    archived_file: bool = False,
    decisions_project: str = "",
) -> ParsedFile:
    pf = ParsedFile(space=space, project=project, role="decisions_archive" if archived_file else "decisions", path=path)
    lines = _read_lines(path, pf)
    if not lines:
        return pf

    in_rejected = False
    retracted_block = False
    i = 0
    n = len(lines)
    seen: dict[str, RecordRow] = {}
    rej_counts: dict[str, int] = {}

    while i < n:
        line = lines[i]
        m2 = H2_RE.match(line)
        if m2:
            in_rejected = bool(REJECT_HEAD_RE.match(m2.group(1).strip()))
            retracted_block = archived_file and bool(ARCHIVE_RETRACTED_RE.match(line))
            i += 1
            continue

        stripped = line.strip()
        if not stripped and i and lines[i - 1].strip() and not H2_RE.match(lines[i - 1]):
            # The block of a heading ends at the blank line after its entries; entries of 0.2 follow without a heading
            retracted_block = False
        if not stripped or stripped.startswith("<!--"):
            if stripped.startswith("<!--") and "-->" not in stripped:
                while i < n and "-->" not in lines[i]:
                    i += 1
            i += 1
            continue

        # 1. Rejection entry (under ## Rejected / ## 却下 or starting with × YYYY-MM-DD)
        mr = REJECT_LINE_RE.match(stripped)
        if mr or (in_rejected and stripped.startswith(("- ", "* "))):
            start_line = i + 1
            if mr:
                dt, rest = mr.group(1), mr.group(2).strip()
            else:
                dt, rest = "", stripped[2:].strip()
            attrs: dict[str, str] = {}
            j = _entry_end(lines, i)
            parts = [rest]
            for nxt in _with_wrapped_attributes(lines[i + 1 : j]):
                ma = IND_ATTR_RE.match(nxt)
                key = ma.group(1).strip().lower().replace(" ", "_") if ma else ""
                if key in ("by", "記録者", "reopen_when", "再検討条件", "見直す条件"):
                    attrs[key] = ma.group(2).strip()
                else:
                    parts.append(nxt.strip())
            rest = _join_wrapped(parts)
            old = REJECT_ID_TEXT_RE.match(line)
            digest = short_hash(old.group(1) if old else rest, 6)
            rid = _nth_id(_qualify_id(space, project, f"x:{dt}:{digest}" if dt else f"x:{digest}"), rej_counts)
            reopen = attrs.get("reopen_when") or attrs.get("再検討条件") or attrs.get("見直す条件") or ""
            author = attrs.get("by") or attrs.get("記録者") or ""
            title = rest.split("·", 1)[0].strip()[:80]
            pf.records.append(
                RecordRow(
                    id=rid,
                    space=space,
                    project=project,
                    kind="rejection",
                    status="superseded" if archived_file else "active",
                    date=dt,
                    author=author,
                    title=title,
                    body=rest,
                    reopen_when=reopen,
                    path=path,
                    line=start_line,
                    end_line=j,
                )
            )
            pf.edges.extend(extract_text_edges(rid, rest, space, project, decisions_project))
            i = j
            continue

        # 2. Decision entry (v0.2 indented-bullet format AND v0.1 single-line format)
        md = DECISION_LINE_RE.match(stripped)
        if md:
            start_line = i + 1
            local_did, dt, rest = md.group(1), md.group(2), md.group(3).strip()
            rid = _qualify_id(space, project, local_did)

            status = entry_status(rest)
            own = _own_text(rest)
            words = rest[len(own) :]
            own, replaces_targets, corrects_targets = _take_legacy_relations(own)
            # A leading mark is no title
            if lead := STATUS_FIELD_RE.match(own):
                own, more_replaced, more_corrected = _take_legacy_relations(own[lead.end() :].lstrip())
                replaces_targets += more_replaced
                corrects_targets += more_corrected

            depends_targets: list[str] = []
            partial_targets: list[str] = []
            author = ""
            evidence = ""
            reopen_when = ""

            rest = own + words if own else words.lstrip("· ")

            # Parse legacy inline (rests on ...) / （前提：...）
            for m_prem in RESTS_INLINE_RE.finditer(own):
                depends_targets.extend(t for t in _split_id_list(m_prem.group(1)) if SPACED_REF_RE.fullmatch(t))

            # Parse legacy inline (recorded by: ...; evidence: ...; reopen when: ...)
            for m_det in DETAILS_INLINE_RE.finditer(own):
                for chunk in re.split(r"[;；]", m_det.group(1)):
                    k, sep, val = chunk.partition(":")
                    if not sep:
                        k, sep, val = chunk.partition("：")
                    if not sep:
                        continue
                    kl, vclean = k.strip().lower(), val.strip()
                    if kl in ("recorded by", "by", "記録者"):
                        author = vclean
                    elif kl in ("evidence", "根拠"):
                        evidence = vclean
                    elif kl in ("reopen when", "reopen_when", "見直す条件", "再検討条件"):
                        reopen_when = vclean

            # Extract optional bracketed title [Title] or 【題】
            title = ""
            mt = TITLE_BRACKET_RE.match(rest)
            if mt:
                title = (mt.group(1) or mt.group(2) or "").strip()
                mark = _mark_after_title(own)
                body_main = rest[mt.end() + (mark.end() if mark else 0) :].strip()
            else:
                body_main = rest
                title = body_main.split("·", 1)[0].strip()[:80]

            # Parse v0.2 indented attribute bullets (no character restrictions on parentheses or semicolons!)
            j = _entry_end(lines, i)
            extra_lines: list[str] = []
            for nxt in _with_wrapped_attributes(lines[i + 1 : j]):
                ma = IND_ATTR_RE.match(nxt)
                if ma:
                    akey = ma.group(1).strip().lower().replace(" ", "_")
                    aval = ma.group(2).strip()
                    if akey in ("replaces", "置き換え", "corrects", "訂正"):
                        whole, in_part = _split_relation(aval)
                        (replaces_targets if akey in ("replaces", "置き換え") else corrects_targets).extend(whole)
                        if in_part:
                            partial_targets.extend(in_part)
                            extra_lines.append(nxt.strip())
                    elif akey in ("depends", "depends_on", "rests_on", "前提"):
                        depends_targets.extend(_split_id_list(aval))
                    elif akey in ("evidence", "根拠"):
                        evidence = aval
                    elif akey in ("reopen_when", "reopen", "再検討条件", "見直す条件"):
                        reopen_when = aval
                    elif akey in ("by", "author", "recorded_by", "記録者"):
                        author = aval
                    elif akey in ("status", "状態") and aval.lower() in STATUS_WORDS:
                        status = STATUS_WORDS[aval.lower()]
                    elif akey not in ("promoted_from", "昇格元"):
                        # The origin of a promoted decision names a personal record and is no reference
                        extra_lines.append(nxt.strip())
                else:
                    extra_lines.append(nxt.strip())

            i = j
            if archived_file and status in ("active", "pending"):
                status = "retracted" if retracted_block else "superseded"
            if not pf.claim_id(seen, rid, status, start_line):
                continue
            full_body = body_main if not extra_lines else (body_main + "\n" + "\n".join(extra_lines))
            seen[rid] = RecordRow(
                id=rid,
                space=space,
                project=project,
                kind="decision",
                status=status,
                date=dt,
                author=author,
                title=title or local_did,
                body=full_body,
                evidence=evidence,
                reopen_when=reopen_when,
                path=path,
                line=start_line,
                end_line=j,
            )
            pf.records.append(seen[rid])
            pf.names.append(NameRow(normalize(rid), "decision", rid, space, title or local_did, path))
            if project:
                pf.names.append(
                    NameRow(normalize(f"{project}:{local_did}"), "decision", rid, space, title or local_did, path)
                )

            for t in replaces_targets:
                pf.edges.append(EdgeRow(rid, "replaces", _resolve_ref_target(t, space, project, decisions_project)))
            for t in corrects_targets:
                pf.edges.append(EdgeRow(rid, "corrects", _resolve_ref_target(t, space, project, decisions_project)))
            for t in depends_targets:
                pf.edges.append(EdgeRow(rid, "depends", _resolve_ref_target(t, space, project, decisions_project)))
            mentions = extract_text_edges(rid, f"{full_body} {evidence}", space, project, decisions_project)
            for t in partial_targets:
                edge = EdgeRow(rid, "mentions", _resolve_ref_target(t, space, project, decisions_project))
                if edge not in mentions:
                    mentions.append(edge)
            pf.edges.extend(mentions)
            continue

        i += 1
    return pf


def parse_log_file(
    space: str,
    proj: ProjectSpec,
    path: str,
    space_root: str,
    decisions_project: str = "",
) -> ParsedFile:
    pf = ParsedFile(space=space, project=proj.name, role="log", path=path)
    lines = _read_lines(path, pf)
    if not lines:
        return pf

    # An entry ends at the next ``## `` heading outside a code fence, dated or not, as in the monthly rotation
    fenced = fenced_lines(lines)
    heads = [(i, m.group(1).strip()) for i, ln in enumerate(lines) if i not in fenced and (m := H2_RE.match(ln))]
    # As in labmemo 0.1, the ID hashes the heading's text, and repeats are numbered from the bottom of the file:
    # new entries go on top, so an older entry keeps its ID, also in the monthly file
    ids: dict[int, str] = {}
    counts: dict[str, int] = {}
    for start, head in reversed(heads):
        dated = LOG_H2_RE.match(lines[start])
        local = f"log:{dated.group(1)}:{short_hash(dated.group(2), 6)}" if dated else f"log:{short_hash(head, 6)}"
        ids[start] = _nth_id(_qualify_id(space, proj.name, local), counts)

    for (start, head), (end, _) in zip(heads, [*heads[1:], (len(lines), "")]):
        dated = LOG_H2_RE.match(lines[start])
        dt, head_rest = (dated.group(1), dated.group(3)) if dated else ("", head)
        body_lines = lines[start + 1 : end]
        s_line, e_line = start + 1, end
        low_head = head_rest.lower()
        is_inc = low_head.startswith(("incident", "失敗"))
        kind = "incident" if is_inc else "log"
        body_str = "\n".join(l for l in body_lines if l.strip()).strip()
        if not dt and not body_str:
            continue
        rid = ids[start]

        rule_text = ""
        on_targets: list[str] = []
        for first, *below in _bullets([ln for i, ln in enumerate(lines[start + 1 : end], start + 1) if i not in fenced]):
            if mr := RULE_BULLET_RE.match(first):
                rule_text = _join_wrapped([mr.group(1).strip(), *below])
            if mo := ON_BULLET_RE.match(first):
                # Targets stand after a comma or as nested bullets, and may be in Markdown code marks (`Makefile`)
                for part in (mo.group(1), *(re.sub(r"^[-*]\s+", "", x) for x in below)):
                    targets = [x.strip().strip("`").strip() for x in re.split(r"[,、]+", part)]
                    on_targets.extend(x for x in targets if x and x.lower() not in ("none", "なし", "-"))

        pf.records.append(
            RecordRow(
                id=rid,
                space=space,
                project=proj.name,
                kind=kind,
                status="active",
                date=dt,
                author="",
                title=head_rest or dt,
                body=body_str,
                path=path,
                line=s_line,
                end_line=e_line,
            )
        )
        pf.edges.extend(extract_text_edges(rid, f"{head_rest}\n{body_str}", space, proj.name, decisions_project))

        if rule_text and on_targets:
            for raw_t in on_targets:
                rel_p, abs_p, is_dir = normalize_rule_target(raw_t, proj.root, space_root)
                pf.rules.append(
                    RuleRow(
                        rec_id=rid,
                        space=space,
                        project=proj.name,
                        rel_path=rel_p,
                        abs_path=abs_p,
                        is_dir=is_dir,
                        rule_text=rule_text,
                    )
                )
                pf.edges.append(EdgeRow(rid, "rule_on", rel_p or abs_p))
    return pf


def _body_and_rest(lines: list[str], first_line: int) -> tuple[str, list[tuple[str, int, str]]]:
    """A note's text as its body and, beyond ``NOTE_BODY_CHARS``, pieces ``(heading above, line, text)`` of the rest."""
    size = cut = 0
    while cut < len(lines) and size + len(lines[cut]) <= NOTE_BODY_CHARS:
        size += len(lines[cut]) + 1
        cut += 1
    head, tail = lines[:cut], lines[cut:]
    if not tail:
        return "\n".join(lines).strip(), []
    if not "".join(head).strip():
        # One overlong line: the pieces overlap the body so that a word on the boundary stays whole
        head, tail = [tail[0][:NOTE_BODY_CHARS]], [tail[0][NOTE_BODY_CHARS - 50 :], *tail[1:]]
    title = next((ln for ln in reversed(head) if ln.startswith("#")), "").lstrip("#").strip()
    parts: list[tuple[str, int, list[str]]] = [(title, cut, [])]
    for k, line in enumerate(tail, start=cut):
        if re.match(r"#{1,6}\s", line):
            parts.append((line.lstrip("#").strip(), k, []))
        parts[-1][2].append(line)
    rest = [
        (mark or label, first_line + start + lno - 1, text)
        for label, start, part in parts
        for mark, lno, text in split_page_text(part)
    ]
    return "\n".join(head).strip() + "\n…", rest


def parse_dated_note(
    space: str,
    proj: ProjectSpec,
    path: str,
    date_str: str,
    decisions_project: str = "",
) -> ParsedFile:
    pf = ParsedFile(space=space, project=proj.name, role="dated", path=path)
    lines = _read_lines(path, pf)
    if not lines:
        return pf
    rel = os.path.relpath(path, proj.root).replace(os.sep, "/")
    title = rel
    for ln in lines[:10]:
        m1 = H1_RE.match(ln)
        if m1:
            title = m1.group(1).strip()
            break
    body, rest = _body_and_rest(lines, 1)
    if not body:
        return pf
    rid = _qualify_id(space, proj.name, f"note:{short_hash(rel, 8)}")
    pf.pages.extend(PageRow(rid, label, path, lno, text) for label, lno, text in rest)
    pf.records.append(
        RecordRow(
            id=rid,
            space=space,
            project=proj.name,
            kind="note",
            status="active",
            date=date_str,
            author="",
            title=title,
            body=body,
            path=path,
            line=1,
            end_line=len(lines),
        )
    )
    pf.edges.extend(extract_text_edges(rid, "\n".join(lines), space, proj.name, decisions_project))
    return pf


def _parse_front_matter(lines: list[str]) -> tuple[dict[str, str], int]:
    """Parse simple ``---`` YAML-subset front matter (``key: value``), returning ``(meta, body_start_idx)``."""
    if not lines or lines[0].strip() != "---":
        return {}, 0
    meta: dict[str, str] = {}
    for idx in range(1, min(len(lines), 40)):
        if lines[idx].strip() == "---":
            return meta, idx + 1
        k, sep, v = lines[idx].partition(":")
        if sep:
            meta[k.strip().lower()] = v.strip().strip("\"'")
    return {}, 0


def _is_under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _doc_rel(path: str, base_dir: str) -> str:
    """``path`` below ``base_dir``, or the bare file stem of a file outside it."""
    if _is_under(path, base_dir):
        return os.path.relpath(path, base_dir).replace(os.sep, "/")
    return os.path.splitext(os.path.basename(path))[0]


def parse_knowledge_markdown(
    space: str,
    path: str,
    base_dir: str,
    space_root: str,
    *,
    is_rules_file: bool = False,
    decisions_project: str = "",
    projects: dict[str, ProjectSpec] | None = None,
    id_tag: str = "",
) -> ParsedFile:
    pf = ParsedFile(space=space, project="", role="rules" if is_rules_file else "knowledge", path=path)
    lines = _read_lines(path, pf)
    if not lines:
        return pf

    meta, start_idx = _parse_front_matter(lines)
    stem = os.path.splitext(os.path.basename(path))[0]
    rel = _doc_rel(path, base_dir)
    prefix = f"{space}/doc:{rel}{id_tag}" if space != "personal" else f"doc:{rel}{id_tag}"

    # Front-matter standalone note / knowhow / rule file (supports both new notes/*.md and legacy store/*.md)
    if meta and ("kind" in meta or "id" in meta):
        rid = meta.get("id") or prefix
        if space != "personal" and not rid.startswith(f"{space}/"):
            rid = f"{space}/{rid}"
        kind = meta.get("kind") or ("rule" if is_rules_file else "knowhow")
        if kind not in ("knowhow", "rule", "note", "decision", "incident"):
            kind = "knowhow"
        status = meta.get("status") or "active"
        dt = meta.get("date") or meta.get("created") or ""
        author = meta.get("by") or meta.get("author") or ""
        proj = (meta.get("project") or "").removeprefix(f"{space}/")
        body_lines = lines[start_idx:]
        title = meta.get("title") or stem
        text_lines = body_lines
        for idx_bl, bl in enumerate(body_lines[:5]):
            m1 = H1_RE.match(bl)
            if m1:
                title = m1.group(1).strip()
                text_lines = body_lines[idx_bl + 1 :]
                break
        body_text = "\n".join(body_lines).strip()
        pf.records.append(
            RecordRow(
                id=rid,
                space=space,
                project=proj,
                kind=kind,
                status=status,
                date=dt,
                author=author,
                title=title,
                body=body_text,
                path=path,
                line=start_idx + 1,
                end_line=len(lines),
            )
        )
        pf.names.append(NameRow(normalize(title), "knowledge", rid, space, title, path))
        pf.edges.extend(extract_text_edges(rid, body_text, space, proj, decisions_project))
        on_val = meta.get("on") or ""
        if on_val and status == "active":
            # ``on:`` is relative to the vault root; inside the note's project the rule covers the project-relative path
            spec = (projects or {}).get(proj)
            target = expand(on_val, space_root) + ("/" if on_val.endswith("/") else "")
            rel_p, abs_p, is_dir = normalize_rule_target(target, spec.root if spec else "", space_root)
            instruction = _shorten(re.sub(r"\s+", " ", " ".join(text_lines)).strip(), RULE_TEXT_CHARS)
            rule_text = f"{title}: {instruction}" if instruction else title
            pf.rules.append(RuleRow(rid, space, proj, rel_p, abs_p, is_dir, rule_text))
            pf.edges.append(EdgeRow(rid, "rule_on", rel_p or abs_p))
        return pf

    # Standard multi-section Markdown document (knowledge/*, skills/*/SKILL.md, RULES.md, RESEARCH.md)
    doc_title = stem
    if stem.upper() == "SKILL":
        doc_title = os.path.basename(os.path.dirname(path))
    pf.names.append(NameRow(normalize(doc_title), "knowledge", f"{prefix}:lead", space, doc_title, path))

    sections: list[tuple[str, int, int, list[str]]] = []
    cur_h = doc_title
    cur_s = start_idx + 1
    cur_b: list[str] = []
    for idx in range(start_idx, len(lines)):
        ln = lines[idx]
        m1 = H1_RE.match(ln)
        m2 = H2_RE.match(ln)
        if m1 and idx == start_idx:
            cur_h = m1.group(1).strip()
            continue
        if m2:
            if cur_b:
                sections.append((cur_h, cur_s, idx, cur_b))
            cur_h = m2.group(1).strip()
            cur_s = idx + 1
            cur_b = []
        else:
            cur_b.append(ln)
    if cur_b:
        sections.append((cur_h, cur_s, len(lines), cur_b))

    slug_counts: dict[str, int] = {}
    for idx_sec, (head, s_line, e_line, b_lines) in enumerate(sections):
        text_sec, rest = _body_and_rest(b_lines, e_line - len(b_lines) + 1)
        if not text_sec:
            continue
        is_must = bool(MUST_HEAD_RE.match(head)) or is_rules_file
        slug = "lead" if idx_sec == 0 and s_line <= start_idx + 2 else (
            re.sub(r"\W+", "-", head).strip("-")[:32] or f"sec{idx_sec}"
        )
        cnt = slug_counts[slug.lower()] = slug_counts.get(slug.lower(), 0) + 1  # IDs ignore letter case
        rid = f"{prefix}:{slug}" if cnt == 1 else f"{prefix}:{slug}~{cnt}"
        pf.records.append(
            RecordRow(
                id=rid,
                space=space,
                project="",
                kind="rule" if is_must else "knowhow",
                status="active",
                date="",
                author="",
                title=f"{doc_title} — {head}" if head != doc_title else doc_title,
                body=text_sec,
                path=path,
                line=s_line,
                end_line=e_line,
            )
        )
        pf.pages.extend(PageRow(rid, label, path, lno, text) for label, lno, text in rest)
        pf.edges.extend(extract_text_edges(rid, "\n".join(b_lines), space, "", decisions_project))
    return pf


def split_page_text(lines: list[str]) -> Iterator[tuple[str, int, str]]:
    """Split extracted text into ``(page label, first line, text)`` pieces of at most ``PAGE_CHUNK_CHARS`` characters.

    A ``[Page n]`` / ``[Slide n]`` / ``[Sheet: name]`` marker always starts a new piece."""
    label, start, buf, size = "", 1, [], 0
    for lno, line in enumerate(lines, start=1):
        mark = PAGE_MARK_RE.match(line)
        if buf and (mark or size + len(line) > PAGE_CHUNK_CHARS):
            yield label, start, "\n".join(buf)
            buf, size = [], 0
        if mark:
            label = mark.group(1)
        if not buf:
            start = lno
        while len(line) > PAGE_CHUNK_CHARS:
            cut = line.rfind(" ", PAGE_CHUNK_CHARS - 500, PAGE_CHUNK_CHARS)
            yield label, lno, line[:cut] if cut > 0 else line[:PAGE_CHUNK_CHARS]
            # Without a space to cut at, the pieces overlap so that a word on the boundary stays whole in one of them
            line = line[cut + 1 :] if cut > 0 else line[PAGE_CHUNK_CHARS - 50 :]
        if line.strip():
            buf.append(line)
            size += len(line) + 1
    if buf:
        yield label, start, "\n".join(buf)


def page_files(ws: Workspace, sp: Space, meta_path: str) -> list[str]:
    """Extracted text files (``.pages/*.txt``, ``pages/*.txt``) of a bookshelf entry that ``sp`` may index."""
    out: list[str] = []
    for sub in (".pages", "pages"):
        pdir = os.path.join(os.path.dirname(meta_path), sub)
        try:
            names = sorted(fn for fn in os.listdir(pdir) if fn.endswith(".txt"))
        except OSError:
            continue
        for fn in names:
            fp = os.path.join(pdir, fn)
            if os.path.isfile(fp) and ws.may_index(sp, fp) and not ws.is_excluded(fp):
                out.append(fp)
    return out


def parse_paper_abstract(
    space: str,
    path: str,
    shelf_root: str,
    decisions_project: str = "",
    *,
    pages: Iterable[str] = (),
    id_tag: str = "",
) -> ParsedFile:
    pf = ParsedFile(space=space, project="", role="paper", path=path)
    lines = _read_lines(path, pf)
    if not lines:
        return pf
    meta, start_idx = _parse_front_matter(lines)
    paper_dir = os.path.dirname(path)
    slug = os.path.relpath(paper_dir, shelf_root).replace(os.sep, "/")
    shelf_kind = infer_shelf_type(meta, slug)
    rid_local = f"{shelf_kind}:{slug}{id_tag}"
    rid = f"{space}/{rid_local}" if space != "personal" else rid_local
    title = meta.get("title") or os.path.basename(paper_dir)
    body_lines = lines[start_idx:]
    for ln in body_lines[:10]:
        m1 = H1_RE.match(ln)
        if m1:
            title = m1.group(1).strip()
            break
    body = "\n".join(body_lines).strip()
    # Identifiers in the front matter belong to the searchable text
    for key, name in (("doi", "DOI"), ("arxiv", "arXiv")):
        if meta.get(key) and meta[key] not in body:
            body = f"{body}\n{name}: {meta[key]}".strip()
    ext_src = meta.get("source_path") or ""
    if ext_src:
        pf.original = expand(ext_src, paper_dir)
        body = (body + f"\nSource file: {ext_src}").strip()

    for page_path in pages:
        stem = os.path.splitext(os.path.basename(page_path))[0]
        for label, lno, text in split_page_text(_read_lines(page_path) or []):
            pf.pages.append(PageRow(rid, label or stem, page_path, lno, text))

    pf.records.append(
        RecordRow(
            id=rid,
            space=space,
            project="",
            kind=shelf_kind,
            status="active",
            date=meta.get("date") or "",
            author=meta.get("by") or meta.get("author") or "",
            title=title,
            body=body,
            path=path,
            line=start_idx + 1,
            end_line=len(lines),
        )
    )
    pf.names.append(NameRow(normalize(os.path.basename(paper_dir)), shelf_kind, rid, space, title, path))
    for m in DOI_RE.finditer(body):
        doi = m.group(1).rstrip(".,;:)]}>\"'").lower()
        pf.names.append(NameRow(doi, "doi", rid, space, title, path))
    for m in ARXIV_RE.finditer(body):
        aid = m.group(1).lower()
        pf.names.append(NameRow(aid, "arxiv", rid, space, title, path))
        pf.names.append(NameRow(f"arxiv:{aid}", "arxiv", rid, space, title, path))
    pf.edges.extend(extract_text_edges(rid, body, space, "", decisions_project))
    return pf


def parse_catalog_tsv(space: str, path: str) -> ParsedFile:
    """Compatibility parser for ``bookshelf/CATALOG.tsv`` entries without ``ABSTRACT.md``."""
    pf = ParsedFile(space=space, project="", role="catalog", path=path)
    lines = _read_lines(path, pf)
    if not lines:
        return pf
    headers = [h.strip().lower() for h in lines[0].split("\t")]

    def col(*cands: str) -> int:
        for c in cands:
            for idx, h in enumerate(headers):
                if h == c or h.startswith(c):
                    return idx
        return -1

    i_id = col("id", "slug", "key")
    i_title = col("title", "題")
    i_doi = col("doi")
    i_path = col("path", "file")
    shelf_dir = os.path.dirname(path)
    seen: dict[str, RecordRow] = {}

    for lno, row in enumerate(lines[1:], start=2):
        if not row.strip() or row.lstrip().startswith("#"):
            continue
        cols = row.split("\t")
        slug = cols[i_id].strip() if 0 <= i_id < len(cols) else f"row{lno}"
        if not slug:
            continue
        rel_p = cols[i_path].strip() if 0 <= i_path < len(cols) else ""
        abs_target = expand(rel_p, shelf_dir) if rel_p else ""
        # Skip if ABSTRACT.md already exists so we do not create duplicate paper records
        if abs_target:
            cand_dir = abs_target if os.path.isdir(abs_target) else os.path.dirname(abs_target)
            if any(os.path.isfile(os.path.join(cand_dir, mn)) for mn in SHELF_META_NAMES):
                continue
        title = cols[i_title].strip() if 0 <= i_title < len(cols) and cols[i_title].strip() else slug
        doi = cols[i_doi].strip().lower() if 0 <= i_doi < len(cols) else ""
        rid = f"{space}/paper:{slug}" if space != "personal" else f"paper:{slug}"
        if not pf.claim_id(seen, rid, "active", lno):
            continue
        seen[rid] = RecordRow(
            id=rid,
            space=space,
            project="",
            kind="paper",
            status="active",
            date="",
            author="",
            title=title,
            body="\t".join(cols),
            path=path,
            line=lno,
            end_line=lno,
        )
        pf.records.append(seen[rid])
        pf.names.append(NameRow(normalize(slug), "paper", rid, space, title, path))
        if doi:
            pf.names.append(NameRow(doi, "doi", rid, space, title, path))
    return pf


def parse_keywords_tsv(space: str, path: str) -> ParsedFile:
    """Parse ``keywords*.tsv`` (`<record_id>\\t<kw1, kw2, ...>`) for 2-keyword prompt recall."""
    pf = ParsedFile(space=space, project="", role="keywords", path=path)
    lines = _read_lines(path, pf)
    if not lines:
        return pf
    for ln in lines:
        s = ln.strip()
        if not s or s.startswith("#") or "\t" not in s:
            continue
        rid, _, kw_part = s.partition("\t")
        rid = rid.strip()
        if not rid or rid.lower() in ("id", "record"):
            continue
        if space != "personal" and "/" not in rid.split(":", 1)[0]:
            rid = f"{space}/{rid}"
        for kw in re.split(r"[,、]+", kw_part):
            raw_kw = kw.strip()
            norm_kw = normalize(raw_kw)
            if norm_kw:
                pf.keywords.append((rid, norm_kw, raw_kw))
    return pf


def parse_scenes_tsv(space: str, path: str, space_root: str) -> ParsedFile:
    """Parse ``scenes.tsv`` task-rule triggers (`scene | prompt_re | cmd_re | path_globs | scope | source`).

    ``source`` is relative to the table's own directory. A shared vault's table may only name files in that vault."""
    pf = ParsedFile(space=space, project="", role="scenes", path=path)
    lines = _read_lines(path, pf)
    if not lines:
        return pf
    for ln in lines:
        if not ln.strip() or ln.lstrip().startswith("#"):
            continue
        cols = ln.split("\t")
        if len(cols) < 6 or cols[0].strip() in ("場面", "scene", "name"):
            continue
        sname = cols[0].strip()
        prompt_re = cols[1].strip()
        cmd_re = cols[2].strip()
        path_globs = cols[3].strip()
        scope_flt = cols[4].strip()
        raw_src = cols[5].strip()
        src_file, _, sec_name = raw_src.partition("#")
        full_src = expand(src_file, os.path.dirname(os.path.abspath(path)))
        if space != "personal" and not is_within(full_src, space_root):
            continue
        pf.scenes.append(
            {
                "space": space,
                "name": sname,
                "prompt_re": prompt_re,
                "cmd_re": cmd_re,
                "path_globs": path_globs,
                "scope_filter": scope_flt,
                "source_path": full_src,
                "section_name": sec_name.strip(),
            }
        )
    return pf


def knowledge_roots(sp: Space) -> list[str]:
    """Knowledge sources of ``sp``; in a personal vault also the directory `record note` writes to by default."""
    fallback = sp.default_knowledge_dir
    return sp.knowledge if sp.shared or fallback in sp.knowledge else [*sp.knowledge, fallback]


def shelf_roots(sp: Space) -> list[str]:
    """Bookshelves of ``sp``; in a personal vault also the directory `record shelf` writes to by default."""
    fallback = sp.default_bookshelf_dir
    return sp.bookshelves if sp.shared or fallback in sp.bookshelves else [*sp.bookshelves, fallback]


def _doc_base(sp: Space, role: str, path: str) -> str:
    """The configured directory that holds a knowledge or bookshelf file, else the vault root."""
    roots = shelf_roots(sp) if role == "paper" else knowledge_roots(sp)
    base = next((d for d in roots if _is_under(path, d)), sp.root)
    return os.path.dirname(base) if base == path else base


def clashing_id_tags(discovered: Iterable[tuple[Space, ProjectSpec | None, str, str]]) -> dict[tuple[str, str], str]:
    """``{(space, path): tag}`` for documents whose place below their directory equals that of an earlier document.

    The first document in configuration order keeps the plain ID (``doc:README.md``); a later one gets a tag."""
    used: set[tuple[str, str, str]] = set()
    tags: dict[tuple[str, str], str] = {}
    for sp, _, role, path in discovered:
        if role not in ("knowledge", "rules", "paper"):
            continue
        base = _doc_base(sp, role, path)
        is_paper = role == "paper"
        place = _doc_rel(os.path.dirname(path) if is_paper else path, base)
        key = (sp.name, "shelf" if is_paper else "doc", place.lower())  # IDs ignore letter case
        if key in used:
            where = os.path.relpath(path, sp.root) if _is_under(path, sp.root) else path
            tags[(sp.name, path)] = f"~{short_hash(where, 4)}"
        used.add(key)
    return tags


def discover_candidate_files(
    ws: Workspace,
    spaces: Iterable[Space] | None = None,
) -> list[tuple[Space, ProjectSpec | None, str, str]]:
    """Discover authoritative files for ``spaces`` (defaults to ``ws.all_indexed_spaces()``)."""
    found: list[tuple[Space, ProjectSpec | None, str, str]] = []
    seen_paths: set[tuple[str, str]] = set()

    def emit(sp: Space, proj: ProjectSpec | None, role: str, fpath: str) -> None:
        ap = os.path.abspath(fpath)
        if not os.path.isfile(ap):
            return
        rp = os.path.realpath(ap)
        key = (sp.name, rp)
        if key in seen_paths or ws.is_excluded(rp) or not ws.may_index(sp, rp):
            return
        seen_paths.add(key)
        found.append((sp, proj, role, ap))

    target_spaces = list(spaces) if spaces is not None else ws.all_indexed_spaces()
    for sp in target_spaces:
        # 1. Projects
        for proj in sp.projects.values():
            if not os.path.isdir(proj.root) or ws.is_excluded(proj.root):
                continue
            emit(sp, proj, "track", proj.status_path)
            emit(sp, proj, "decisions", os.path.join(proj.root, "DECISIONS.md"))
            emit(sp, proj, "decisions_archive", os.path.join(proj.root, "log", "decisions_replaced.md"))
            emit(sp, proj, "log", os.path.join(proj.root, "LOG.md"))
            log_dir = os.path.join(proj.root, "log")
            if os.path.isdir(log_dir):
                try:
                    for fn in sorted(os.listdir(log_dir)):
                        if re.fullmatch(r"\d{4}-\d{2}\.md", fn):
                            emit(sp, proj, "log", os.path.join(log_dir, fn))
                except OSError:
                    pass
            try:
                with os.scandir(proj.root) as it:
                    entries = sorted(it, key=lambda e: e.name)
            except OSError:
                entries = []
            for ent in entries:
                if ent.name.startswith(".") or not DATE_DIR_RE.match(ent.name):
                    continue
                if not ent.is_dir():
                    continue
                for dated_fn in ("README.md", "REPORT.md", "report.md", "PLAN.md"):
                    emit(sp, proj, "dated", os.path.join(ent.path, dated_fn))

        # 2. Rules & Knowledge Markdown trees (excluding unaccepted inbox proposals & cache dirs)
        for rf in sp.rules_files:
            emit(sp, None, "rules", rf)
        for kp in knowledge_roots(sp):
            if os.path.isfile(kp) and kp.endswith(".md"):
                emit(sp, None, "knowledge", kp)
            elif os.path.isdir(kp):
                for root_d, dirs, files in os.walk(kp):
                    dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS)
                    for fn in sorted(files):
                        if fn.endswith(".md") and fn != "reviews.md":
                            emit(sp, None, "knowledge", os.path.join(root_d, fn))

        # 3. Bookshelves (`SUMMARY.md`, `ABSTRACT.md`, or legacy `CATALOG.tsv`)
        for shelf in shelf_roots(sp):
            if not os.path.isdir(shelf):
                continue
            emit(sp, None, "catalog", os.path.join(shelf, "CATALOG.tsv"))
            for root_d, dirs, files in os.walk(shelf):
                fset = set(files)
                matched_meta = False
                for meta_fn in SHELF_META_NAMES:
                    if meta_fn in fset:
                        emit(sp, None, "paper", os.path.join(root_d, meta_fn))
                        matched_meta = True
                        break
                if matched_meta:
                    dirs[:] = []
                else:
                    dirs[:] = sorted(
                        d
                        for d in dirs
                        if not d.startswith(".")
                        and (
                            d not in SHELF_SKIP_DIRS
                            or any(os.path.isfile(os.path.join(root_d, d, mn)) for mn in SHELF_META_NAMES)
                        )
                    )

        # 4. Keywords & Scenes tables
        for kwf in sp.keyword_files:
            emit(sp, None, "keywords", kwf)
        if not sp.keyword_files and sp.default_knowledge_dir in knowledge_roots(sp):
            emit(sp, None, "keywords", os.path.join(sp.default_knowledge_dir, "keywords.tsv"))
        for scf in sp.scenes_files:
            emit(sp, None, "scenes", scf)

    return found


def parse_discovered_file(
    sp: Space,
    proj: ProjectSpec | None,
    role: str,
    path: str,
    *,
    pages: Iterable[str] = (),
    id_tag: str = "",
) -> ParsedFile:
    """Dispatch a single discovered file to its canonical parser.

    ``pages`` are the entry's text files from :func:`page_files`, ``id_tag`` comes from :func:`clashing_id_tags`."""
    dp = sp.decisions_project
    if role == "track" and proj is not None:
        return parse_track_file(sp.name, proj, path, dp)
    if role == "decisions" and proj is not None:
        return parse_decisions_file(sp.name, proj.name, path, archived_file=False, decisions_project=dp)
    if role == "decisions_archive" and proj is not None:
        return parse_decisions_file(sp.name, proj.name, path, archived_file=True, decisions_project=dp)
    if role == "log" and proj is not None:
        return parse_log_file(sp.name, proj, path, sp.root, dp)
    if role == "dated" and proj is not None:
        rel = os.path.relpath(path, proj.root).replace(os.sep, "/")
        folder = rel.split("/", 1)[0]
        m = DATE_DIR_RE.match(folder)
        dt = f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else ""
        return parse_dated_note(sp.name, proj, path, dt, dp)
    if role in ("knowledge", "rules"):
        return parse_knowledge_markdown(
            sp.name,
            path,
            _doc_base(sp, role, path),
            sp.root,
            is_rules_file=(role == "rules"),
            decisions_project=dp,
            projects=sp.projects,
            id_tag=id_tag,
        )
    if role == "paper":
        return parse_paper_abstract(sp.name, path, _doc_base(sp, role, path), dp, pages=pages, id_tag=id_tag)
    if role == "catalog":
        return parse_catalog_tsv(sp.name, path)
    if role == "keywords":
        return parse_keywords_tsv(sp.name, path)
    if role == "scenes":
        return parse_scenes_tsv(sp.name, path, sp.root)
    return ParsedFile(space=sp.name, project=proj.name if proj else "", role=role, path=path)
