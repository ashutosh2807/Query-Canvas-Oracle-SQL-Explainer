"""Bounded source analysis for PL/SQL strings. Never evaluates user code."""

from dataclasses import dataclass
import re


MAX_SQL_PATHS = 8
_MAX_LENGTH = 100_000
_MAX_LINES = 48
_MAX_INPUTS = 32
_MAX_DEPTH = 24
_HOLE = re.compile(r"\x00([^\x00]*)\x00")
_SLOT = re.compile(r":qc_dynamic_\d+")
_TAIL = re.compile(r"\s:qc_dynamic_\d+\s*;?\s*\Z")
_ANALYSIS_SLOT = re.compile(r"(?<!:)\bqc_dynamic_\d+\b", re.I)


@dataclass(frozen=True, slots=True)
class _Value:
    text: str
    lines: tuple = ()


def _unknown(name):
    return _Value("\0" + name.replace("\0", "")[:120] + "\0")


def _join(values, line=None):
    if sum(len(value.text) for value in values) > _MAX_LENGTH:
        return _unknown("expression exceeds size limit")
    lines = {n for value in values for n in value.lines}
    if line:
        lines.add(line)
    return _Value("".join(value.text for value in values), tuple(sorted(lines)[-_MAX_LINES:]))


def _paths(states):
    # Keep complete environments together. Combining independent sets of
    # variable values would invent source/target pairs across IF branches.
    distinct = []
    for state in states:
        if state not in distinct:
            distinct.append(state)
        if len(distinct) > MAX_SQL_PATHS:
            return [{key: value for key, value in states[0].items()
                     if all(s.get(key) == value for s in states[1:])}]
    return distinct


def _literal(token):
    quote = token.value.index("'")
    if token.kind == "qquote":
        return token.value[quote + 2:-2]
    return token.value[quote + 1:-1].replace("''", "'")


def analysis_text(sql, metadata):
    """Join placeholder fragments to their identifiers before SQL parsing.

    A runtime suffix on SALES_ must never produce a table named SALES_.
    Use a single identifier token for the parse, then discard any dependency
    containing the reserved marker. Keep normal bind syntax in the UI.
    """
    if metadata and metadata.get("unresolved"):
        return _SLOT.sub(lambda match: match[0][1:], sql)
    return sql


def runtime_name(name):
    return "QC_DYNAMIC_" in name.upper()


def display_text(value):
    return _ANALYSIS_SLOT.sub(lambda m: ":" + m[0].lower(), value)


def before_unknown_tail(sql):
    # An appended clause can make a valid statement syntactically incomplete
    # in the template. Retry the known prefix only at a whitespace boundary.
    tail = _TAIL.search(sql)
    if tail:
        return sql[:tail.start()].rstrip()


