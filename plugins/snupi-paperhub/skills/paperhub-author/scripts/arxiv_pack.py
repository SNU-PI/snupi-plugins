#!/usr/bin/env python3
r"""Local safe arXiv cleanup packer (ADR-0023, Python 3 stdlib only).

Reads a local LaTeX source directory strictly read-only via pinned `dir_fd`
traversal (`O_DIRECTORY | O_NOFOLLOW`), strips TeX `%` comments with 100%
token-preserving semantics (keeping bare `%` on inline comments and removing
full-line comments without creating blank lines), preserves `\%`, `\verb`,
`\lstinline`, `\url`, `\href` URLs, and verbatim environments, truncates
post-`\end{document}` notes in the main file, bundles only the reachable
TeX/graphics/style/bibliography closure, scans both stripped and surviving text
for leaks with redacted default output, and writes atomically to either a
staged `0o700` directory (`0o600` files) or a deterministic streaming `0o600`
`.tar.gz` archive strictly disjoint from `<tex-dir>`.
"""

from __future__ import annotations

import argparse
import contextlib
import errno
import gzip
import io
import json
import os
import re
import secrets
import stat
import sys
import tarfile
import unicodedata
from pathlib import Path

try:
    import tomllib
except ImportError:  # Python 3.10
    import runpy

    tomllib = runpy.run_path(str(Path(__file__).resolve().with_name("_paperhub_toml.py")))["tomllib"]


class ArxivPackError(Exception):
    """Raised when arXiv packing violates safety invariants or cannot resolve sources."""


PackError = ArxivPackError


VERBATIM_ENVS = ("verbatim", "verbatim*", "lstlisting", "minted")
BEGIN_SPECIAL_ENV_RE = re.compile(r"\\begin[ \t]*\{[ \t]*(verbatim\*?|lstlisting|minted|comment)[ \t]*\}")
END_COMMENT_LINE_RE = re.compile(r"^[ \t]*\\end\{comment\}[ \t]*$", re.MULTILINE)
VERB_RE = re.compile(r"\\verb\*?(?=[^A-Za-z\s\n])")
LSTINLINE_RE = re.compile(r"\\lstinline(?![A-Za-z@])")
URL_HREF_RE = re.compile(r"\\(url|href)(?![A-Za-z@])[ \t]*\{")
END_DOCUMENT_RE = re.compile(r"\\end[ \t]*\{[ \t]*document[ \t]*\}")

PAT_RE = re.compile(r"phub_pat_[A-Za-z0-9_-]*", re.IGNORECASE)

STRIPPED_LEAK_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("token", PAT_RE),
    ("todo", re.compile(r"\b(?:TODO|FIXME|XXX|HACK)\b", re.IGNORECASE)),
    ("internal", re.compile(r"(?:secret|internal|review|rebuttal|교수|피드백|약함|아이디어)", re.IGNORECASE)),
    ("local_path", re.compile(r"(?:/home/|/Users/)")),
    ("url", re.compile(r"https?://", re.IGNORECASE)),
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
)

REMAINING_LEAK_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("token", PAT_RE),
    ("conditional_hidden", re.compile(r"\\iffalse(?![A-Za-z@])")),
    ("todo_macro", re.compile(r"\\(?:todo|fixme|TODO|FIXME|mynote|draftnote)(?![A-Za-z@])(?:\s*\[[^\]]*\])?\s*\{")),
    ("local_path", re.compile(r"(?:/home/|/Users/)")),
    (
        "internal_url",
        re.compile(
            r"https?://(?:localhost|127\.0\.0\.1|10\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|"
            r"172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+|"
            r"[^/\s{}]*(?:\.local|\.internal|\.lan|overleaf\.com/project|paperhub|snupi)[^/\s{}]*)",
            re.IGNORECASE,
        ),
    ),
)

# TeX asset & include extraction patterns (run on comment-stripped, verbatim-masked TeX).
TEX_INCLUDE_RE = re.compile(r"\\(input|include|subfile|InputIfFileExists)(?![A-Za-z@])[ \t]*\{([^{}\n]+)\}")
TEX_UNBRACED_INPUT_RE = re.compile(r"\\input(?![A-Za-z@])[ \t]+([^\s{}%\\]+)")
TEX_IMPORT_RE = re.compile(r"\\(sub)?(?:import|includefrom)\*?(?![A-Za-z@])[ \t]*\{([^{}\n]*)\}[ \t]*\{([^{}\n]+)\}")
GRAPHICS_PATH_RE = re.compile(r"\\graphicspath(?![A-Za-z@])[ \t]*\{((?:\s*\{[^{}]*\}\s*)+)\}")
GRAPHICS_PATH_ITEM_RE = re.compile(r"\{([^{}]+)\}")
INCLUDE_GRAPHICS_RE = re.compile(r"\\(?:includegraphics|includesvg)\*?(?![A-Za-z@])(?:\s*\[[^\]]*\])*\s*\{([^{}\n]+)\}")
DOCUMENTCLASS_RE = re.compile(
    r"\\(?:documentclass|LoadClass|LoadClassWithOptions)(?![A-Za-z@])(?:\s*\[[^\]]*\])?\s*\{([^{}\n]+)\}"
)
USEPACKAGE_RE = re.compile(
    r"\\(?:usepackage|RequirePackage|RequirePackageWithOptions)(?![A-Za-z@])(?:\s*\[([^\]]*)\])?\s*\{([^{}\n]+)\}"
)
BIBSTYLE_RE = re.compile(r"\\bibliographystyle(?![A-Za-z@])[ \t]*\{([^{}\n]+)\}")
BIBLIOGRAPHY_RE = re.compile(r"\\bibliography(?![A-Za-z@])[ \t]*\{([^{}\n]+)\}")
ADDBIBRESOURCE_RE = re.compile(r"\\addbibresource(?![A-Za-z@])(?:\s*\[[^\]]*\])?\s*\{([^{}\n]+)\}")
CITE_USAGE_RE = re.compile(
    r"\\(?:cite|citep|citet|citealp|citealt|citeauthor|citeyear|autocite|textcite|parencite|footcite|nocite)\*?(?![A-Za-z@])"
)
BIBLATEX_STYLE_OPT_RE = re.compile(r"\b(?:style|bibstyle|citestyle)\s*=\s*([A-Za-z0-9_.-]+)")
CATCODE_RE = re.compile(r"\\catcode(?![A-Za-z@])")
MACRO_DEF_START_RE = re.compile(
    r"\\(?:(?:re)?newcommand\*?|providecommand\*?|NewDocumentCommand|RenewDocumentCommand|"
    r"DeclareRobustCommand|[egx]?def)(?![A-Za-z@])"
)
INCLUDE_OR_GRAPHICS_CMD_RE = re.compile(
    r"\\(?:input|include|subfile|InputIfFileExists|(?:sub)?(?:import|includefrom)|includegraphics|includesvg)(?![A-Za-z@])"
)
GRAPHICS_EXT_RE = re.compile(r"^\.[a-z0-9][a-z0-9._-]{0,15}$")

GRAPHICS_EXTENSIONS = ("", ".pdf", ".png", ".jpg", ".jpeg", ".eps", ".mps", ".svg", ".tex", ".tikz")
TEX_LIKE_EXTENSIONS = (".tex", ".sty", ".cls", ".bbx", ".cbx")
STRICT_UTF8_TEXT_EXTENSIONS = (".tex", ".sty", ".cls", ".bst", ".bbx", ".cbx", ".bbl", ".bib")
PREFERRED_MAINS = ("main.tex", "paper.tex", "ms.tex")

MAX_FILE_BYTES = 128 * 1024 * 1024
MAX_TEX_BYTES = 16 * 1024 * 1024
MAX_TOTAL_FILES = 1000
MAX_TOTAL_BYTES = 256 * 1024 * 1024
MAX_INCLUDE_DEPTH = 32
STREAM_CHUNK_BYTES = 64 * 1024


def _strip_format_chars(text: str) -> str:
    return "".join(ch for ch in text if unicodedata.category(ch) != "Cf")


def _clean_preview(text: str, limit: int = 120) -> str:
    cleaned = _strip_format_chars(text)
    cleaned = PAT_RE.sub("[redacted-token]", cleaned)
    cleaned = re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) > limit:
        return cleaned[: limit - 3] + "..."
    return cleaned


def _find_balanced_brace_end(text: str, open_idx: int) -> int:
    """Finds the matching `}` for `{` at `open_idx`, respecting `\\`, `\\{`, `\\}`."""
    depth = 0
    i = open_idx
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _find_balanced_bracket_end(text: str, open_idx: int) -> int:
    """Finds matching `]` for `[` at `open_idx`, tracking nested `{...}` groups."""
    brace_depth = 0
    i = open_idx + 1
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "{":
            brace_depth += 1
        elif ch == "}" and brace_depth > 0:
            brace_depth -= 1
        elif ch == "]" and brace_depth == 0:
            return i
        i += 1
    return -1


