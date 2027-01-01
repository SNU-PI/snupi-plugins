#!/usr/bin/env python3
"""Zero-Scholar local BibTeX hygiene checker & polite arXiv/Crossref batch verifier (M24, ADR-0033).

Pure Python standard library only. Never calls Google Scholar or bypasses CAPTCHAs.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
import xml.etree.ElementTree as ET
from datetime import datetime

try:
    from datetime import UTC
except ImportError:  # Python 3.10
    from datetime import timezone as _tz

    UTC = _tz.utc  # noqa: UP017 (Python 3.10 fallback)
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

DEFAULT_ARXIV_API_URL = "https://export.arxiv.org/api/query"
DEFAULT_CROSSREF_API_URL = "https://api.crossref.org/works"
USER_AGENT = "PaperHub-Author-CLI/1.0 (mailto:paperhub@localhost)"
ARXIV_BATCH_SIZE = 40
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
MAX_BIB_FILE_BYTES = 16 * 1024 * 1024
MAX_HTTP_BYTES = 8 * 1024 * 1024

ARXIV_NEW_RE = re.compile(r"(?:arxiv:\s*)?(\d{4}\.\d{4,5})(?:v\d+)?\b", re.IGNORECASE)
ARXIV_OLD_RE = re.compile(r"(?:arxiv:\s*)?([a-z-]+(?:\.[a-z-]+)?/\d{7})(?:v\d+)?\b", re.IGNORECASE)
DOI_PREFIX_RE = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", re.IGNORECASE)
OPENREVIEW_URL_RE = re.compile(r"https://openreview\.net/forum\?id=[A-Za-z0-9_-]+")
HTTP_URL_RE = re.compile(r"^https?://[^\s<>\"']+$")
NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")

# Fields stripped from `bibtex_clean` so TeX bibliographies stay compact while Hub keeps `source_url`.
STRIP_BIB_FIELDS = frozenset(
    {
        "url",
        "urldate",
        "file",
        "abstract",
        "keywords",
        "bdsk-url-1",
        "bdsk-url-2",
        "timestamp",
        "biburl",
        "bibsource",
    }
)
CLEAN_FIELD_ORDER = (
    "title",
    "author",
    "editor",
    "booktitle",
    "journal",
    "volume",
    "number",
    "pages",
    "year",
    "month",
    "publisher",
    "organization",
    "institution",
    "school",
    "series",
    "edition",
    "doi",
    "eprint",
    "archiveprefix",
    "primaryclass",
    "note",
)

ATOM_NS = {"atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}


class BibCheckError(Exception):
    pass


class _RefuseCrossHostRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old_host = (urlsplit(req.full_url).hostname or "").casefold()
        new_parts = urlsplit(newurl)
        new_host = (new_parts.hostname or "").casefold()
        if new_host != old_host or (new_parts.scheme != "https" and new_host not in LOOPBACK_HOSTS):
            raise BibCheckError(f"Refused redirect to unexpected host: {new_host or newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def validate_endpoint_url(url: str) -> str:
    parsed = urlsplit(url)
    host = (parsed.hostname or "").casefold()
    scheme_ok = parsed.scheme == "https" or (parsed.scheme == "http" and host in LOOPBACK_HOSTS)
    if (
        not scheme_ok
        or not host
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or re.search(r"[\s\\\x00-\x1f]", url)
    ):
        raise BibCheckError(f"Invalid verification endpoint URL: {url}")
    return url.rstrip("/")


def normalize_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def strip_braces(text: str) -> str:
    """Removes BibTeX grouping braces and common TeX whitespace noise for comparison/display."""
    out = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n and text[i + 1] in "{}%&_#$":
            out.append(text[i + 1])
            i += 2
            continue
        if ch in "{}":
            i += 1
            continue
        out.append(ch)
        i += 1
    return normalize_whitespace("".join(out))


def normalize_title(title: str) -> str:
    """Matches Hub `references.ts` (`NFKC`, `.lower()`, Unicode letters & digits only)."""
    plain = unicodedata.normalize("NFKC", strip_braces(title)).lower()
    return " ".join("".join(ch if ch.isalnum() else " " for ch in plain).split())


def normalize_doi(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = DOI_PREFIX_RE.sub("", strip_braces(raw)).strip().rstrip(".")
    if not cleaned or "/" not in cleaned or not cleaned.startswith("10."):
        return None
    if len(cleaned) > 200 or re.search(r"[\s\x00-\x1f]", cleaned):
        return None
    return cleaned.casefold()


def extract_arxiv_id(fields: dict[str, str]) -> str | None:
    """Extracts a version-stripped base arXiv ID from standard BibTeX fields."""
    candidates: list[str] = []
    eprint = strip_braces(fields.get("eprint", ""))
    archive_prefix = strip_braces(fields.get("archiveprefix", "")).casefold()
    eprint_type = strip_braces(fields.get("eprinttype", "")).casefold()
    if eprint and (archive_prefix in ("", "arxiv") and eprint_type in ("", "arxiv")):
        candidates.append(eprint)
    for key in ("arxiv", "journal", "journaltitle", "booktitle", "note", "url", "howpublished", "doi"):
        val = fields.get(key)
        if val and ("arxiv" in val.casefold() or "corr" in val.casefold() or "10.48550" in val.casefold()):
            candidates.append(strip_braces(val))
    for text in candidates:
        m = ARXIV_NEW_RE.search(text)
        if m:
            return m.group(1).casefold()
        m = ARXIV_OLD_RE.search(text)
        if m and "/" in m.group(1):
            head = m.group(1).split("/", 1)[0].casefold()
            if head not in ("http", "https", "abs", "pdf", "doi", "org"):
                return m.group(1).casefold()
    return None


def arxiv_year_from_id(arxiv_id: str | None) -> int | None:
    if not arxiv_id:
        return None
    m = re.match(r"^(\d{2})(\d{2})\.\d{4,5}$", arxiv_id)
    if m:
        yy = int(m.group(1))
        return 2000 + yy if yy <= 90 else 1900 + yy
    m_old = re.match(r"^[a-z-]+(?:\.[a-z-]+)?/(\d{2})(\d{2})\d{3}$", arxiv_id)
    if m_old:
        yy = int(m_old.group(1))
        return 1900 + yy if yy >= 91 else 2000 + yy
    return None


def parse_year(raw: str | None) -> int | None:
    if not raw:
        return None
    m = re.search(r"\b(1[89]\d{2}|20\d{2}|2100)\b", strip_braces(raw))
    if not m:
        return None
    year = int(m.group(1))
    return year if 1800 <= year <= 2100 else None


def split_authors(raw: str | None) -> list[str]:
    if not raw:
        return []
    parts: list[str] = []
    depth = 0
    buf: list[str] = []
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch == "{":
            depth += 1
            buf.append(ch)
            i += 1
        elif ch == "}":
            depth = max(0, depth - 1)
            buf.append(ch)
            i += 1
        elif depth == 0:
            m = re.match(r"\s+and\s+", raw[i:], re.IGNORECASE)
            if m is not None:
                author = strip_braces("".join(buf))
                if author:
                    parts.append(author[:300])
                buf = []
                i += m.end()
                continue
            buf.append(ch)
            i += 1
        else:
            buf.append(ch)
            i += 1
    tail = strip_braces("".join(buf))
    if tail:
        parts.append(tail[:300])
    return parts[:200]


def compute_fingerprint(doi: str | None, arxiv_id: str | None, title: str) -> str:
    if doi:
        return f"doi:{doi.casefold()}"[:300]
    if arxiv_id:
        return f"arxiv:{arxiv_id.casefold()}"[:300]
    norm = normalize_title(title)
    digest = hashlib.sha256(norm.encode("utf-8")).hexdigest()
    return f"title:{digest}"


def _read_value(text: str, pos: int, strings: dict[str, str]) -> tuple[str, int]:
    """Reads one BibTeX field value (supporting `{...}`, `"..."`, bare tokens, and `#` concat)."""
    n = len(text)
    chunks: list[str] = []
    while pos < n:
        while pos < n and text[pos].isspace():
            pos += 1
        if pos >= n:
            break
        ch = text[pos]
        if ch == "{":
            depth = 1
            pos += 1
            start = pos
            while pos < n and depth > 0:
                if text[pos] == "\\" and pos + 1 < n:
                    pos += 2
                    continue
                if text[pos] == "{":
                    depth += 1
                elif text[pos] == "}":
                    depth -= 1
                pos += 1
            end = pos - 1 if depth == 0 else pos
            chunks.append(text[start:end])
        elif ch == '"':
            pos += 1
            start = pos
            depth = 0
            while pos < n:
                if text[pos] == "\\" and pos + 1 < n:
                    pos += 2
                    continue
                if text[pos] == "{":
                    depth += 1
                elif text[pos] == "}":
                    depth = max(0, depth - 1)
                elif text[pos] == '"' and depth == 0:
                    break
                pos += 1
            chunks.append(text[start:pos])
            if pos < n and text[pos] == '"':
                pos += 1
        else:
            start = pos
            while pos < n and text[pos] not in ",})\r\n#":
                pos += 1
            tok = text[start:pos].strip()
            if tok:
                chunks.append(strings.get(tok.casefold(), tok))
        while pos < n and text[pos].isspace():
            pos += 1
        if pos < n and text[pos] == "#":
            pos += 1
            continue
        break
    return normalize_whitespace("".join(chunks)), pos


def parse_bibtex(text: str, *, source_name: str = "<string>") -> list[dict[str, Any]]:
    """Pure-Python BibTeX parser handling nested braces, quotes, @string macros, and comments."""
    entries: list[dict[str, Any]] = []
    strings: dict[str, str] = {}
    n = len(text)
    pos = 0
    while pos < n:
        at = text.find("@", pos)
        if at == -1:
            break
        line = text.count("\n", 0, at) + 1
        pos = at + 1
        while pos < n and text[pos].isspace():
            pos += 1
        type_start = pos
        while pos < n and (text[pos].isalnum() or text[pos] in "_-"):
            pos += 1
        entry_type = text[type_start:pos].strip().casefold()
        while pos < n and text[pos].isspace():
            pos += 1
        if not entry_type or pos >= n or text[pos] not in "{(":
            continue
        open_ch = text[pos]
        close_ch = "}" if open_ch == "{" else ")"
        pos += 1

        if entry_type in ("comment", "preamble"):
            depth = 1
            while pos < n and depth > 0:
                if text[pos] == open_ch:
                    depth += 1
                elif text[pos] == close_ch:
                    depth -= 1
                pos += 1
            continue

        if entry_type == "string":
            while pos < n and text[pos].isspace():
                pos += 1
            k_start = pos
            while pos < n and text[pos] not in f"={close_ch}\r\n":
                pos += 1
            key = text[k_start:pos].strip().casefold()
            if pos < n and text[pos] == "=":
                pos += 1
                val, pos = _read_value(text, pos, strings)
                if key:
                    strings[key] = val
            while pos < n and text[pos] != close_ch:
                pos += 1
            if pos < n:
                pos += 1
            continue

        while pos < n and text[pos].isspace():
            pos += 1
        key_start = pos
        while pos < n and text[pos] not in f",{close_ch}\r\n":
            pos += 1
        cite_key = text[key_start:pos].strip()
        if pos < n and text[pos] == ",":
            pos += 1

        fields: dict[str, str] = {}
        while pos < n:
            while pos < n and (text[pos].isspace() or text[pos] == ","):
                pos += 1
            if pos >= n or text[pos] == close_ch:
                if pos < n:
                    pos += 1
                break
            f_start = pos
            while pos < n and text[pos] not in f"={close_ch},\r\n":
                pos += 1
            fname = text[f_start:pos].strip().casefold()
            while pos < n and text[pos].isspace():
                pos += 1
            if pos >= n or text[pos] != "=":
                if pos < n and text[pos] == close_ch:
                    pos += 1
                    break
                pos += 1
                continue
            pos += 1
            fval, pos = _read_value(text, pos, strings)
            if fname:
                fields[fname] = fval

        if cite_key:
            entries.append(
                {
                    "entry_type": entry_type[:32],
                    "cite_key": cite_key[:120],
                    "fields": fields,
                    "line": line,
                    "file": source_name,
                }
            )
    return entries


def is_arxiv_only_preprint(entry: dict[str, Any], arxiv_id: str | None) -> bool:
    if not arxiv_id:
        return False
    etype = entry["entry_type"]
    fields = entry["fields"]
    booktitle = strip_braces(fields.get("booktitle", ""))
    journal = strip_braces(fields.get("journal", "") or fields.get("journaltitle", ""))
    if etype in ("inproceedings", "proceedings", "incollection", "book") and booktitle:
        return False
    return not (journal and not re.search(r"\b(?:arxiv|corr|preprint)\b", journal, re.IGNORECASE))


def _extract_openreview_url(fields: dict[str, str]) -> str | None:
    for key in ("url", "howpublished", "note"):
        val = fields.get(key, "")
        m = OPENREVIEW_URL_RE.search(val)
        if m:
            return m.group(0)
    return None


def _extract_explicit_url(fields: dict[str, str]) -> str | None:
    raw = strip_braces(fields.get("url", ""))
    if raw and HTTP_URL_RE.fullmatch(raw) and len(raw) <= 1000:
        return raw
    return None


def format_bibtex_clean(
    entry_type: str,
    cite_key: str,
    fields: dict[str, str],
) -> str:
    """Renders a clean BibTeX entry without forced `url` bloat."""
    cleaned: dict[str, str] = {}
    for k, v in fields.items():
        kl = k.casefold()
        if kl in STRIP_BIB_FIELDS:
            continue
        val = normalize_whitespace(v)
        if val:
            cleaned[kl] = val
    ordered_keys = [k for k in CLEAN_FIELD_ORDER if k in cleaned] + sorted(
        k for k in cleaned if k not in CLEAN_FIELD_ORDER
    )
    lines = [f"@{entry_type}{{{cite_key},"]
    for idx, k in enumerate(ordered_keys):
        comma = "," if idx < len(ordered_keys) - 1 else ""
        lines.append(f"  {k} = {{{cleaned[k]}}}{comma}")
    lines.append("}")
    rendered = "\n".join(lines)
    return rendered[:8000]


def analyze_entries_offline(
    entries: list[dict[str, Any]],
    *,
    current_year: int | None = None,
) -> dict[str, Any]:
    """Zero-cost offline analysis: duplicates, missing fields, missing journals, stale arXiv preprints."""
    year_now = current_year if current_year is not None else datetime.now(UTC).year
    issues: list[dict[str, Any]] = []

    by_cite_key: dict[str, list[dict[str, Any]]] = {}
    by_doi: dict[str, list[str]] = {}
    by_arxiv: dict[str, list[str]] = {}
    by_title: dict[str, list[str]] = {}

    enriched: list[dict[str, Any]] = []

    for entry in entries:
        key = entry["cite_key"]
        etype = entry["entry_type"]
        fields = entry["fields"]
        title_raw = fields.get("title", "")
        title_plain = strip_braces(title_raw)
        norm_title = normalize_title(title_raw)
        doi = normalize_doi(fields.get("doi"))
        arxiv_id = extract_arxiv_id(fields)
        year = parse_year(fields.get("year")) or arxiv_year_from_id(arxiv_id)
        authors = split_authors(fields.get("author") or fields.get("editor"))
        venue_raw = fields.get("booktitle") or fields.get("journal") or fields.get("journaltitle")
        venue = strip_braces(venue_raw)[:300] if venue_raw else None
        openreview_url = _extract_openreview_url(fields)
        explicit_url = _extract_explicit_url(fields)

        by_cite_key.setdefault(key, []).append(entry)
        if doi:
            by_doi.setdefault(doi, []).append(key)
        if arxiv_id:
            by_arxiv.setdefault(arxiv_id, []).append(key)
        if len(norm_title) >= 20:
            by_title.setdefault(norm_title, []).append(key)

        missing: list[str] = []
        has_author = bool(fields.get("author") or (etype in ("book", "proceedings") and fields.get("editor")))
        if not has_author:
            missing.append("author")
        if not title_plain:
            missing.append("title")
        if not parse_year(fields.get("year")):
            missing.append("year")
        if missing:
            issues.append(
                {
                    "kind": "missing_field",
                    "severity": "major" if "title" in missing or "author" in missing else "minor",
                    "cite_key": key,
                    "fields": missing,
                    "file": entry["file"],
                    "line": entry["line"],
                }
            )

        if (
            etype == "article"
            and not (fields.get("journal") or fields.get("journaltitle"))
            and not fields.get("eprint")
        ):
            issues.append(
                {
                    "kind": "missing_journal",
                    "severity": "minor",
                    "cite_key": key,
                    "file": entry["file"],
                    "line": entry["line"],
                }
            )

        preprint = is_arxiv_only_preprint(entry, arxiv_id)
        if preprint and year is not None and year <= year_now - 2:
            issues.append(
                {
                    "kind": "stale_arxiv",
                    "severity": "question",
                    "cite_key": key,
                    "arxiv_id": arxiv_id,
                    "year": year,
                    "file": entry["file"],
                    "line": entry["line"],
                }
            )

        source_url = None
        verification_source = "author-verified"
        if doi:
            source_url = f"https://doi.org/{doi}"
        elif openreview_url:
            source_url = openreview_url
            verification_source = "openreview"
        elif arxiv_id:
            source_url = f"https://arxiv.org/abs/{arxiv_id}"
        elif explicit_url:
            source_url = explicit_url

        enriched.append(
            {
                "cite_key": key,
                "entry_type": etype,
                "title": (title_plain or key)[:600],
                "authors": authors,
                "venue": venue or None,
                "year": year,
                "doi": doi,
                "arxiv_id": arxiv_id,
                "openreview_url": openreview_url,
                "source_url": source_url,
                "bibtex_clean": format_bibtex_clean(etype, key, fields),
                "verification_source": verification_source,
                "fingerprint": compute_fingerprint(doi, arxiv_id, title_plain or key),
                "is_arxiv_preprint": preprint,
                "raw_fields": fields,
                "file": entry["file"],
                "line": entry["line"],
                "venue_upgrade": None,
                "online_verified": False,
            }
        )

    for key, dup_entries in sorted(by_cite_key.items()):
        if len(dup_entries) > 1:
            issues.append(
                {
                    "kind": "duplicate",
                    "reason": "cite_key",
                    "severity": "major",
                    "keys": [key] * len(dup_entries),
                    "value": key,
                }
            )

    seen_dup_sets: set[tuple[str, ...]] = set()
    for reason, group in (("doi", by_doi), ("arxiv", by_arxiv), ("title", by_title)):
        for val, keys in sorted(group.items()):
            uniq = sorted(set(keys))
            if len(uniq) > 1:
                sig = tuple(uniq)
                if sig in seen_dup_sets:
                    continue
                seen_dup_sets.add(sig)
                issues.append(
                    {
                        "kind": "duplicate",
                        "reason": reason,
                        "severity": "minor",
                        "keys": uniq,
                        "value": val,
                    }
                )

    return {
        "entry_count": len(enriched),
        "issue_count": len(issues),
        "issues": issues,
        "entries": enriched,
    }


def _http_get_bytes(url: str, *, accept: str, timeout: float = 20.0) -> bytes:
    host = (urlsplit(url).hostname or "").casefold()
    proxy_handler = ProxyHandler({}) if host in LOOPBACK_HOSTS else ProxyHandler()
    opener = build_opener(proxy_handler, _RefuseCrossHostRedirect())
    req = Request(  # noqa: S310 (validated https or loopback endpoint)
        url,
        headers={"User-Agent": USER_AGENT, "Accept": accept},
        method="GET",
    )
    with opener.open(req, timeout=timeout) as resp:
        data = resp.read(MAX_HTTP_BYTES + 1)
        if len(data) > MAX_HTTP_BYTES:
            raise BibCheckError("Remote verification response exceeded size limit.")
        return data


def fetch_arxiv_batch(
    arxiv_ids: list[str],
    *,
    arxiv_api_url: str = DEFAULT_ARXIV_API_URL,
    timeout: float = 20.0,
) -> dict[str, dict[str, Any]]:
    """Resolves arXiv IDs in polite batches (<= 40 IDs per HTTP GET)."""
    base = validate_endpoint_url(arxiv_api_url)
    out: dict[str, dict[str, Any]] = {}
    unique_ids = sorted(set(arxiv_ids))
    for i in range(0, len(unique_ids), ARXIV_BATCH_SIZE):
        batch = unique_ids[i : i + ARXIV_BATCH_SIZE]
        qs = urlencode({"id_list": ",".join(batch), "max_results": str(len(batch))})
        raw = _http_get_bytes(f"{base}?{qs}", accept="application/atom+xml, application/xml", timeout=timeout)
        try:
            root = ET.fromstring(raw)  # noqa: S314 (stdlib ET does not expand external entities)
        except ET.ParseError as exc:
            raise BibCheckError(f"Failed to parse arXiv XML response: {exc}") from None
        for entry_el in root.findall("atom:entry", ATOM_NS):
            id_text = (entry_el.findtext("atom:id", default="", namespaces=ATOM_NS) or "").strip()
            m = ARXIV_NEW_RE.search(id_text) or ARXIV_OLD_RE.search(id_text)
            if not m:
                continue
            aid = m.group(1).casefold()
            title = normalize_whitespace(entry_el.findtext("atom:title", default="", namespaces=ATOM_NS) or "")
            authors = [
                normalize_whitespace(a.findtext("atom:name", default="", namespaces=ATOM_NS) or "")
                for a in entry_el.findall("atom:author", ATOM_NS)
            ]
            authors = [a[:300] for a in authors if a][:200]
            published = (entry_el.findtext("atom:published", default="", namespaces=ATOM_NS) or "").strip()
            year = parse_year(published) or arxiv_year_from_id(aid)
            doi = normalize_doi(entry_el.findtext("arxiv:doi", default="", namespaces=ATOM_NS))
            journal_ref = normalize_whitespace(
                entry_el.findtext("arxiv:journal_ref", default="", namespaces=ATOM_NS) or ""
            )
            out[aid] = {
                "arxiv_id": aid,
                "title": title[:600] if title else None,
                "authors": authors,
                "year": year,
                "doi": doi,
                "journal_ref": journal_ref[:300] if journal_ref else None,
                "source_url": f"https://doi.org/{doi}" if doi else f"https://arxiv.org/abs/{aid}",
            }
    return out


def fetch_crossref_work(
    doi: str,
    *,
    crossref_api_url: str = DEFAULT_CROSSREF_API_URL,
    timeout: float = 20.0,
) -> dict[str, Any] | None:
    """Resolves a single DOI politely via Crossref REST API (no Google Scholar)."""
    base = validate_endpoint_url(crossref_api_url)
    norm_doi = normalize_doi(doi)
    if not norm_doi:
        return None
    url = f"{base}/{quote(norm_doi, safe='')}"
    try:
        raw = _http_get_bytes(url, accept="application/json", timeout=timeout)
    except HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    doc = json.loads(raw.decode("utf-8"))
    msg = doc.get("message") if isinstance(doc, dict) else None
    if not isinstance(msg, dict):
        return None
    titles = msg.get("title")
    title = (
        normalize_whitespace(titles[0]) if isinstance(titles, list) and titles and isinstance(titles[0], str) else None
    )
    containers = msg.get("container-title")
    venue = (
        normalize_whitespace(containers[0])
        if isinstance(containers, list) and containers and isinstance(containers[0], str)
        else None
    )
    authors: list[str] = []
    for a in msg.get("author") or []:
        if not isinstance(a, dict):
            continue
        given = normalize_whitespace(str(a.get("given") or ""))
        family = normalize_whitespace(str(a.get("family") or ""))
        name = f"{given} {family}".strip() if (given or family) else normalize_whitespace(str(a.get("name") or ""))
        if name:
            authors.append(name[:300])
    year = None
    for date_key in ("published-print", "published-online", "issued", "created"):
        part = msg.get(date_key)
        if isinstance(part, dict):
            dp = part.get("date-parts")
            if isinstance(dp, list) and dp and isinstance(dp[0], list) and dp[0] and isinstance(dp[0][0], int):
                y = dp[0][0]
                if 1800 <= y <= 2100:
                    year = y
                    break
    cr_type = str(msg.get("type") or "").casefold()
    if cr_type == "proceedings-article":
        entry_type = "inproceedings"
    elif cr_type == "journal-article":
        entry_type = "article"
    elif cr_type in ("book", "monograph"):
        entry_type = "book"
    elif cr_type == "book-chapter":
        entry_type = "incollection"
    else:
        entry_type = "misc"
    canonical_doi = normalize_doi(str(msg.get("DOI") or norm_doi)) or norm_doi
    return {
        "doi": canonical_doi,
        "title": title[:600] if title else None,
        "authors": authors[:200],
        "venue": venue[:300] if venue else None,
        "year": year,
        "entry_type": entry_type,
        "source_url": f"https://doi.org/{canonical_doi}",
    }


def verify_entries_online(
    analysis: dict[str, Any],
    *,
    arxiv_api_url: str = DEFAULT_ARXIV_API_URL,
    crossref_api_url: str = DEFAULT_CROSSREF_API_URL,
    timeout: float = 20.0,
) -> dict[str, Any]:
    """Enriches offline analysis via batched arXiv API + polite Crossref DOI lookups."""
    entries = analysis["entries"]
    errors: list[dict[str, str]] = []

    arxiv_ids = sorted({e["arxiv_id"] for e in entries if e.get("arxiv_id")})
    arxiv_map: dict[str, dict[str, Any]] = {}
    if arxiv_ids:
        try:
            arxiv_map = fetch_arxiv_batch(arxiv_ids, arxiv_api_url=arxiv_api_url, timeout=timeout)
        except (BibCheckError, HTTPError, URLError, OSError, ValueError) as exc:
            errors.append({"source": "arxiv", "error": str(exc)[:300]})

    # Collect DOIs from both the .bib entries and any published DOIs discovered via arXiv metadata.
    dois_to_check: set[str] = set()
    for e in entries:
        if e.get("doi"):
            dois_to_check.add(e["doi"])
        aid = e.get("arxiv_id")
        if aid and aid in arxiv_map and arxiv_map[aid].get("doi"):
            dois_to_check.add(arxiv_map[aid]["doi"])

    crossref_map: dict[str, dict[str, Any]] = {}
    for doi in sorted(dois_to_check):
        try:
            work = fetch_crossref_work(doi, crossref_api_url=crossref_api_url, timeout=timeout)
            if work:
                crossref_map[doi] = work
        except (BibCheckError, HTTPError, URLError, OSError, ValueError) as exc:
            errors.append({"source": "crossref", "doi": doi, "error": str(exc)[:300]})

    upgrades: list[dict[str, Any]] = []
    verified_count = 0

    for e in entries:
        aid = e.get("arxiv_id")
        ax = arxiv_map.get(aid) if aid else None
        effective_doi = e.get("doi") or (ax.get("doi") if ax else None)
        cr = crossref_map.get(effective_doi) if effective_doi else None

        fields = dict(e["raw_fields"])
        if cr:
            if cr.get("title"):
                e["title"] = cr["title"]
                fields["title"] = cr["title"]
            if cr.get("authors"):
                e["authors"] = cr["authors"]
                fields["author"] = " and ".join(cr["authors"])
            if cr.get("venue"):
                e["venue"] = cr["venue"]
                if cr["entry_type"] == "inproceedings":
                    fields["booktitle"] = cr["venue"]
                    fields.pop("journal", None)
                else:
                    fields["journal"] = cr["venue"]
            if cr.get("year"):
                e["year"] = cr["year"]
                fields["year"] = str(cr["year"])
            e["entry_type"] = cr["entry_type"]
            e["doi"] = cr["doi"]
            fields["doi"] = cr["doi"]
            e["source_url"] = cr["source_url"]
            e["verification_source"] = "crossref"
            e["online_verified"] = True
            verified_count += 1
            if e["is_arxiv_preprint"] and cr.get("venue"):
                upgrade = {
                    "cite_key": e["cite_key"],
                    "arxiv_id": aid,
                    "doi": cr["doi"],
                    "venue": cr["venue"],
                    "year": cr.get("year"),
                    "source_url": cr["source_url"],
                }
                e["venue_upgrade"] = upgrade
                upgrades.append(upgrade)
        elif ax:
            if ax.get("title"):
                e["title"] = ax["title"]
                fields["title"] = ax["title"]
            if ax.get("authors"):
                e["authors"] = ax["authors"]
                fields["author"] = " and ".join(ax["authors"])
            if ax.get("year"):
                e["year"] = ax["year"]
                fields["year"] = str(ax["year"])
            if ax.get("doi"):
                e["doi"] = ax["doi"]
                fields["doi"] = ax["doi"]
            if ax.get("journal_ref"):
                e["venue"] = ax["journal_ref"]
                fields["journal"] = ax["journal_ref"]
                if e["is_arxiv_preprint"]:
                    upgrade = {
                        "cite_key": e["cite_key"],
                        "arxiv_id": aid,
                        "doi": ax.get("doi"),
                        "venue": ax["journal_ref"],
                        "year": ax.get("year"),
                        "source_url": ax["source_url"],
                    }
                    e["venue_upgrade"] = upgrade
                    upgrades.append(upgrade)
            e["source_url"] = ax["source_url"]
            e["verification_source"] = "arxiv"
            e["online_verified"] = True
            verified_count += 1
        elif e.get("openreview_url"):
            e["source_url"] = e["openreview_url"]
            e["verification_source"] = "openreview"

        e["fingerprint"] = compute_fingerprint(e.get("doi"), e.get("arxiv_id"), e["title"])
        e["bibtex_clean"] = format_bibtex_clean(e["entry_type"], e["cite_key"], fields)

    analysis["online"] = {
        "enabled": True,
        "arxiv_queried": len(arxiv_ids),
        "arxiv_resolved": len(arxiv_map),
        "crossref_queried": len(dois_to_check),
        "crossref_resolved": len(crossref_map),
        "verified_entries": verified_count,
        "venue_upgrades": upgrades,
        "errors": errors,
    }
    return analysis


def build_verified_upload_items(
    entries: list[dict[str, Any]],
    *,
    paper: str | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Builds strict `verifiedBibUpsertBatchSchema` item payloads; skips entries without valid http(s) `source_url`."""
    items: list[dict[str, Any]] = []
    skipped = 0
    seen_fp: set[str] = set()
    for e in entries:
        src = e.get("source_url")
        if not isinstance(src, str) or not HTTP_URL_RE.fullmatch(src) or len(src) > 1000:
            skipped += 1
            continue
        fp = e.get("fingerprint")
        if not isinstance(fp, str) or not re.match(r"^(?:doi|arxiv|title):.+", fp) or not (6 <= len(fp) <= 300):
            skipped += 1
            continue
        if fp in seen_fp:
            continue
        seen_fp.add(fp)
        item: dict[str, Any] = {
            "fingerprint": fp,
            "cite_key": str(e["cite_key"]).strip()[:120],
            "entry_type": str(e["entry_type"]).strip()[:32] or "misc",
            "title": str(e["title"]).strip()[:600],
            "authors": [str(a).strip()[:300] for a in (e.get("authors") or []) if str(a).strip()][:200],
            "venue": (str(e["venue"]).strip()[:300] or None) if e.get("venue") else None,
            "year": e["year"] if isinstance(e.get("year"), int) and 1800 <= e["year"] <= 2100 else None,
            "doi": (str(e["doi"]).strip()[:200] or None) if e.get("doi") else None,
            "arxiv_id": (str(e["arxiv_id"]).strip()[:64] or None) if e.get("arxiv_id") else None,
            "source_url": src,
            "bibtex_clean": str(e["bibtex_clean"])[:8000],
            "verification_source": e["verification_source"]
            if e.get("verification_source") in ("crossref", "arxiv", "openreview", "author-verified")
            else "author-verified",
        }
        if paper is not None:
            item["paper_cite_key"] = item["cite_key"]
        items.append(item)
    return items, skipped


