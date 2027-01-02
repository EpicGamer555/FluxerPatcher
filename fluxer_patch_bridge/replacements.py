"""Text replacement primitives shared by the patch engine and the asar writer.

A replacement entry is either an exact-text change::

    {"old": "x=50", "new": "x=100", "old_count": 1}

or a regex change that survives minifier identifier churn between Fluxer
builds (bundlers rename ``te`` -> ``tt``, ``E`` -> ``M`` on every rebuild)::

    {"old_regex": "tickHost\\(e\\)\\{\\(0,([\\w$]+)\\.IS\\)...",
     "new": "tickHost(e){...;(0,{{1}}.IS)...,", "old_count": 1}

In the regex form ``{{N}}`` inside ``new`` expands to capture group ``N`` of
the match, so the replacement keeps whatever identifier the build used.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Any

REF_RE = re.compile(r"\{\{(\d+)\}\}")

# change_state() verdicts
READY = "ready"        # the old text (or regex) still matches: needs applying
APPLIED = "applied"    # the new text is already present
PARTIAL = "partial"    # some replacements applied, some still match
MISSING = "missing"    # neither old nor new text found: build changed the code


def is_regex(change: dict[str, Any]) -> bool:
    return change.get("old_regex") is not None


@lru_cache(maxsize=256)
def _compile_pattern(source: str) -> re.Pattern[str]:
    return re.compile(source)


def _compiled(change: dict[str, Any]) -> re.Pattern[str]:
    return _compile_pattern(str(change["old_regex"]))


def _expand(template: str, match: re.Match) -> str:
    def replace(ref: re.Match) -> str:
        index = int(ref.group(1))
        try:
            value = match.group(index)
        except IndexError as error:
            raise ValueError(
                f"replacement new text references group {{{{{index}}}}} but old_regex has {match.re.groups} group(s)"
            ) from error
        return value or ""
    return REF_RE.sub(replace, template)


def change_count(text: str, change: dict[str, Any]) -> int:
    """Number of places the change's old text / regex matches in ``text``."""
    if is_regex(change):
        return sum(1 for _ in _compiled(change).finditer(text))
    old = change.get("old")
    if not isinstance(old, str) or not old:
        return 0
    return text.count(old)


def is_deletion(change: dict[str, Any]) -> bool:
    """True for a replacement that deletes its old text (empty ``new``)."""
    return change.get("new") == ""


def apply_change(text: str, change: dict[str, Any]) -> str:
    """Apply one replacement entry to ``text`` (all occurrences)."""
    new = change.get("new", "")
    if is_regex(change):
        return _compiled(change).sub(lambda match: _expand(str(new), match), text)
    return text.replace(str(change.get("old", "")), str(new))


def _template_count(text: str, parts: list[str]) -> int:
    """Count ``parts[0] ... parts[1] ...`` in order (greedy-free, like ``.*?``).

    Plain ``str.find`` instead of a ``.*?`` DOTALL regex: on multi-megabyte
    renderer chunks the regex engine is ~100x slower for the same answer.
    """
    parts = [part for part in parts if part]
    if not parts:
        return 0
    first, rest = parts[0], parts[1:]
    count = 0
    pos = 0
    while True:
        start = text.find(first, pos)
        if start < 0:
            return count
        cursor = start + len(first)
        for part in rest:
            found = text.find(part, cursor)
            if found < 0:
                # A later ``first`` starts even further right, so nothing after
                # this point can complete either.
                return count
            cursor = found + len(part)
        count += 1
        pos = cursor


def new_text_count(text: str, change: dict[str, Any]) -> int:
    """Number of places the replacement's ``new`` text appears in ``text``."""
    new = change.get("new")
    if not isinstance(new, str) or new == "":
        return 0
    if "{{" not in new:
        return text.count(new)
    return _template_count(text, REF_RE.split(new)[0::2])


def new_text_present(text: str, change: dict[str, Any]) -> bool:
    """True when the replacement's ``new`` text already appears in ``text``.

    ``{{N}}`` placeholders become a short wildcard so a build using a
    different minified identifier still matches.  A deletion (empty ``new``)
    is present once the old text is gone.
    """
    if change.get("new") == "":
        return change_count(text, change) == 0
    return new_text_count(text, change) > 0


def change_state(text: str, change: dict[str, Any]) -> str:
    """Classify one replacement entry against the current file content."""
    count = change_count(text, change)
    expected = change.get("old_count")
    if is_deletion(change):
        if count == 0:
            return APPLIED
        if expected is None or count == int(expected):
            return READY
        return MISSING
    new_count = new_text_count(text, change)
    if new_count > 0:
        if expected is None or new_count >= int(expected):
            return APPLIED
        return MISSING
    if count > 0 and (expected is None or count == int(expected)):
        return READY
    return MISSING


def replacement_problem(text: str, replacements: list[dict[str, Any]]) -> str | None:
    """Return the first mismatch for a list of replacements, or None.

    Mirrors what ``apply_change`` will do: replacements are chained in order
    over a working copy of ``text``.
    """
    seen = text
    for change in replacements:
        new = change.get("new")
        if not isinstance(new, str):
            return "replacement entries require old text and a new string"
        if is_regex(change):
            regex = change.get("old_regex")
            if not isinstance(regex, str) or not regex:
                return "replacement entries require a non-empty old_regex"
            try:
                compiled = re.compile(regex)
            except re.error as error:
                return f"invalid old_regex: {error}"
            for ref in REF_RE.findall(new):
                if int(ref) > compiled.groups:
                    return (
                        f"replacement new text references group {{{{{ref}}}}} "
                        f"but old_regex has {compiled.groups} group(s)"
                    )
            occurrences = sum(1 for _ in compiled.finditer(seen))
            shown = regex
        else:
            old = change.get("old")
            if not isinstance(old, str) or not old:
                return "replacement entries require non-empty old and new text"
            occurrences = seen.count(old)
            shown = old
        if occurrences == 0:
            return f"replacement text was not found: {shown[:80]!r}"
        expected = change.get("old_count")
        if expected is not None and occurrences != int(expected):
            return f"expected {expected} occurrence(s), found {occurrences}: {shown[:80]!r}"
        seen = apply_change(seen, change)
    return None
