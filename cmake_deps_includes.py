"""
cmake_deps_includes.py - Find #include lines in C and C++ files.

This is not a preprocessor: conditions are recorded as text and macros are
not expanded. Comments, strings, raw strings and line continuations are
handled, so that only real directives count.
"""
from __future__ import annotations

import bisect
import codecs
import re
from dataclasses import dataclass
from pathlib import Path
from typing import List, Tuple

_SPLICE_RE = re.compile(r"\\[ \t]*\n")
# In order of precedence. Group 1 is dropped, everything else is kept as it is.
_SKIP_RE = re.compile(r"""
    ^[^\S\n]*\#[^\S\n]*(?:include(?:_next)?|import)[^\S\n]*(?:"[^"\n]*"|<[^>\n]*>)
  | ( //[^\n]*
    | /\*.*?(?:\*/|\Z)
    | \b(?:u8|[uUL])?R"(?P<delimiter>[^\s()\\"]{0,16})\(.*?\)(?P=delimiter)"
    )
  | "(?:\\.|[^"\\\n])*"
  | \b\d(?:'?[\w.])*                 # 1'000 is a number, not a character
  | '(?:\\.|[^'\\\n])+'
""", re.X | re.M | re.S)
_DIRECTIVE_RE = re.compile(r"^[^\S\n]*#[^\S\n]*([a-z_]+)[^\S\n]*(.*)$", re.M)
_TARGET_RE = re.compile(r'"([^"]*)"|<([^>]*)>')
_SIMPLE_RE = re.compile(r"!?(?:defined\(\w+\)|\w+)")
_DEFINED_RE = re.compile(r"\bdefined\s*(?:\(\s*(\w+)\s*\)|(\w+))")
_NOT_DEFINED_RE = re.compile(r"!\s*defined\((\w+)\)")


@dataclass(frozen=True)
class Include:
    """One #include line; `name` is the macro if `macro` is set."""
    name: str
    line: int
    quoted: bool = True
    macro: bool = False
    terms: Tuple[str, ...] = ()  # preprocessor conditions that all have to hold

    @property
    def condition(self) -> str:
        return join_conditions(self.terms)


def join_conditions(terms: Tuple[str, ...]) -> str:
    terms = tuple(dict.fromkeys(terms))
    if len(terms) == 1:
        return terms[0]
    return " && ".join(t if _SIMPLE_RE.fullmatch(t) or t.startswith("!(") else f"({t})"
                       for t in terms)


def _negate(condition: str) -> str:
    if _SIMPLE_RE.fullmatch(condition):
        return condition[1:] if condition.startswith("!") else f"!{condition}"
    return f"!({condition})"


def _condition(name: str, text: str) -> str:
    if name in ("ifdef", "elifdef"):
        return f"defined({text.split()[0]})" if text else ""
    if name in ("ifndef", "elifndef"):
        return f"!defined({text.split()[0]})" if text else ""
    return _DEFINED_RE.sub(lambda m: f"defined({m.group(1) or m.group(2)})", " ".join(text.split()))


def read_text(path: Path) -> str:
    """Text of a source file; Windows tools also write UTF-16."""
    data = path.read_bytes()
    utf16 = data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))
    return data.decode("utf-16" if utf16 else "utf-8-sig", errors="replace")


def scan_includes(text: str) -> List[Include]:
    """All #include, #include_next and #import lines, except those in #if 0."""
    if "include" not in text and "import" not in text:
        return []
    text = text.replace("\r\n", "\n")
    # Join continued lines; `removed` holds the positions where a line is missing.
    removed: List[int] = []
    parts: List[str] = []
    end = length = 0
    for m in _SPLICE_RE.finditer(text):
        parts.append(text[end:m.start()])
        length += m.start() - end
        removed.append(length)
        end = m.end()
    # Comments become spaces, because dropping them would shift the positions.
    text = _SKIP_RE.sub(_blank, "".join(parts) + text[end:])

    out: List[Include] = []
    blocks: List[List[str]] = []  # per open #if: negated earlier branches + current condition
    directives = [m for m in _DIRECTIVE_RE.finditer(text) if m.group(1) != "pragma"]
    line, position = 1, 0
    for i, m in enumerate(directives):
        name, rest = m.group(1), m.group(2).strip()
        line += text.count("\n", position, m.start())
        position = m.start()
        if name in ("if", "ifdef", "ifndef"):
            condition = _condition(name, rest)
            guard = _NOT_DEFINED_RE.fullmatch(condition)
            if i == 0 and guard and _defines(directives, 1, guard.group(1)):
                condition = ""  # include guard
            blocks.append([condition])
        elif name in ("elif", "elifdef", "elifndef", "else"):
            if blocks:
                blocks[-1][-1] = _negate(blocks[-1][-1]) if blocks[-1][-1] else ""
                blocks[-1].append(_condition(name, rest) if name != "else" else "")
        elif name == "endif":
            if blocks:
                blocks.pop()
        elif name in ("include", "include_next", "import"):
            terms = tuple(t for block in blocks for t in block if t and t != "!0")
            if "0" in terms or not rest:
                continue
            target = _TARGET_RE.match(rest)
            number = line + bisect.bisect_right(removed, m.start() - 1)
            if target:
                quoted = target.group(1) is not None
                out.append(Include(target.group(1) if quoted else target.group(2), number, quoted,
                                   terms=terms))
            else:
                out.append(Include(rest.split()[0], number, quoted=False, macro=True, terms=terms))
    return out


def _blank(m: "re.Match[str]") -> str:
    """Replace comments and raw strings by spaces, keeping line breaks and length."""
    if m.group(1) is None:
        return m.group(0)
    return re.sub(r"[^\n]", " ", m.group(0))


def _defines(directives: List["re.Match[str]"], index: int, name: str) -> bool:
    if index >= len(directives):
        return False
    m = directives[index]
    return m.group(1) == "define" and m.group(2).split()[:1] == [name]