def _match_lstinline_end(text: str, start_idx: int) -> int | None:
    """Returns end index of `\\lstinline[...]<delim>...<delim>` or `\\lstinline[...]{...}` if matched."""
    m = LSTINLINE_RE.match(text, start_idx)
    if m is None:
        return None
    n = len(text)
    pos = m.end()
    while pos < n and text[pos] in (" ", "\t"):
        pos += 1
    if pos < n and text[pos] == "[":
        close_br = _find_balanced_bracket_end(text, pos)
        if close_br == -1:
            return None
        pos = close_br + 1
        while pos < n and text[pos] in (" ", "\t"):
            pos += 1
    if pos >= n or text[pos] in ("\n", "\r"):
        return None
    delim = text[pos]
    if delim == "{":
        close_b = _find_balanced_brace_end(text, pos)
        return (close_b + 1) if close_b != -1 else None
    nl_idx = text.find("\n", pos + 1)
    search_limit = n if nl_idx == -1 else nl_idx
    close_d = text.find(delim, pos + 1, search_limit)
    return (close_d + 1) if close_d != -1 else search_limit


def _scan_text_hits(
    text: str,
    rel_path: str,
    rules: tuple[tuple[str, re.Pattern[str]], ...],
    *,
    start_line: int = 1,
    show_snippets: bool = False,
) -> list[dict[str, object]]:
    hits: list[dict[str, object]] = []
    for offset, line in enumerate(text.split("\n")):
        normalized = _strip_format_chars(line)
        for category, pattern in rules:
            if pattern.search(normalized):
                entry: dict[str, object] = {
                    "file": rel_path,
                    "line": start_line + offset,
                    "category": category,
                }
                if show_snippets:
                    entry["preview"] = _clean_preview(line, 120)
                hits.append(entry)
    return hits


