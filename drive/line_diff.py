"""Bounded, line-based Myers diff for Drive history."""

import re
from typing import NamedTuple


MAX_INPUT_LINES = 60_000
MAX_FRONTIER_STATES = 80_000
MAX_MATCH_STEPS = 300_000
MAX_PREVIEW_ROWS = 500
MAX_PREVIEW_CHARS = 65_536
MAX_LINE_CHARS = 2_048
MAX_UNALIGNED_LINES = 12
CONTEXT_LINES = 3
LINE_END = re.compile(r"\r\n|[\r\n]")


class Span(NamedTuple):
    kind: str
    old_start: int
    old_end: int
    new_start: int
    new_end: int


def split_source(text):
    """Keep line endings so changing them is visible in the diff."""
    lines = []
    start = 0
    for end in LINE_END.finditer(text):
        if len(lines) == MAX_INPUT_LINES:
            return lines, True
        lines.append(text[start:end.end()])
        start = end.end()
    if start < len(text):
        if len(lines) == MAX_INPUT_LINES:
            return lines, True
        lines.append(text[start:])
    return lines, False


def follows_insertion(frontier, diagonal, distance):
    return diagonal == -distance or (
        diagonal != distance and frontier[diagonal - 1] < frontier[diagonal + 1]
    )


def backtrack(trace, old_end, new_end):
    spans = []
    for distance in range(len(trace) - 1, 0, -1):
        frontier = trace[distance]
        diagonal = old_end - new_end
        insert = follows_insertion(frontier, diagonal, distance)
        previous_diagonal = diagonal + 1 if insert else diagonal - 1
        old_start = frontier[previous_diagonal]
        new_start = old_start - previous_diagonal
        old_match = old_start + (not insert)
        new_match = new_start + insert
        if old_match < old_end:
            spans.append(Span("context", old_match, old_end, new_match, new_end))
        spans.append(Span("add" if insert else "remove", old_start, old_match, new_start, new_match))
        old_end, new_end = old_start, new_start
    if old_end:
        spans.append(Span("context", 0, old_end, 0, new_end))
    return reversed(spans)


def myers(old, new):
    """Return a shortest edit path, or None if the comparison exceeds its budget."""
    old_size, new_size = len(old), len(new)
    if not old_size:
        return [Span("add", 0, 0, 0, new_size)] if new_size else []
    if not new_size:
        return [Span("remove", 0, old_size, 0, 0)]

    frontier = {1: 0}
    trace = []
    states = MAX_FRONTIER_STATES
    match_steps = MAX_MATCH_STEPS
    for distance in range(old_size + new_size + 1):
        # Retaining each frontier makes backtracking simple and bounds its memory.
        states -= distance + 1
        if states < 0:
            return None
        trace.append(frontier)
        next_frontier = {}
        for diagonal in range(-distance, distance + 1, 2):
            if follows_insertion(frontier, diagonal, distance):
                x = frontier[diagonal + 1]
            else:
                x = frontier[diagonal - 1] + 1
            y = x - diagonal
            while x < old_size and y < new_size and old[x] == new[y]:
                match_steps -= 1
                if match_steps < 0:
                    return None
                x += 1
                y += 1
            if x >= old_size and y >= new_size:
                return backtrack(trace, x, y)
            next_frontier[diagonal] = x
        frontier = next_frontier
    return None


def trim_equal_edges(old, new):
    shorter = min(len(old), len(new))
    leading = 0
    while leading < shorter and old[leading] == new[leading]:
        leading += 1
    trailing = 0
    while leading + trailing < shorter and old[-trailing - 1] == new[-trailing - 1]:
        trailing += 1
    return leading, trailing