def discover_bib_files(path: Path | None) -> list[Path]:
    """Finds `.bib` files safely from a file path, directory, or cwd (never following symlinks)."""
    target = path if path is not None else Path()
    if target.is_symlink():
        raise BibCheckError(f"Symlink path is not allowed: {target}")
    if target.is_file():
        return [target]
    if not target.is_dir():
        raise BibCheckError(f"BibTeX path not found: {target}")
    found: list[Path] = []
    for candidate in sorted(target.rglob("*.bib")):
        if ".git" in candidate.parts or "node_modules" in candidate.parts:
            continue
        if candidate.is_symlink() or any(
            p.is_symlink() for p in candidate.parents if p != target and target in p.parents
        ):
            continue
        if candidate.is_file():
            found.append(candidate)
    if not found:
        raise BibCheckError(f"No .bib files found under: {target}")
    return found


def format_report_text(report: dict[str, Any]) -> str:
    lines = [
        f"bib-check: {report['entry_count']} entries, {report['issue_count']} issue(s)",
    ]
    for issue in report["issues"]:
        kind = issue["kind"]
        if kind == "duplicate":
            keys = ", ".join(issue["keys"])
            lines.append(f"  [duplicate/{issue['reason']}] {keys}")
        elif kind == "missing_field":
            fields = ", ".join(issue["fields"])
            lines.append(f"  [missing_field] {issue['cite_key']} ({issue['file']}:{issue['line']}): missing {fields}")
        elif kind == "missing_journal":
            loc = f"{issue['file']}:{issue['line']}"
            lines.append(f"  [missing_journal] {issue['cite_key']} ({loc}): @article missing journal")
        elif kind == "stale_arxiv":
            lines.append(
                f"  [stale_arxiv] {issue['cite_key']} "
                f"(arXiv:{issue['arxiv_id']}, {issue['year']}): check for published venue"
            )
    online = report.get("online")
    if isinstance(online, dict) and online.get("enabled"):
        lines.append(
            f"  [online] arxiv {online['arxiv_resolved']}/{online['arxiv_queried']}, "
            f"crossref {online['crossref_resolved']}/{online['crossref_queried']}, "
            f"verified {online['verified_entries']}, upgrades {len(online['venue_upgrades'])}"
        )
        for up in online["venue_upgrades"]:
            lines.append(
                f"  [upgrade] {up['cite_key']} -> {up['venue']} ({up.get('year') or '?'}) [{up['source_url']}]"
            )
    upload = report.get("upload")
    if isinstance(upload, dict):
        lines.append(
            f"  [upload] created={upload['created']} updated={upload['updated']} "
            f"linked={upload['linked']} skipped_no_url={upload['skipped_no_source_url']}"
        )
    return "\n".join(lines)