def strip_tex_comments(
    text: str, rel_path: str = "<tex>", *, show_snippets: bool = False
) -> tuple[str, int, list[dict[str, object]]]:
    """Strips TeX `%` comments and `comment` environments with 100% token-preserving semantics.

    - Full-line comments (`^[ \\t]*%...\\n`) are removed completely without creating blank lines.
    - Inline comments (`prefix` with non-space chars before unescaped `%`) emit `prefix + "%" + newline`
      verbatim, preserving `\\ %`, control words, `@`, and exact spacing with zero token drift.
    - `\\begin{comment}...\\end{comment}` closes only on a line of its own (`^[ \\t]*\\\\end\\{comment\\}[ \\t]*$`).

    Returns `(stripped_text, stripped_comment_count, stripped_hits)`.
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    n = len(text)
    i = 0
    line_no = 1
    out_chunks: list[str] = []
    line_buf: list[str] = []
    stripped_count = 0
    flagged: list[dict[str, object]] = []

    def check_sensitive(comment_text: str, start_line: int) -> None:
        flagged.extend(
            _scan_text_hits(
                comment_text,
                rel_path,
                STRIPPED_LEAK_RULES,
                start_line=start_line,
                show_snippets=show_snippets,
            )
        )

    def emit_verbatim_span(span: str) -> None:
        nonlocal line_no
        line_no += span.count("\n")
        last_nl = span.rfind("\n")
        if last_nl == -1:
            line_buf.append(span)
        else:
            out_chunks.append("".join(line_buf) + span[: last_nl + 1])
            line_buf.clear()
            tail = span[last_nl + 1 :]
            if tail:
                line_buf.append(tail)

    while i < n:
        ch = text[i]
        if ch == "\n":
            out_chunks.append("".join(line_buf) + "\n")
            line_buf.clear()
            i += 1
            line_no += 1
            continue

        if ch == "\\":
            if i + 1 < n and text[i + 1] == "\\":
                line_buf.append("\\\\")
                i += 2
                continue

            if i + 1 < n and text[i + 1] == "%":
                line_buf.append("\\%")
                i += 2
                continue

            env_m = BEGIN_SPECIAL_ENV_RE.match(text, i)
            if env_m is not None:
                env = env_m.group(1)
                if env == "comment":
                    end_m = END_COMMENT_LINE_RE.search(text, env_m.end())
                    start_line = line_no
                    stripped_count += 1
                    if end_m is None:
                        body = text[env_m.end() :]
                        check_sensitive(body, start_line)
                        if "".join(line_buf).strip(" \t") == "":
                            line_buf.clear()
                        i = n
                        break
                    body = text[env_m.end() : end_m.start()]
                    check_sensitive(body, start_line)
                    line_no += text[i : end_m.end()].count("\n")
                    end_pos = end_m.end()
                    if "".join(line_buf).strip(" \t") == "":
                        line_buf.clear()
                        if end_pos < n and text[end_pos] == "\n":
                            i = end_pos + 1
                            line_no += 1
                        else:
                            i = end_pos
                    else:
                        i = end_pos
                    continue
                else:
                    end_re = re.compile(r"\\end[ \t]*\{[ \t]*" + re.escape(env) + r"[ \t]*\}")
                    end_m = end_re.search(text, env_m.end())
                    end_pos = end_m.end() if end_m is not None else n
                    emit_verbatim_span(text[i:end_pos])
                    i = end_pos
                    continue

            verb_m = VERB_RE.match(text, i)
            if verb_m is not None:
                delim_idx = verb_m.end()
                delim = text[delim_idx]
                nl_idx = text.find("\n", delim_idx + 1)
                search_limit = n if nl_idx == -1 else nl_idx
                close_idx = text.find(delim, delim_idx + 1, search_limit)
                end_pos = (close_idx + 1) if close_idx != -1 else search_limit
                line_buf.append(text[i:end_pos])
                i = end_pos
                continue

            lst_end = _match_lstinline_end(text, i)
            if lst_end is not None:
                emit_verbatim_span(text[i:lst_end])
                i = lst_end
                continue

            url_m = URL_HREF_RE.match(text, i)
            if url_m is not None:
                brace_open = url_m.end() - 1
                brace_close = _find_balanced_brace_end(text, brace_open)
                if brace_close != -1:
                    emit_verbatim_span(text[i : brace_close + 1])
                    i = brace_close + 1
                    continue

            # Consume a full control word (`\foo`) or control symbol (`\ `, `\{`, `\$`, etc.).
            if i + 1 < n and (text[i + 1].isalpha() or text[i + 1] == "@"):
                j = i + 2
                while j < n and (text[j].isalpha() or text[j] == "@"):
                    j += 1
                line_buf.append(text[i:j])
                i = j
            elif i + 1 < n:
                line_buf.append(text[i : i + 2])
                i += 2
            else:
                line_buf.append("\\")
                i += 1
            continue

        if ch == "%":
            nl_idx = text.find("\n", i + 1)
            has_nl = nl_idx != -1
            comment_end = nl_idx if has_nl else n
            comment_body = text[i + 1 : comment_end]
            stripped_count += 1
            check_sensitive(comment_body, line_no)

            prefix = "".join(line_buf)
            line_buf.clear()
            if prefix.strip(" \t") == "":
                # Full-line comment: delete entire line including newline so no `\par` is created.
                pass
            else:
                # Inline comment: keep exact untouched prefix + bare `%` + newline (zero token drift).
                out_chunks.append(prefix + "%" + ("\n" if has_nl else ""))

            if has_nl:
                i = nl_idx + 1
                line_no += 1
            else:
                i = n
            continue

        line_buf.append(ch)
        i += 1

    if line_buf:
        out_chunks.append("".join(line_buf))

    return "".join(out_chunks), stripped_count, flagged


def _truncate_after_end_document(
    stripped_tex: str, rel_path: str, *, show_snippets: bool = False
) -> tuple[str, int, list[dict[str, object]]]:
    """Truncates content after the first unescaped `\\end{document}` outside verbatim spans."""
    n = len(stripped_tex)
    i = 0
    while i < n:
        ch = stripped_tex[i]
        if ch == "\\":
            if i + 1 < n and stripped_tex[i + 1] == "\\":
                i += 2
                continue
            env_m = BEGIN_SPECIAL_ENV_RE.match(stripped_tex, i)
            if env_m is not None and env_m.group(1) in VERBATIM_ENVS:
                env = env_m.group(1)
                end_re = re.compile(r"\\end[ \t]*\{[ \t]*" + re.escape(env) + r"[ \t]*\}")
                end_m = end_re.search(stripped_tex, env_m.end())
                i = end_m.end() if end_m is not None else n
                continue
            verb_m = VERB_RE.match(stripped_tex, i)
            if verb_m is not None:
                delim_idx = verb_m.end()
                delim = stripped_tex[delim_idx]
                nl_idx = stripped_tex.find("\n", delim_idx + 1)
                search_limit = n if nl_idx == -1 else nl_idx
                close_idx = stripped_tex.find(delim, delim_idx + 1, search_limit)
                i = (close_idx + 1) if close_idx != -1 else search_limit
                continue
            lst_end = _match_lstinline_end(stripped_tex, i)
            if lst_end is not None:
                i = lst_end
                continue
            end_doc_m = END_DOCUMENT_RE.match(stripped_tex, i)
            if end_doc_m is not None:
                cut_end = end_doc_m.end()
                j = cut_end
                while j < n and stripped_tex[j] in (" ", "\t"):
                    j += 1
                if j < n and stripped_tex[j] == "%":
                    j += 1
                if j < n and stripped_tex[j] == "\n":
                    kept = stripped_tex[: j + 1]
                    tail = stripped_tex[j + 1 :]
                else:
                    kept = stripped_tex[:cut_end] + ("\n" if cut_end < n else "")
                    tail = stripped_tex[cut_end:]
                non_empty_lines = sum(1 for ln in tail.splitlines() if ln.strip())
                tail_hits: list[dict[str, object]] = []
                if tail.strip():
                    start_line = kept.count("\n") + 1
                    tail_hits = _scan_text_hits(
                        tail,
                        rel_path,
                        STRIPPED_LEAK_RULES,
                        start_line=start_line,
                        show_snippets=show_snippets,
                    )
                return kept, non_empty_lines, tail_hits
        i += 1
    return stripped_tex, 0, []


def _mask_verbatim_for_scanning(tex: str) -> str:
    """Replaces verbatim environments, `\\verb`, and `\\lstinline` with spaces for safe macro scanning."""
    out: list[str] = []
    i = 0
    n = len(tex)
    while i < n:
        ch = tex[i]
        if ch == "\\":
            if i + 1 < n and tex[i + 1] == "\\":
                out.append("\\\\")
                i += 2
                continue
            env_m = BEGIN_SPECIAL_ENV_RE.match(tex, i)
            if env_m is not None and env_m.group(1) in VERBATIM_ENVS:
                env = env_m.group(1)
                end_re = re.compile(r"\\end[ \t]*\{[ \t]*" + re.escape(env) + r"[ \t]*\}")
                end_m = end_re.search(tex, env_m.end())
                end_pos = end_m.end() if end_m is not None else n
                out.append(" ")
                i = end_pos
                continue
            verb_m = VERB_RE.match(tex, i)
            if verb_m is not None:
                delim_idx = verb_m.end()
                delim = tex[delim_idx]
                nl_idx = tex.find("\n", delim_idx + 1)
                search_limit = n if nl_idx == -1 else nl_idx
                close_idx = tex.find(delim, delim_idx + 1, search_limit)
                end_pos = (close_idx + 1) if close_idx != -1 else search_limit
                out.append(" ")
                i = end_pos
                continue
            lst_end = _match_lstinline_end(tex, i)
            if lst_end is not None:
                out.append(" ")
                i = lst_end
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _validate_user_path_syntax(raw: str, label: str) -> None:
    if not raw or "\x00" in raw or "\\" in raw or re.search(r"[\x00-\x1f\x7f-\x9f]", raw):
        raise ArxivPackError(f"안전하지 않은 {label} 경로입니다.")
    if any(unicodedata.category(ch) == "Cf" for ch in raw):
        raise ArxivPackError(f"안전하지 않은 {label} 경로입니다.")
    parts = [seg for seg in raw.split("/") if seg != ""]
    if any(seg == ".." for seg in parts):
        raise ArxivPackError(f"{label} 경로에 상위 경로(`..`)를 사용할 수 없습니다.")


def _open_dir_walk_fd(path: Path, label: str, *, create: bool = False, mode: int = 0o700) -> int:
    """Opens `path` by walking component-by-component with `O_RDONLY | O_DIRECTORY | O_NOFOLLOW`."""
    _validate_user_path_syntax(str(path), label)
    raw_str = str(path)
    is_abs = raw_str.startswith("/")
    segments = [seg for seg in raw_str.split("/") if seg not in ("", ".")]
    if any(seg == ".git" for seg in segments):
        raise ArxivPackError(f"{label} 경로에 .git을 사용할 수 없습니다.")
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    base_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC
    cur_fd = os.open("/", base_flags) if is_abs else os.open(".", dir_flags)
    try:
        for seg in segments:
            try:
                nxt = os.open(seg, dir_flags, dir_fd=cur_fd)
            except OSError as e:
                if e.errno == errno.ELOOP:
                    raise ArxivPackError(f"{label} 경로에 심볼릭 링크가 포함되어 있습니다: {seg}") from None
                if e.errno == errno.ENOTDIR:
                    raise ArxivPackError(f"{label} 경로는 디렉터리여야 합니다: {seg}") from None
                if e.errno == errno.ENOENT and create:
                    with contextlib.suppress(FileExistsError):
                        os.mkdir(seg, mode, dir_fd=cur_fd)
                    try:
                        nxt = os.open(seg, dir_flags, dir_fd=cur_fd)
                    except OSError as open_err:
                        if open_err.errno == errno.ELOOP:
                            raise ArxivPackError(f"{label} 경로에 심볼릭 링크가 포함되어 있습니다: {seg}") from None
                        raise ArxivPackError(f"{label} 디렉터리를 열 수 없습니다: {path}") from None
                else:
                    raise ArxivPackError(f"{label} 디렉터리를 열 수 없습니다: {path}") from None
            os.close(cur_fd)
            cur_fd = nxt
        out_fd = cur_fd
        cur_fd = None
        return out_fd
    finally:
        if cur_fd is not None:
            os.close(cur_fd)


def _open_root_dir_fd(tex_dir: Path) -> int:
    return _open_dir_walk_fd(tex_dir, "<tex-dir>", create=False)


def _real_path_from_fd(dir_fd: int, fallback: Path) -> Path:
    proc_link = f"/proc/self/fd/{dir_fd}"
    try:
        return Path(os.path.realpath(proc_link))
    except OSError:
        return fallback.resolve(strict=True)


def _split_out_parent_and_leaf(raw_out: Path) -> tuple[bool, list[str], str]:
    _validate_user_path_syntax(str(raw_out), "--out")
    raw_str = str(raw_out)
    is_abs = raw_str.startswith("/")
    segments = [seg for seg in raw_str.split("/") if seg not in ("", ".")]
    if not segments:
        raise ArxivPackError("유효하지 않은 --out 경로입니다.")
    if any(seg == ".git" for seg in segments):
        raise ArxivPackError(".git 경로에는 출력할 수 없습니다.")
    return is_abs, segments[:-1], segments[-1]


def _open_out_parent_fd(raw_out: Path, *, create: bool) -> tuple[int, str]:
    """Opens the parent directory of `raw_out` via component-by-component `O_NOFOLLOW` walk.

    Supports relative paths in the current working directory (e.g. `--out bundle.tar.gz`),
    opening `.` with `O_RDONLY | O_DIRECTORY | O_NOFOLLOW`.
    """
    is_abs, parent_segs, leaf = _split_out_parent_and_leaf(raw_out)
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    base_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC
    cur_fd = os.open("/", base_flags) if is_abs else os.open(".", dir_flags)
    try:
        for seg in parent_segs:
            try:
                nxt = os.open(seg, dir_flags, dir_fd=cur_fd)
            except OSError as e:
                if e.errno == errno.ELOOP:
                    raise ArxivPackError("출력 경로에 심볼릭 링크를 사용할 수 없습니다.") from None
                if e.errno == errno.ENOTDIR:
                    raise ArxivPackError("출력 경로의 상위 항목이 디렉터리가 아닙니다.") from None
                if e.errno == errno.ENOENT and create:
                    with contextlib.suppress(FileExistsError):
                        os.mkdir(seg, 0o700, dir_fd=cur_fd)
                    try:
                        nxt = os.open(seg, dir_flags, dir_fd=cur_fd)
                    except OSError as open_err:
                        if open_err.errno == errno.ELOOP:
                            raise ArxivPackError("출력 경로에 심볼릭 링크를 사용할 수 없습니다.") from None
                        raise ArxivPackError("출력 상위 디렉터리를 열 수 없습니다.") from None
                else:
                    raise ArxivPackError("출력 상위 디렉터리에 접근할 수 없습니다.") from None
            os.close(cur_fd)
            cur_fd = nxt
        out_fd = cur_fd
        cur_fd = None
        return out_fd, leaf
    finally:
        if cur_fd is not None:
            os.close(cur_fd)


def _check_out_existing_no_symlinks(raw_out: Path) -> Path:
    """Walks all existing components of `raw_out` with `O_NOFOLLOW` and returns its resolved path."""
    is_abs, parent_segs, leaf = _split_out_parent_and_leaf(raw_out)
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    base_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC
    cur_fd = os.open("/", base_flags) if is_abs else os.open(".", dir_flags)
    try:
        resolved_base = _real_path_from_fd(cur_fd, Path("/") if is_abs else Path.cwd())
        missing_tail: list[str] = []
        hit_missing = False
        for seg in parent_segs:
            if hit_missing:
                missing_tail.append(seg)
                continue
            try:
                nxt = os.open(seg, dir_flags, dir_fd=cur_fd)
            except OSError as e:
                if e.errno == errno.ELOOP:
                    raise ArxivPackError("출력 경로에 심볼릭 링크를 사용할 수 없습니다.") from None
                if e.errno == errno.ENOTDIR:
                    raise ArxivPackError("출력 경로의 상위 항목이 디렉터리가 아닙니다.") from None
                if e.errno == errno.ENOENT:
                    hit_missing = True
                    missing_tail.append(seg)
                    continue
                raise ArxivPackError("출력 경로에 접근할 수 없습니다.") from None
            os.close(cur_fd)
            cur_fd = nxt
            resolved_base = _real_path_from_fd(cur_fd, resolved_base / seg)
        if not hit_missing:
            try:
                st = os.lstat(leaf, dir_fd=cur_fd)
            except FileNotFoundError:
                pass
            else:
                if stat.S_ISLNK(st.st_mode):
                    raise ArxivPackError("출력 경로에 심볼릭 링크를 사용할 수 없습니다.")
            return resolved_base / leaf
        return resolved_base.joinpath(*missing_tail, leaf)
    finally:
        os.close(cur_fd)


def _normalize_rel_inside_root(base_dir: str, target: str) -> str:
    """Resolves a POSIX relative reference inside `<tex-dir>`, rejecting traversal escapes."""
    raw = target.strip()
    if not raw or "\x00" in raw or "\\" in raw or re.search(r"[\x00-\x1f\x7f-\x9f]", raw):
        raise ArxivPackError(f"안전하지 않은 TeX 참조 경로입니다: {raw!r}")
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise ArxivPackError(f"절대 경로 TeX 참조는 허용되지 않습니다: {raw!r}")
    combined = f"{base_dir}/{raw}" if base_dir else raw
    stack: list[str] = []
    for seg in combined.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            if not stack:
                raise ArxivPackError(f"<tex-dir> 밖으로 벗어나는 경로 참조(`..`)는 거부됩니다: {raw!r}")
            stack.pop()
            continue
        if seg == ".git":
            raise ArxivPackError(f".git 경로 참조는 허용되지 않습니다: {raw!r}")
        stack.append(seg)
    if not stack:
        raise ArxivPackError(f"유효하지 않은 TeX 참조 경로입니다: {raw!r}")
    return "/".join(stack)


def _normalize_graphics_path(gp: str) -> str:
    """Normalizes a `\\graphicspath` item (`./` maps cleanly to root `""`)."""
    raw = gp.strip()
    if not raw or "\x00" in raw or "\\" in raw or re.search(r"[\x00-\x1f\x7f-\x9f]", raw):
        raise ArxivPackError(f"안전하지 않은 \\graphicspath 경로입니다: {raw!r}")
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise ArxivPackError(f"절대 경로 \\graphicspath는 허용되지 않습니다: {raw!r}")
    stack: list[str] = []
    for seg in raw.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            if not stack:
                raise ArxivPackError(f"<tex-dir> 밖으로 벗어나는 \\graphicspath(`..`)는 거부됩니다: {raw!r}")
            stack.pop()
            continue
        if seg == ".git":
            raise ArxivPackError(f".git \\graphicspath는 허용되지 않습니다: {raw!r}")
        stack.append(seg)
    return "/".join(stack)


def _open_rel_file_fd(root_fd: int, rel_posix: str) -> int:
    """Opens `rel_posix` under `root_fd` component-by-component with `O_NOFOLLOW | O_NONBLOCK`."""
    parts = [p for p in rel_posix.split("/") if p]
    if not parts or any(p in (".", "..", ".git") for p in parts):
        raise ArxivPackError(f"안전하지 않은 상대 경로입니다: {rel_posix!r}")
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    file_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    cur_fd = os.dup(root_fd)
    try:
        for seg in parts[:-1]:
            try:
                nxt = os.open(seg, dir_flags, dir_fd=cur_fd)
            except OSError as e:
                if e.errno == errno.ELOOP:
                    raise ArxivPackError(f"심볼릭 링크 디렉터리는 거부됩니다: {rel_posix}") from None
                raise
            os.close(cur_fd)
            cur_fd = nxt
        try:
            ffd = os.open(parts[-1], file_flags, dir_fd=cur_fd)
        except OSError as e:
            if e.errno == errno.ELOOP:
                raise ArxivPackError(f"심볼릭 링크 파일은 거부됩니다: {rel_posix}") from None
            raise
        try:
            info = os.fstat(ffd)
            if not stat.S_ISREG(info.st_mode):
                raise ArxivPackError(f"일반 파일이 아닙니다: {rel_posix}")
            os.set_blocking(ffd, True)
        except BaseException:
            os.close(ffd)
            raise
        return ffd
    finally:
        os.close(cur_fd)


def _stat_rel_file_size(root_fd: int, rel_posix: str, limit: int = MAX_FILE_BYTES) -> int:
    ffd = _open_rel_file_fd(root_fd, rel_posix)
    try:
        st = os.fstat(ffd)
        if st.st_size > limit:
            raise ArxivPackError(f"파일 크기 상한을 초과했습니다: {rel_posix}")
        return st.st_size
    finally:
        os.close(ffd)


def _read_rel_bytes(root_fd: int, rel_posix: str, limit: int = MAX_FILE_BYTES) -> bytes:
    ffd = _open_rel_file_fd(root_fd, rel_posix)
    with os.fdopen(ffd, "rb") as f:
        data = f.read(limit + 1)
    if len(data) > limit:
        raise ArxivPackError(f"파일 크기 상한을 초과했습니다: {rel_posix}")
    return data


def _read_rel_text(root_fd: int, rel_posix: str) -> str:
    """Reads a TeX/style/bibliography text file strictly as UTF-8 (no silent Latin-1 transcoding)."""
    data = _read_rel_bytes(root_fd, rel_posix, limit=MAX_TEX_BYTES)
    try:
        return data.decode("utf-8", errors="strict")
    except UnicodeDecodeError as e:
        raise ArxivPackError(
            f"UTF-8로 디코딩할 수 없는 파일입니다({rel_posix}, byte {e.start}): "
            "UTF-8 인코딩으로 변환한 뒤 다시 시도하세요."
        ) from None


def _scan_source_inventory(root_fd: int) -> set[str]:
    """Walks `<tex-dir>` via `dir_fd` + `O_NOFOLLOW`, rejecting any symlink inside `<tex-dir>`."""
    files: set[str] = set()
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC

    def walk(dir_fd: int, prefix: str) -> None:
        names = sorted(os.listdir(dir_fd))
        for name in names:
            if name == ".git":
                continue
            rel = f"{prefix}/{name}" if prefix else name
            st = os.lstat(name, dir_fd=dir_fd)
            if stat.S_ISLNK(st.st_mode):
                raise ArxivPackError(f"<tex-dir> 내부의 심볼릭 링크는 허용되지 않습니다: {rel}")
            if stat.S_ISDIR(st.st_mode):
                try:
                    sub_fd = os.open(name, dir_flags, dir_fd=dir_fd)
                except OSError as e:
                    if e.errno == errno.ELOOP:
                        raise ArxivPackError(f"<tex-dir> 내부의 심볼릭 링크는 허용되지 않습니다: {rel}") from None
                    raise
                try:
                    walk(sub_fd, rel)
                finally:
                    os.close(sub_fd)
            elif stat.S_ISREG(st.st_mode):
                files.add(rel)

    walk(root_fd, "")
    return files


def _detect_main_from_manifest(root_fd: int, inventory: set[str]) -> str | None:
    if ".paperhub.toml" not in inventory:
        return None
    try:
        raw = _read_rel_text(root_fd, ".paperhub.toml")
        doc = tomllib.loads(raw)
    except Exception:
        return None
    if isinstance(doc.get("main"), str) and doc["main"].strip():
        candidate = _normalize_rel_inside_root("", doc["main"].strip())
        if candidate in inventory:
            return candidate
    papers = doc.get("paper")
    if isinstance(papers, list):
        mains: list[str] = []
        for entry in papers:
            if isinstance(entry, dict) and isinstance(entry.get("main"), str) and entry["main"].strip():
                candidate = _normalize_rel_inside_root("", entry["main"].strip())
                if candidate in inventory:
                    mains.append(candidate)
        if len(mains) == 1:
            return mains[0]
    return None


def _detect_main_tex(root_fd: int, inventory: set[str], explicit_main: str | None) -> str:
    if explicit_main is not None:
        _validate_user_path_syntax(explicit_main, "--main")
        rel = _normalize_rel_inside_root("", explicit_main)
        if rel not in inventory:
            raise ArxivPackError(f"지정한 --main 파일을 찾을 수 없습니다: {explicit_main}")
        return rel

    manifest_main = _detect_main_from_manifest(root_fd, inventory)
    if manifest_main is not None:
        return manifest_main

    candidates: list[str] = []
    for rel in sorted(inventory):
        if not rel.lower().endswith(".tex"):
            continue
        text = _read_rel_text(root_fd, rel)
        stripped, _, _ = strip_tex_comments(text, rel)
        masked = _mask_verbatim_for_scanning(stripped)
        if DOCUMENTCLASS_RE.search(masked):
            candidates.append(rel)

    if not candidates:
        raise ArxivPackError("\\documentclass가 포함된 메인 .tex 파일을 찾지 못했습니다(--main으로 지정하세요).")

    for preferred in PREFERRED_MAINS:
        if preferred in candidates:
            return preferred
    candidates.sort(key=lambda p: (p.count("/"), p))
    return candidates[0]


def _resolve_existing_candidate(
    inventory: set[str], base_dir: str, target: str, extensions: tuple[str, ...]
) -> str | None:
    rel = _normalize_rel_inside_root(base_dir, target)
    for ext in extensions:
        cand = rel if ext == "" else (rel if rel.lower().endswith(ext) else rel + ext)
        if cand in inventory:
            return cand
    return None


def _rmtree_in_dir_fd(parent_fd: int, name: str) -> None:
    """Safely removes directory `name` under `parent_fd` without ever following symlinks."""
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        st = os.lstat(name, dir_fd=parent_fd)
    except FileNotFoundError:
        return
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        with contextlib.suppress(FileNotFoundError):
            os.unlink(name, dir_fd=parent_fd)
        return
    sub_fd = os.open(name, dir_flags, dir_fd=parent_fd)
    try:
        for child in os.listdir(sub_fd):  # noqa: PTH208 (dir_fd-pinned removal)
            cst = os.lstat(child, dir_fd=sub_fd)
            if stat.S_ISDIR(cst.st_mode) and not stat.S_ISLNK(cst.st_mode):
                _rmtree_in_dir_fd(sub_fd, child)
            else:
                os.unlink(child, dir_fd=sub_fd)
    finally:
        os.close(sub_fd)
    os.rmdir(name, dir_fd=parent_fd)


def _create_unique_subdir(parent_fd: int, prefix: str, mode: int = 0o700) -> tuple[str, int]:
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    for _ in range(32):
        candidate = f"{prefix}{secrets.token_hex(12)}"
        try:
            os.mkdir(candidate, mode, dir_fd=parent_fd)
        except FileExistsError:
            continue
        fd = os.open(candidate, dir_flags, dir_fd=parent_fd)
        return candidate, fd
    raise ArxivPackError("임시 스테이징 디렉터리를 만들지 못했습니다.")


def _write_new_file_in_dir_fd(
    dir_fd: int,
    filename: str,
    *,
    data: bytes | None = None,
    src_root_fd: int | None = None,
    src_rel: str | None = None,
    mode: int = 0o600,
) -> int:
    """Creates a brand-new `0o600` file in a freshly staged directory, streaming binary sources."""
    if not filename or filename in (".", "..") or "/" in filename or "\x00" in filename:
        raise ArxivPackError(f"유효하지 않은 출력 파일 이름입니다: {filename!r}")
    out_fd = os.open(
        filename,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
        mode,
        dir_fd=dir_fd,
    )
    written = 0
    with os.fdopen(out_fd, "wb") as out_f:
        if data is not None:
            out_f.write(data)
            written = len(data)
        else:
            if src_root_fd is None or src_rel is None:
                raise ArxivPackError("출력 소스 파일 정보가 누락되었습니다.")
            in_fd = _open_rel_file_fd(src_root_fd, src_rel)
            with os.fdopen(in_fd, "rb") as in_f:
                while True:
                    chunk = in_f.read(STREAM_CHUNK_BYTES)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > MAX_FILE_BYTES:
                        raise ArxivPackError(f"파일 크기 상한을 초과했습니다: {src_rel}")
                    out_f.write(chunk)
        out_f.flush()
    return written


def _write_clean_directory(
    out_dir: Path,
    root_fd: int,
    included_files: list[str],
    text_payloads: dict[str, bytes],
    *,
    force: bool = False,
) -> None:
    parent_fd, leaf = _open_out_parent_fd(out_dir, create=True)
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    stage_name: str | None = None
    backup_name: str | None = None
    try:
        target_existed = False
        try:
            existing = os.lstat(leaf, dir_fd=parent_fd)
        except FileNotFoundError:
            pass
        else:
            if stat.S_ISLNK(existing.st_mode):
                raise ArxivPackError("출력 경로에 심볼릭 링크를 사용할 수 없습니다.")
            if not stat.S_ISDIR(existing.st_mode):
                raise ArxivPackError("디렉터리 출력 경로에 이미 일반 파일이 존재합니다.")
            if not force:
                raise ArxivPackError("출력 디렉터리가 이미 존재합니다. 교체하려면 --force를 지정하세요.")
            target_existed = True

        stage_name, stage_fd = _create_unique_subdir(parent_fd, ".arxiv-pack-stage-", mode=0o700)
        try:
            total_written = 0
            for rel_posix in included_files:
                parts = rel_posix.split("/")
                cur_fd = os.dup(stage_fd)
                try:
                    for seg in parts[:-1]:
                        try:
                            nxt = os.open(seg, dir_flags, dir_fd=cur_fd)
                        except OSError as e:
                            if e.errno == errno.ENOENT:
                                os.mkdir(seg, 0o700, dir_fd=cur_fd)
                                nxt = os.open(seg, dir_flags, dir_fd=cur_fd)
                            else:
                                raise
                        os.close(cur_fd)
                        cur_fd = nxt
                    if rel_posix in text_payloads:
                        written = _write_new_file_in_dir_fd(
                            cur_fd, parts[-1], data=text_payloads[rel_posix], mode=0o600
                        )
                    else:
                        written = _write_new_file_in_dir_fd(
                            cur_fd, parts[-1], src_root_fd=root_fd, src_rel=rel_posix, mode=0o600
                        )
                    total_written += written
                    if total_written > MAX_TOTAL_BYTES:
                        raise ArxivPackError("전체 번들 크기 상한(256 MiB)을 초과했습니다.")
                finally:
                    os.close(cur_fd)
        finally:
            os.close(stage_fd)

        if target_existed:
            recheck = os.lstat(leaf, dir_fd=parent_fd)
            if stat.S_ISLNK(recheck.st_mode) or not stat.S_ISDIR(recheck.st_mode):
                raise ArxivPackError("출력 경로가 변경되어 교체할 수 없습니다.")
            backup_name = f".arxiv-pack-old-{secrets.token_hex(12)}"
            os.rename(leaf, backup_name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
            try:
                os.rename(stage_name, leaf, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
                stage_name = None
            except BaseException:
                with contextlib.suppress(OSError):
                    os.rename(backup_name, leaf, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
                    backup_name = None
                raise
            _rmtree_in_dir_fd(parent_fd, backup_name)
            backup_name = None
        else:
            try:
                os.lstat(leaf, dir_fd=parent_fd)
            except FileNotFoundError:
                pass
            else:
                raise ArxivPackError("출력 디렉터리가 이미 존재합니다. 교체하려면 --force를 지정하세요.")
            os.rename(stage_name, leaf, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
            stage_name = None
    finally:
        if stage_name is not None:
            with contextlib.suppress(OSError):
                _rmtree_in_dir_fd(parent_fd, stage_name)
        if backup_name is not None:
            with contextlib.suppress(OSError):
                _rmtree_in_dir_fd(parent_fd, backup_name)
        os.close(parent_fd)


class _ExactStreamReader:
    """Streams up to `expected_size` bytes in bounded chunks and rejects mid-stream size drift."""

    def __init__(self, fobj: io.BufferedReader, expected_size: int, rel_posix: str) -> None:
        self._fobj = fobj
        self._remaining = expected_size
        self._rel = rel_posix

    def read(self, size: int = -1) -> bytes:
        if self._remaining == 0:
            return b""
        to_read = self._remaining if size < 0 else min(size, self._remaining, STREAM_CHUNK_BYTES)
        chunk = self._fobj.read(to_read)
        if not chunk:
            raise ArxivPackError(f"읽기 도중 파일 크기가 변경되었습니다: {self._rel}")
        self._remaining -= len(chunk)
        return chunk


def _write_deterministic_tar_gz(
    out_file: Path,
    root_fd: int,
    included_files: list[str],
    text_payloads: dict[str, bytes],
) -> None:
    parent_fd, leaf = _open_out_parent_fd(out_file, create=True)
    tmp_name: str | None = None
    try:
        try:
            existing = os.lstat(leaf, dir_fd=parent_fd)
        except FileNotFoundError:
            pass
        else:
            if stat.S_ISLNK(existing.st_mode):
                raise ArxivPackError("출력 경로에 심볼릭 링크를 사용할 수 없습니다.")
            if stat.S_ISDIR(existing.st_mode):
                raise ArxivPackError("--tar-gz 출력 경로는 디렉터리가 아닌 파일이어야 합니다.")
            if not stat.S_ISREG(existing.st_mode):
                raise ArxivPackError("출력 대상이 일반 파일이 아닙니다.")

        tmp_fd = -1
        for _ in range(32):
            candidate = f".arxiv-pack-tmp-{secrets.token_hex(12)}"
            try:
                tmp_fd = os.open(
                    candidate,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                    0o600,
                    dir_fd=parent_fd,
                )
                tmp_name = candidate
                break
            except FileExistsError:
                continue
        if tmp_name is None:
            raise ArxivPackError("임시 아카이브 파일을 만들지 못했습니다.")

        total_written = 0
        with os.fdopen(tmp_fd, "wb") as raw_f:
            with (
                gzip.GzipFile(filename="", mode="wb", fileobj=raw_f, mtime=0) as gz,
                tarfile.open(fileobj=gz, mode="w") as tf,
            ):
                for rel_posix in included_files:
                    info = tarfile.TarInfo(name=rel_posix)
                    info.mtime = 0
                    info.uid = 0
                    info.gid = 0
                    info.uname = ""
                    info.gname = ""
                    info.mode = 0o644
                    info.type = tarfile.REGTYPE
                    if rel_posix in text_payloads:
                        data = text_payloads[rel_posix]
                        total_written += len(data)
                        if total_written > MAX_TOTAL_BYTES:
                            raise ArxivPackError("전체 번들 크기 상한(256 MiB)을 초과했습니다.")
                        info.size = len(data)
                        tf.addfile(info, io.BytesIO(data))
                    else:
                        in_fd = _open_rel_file_fd(root_fd, rel_posix)
                        with os.fdopen(in_fd, "rb") as in_f:
                            st = os.fstat(in_f.fileno())
                            if st.st_size > MAX_FILE_BYTES:
                                raise ArxivPackError(f"파일 크기 상한을 초과했습니다: {rel_posix}")
                            total_written += st.st_size
                            if total_written > MAX_TOTAL_BYTES:
                                raise ArxivPackError("전체 번들 크기 상한(256 MiB)을 초과했습니다.")
                            info.size = st.st_size
                            reader = _ExactStreamReader(in_f, st.st_size, rel_posix)
                            tf.addfile(info, reader)  # type: ignore[arg-type]
                            if in_f.read(1):
                                raise ArxivPackError(f"읽기 도중 파일 크기가 변경되었습니다: {rel_posix}")
            raw_f.flush()

        os.replace(tmp_name, leaf, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
        tmp_name = None
    finally:
        if tmp_name is not None:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name, dir_fd=parent_fd)
        os.close(parent_fd)


def _resolve_graphics_extensions(spec: str | list[str] | tuple[str, ...] | None) -> tuple[str, ...]:
    """Builds the ordered graphics extension priority tuple (exact match `""` first)."""
    if spec is None:
        return GRAPHICS_EXTENSIONS
    raw_items = spec.split(",") if isinstance(spec, str) else list(spec)
    custom: list[str] = []
    seen: set[str] = set()
    for raw in raw_items:
        if not isinstance(raw, str):
            raise ArxivPackError("유효하지 않은 --graphics-ext 항목입니다.")
        item = raw.strip().lower()
        if not item:
            continue
        ext = item if item.startswith(".") else "." + item
        if ".." in ext or not GRAPHICS_EXT_RE.fullmatch(ext):
            raise ArxivPackError(f"유효하지 않은 그래픽스 확장자입니다: {raw!r}")
        if ext not in seen:
            seen.add(ext)
            custom.append(ext)
    if not custom or len(custom) > 32:
        raise ArxivPackError("--graphics-ext에는 1~32개의 유효한 확장자를 쉼표로 지정하세요(예: .png,.pdf,.eps).")
    tail = [e for e in GRAPHICS_EXTENSIONS if e and e not in seen]
    return ("", *custom, *tail)


def _has_custom_include_macro(masked_tex: str) -> bool:
    """Returns True if a macro definition body invokes an include or graphics command."""
    n = len(masked_tex)
    for m in MACRO_DEF_START_RE.finditer(masked_tex):
        cmd = m.group(0)
        pos = m.end()
        while pos < n and masked_tex[pos] in (" ", "\t", "\n"):
            pos += 1
        if cmd in ("\\def", "\\edef", "\\gdef", "\\xdef"):
            brace_open = masked_tex.find("{", pos, min(n, pos + 160))
        else:
            # Skip macro name (`{\foo}` or `\foo`)
            if pos < n and masked_tex[pos] == "{":
                name_end = _find_balanced_brace_end(masked_tex, pos)
                if name_end == -1:
                    continue
                pos = name_end + 1
            elif pos < n and masked_tex[pos] == "\\":
                pos += 1
                while pos < n and (masked_tex[pos].isalpha() or masked_tex[pos] == "@"):
                    pos += 1
            while pos < n and masked_tex[pos] in (" ", "\t", "\n"):
                pos += 1
            if cmd in ("\\NewDocumentCommand", "\\RenewDocumentCommand"):
                if pos < n and masked_tex[pos] == "{":
                    spec_end = _find_balanced_brace_end(masked_tex, pos)
                    if spec_end == -1:
                        continue
                    pos = spec_end + 1
            else:
                # Skip up to two optional `[...]` specs (`[nargs][default]`)
                for _ in range(2):
                    while pos < n and masked_tex[pos] in (" ", "\t", "\n"):
                        pos += 1
                    if pos < n and masked_tex[pos] == "[":
                        br_end = _find_balanced_bracket_end(masked_tex, pos)
                        if br_end == -1:
                            break
                        pos = br_end + 1
                    else:
                        break
            while pos < n and masked_tex[pos] in (" ", "\t", "\n"):
                pos += 1
            brace_open = pos if (pos < n and masked_tex[pos] == "{") else -1
        if brace_open == -1:
            continue
        brace_close = _find_balanced_brace_end(masked_tex, brace_open)
        if brace_close == -1:
            continue
        if INCLUDE_OR_GRAPHICS_CMD_RE.search(masked_tex[brace_open + 1 : brace_close]):
            return True
    return False


def pack_arxiv(
    tex_dir: Path,
    *,
    out_path: Path | None = None,
    main: str | None = None,
    tar_gz: bool = False,
    keep_bib: bool = False,
    dry_run: bool = False,
    force: bool = False,
    allow_missing: bool = False,
    show_snippets: bool = False,
    graphics_extensions: str | list[str] | tuple[str, ...] | None = None,
) -> dict[str, object]:
    """Builds a cleaned arXiv submission closure from `tex_dir` without modifying `tex_dir`."""
    tex_dir = Path(tex_dir)
    resolved_graphics_exts = _resolve_graphics_extensions(graphics_extensions)
    if not dry_run and out_path is None:
        raise ArxivPackError("--dry-run이 아니면 --out <출력 경로>를 지정해야 합니다.")

    root_fd = _open_root_dir_fd(tex_dir)
    try:
        src_resolved = _real_path_from_fd(root_fd, tex_dir)
        out_resolved: Path | None = None
        if out_path is not None:
            out_path = Path(out_path)
            out_resolved = _check_out_existing_no_symlinks(out_path)
            if (
                out_resolved == src_resolved
                or src_resolved in out_resolved.parents
                or out_resolved in src_resolved.parents
            ):
                raise ArxivPackError("출력 경로와 원본 <tex-dir>은 서로 겹치거나 포함 관계일 수 없습니다.")
            if ".git" in out_resolved.parts:
                raise ArxivPackError(".git 디렉터리 아래에는 출력할 수 없습니다.")

        inventory = _scan_source_inventory(root_fd)
        main_rel = _detect_main_tex(root_fd, inventory, main)

        # 1. Walk reachable `.tex` and local style (`.sty`/`.cls`/`.bbx`/`.cbx`) closure,
        #    stripping comments (and post-\end{document} in main) BEFORE scanning references.
        scan_queue: list[tuple[str, int]] = [(main_rel, 0)]
        stripped_text: dict[str, str] = {}
        masked_text: dict[str, str] = {}
        total_stripped_comments = 0
        post_doc_lines_stripped = 0
        stripped_hits: list[dict[str, object]] = []
        missing_assets: list[str] = []
        missing_seen: set[str] = set()

        graphics_paths: list[str] = []
        graphics_refs: list[tuple[str, str]] = []
        extra_assets: set[str] = set()
        bib_targets: set[str] = set()
        explicit_bbl_targets: set[str] = set()
        uses_bibliography = False
        catcode_files: list[str] = []
        custom_macro_files: list[str] = []
        dynamic_ref_files: list[str] = []

        def note_missing(ref: str) -> None:
            if ref not in missing_seen:
                missing_seen.add(ref)
                missing_assets.append(ref)

        def enqueue_tex_like(rel: str, depth: int) -> None:
            if depth > MAX_INCLUDE_DEPTH:
                raise ArxivPackError(f"최대 포함 깊이({MAX_INCLUDE_DEPTH})를 초과했습니다: {rel}")
            if rel not in stripped_text:
                scan_queue.append((rel, depth))

        while scan_queue:
            cur_rel, cur_depth = scan_queue.pop(0)
            if cur_rel in stripped_text:
                continue
            if cur_depth > MAX_INCLUDE_DEPTH:
                raise ArxivPackError(f"최대 포함 깊이({MAX_INCLUDE_DEPTH})를 초과했습니다: {cur_rel}")

            raw_text = _read_rel_text(root_fd, cur_rel)
            cleaned, count, flags = strip_tex_comments(raw_text, cur_rel, show_snippets=show_snippets)
            if cur_rel == main_rel:
                cleaned, post_doc_lines_stripped, post_hits = _truncate_after_end_document(
                    cleaned, cur_rel, show_snippets=show_snippets
                )
                flags.extend(post_hits)

            stripped_text[cur_rel] = cleaned
            masked = _mask_verbatim_for_scanning(cleaned)
            masked_text[cur_rel] = masked
            total_stripped_comments += count
            stripped_hits.extend(flags)
            if CATCODE_RE.search(masked):
                catcode_files.append(cur_rel)
            if _has_custom_include_macro(masked):
                custom_macro_files.append(cur_rel)

            cur_dir = cur_rel.rsplit("/", 1)[0] if "/" in cur_rel else ""
            is_tex_file = cur_rel.lower().endswith(".tex")
            include_exts = ("", ".tex") if is_tex_file else ("", ".tex", ".sty", ".def", ".clo", ".fd")

            # Braced `\input`, `\include`, `\subfile`, `\InputIfFileExists`
            for m in TEX_INCLUDE_RE.finditer(masked):
                cmd_name = m.group(1)
                target = m.group(2).strip()
                if not target or "\\" in target or "#" in target:
                    if ("\\" in target or "#" in target) and cur_rel not in dynamic_ref_files:
                        dynamic_ref_files.append(cur_rel)
                    continue
                is_subfile = cmd_name == "subfile"
                is_optional = cmd_name == "InputIfFileExists"
                search_bases = (cur_dir, "") if is_subfile and cur_dir else ("", cur_dir)
                found = None
                for base in dict.fromkeys(search_bases):
                    found = _resolve_existing_candidate(inventory, base, target, include_exts)
                    if found is not None:
                        break
                if found is not None:
                    if found.lower().endswith(TEX_LIKE_EXTENSIONS):
                        enqueue_tex_like(found, cur_depth + 1)
                    else:
                        extra_assets.add(found)
                        if found.lower().endswith(".bbl"):
                            explicit_bbl_targets.add(found)
                elif not is_optional and is_tex_file:
                    note_missing(target)

            # Unbraced `\input foo`
            for m in TEX_UNBRACED_INPUT_RE.finditer(masked):
                target = m.group(1).strip()
                if not target or "#" in target:
                    if "#" in target and cur_rel not in dynamic_ref_files:
                        dynamic_ref_files.append(cur_rel)
                    continue
                found = None
                for base in dict.fromkeys(("", cur_dir)):
                    found = _resolve_existing_candidate(inventory, base, target, include_exts)
                    if found is not None:
                        break
                if found is not None:
                    if found.lower().endswith(TEX_LIKE_EXTENSIONS):
                        enqueue_tex_like(found, cur_depth + 1)
                    else:
                        extra_assets.add(found)
                        if found.lower().endswith(".bbl"):
                            explicit_bbl_targets.add(found)
                elif is_tex_file:
                    note_missing(target)

            # `\import`, `\subimport`, `\includefrom`, `\subincludefrom`
            for m in TEX_IMPORT_RE.finditer(masked):
                is_sub = bool(m.group(1))
                imp_dir = m.group(2).strip()
                imp_file = m.group(3).strip()
                if not imp_file or "\\" in imp_dir or "\\" in imp_file or "#" in imp_dir or "#" in imp_file:
                    if (
                        "\\" in imp_dir or "\\" in imp_file or "#" in imp_dir or "#" in imp_file
                    ) and cur_rel not in dynamic_ref_files:
                        dynamic_ref_files.append(cur_rel)
                    continue
                base = f"{cur_dir}/{imp_dir}" if (is_sub and cur_dir) else imp_dir
                found = _resolve_existing_candidate(inventory, base, imp_file, include_exts)
                if found is not None:
                    if found.lower().endswith(TEX_LIKE_EXTENSIONS):
                        enqueue_tex_like(found, cur_depth + 1)
                    else:
                        extra_assets.add(found)
                        if found.lower().endswith(".bbl"):
                            explicit_bbl_targets.add(found)
                elif is_tex_file:
                    note_missing(f"{imp_dir}{imp_file}")

            # `\graphicspath` (record in declaration order)
            for gp_m in GRAPHICS_PATH_RE.finditer(masked):
                for item_m in GRAPHICS_PATH_ITEM_RE.finditer(gp_m.group(1)):
                    gp = item_m.group(1).strip()
                    if not gp:
                        continue
                    norm_gp = _normalize_graphics_path(gp)
                    if norm_gp not in graphics_paths:
                        graphics_paths.append(norm_gp)

            # Record graphics refs to resolve once all `\graphicspath` declarations are collected
            for g_m in INCLUDE_GRAPHICS_RE.finditer(masked):
                target = g_m.group(1).strip()
                if target and "\\" not in target and "#" not in target:
                    graphics_refs.append((cur_dir, target))
                elif ("\\" in target or "#" in target) and cur_rel not in dynamic_ref_files:
                    dynamic_ref_files.append(cur_rel)

            # Local `.cls`
            for cls_m in DOCUMENTCLASS_RE.finditer(masked):
                cls_name = cls_m.group(1).strip()
                if cls_name and "\\" not in cls_name:
                    found = _resolve_existing_candidate(inventory, "", cls_name, (".cls", ""))
                    if found:
                        enqueue_tex_like(found, cur_depth + 1)

            # Local `.sty` and biblatex `.bbx`/`.cbx`
            for pkg_m in USEPACKAGE_RE.finditer(masked):
                opts = pkg_m.group(1) or ""
                pkgs = pkg_m.group(2)
                for raw_pkg in pkgs.split(","):
                    pkg = raw_pkg.strip()
                    if not pkg or "\\" in pkg:
                        continue
                    found = _resolve_existing_candidate(inventory, "", pkg, (".sty", ""))
                    if found:
                        enqueue_tex_like(found, cur_depth + 1)
                    if pkg == "biblatex" and opts:
                        for st_m in BIBLATEX_STYLE_OPT_RE.finditer(opts):
                            st_name = st_m.group(1)
                            for ext in (".bbx", ".cbx"):
                                f_st = _resolve_existing_candidate(inventory, "", st_name, (ext,))
                                if f_st:
                                    enqueue_tex_like(f_st, cur_depth + 1)

            # Local `.bst`
            for bst_m in BIBSTYLE_RE.finditer(masked):
                bst = bst_m.group(1).strip()
                if bst and "\\" not in bst:
                    found = _resolve_existing_candidate(inventory, "", bst, (".bst", ""))
                    if found:
                        extra_assets.add(found)

            # Bibliography files
            for bib_m in BIBLIOGRAPHY_RE.finditer(masked):
                uses_bibliography = True
                for raw_bib in bib_m.group(1).split(","):
                    bib = raw_bib.strip()
                    if not bib or "\\" in bib:
                        continue
                    found = _resolve_existing_candidate(inventory, "", bib, (".bib", ""))
                    if found:
                        bib_targets.add(found)

            for addbib_m in ADDBIBRESOURCE_RE.finditer(masked):
                uses_bibliography = True
                bib = addbib_m.group(1).strip()
                if bib and "\\" not in bib:
                    found = _resolve_existing_candidate(inventory, "", bib, ("", ".bib"))
                    if found:
                        bib_targets.add(found)

            if CITE_USAGE_RE.search(masked):
                uses_bibliography = True

        # 2. Resolve graphics references using declaration-order `\graphicspath` + root `""`.
        if "" not in graphics_paths:
            graphics_paths.append("")
        for cur_dir, target in graphics_refs:
            search_bases = list(graphics_paths)
            if cur_dir and cur_dir not in search_bases:
                search_bases.append(cur_dir)
            found = None
            for base in search_bases:
                found = _resolve_existing_candidate(inventory, base, target, resolved_graphics_exts)
                if found is not None:
                    break
            if found is not None:
                if found.lower().endswith(TEX_LIKE_EXTENSIONS):
                    if found not in stripped_text:
                        raw_t = _read_rel_text(root_fd, found)
                        cleaned_t, cnt_t, fl_t = strip_tex_comments(raw_t, found, show_snippets=show_snippets)
                        stripped_text[found] = cleaned_t
                        total_stripped_comments += cnt_t
                        stripped_hits.extend(fl_t)
                else:
                    extra_assets.add(found)
            else:
                note_missing(target)

        if missing_assets and not allow_missing:
            raise ArxivPackError(
                f"찾지 못한 참조 파일 {len(missing_assets)}건이 있습니다({', '.join(missing_assets[:10])}). "
                "누락된 파일을 보완하거나 의도한 생략이면 --allow-missing을 지정하세요."
            )

        # 3. `.bbl` & `.bib` policy: check `<main_stem>.bbl` (and root `<jobname>.bbl` when main is nested)
        #    plus any explicitly `\input`-ed `.bbl` — NEVER `<bib_stem>.bbl`!
        main_stem = main_rel[:-4] if main_rel.lower().endswith(".tex") else main_rel
        main_bbl_candidates = [main_stem + ".bbl"]
        if "/" in main_stem:
            root_job_bbl = main_stem.rsplit("/", 1)[1] + ".bbl"
            if root_job_bbl not in main_bbl_candidates:
                main_bbl_candidates.append(root_job_bbl)
        for cand_bbl in main_bbl_candidates:
            if cand_bbl in inventory:
                explicit_bbl_targets.add(cand_bbl)
                extra_assets.add(cand_bbl)

        bbl_present = bool(explicit_bbl_targets)
        if keep_bib or not bbl_present:
            extra_assets.update(bib_targets)

        # 4. Assemble bundled file list, enforce file/byte caps without holding binary bytes in RAM,
        #    decode strict UTF-8 text assets, and scan surviving bundled text for leaks.
        all_included_set = set(stripped_text) | extra_assets
        included_files = sorted(all_included_set)
        if len(included_files) > MAX_TOTAL_FILES:
            raise ArxivPackError(f"포함 파일 수가 상한({MAX_TOTAL_FILES}개)을 초과했습니다: {len(included_files)}개")

        text_payloads: dict[str, bytes] = {}
        remaining_hits: list[dict[str, object]] = []
        total_bytes = 0

        for rel in included_files:
            if rel in stripped_text:
                text_content = stripped_text[rel]
                encoded = text_content.encode("utf-8")
                text_payloads[rel] = encoded
                total_bytes += len(encoded)
                remaining_hits.extend(
                    _scan_text_hits(text_content, rel, REMAINING_LEAK_RULES, show_snippets=show_snippets)
                )
            elif rel.lower().endswith(STRICT_UTF8_TEXT_EXTENSIONS):
                text_content = _read_rel_text(root_fd, rel)
                encoded = text_content.encode("utf-8")
                text_payloads[rel] = encoded
                total_bytes += len(encoded)
                remaining_hits.extend(
                    _scan_text_hits(text_content, rel, REMAINING_LEAK_RULES, show_snippets=show_snippets)
                )
            else:
                # Binary asset: only `fstat` during dry-run/planning; streamed in 64 KiB chunks during write.
                total_bytes += _stat_rel_file_size(root_fd, rel, limit=MAX_FILE_BYTES)

            if total_bytes > MAX_TOTAL_BYTES:
                raise ArxivPackError("전체 번들 크기 상한(256 MiB)을 초과했습니다.")

        excluded_files = sorted(f for f in inventory if f not in all_included_set)

        warnings: list[str] = []
        if uses_bibliography and not bbl_present:
            warnings.append(
                f"컴파일된 .bbl 파일({main_bbl_candidates[0]})이 없습니다. arXiv 제출에는 .bbl 포함이 필요합니다. "
                "임시 디렉터리에서 `latexmk -pdf -interaction=nonstopmode -halt-on-error -no-shell-escape -norc`로 "
                ".bbl을 생성한 뒤 다시 패키징하세요."
            )
        if missing_assets:
            warnings.append(f"찾지 못한 참조 파일 {len(missing_assets)}건: {', '.join(missing_assets[:10])}")
        if remaining_hits:
            warnings.append(
                f"번들에 남아 있는 본문에서 민감/미완성 패턴 {len(remaining_hits)}건이 감지되었습니다"
                "(remaining_hits 확인)."
            )

        notices: list[str] = []
        if catcode_files:
            sample = ", ".join(catcode_files[:5])
            notices.append(
                f"동적 \\catcode 변경이 감지되었습니다({sample}). 정적 주석·매크로 탐색이 불완전할 수 있으므로 "
                "임시 디렉터리에서 `latexmk -pdf -interaction=nonstopmode -halt-on-error -no-shell-escape -norc`로 "
                "번들 컴파일 결과를 확인하세요."
            )
        macro_affected = list(dict.fromkeys([*custom_macro_files, *dynamic_ref_files]))
        if macro_affected:
            sample = ", ".join(macro_affected[:5])
            notices.append(
                f"사용자 정의 include/graphics 매크로 또는 매크로 확장 경로가 감지되었습니다({sample}). "
                "정적 탐색이 일부 참조 파일을 놓칠 수 있으므로 excluded_files와 번들 컴파일 결과를 확인하세요."
            )

        fmt = "dry-run" if dry_run else ("tar.gz" if tar_gz else "dir")
        if not dry_run:
            if out_path is None:
                raise ArxivPackError("--dry-run이 아니면 --out <출력 경로>를 지정해야 합니다.")
            if tar_gz:
                _write_deterministic_tar_gz(out_path, root_fd, included_files, text_payloads)
            else:
                _write_clean_directory(out_path, root_fd, included_files, text_payloads, force=force)

        tex_files = sorted(p for p in stripped_text if p.lower().endswith(".tex"))
        return {
            "source_dir": str(src_resolved),
            "main": main_rel,
            "out": str(out_resolved) if out_resolved is not None else None,
            "format": fmt,
            "dry_run": bool(dry_run),
            "bbl_present": bbl_present,
            "uses_bibliography": uses_bibliography,
            "total_bytes": total_bytes,
            "tex_files": tex_files,
            "included_files": included_files,
            "excluded_files": excluded_files,
            "missing_assets": missing_assets,
            "stripped_comments": total_stripped_comments,
            "post_document_lines_stripped": post_doc_lines_stripped,
            "stripped_hits": stripped_hits,
            "flagged_comments": stripped_hits,
            "remaining_hits": remaining_hits,
            "warnings": warnings,
            "notices": notices,
        }
    finally:
        os.close(root_fd)


def _format_hit_line(item: dict[str, object]) -> str:
    base = f"    - {item['file']}:{item['line']} [{item['category']}]"
    if "preview" in item:
        return f"{base} {item['preview']}"
    return base


def format_report(report: dict[str, object]) -> str:
    mode = "DRY-RUN" if report["dry_run"] else str(report["format"]).upper()
    lines = [
        f"arXiv Pack [{mode}] — main: {report['main']}",
        f"  included: {len(report['included_files'])} files ({len(report['tex_files'])} .tex, "
        f"{report.get('total_bytes', 0)} bytes), "
        f"excluded: {len(report['excluded_files'])} files, "
        f"stripped comments: {report['stripped_comments']}",
        f"  bbl_present: {report['bbl_present']}"
        + (
            f"  post_doc_lines_stripped: {report['post_document_lines_stripped']}"
            if report.get("post_document_lines_stripped")
            else ""
        )
        + (f"  out: {report['out']}" if report.get("out") else ""),
    ]
    warnings = report.get("warnings") or []
    for w in warnings:
        lines.append(f"  WARNING: {w}")
    notices = report.get("notices") or []
    for n in notices:
        lines.append(f"  NOTICE: {n}")
    stripped_hits = report.get("stripped_hits") or []
    if stripped_hits:
        lines.append(f"  stripped_hits ({len(stripped_hits)}):")
        for item in stripped_hits[:20]:
            lines.append(_format_hit_line(item))
        if len(stripped_hits) > 20:
            lines.append(f"    ... (+{len(stripped_hits) - 20} more)")
    remaining_hits = report.get("remaining_hits") or []
    if remaining_hits:
        lines.append(f"  remaining_hits ({len(remaining_hits)}):")
        for item in remaining_hits[:20]:
            lines.append(_format_hit_line(item))
        if len(remaining_hits) > 20:
            lines.append(f"    ... (+{len(remaining_hits) - 20} more)")
    return "\n".join(lines)


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Safe read-only arXiv cleanup packer")
    p.add_argument("tex_dir", type=Path)
    p.add_argument("--out", type=Path)
    p.add_argument("--main")
    p.add_argument("--tar-gz", action="store_true", dest="tar_gz")
    p.add_argument("--keep-bib", action="store_true", dest="keep_bib")
    p.add_argument("--dry-run", action="store_true", dest="dry_run")
    p.add_argument("--force", action="store_true", dest="force")
    p.add_argument("--allow-missing", action="store_true", dest="allow_missing")
    p.add_argument("--show-snippets", action="store_true", dest="show_snippets")
    p.add_argument("--graphics-ext", dest="graphics_ext")
    p.add_argument("--json", action="store_true")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    try:
        report = pack_arxiv(
            args.tex_dir,
            out_path=args.out,
            main=args.main,
            tar_gz=args.tar_gz,
            keep_bib=args.keep_bib,
            dry_run=args.dry_run,
            force=args.force,
            allow_missing=args.allow_missing,
            show_snippets=args.show_snippets,
            graphics_extensions=args.graphics_ext,
        )
    except ArxivPackError as e:
        print(str(e), file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report, ensure_ascii=True))
    else:
        print(format_report(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