def comparisons(old, new):
    leading, trailing = trim_equal_edges(old, new)
    old_end, new_end = len(old) - trailing, len(new) - trailing
    # Compare compact IDs in the frontier. Comparing raw strings there could
    # repeatedly scan multi-megabyte lines in generated code.
    symbols = {}
    old_ids = [symbols.setdefault(line, len(symbols)) for line in old[leading:old_end]]
    new_ids = [symbols.setdefault(line, len(symbols)) for line in new[leading:new_end]]
    changes = myers(old_ids, new_ids)
    limited = changes is None
    if limited:
        # Leave room for changes from both versions in a large replacement.
        removed = min(len(old_ids), MAX_UNALIGNED_LINES)
        added = min(len(new_ids), MAX_UNALIGNED_LINES)
        changes = [
            Span("remove", 0, removed, 0, 0),
            Span("add", removed, removed, 0, added),
        ]
    spans = []
    if leading:
        spans.append(Span("context", 0, leading, 0, leading))
    spans.extend(Span(span.kind, *(index + leading for index in span[1:])) for span in changes)
    if trailing and not limited:
        spans.append(Span("context", old_end, len(old), new_end, len(new)))
    return spans, limited


def context_start(span):
    size = min(CONTEXT_LINES, span.old_end - span.old_start)
    return Span("context", span.old_start, span.old_start + size, span.new_start, span.new_start + size)


def context_end(span):
    size = min(CONTEXT_LINES, span.old_end - span.old_start)
    return Span("context", span.old_end - size, span.old_end, span.new_end - size, span.new_end)


def grouped_spans(spans):
    group = []
    has_change = False
    for span in spans:
        if span.kind != "context":
            has_change = True
            group.append(span)
        elif not has_change:
            group = [context_end(span)]
        elif span.old_end - span.old_start > CONTEXT_LINES * 2:
            yield [*group, context_start(span)]
            group = [context_end(span)]
            has_change = False
        else:
            group.append(span)
    if has_change:
        if group[-1].kind == "context":
            group[-1] = context_start(group[-1])
        yield group


def source_rows(old, new, spans):
    for span in spans:
        for offset in range(max(span.old_end - span.old_start, span.new_end - span.new_start)):
            old_index = span.old_start + offset if span.kind != "add" else None
            new_index = span.new_start + offset if span.kind != "remove" else None
            line = old[old_index] if old_index is not None else new[new_index]
            if line.endswith("\r\n"):
                text, ending = line[:-2], "crlf"
            elif line.endswith("\n"):
                text, ending = line[:-1], "lf"
            elif line.endswith("\r"):
                text, ending = line[:-1], "cr"
            else:
                text, ending = line, None
            yield {
                "kind": span.kind,
                "old_line": old_index + 1 if old_index is not None else None,
                "new_line": new_index + 1 if new_index is not None else None,
                "text": text,
                "no_newline": ending is None,
                "line_ending": ending,
            }


def build_line_diff(before, after):
    if before == after:
        return {"hunks": [], "identical": True, "truncated": False}

    old, old_limited = split_source(before)
    new, new_limited = split_source(after)
    spans, alignment_limited = comparisons(old, new)
    reason = ""
    if old_limited or new_limited:
        reason = f"Only the first {MAX_INPUT_LINES:,} lines of each version were compared."
    if alignment_limited:
        reason += " This edit is too large to align exactly. The preview shows an excerpt of the changed lines."

    hunks = []
    remaining_rows, remaining_chars = MAX_PREVIEW_ROWS, MAX_PREVIEW_CHARS
    exhausted = False
    for spans in grouped_spans(spans):
        rows = []
        for row in source_rows(old, new, spans):
            if not remaining_rows or not remaining_chars:
                reason += " The preview shows only the start of this diff."
                exhausted = True
                break
            count = min(len(row["text"]), MAX_LINE_CHARS, remaining_chars)
            if count < len(row["text"]):
                row["text"] = row["text"][:count]
                row["line_truncated"] = True
                reason = reason or "Some lines were shortened in the diff preview."
            rows.append(row)
            remaining_rows -= 1
            remaining_chars -= count
        if rows:
            hunks.append({"rows": rows})
        if exhausted:
            break

    result = {"hunks": hunks, "identical": False, "truncated": bool(reason)}
    if reason:
        result["limit_reason"] = reason.strip()
    return result
