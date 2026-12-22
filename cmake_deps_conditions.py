"""
cmake_deps_conditions.py - Conditions under which a CMake command applies.

Conditions stay text: nothing is evaluated or simplified beyond dropping
duplicates. A condition is a tuple of terms that all have to hold; an empty
tuple means "always". join_terms() turns it into readable text.
"""
from __future__ import annotations

import re
from typing import Iterable, List, Optional, Sequence, Tuple

Terms = Tuple[str, ...]

_NEEDS_QUOTES_RE = re.compile(r'[\s;"]')
# Conditions that can be stated without evaluating anything, e.g. $<CONFIG:Debug>
_SIMPLE_GENEX_CONDITION_RE = re.compile(r"\$<((?:CONFIG|PLATFORM_ID):[^$<>:]+)>")
_GENEX_WRAPPERS = ("BUILD_INTERFACE", "INSTALL_INTERFACE", "LINK_ONLY")


# --------------------------------------------------------------------------- #
# Condition text
# --------------------------------------------------------------------------- #
def merge_terms(*groups: Iterable[str]) -> Terms:
    """All terms in order, without duplicates."""
    return tuple(dict.fromkeys(term for group in groups for term in group))


def _text(args: Sequence[str]) -> str:
    """Arguments of if() as text, e.g. ["(", "A", "OR", "B", ")"] -> "(A OR B)"."""
    out = ""
    for arg in args:
        if arg not in "()" and _NEEDS_QUOTES_RE.search(arg) or not arg:
            arg = '"' + arg.replace('"', '\\"') + '"'
        separator = "" if not out or out.endswith("(") or arg == ")" else " "
        out += separator + arg
    return out


def _split_top_level(args: Sequence[str], operator: str) -> List[List[str]]:
    """Split `args` at `operator`, ignoring parenthesized parts."""
    parts: List[List[str]] = [[]]
    depth = 0
    for arg in args:
        depth += {"(": 1, ")": -1}.get(arg, 0)
        if arg == operator and depth == 0:
            parts.append([])
        else:
            parts[-1].append(arg)
    return parts


def _terms(args: Sequence[str]) -> Terms:
    """Terms of an if() condition; a top-level OR is a single, parenthesized term."""
    if not args:
        return ()
    if len(_split_top_level(args, "OR")) > 1:
        return (f"({_text(args)})",)
    return merge_terms(_text(part) for part in _split_top_level(args, "AND"))


def _negated(args: Sequence[str]) -> Terms:
    if not args:
        return ()
    if any(len(_split_top_level(args, op)) > 1 for op in ("AND", "OR")):
        return (f"NOT ({_text(args)})",)
    if args[0] == "NOT":
        return (_text(args[1:]),)
    return (f"NOT {_text(args)}",)


def _is_parenthesized(text: str) -> bool:
    """Whether the first '(' of `text` is closed by its last character."""
    if not text.startswith("("):
        return False
    depth = 0
    for i, ch in enumerate(text):
        depth += {"(": 1, ")": -1}.get(ch, 0)
        if depth == 0:
            return i == len(text) - 1
    return False


def join_terms(terms: Terms) -> str:
    if len(terms) == 1 and _is_parenthesized(terms[0]):
        return terms[0][1:-1]
    return " AND ".join(terms)


class ConditionStack:
    """Tracks the open if() blocks of a file on top of an inherited condition."""

    def __init__(self, inherited: Terms = ()):
        self.inherited = inherited
        # Per open if(): negated conditions of the earlier branches, current terms
        self._blocks: List[Tuple[Terms, Terms]] = []
        self._branch_args: List[Sequence[str]] = []
        self.terms = inherited

    @property
    def local_terms(self) -> Terms:
        """Terms from the if() blocks of this file only."""
        return merge_terms(*(earlier + current for earlier, current in self._blocks))

    def feed(self, name: str, args: Sequence[str]) -> bool:
        """Process a command with unexpanded arguments; False if it is not part of if()."""
        if name == "if":
            self._blocks.append(((), _terms(args)))
            self._branch_args.append(args)
        elif name in ("elseif", "else"):
            if self._blocks:
                earlier = self._blocks[-1][0] + _negated(self._branch_args[-1])
                args = args if name == "elseif" else ()  # else(<condition>) is legacy syntax
                self._blocks[-1] = (earlier, _terms(args))
                self._branch_args[-1] = args
        elif name == "endif":
            if self._blocks:
                self._blocks.pop()
                self._branch_args.pop()
        else:
            return False
        self.terms = merge_terms(self.inherited, self.local_terms)
        return True


# --------------------------------------------------------------------------- #
# Generator expressions
# --------------------------------------------------------------------------- #
def split_items(text: str) -> List[str]:
    """Split a ';'-list, keeping generator expressions in one piece."""
    if "$<" not in text:
        return [item for item in text.split(";") if item]
    items, start, depth, i = [], 0, 0, 0
    while i < len(text):
        if text.startswith("$<", i):
            depth += 1
            i += 1
        elif text[i] == ">" and depth:
            depth -= 1
        elif text[i] == ";" and not depth:
            items.append(text[start:i])
            start = i + 1
        i += 1
    items.append(text[start:])
    return [item for item in items if item]


def _genex_end(text: str) -> int:
    """Index after the generator expression at the start of `text`, or -1."""
    depth, i = 0, 0
    while i < len(text):
        if text.startswith("$<", i):
            depth += 1
            i += 1
        elif text[i] == ">":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return -1


def expand_genex(item: str) -> Optional[List[Tuple[str, Terms]]]:
    """Values of `item` with the conditions its generator expressions impose.

    Handles $<$<CONFIG:c>:x>, $<$<PLATFORM_ID:p>:x>, $<BUILD_INTERFACE:x>,
    $<INSTALL_INTERFACE:x> and $<LINK_ONLY:x>, also nested. Returns None for
    everything else: such an expression would have to be evaluated.
    """
    if "$<" not in item:
        return [(item, ())]
    if not item.startswith("$<") or _genex_end(item) != len(item):
        return None
    inner = item[2:-1]
    if inner.startswith("$<"):
        end = _genex_end(inner)
        condition, rest = inner[:end], inner[end:]
        m = _SIMPLE_GENEX_CONDITION_RE.fullmatch(condition)
        if not m or not rest.startswith(":"):
            return None
        term, value = m.group(1), rest[1:]
    else:
        term, _, value = inner.partition(":")
        if term not in _GENEX_WRAPPERS:
            return None
    out: List[Tuple[str, Terms]] = []
    for part in split_items(value):
        expanded = expand_genex(part)
        if expanded is None:
            return None
        out += [(v, merge_terms((term,), terms)) for v, terms in expanded]
    return out