class DynamicSQL:
    def __init__(self, parser, outer=None, parameters=()):
        self.p = parser
        self.constants = dict(outer.constants) if outer else {}
        for parameter in parameters:
            self.constants.pop(parameter["name"], None)
        self.states = [dict(self.constants)]
        self.branches = {}
        self.scopes = {}
        self.limited = False
        self.shadowed = set()

    def _describe(self, start, end):
        name, after = self.p.name(start, end)
        if name and after == end:
            return name[:120]
        if start < end and self.p.tokens[start].kind in {"string", "qquote"} and start + 1 == end:
            return "SQL literal"
        if name and self.p.key(after) == "(":
            return name[:100] + "(…)"
        return "SQL expression"

    def _value(self, state, start, end, depth=0):
        p = self.p
        if start >= end or depth >= _MAX_DEPTH or p.dynamic_budget <= 0:
            return _unknown("expression limit")
        while p.parens.get(start) == end - 1:
            start, end = start + 1, end - 1
        if start >= end:
            return _unknown("empty expression")
        key = p.key(start)
        if start + 1 == end:
            token = p.tokens[start]
            if token.kind in {"string", "qquote"} and key.endswith("'") and "\0" not in key:
                return _Value(_literal(token))
            if key == "NULL":
                return _Value("")
            if key in state:
                return state[key]
        if p.seek(start, {"||"}, end) < end:
            parts, size = [], 0
            while start < end:
                stop = p.seek(start, {"||"}, end)
                part = self._value(state, start, stop, depth + 1)
                size += len(part.text)
                if size > _MAX_LENGTH or len(parts) >= 1024:
                    return _unknown("concatenation limit")
                parts.append(part)
                start = stop + 1
            return _join(parts)
        if re.fullmatch(r"[+-]?\d{1,38}", p.text(start, end)):
            return _Value(p.text(start, end))
        if p.parens.get(start + 1) == end - 1 and key in {
                "CONCAT", "REPLACE", "UPPER", "LOWER", "TO_CLOB", "TO_NCLOB", "CHR", "TRIM"}:
            ranges = p.split_args(start + 2, end - 1)
            if len(ranges) > 3:
                return _unknown(key)
            args = [self._value(state, a, b, depth + 1) for a, b in ranges]
            if key == "CONCAT" and len(args) == 2:
                return _join(args)
            if len(args) == 1 and key in {"TO_CLOB", "TO_NCLOB"}:
                return args[0]
            if len(args) == 1 and "\0" not in args[0].text:
                arg = args[0].text
                if key == "CHR" and arg in {"9", "10", "13", "32", "39"}:
                    return _Value(chr(int(arg)), args[0].lines)
                op = {"TRIM": str.strip, "UPPER": str.upper, "LOWER": str.lower}.get(key)
                if op and arg.isascii():
                    return _Value(op(arg), args[0].lines)
            if key == "REPLACE" and len(args) in {2, 3}:
                text, find = args[0].text, args[1].text
                replacement = args[2].text if len(args) == 3 else ""
                if (find and "\0" not in text + find and
                        len(text) + text.count(find) * (len(replacement) - len(find)) <= _MAX_LENGTH):
                    return _Value(text.replace(find, replacement), _join(args).lines)
        return _unknown(self._describe(start, end))

    def assign(self, name, start, end, line, *, constant=False, append=False):
        if self.p.key(start) == "CASE" and self.p.key(end - 1) == "END":
            choices = self._case_choices(start, end)
            if choices and len(self.states) * len(choices) <= MAX_SQL_PATHS:
                expanded = []
                for state in self.states:
                    for a, b in choices:
                        value = self._value(state, a, b) if a < b else _Value("")
                        self.p.dynamic_budget -= len(value.text)
                        expanded.append({**state, name: _join([value], self.p.line(a))})
                self.states = _paths(expanded)
            else:
                self.limited = True
                self.forget(name)
            return
        for state in self.states:
            value = self._value(state, start, end)
            parts = [state.get(name, _unknown(name)), value] if append else [value]
            value = _join(parts, line)
            self.p.dynamic_budget -= len(value.text)
            if self.p.dynamic_budget < 0:
                state.pop(name, None)
                continue
            state[name] = value
            if constant:
                self.constants[name] = value

    def _case_choices(self, start, end):
        """Enumerate simple CASE alternatives without evaluating predicates."""
        p = self.p
        branches = []
        index = p.seek(start + 1, {"WHEN", "CASE"}, end)
        while index < end and p.key(index) == "WHEN":
            then = p.seek(index + 1, {"THEN", "CASE"}, end)
            if p.key(then) != "THEN":
                return []
            stop = p.seek(then + 1, {"WHEN", "ELSE", "END", "CASE"}, end)
            if stop <= then + 1 or p.key(stop) == "CASE":
                return []
            branches.append((then + 1, stop))
            if len(branches) >= MAX_SQL_PATHS:
                return []
            index = stop
        if p.key(index) == "ELSE" and p.seek(index + 1, {"CASE", "END"}, end) == end - 1:
            return [*branches, (index + 1, end - 1)]
        # No ELSE means NULL for an unmatched CASE.
        return [*branches, (end, end)] if branches and index == end - 1 else []

    def initialize_null(self, name, line):
        # Oracle concatenation treats a NULL string as an empty fragment.
        for state in self.states:
            state[name] = _Value("", (line,))

    def forget(self, name):
        if name not in self.constants:
            for state in self.states:
                state.pop(name, None)

    def declare(self, name):
        self.shadowed.add(name)
        if self.scopes:
            level = next(reversed(self.scopes))
            constants, locals_ = self.scopes[level]
            if name not in locals_:
                locals_.add(name)
                if name in self.constants:
                    constants[name] = self.constants[name]
                for state in self.states:
                    if name in state:
                        state[level, name] = state[name]
        self.constants.pop(name, None)
        self.forget(name)

    def enter_scope(self, level):
        self.scopes[level] = ({}, set())

    def invalidate_into(self, start, end):
        p = self.p
        into = p.seek(start, {"INTO"}, end)
        if into < end:
            stop = p.seek(into + 1, {"FROM", "USING", "LIMIT"}, end)
            targets = p.split_args(into + 1, stop)
            for a, _ in targets:
                self.forget(p.key(a))
            if (p.key(start) == "SELECT" and len(targets) == 1 and stop == into + 2 and
                    p.key(stop) == "FROM" and p.name(stop + 1, end) in {("DUAL", end), ("SYS.DUAL", end)}):
                self.assign(p.key(into + 1), start + 1, into, p.line(start))

    def call(self, name, paren, start):
        p = self.p
        args = p.split_args(paren + 1, p.parens[paren])
        name = name.removeprefix("SYS.")
        args = [(a + 2 if p.key(a + 1) == "=>" else a, b) for a, b in args]
        if (name == "DBMS_LOB.APPEND" and len(args) == 2 and args[0][0] + 1 == args[0][1]
                and p.key(paren + 2) != "=>"):
            self.assign(p.key(args[0][0]), *args[1], p.line(start), append=True)
        elif name not in {"DBMS_OUTPUT.PUT_LINE", "DBMS_OUTPUT.PUT", "DBMS_SQL.BIND_VARIABLE"}:
            # Unknown procedure arguments can be OUT or IN OUT.
            for a, b in args:
                if a + 1 == b:
                    self.forget(p.key(a))

    def _merge(self, states):
        result = _paths(states)
        if len(states) > MAX_SQL_PATHS and len(result) == 1 and any(s != states[0] for s in states[1:]):
            self.limited = True
        return result

    def start(self, key, level):
        # Charge for copying the environment as well as the text. Deeply
        # nested branches must not multiply a large set of declarations.
        if key in {"IF", "CASE", "FOR", "WHILE", "LOOP", "EXCEPTION", "ELSIF", "ELSE", "WHEN"}:
            initial = self.branches[level][0] if level in self.branches else self.states
            self.p.dynamic_budget -= sum(len(s) + 1 for s in initial)
            if level > 48 or self.p.dynamic_budget <= 0:
                self.limited = True
                self.p.dynamic_budget = 0
                self.states = [{}]
                return
        if key in {"IF", "CASE", "FOR", "WHILE", "LOOP"}:
            self.branches[level] = [self.states, [], False, key]
            self.states = [s.copy() for s in self.states]
        elif key == "EXCEPTION":
            # A handler can be reached from many instructions. Values in
            # scope at the end of the normal path need not be valid there.
            self.branches[level] = [[self.constants.copy()], self.states, False, key]
            self.states = []
        elif key in {"ELSIF", "ELSE", "WHEN"} and level in self.branches:
            initial, previous, _, kind = self.branches[level]
            if kind == "CASE" and not previous and key == "WHEN":
                self.branches[level][3] = "WHEN"
                return
            self.branches[level][1] = self._merge(previous + self.states)
            self.branches[level][2] = key == "ELSE"
            self.states = [s.copy() for s in initial]

    def finish(self, level):
        if level in self.branches:
            initial, previous, complete, kind = self.branches.pop(level)
            if kind in {"FOR", "WHILE", "LOOP"}:
                # Do not assume a loop ran once or that its final text is known.
                self.states = [{k:v for k,v in s.items() if all(t.get(k) == v for t in self.states)}
                               for s in initial]
            else:
                self.states = self._merge(previous + self.states + ([] if complete else initial))
        if level in self.scopes:
            constants, names = self.scopes.pop(level)
            for name in names:
                self.constants.pop(name, None)
                for state in self.states:
                    state.pop(name, None)
                    if (level, name) in state:
                        state[name] = state.pop((level, name))
            self.constants.update(constants)

    def resolve(self, start, end):
        """Return unique SQL templates and the source lines that built them."""
        variants = {}
        for state in self.states:
            value = self._value(state, start, end)
            inputs = []

            def marker(match):
                if match[1] not in inputs:
                    inputs.append(match[1])
                return ":qc_dynamic_" + str(inputs.index(match[1]) + 1)

            if (self.p.dynamic_budget <= 0 or len(value.text) > _MAX_LENGTH or
                    value.text.count("\0") > 2 * _MAX_INPUTS or
                    "\0" in value.text and runtime_name(value.text)):
                return []
            text = _HOLE.sub(marker, value.text).strip()
            self.p.dynamic_budget -= len(text)
            variants.setdefault((text, tuple(inputs)), {
                "resolution": "partial" if inputs else "resolved",
                "expression": self._describe(start, end), "lines": list(value.lines), "unresolved": inputs,
            })
        return [(text, info) for (text, _), info in variants.items()]
