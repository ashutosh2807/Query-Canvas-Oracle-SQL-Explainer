"""Locate Oracle PL/SQL routines and static dependencies without executing code.

This extractor understands PL/SQL block structure and leaves SQL semantics to
the Oracle SQL analyzer. Runtime values and overloaded calls are not evaluated.
"""

from dataclasses import dataclass
import re


_LEXEME = re.compile(
    r"(?P<space>\s+)|(?P<comment>--[^\r\n]*|/\*[\s\S]*?(?:\*/|\Z))"
    r"|(?P<qquote>(?:N?Q)')|(?P<string>N?'(?:[^']|'')*(?:'|\Z))"
    r'|(?P<quoted>"(?:[^"]|"")*(?:"|\Z))'
    r"|(?P<word>[^\W\d][\w$#]*)|(?P<symbol>:=|=>|\|\||\.\.|.)",
    re.IGNORECASE | re.DOTALL,
)
_SQL_START = frozenset({"SELECT", "WITH", "INSERT", "UPDATE", "DELETE", "MERGE", "CREATE", "ALTER", "DROP", "TRUNCATE", "LOCK"})
_UNITS = frozenset({"PACKAGE", "PROCEDURE", "FUNCTION"})
_BLOCK_END = frozenset({"IF", "LOOP", "CASE"})
_CALL_KEYWORDS = frozenset({
    "ALL", "AND", "ANY", "AS", "AT", "BEGIN", "BULK", "BY", "CALL", "CASE",
    "CLOSE", "COMMIT", "CONTINUE", "CURSOR", "DATE", "DECLARE", "DELETE",
    "DISTINCT", "ELSE", "ELSIF", "END", "EXCEPTION", "EXECUTE", "EXISTS", "EXIT",
    "FETCH", "FOR", "FORALL", "FROM", "GOTO", "GROUP", "HAVING", "IF", "IN",
    "INSERT", "INTERSECT", "INTO", "IS", "JOIN", "LIKE", "LOOP", "MERGE", "MINUS",
    "NOT", "NULL", "ON", "OPEN", "OR", "ORDER", "OVER", "PARTITION", "PIPE",
    "PRIOR", "RAISE", "RETURN", "RETURNING", "ROLLBACK", "ROW", "SAVEPOINT", "SELECT",
    "SET", "TABLE", "THEN", "TIMESTAMP", "UNION", "UPDATE", "USING", "VALUES",
    "WHEN", "WHERE", "WHILE", "WITH", "WITHIN",
})
_OBJECT_PREFIXES = frozenset({"FROM", "JOIN", "INTO", "UPDATE", "TABLE", "USING", "SAVEPOINT", "TO"})
_BUILTINS = frozenset({
    "ABS", "ADD_MONTHS", "AVG", "CAST", "CEIL", "COALESCE", "CONCAT", "COUNT", "DECODE",
    "EXTRACT", "FLOOR", "GREATEST", "INSTR", "JSON_ARRAY", "JSON_OBJECT", "JSON_VALUE",
    "LEAST", "LENGTH", "LISTAGG", "LOWER", "LPAD", "LTRIM", "MAX", "MIN", "MOD",
    "MONTHS_BETWEEN", "NULLIF", "NVL", "NVL2", "REGEXP_LIKE", "REGEXP_REPLACE",
    "REGEXP_SUBSTR", "REPLACE", "ROUND", "ROW_NUMBER", "RPAD", "RTRIM", "SUBSTR",
    "SUM", "SYS_CONTEXT", "TO_CHAR", "TO_DATE", "TO_NUMBER", "TO_TIMESTAMP", "TRIM",
    "TRUNC", "UPPER", "XMLAGG", "XMLELEMENT",
})
_END_OF_HEADER = frozenset({"IS", "AS", ";", "WRAPPED"})
_TRANSACTIONS = frozenset({"COMMIT", "ROLLBACK", "SAVEPOINT"})
_CURSOR_OPS = frozenset({"CLOSE", "FETCH", "OPEN"})
_MAX_NESTING = 48


@dataclass(frozen=True, slots=True)
class _Token:
    kind: str
    value: str
    start: int
    end: int
    line: int


def _tokenize(source):
    tokens, warnings = [], []
    offset, line = 0, 1
    while offset < len(source):
        match = _LEXEME.match(source, offset)
        kind, end = match.lastgroup, match.end()
        if kind == "comment" and source.startswith("/*", offset) and not source.endswith("*/", offset, end):
            warnings.append({"line": line, "message": "Unterminated block comment. Close it with */ to analyze the remaining source."})
        if kind == "qquote":
            pair = source[end:end + 1]
            close = {"[": "]", "{": "}", "(": ")", "<": ">"}.get(pair, pair)
            terminator = source.find(close + "'", end + 1) if pair else -1
            if terminator < 0:
                warnings.append({"line": line, "message": "Unterminated alternative quoted string."})
            end = len(source) if terminator < 0 else terminator + 2
        if kind not in {"space", "comment"}:
            value = source[offset:end]
            if kind == "word":
                value = value.upper()
            if kind == "symbol" and value == "/":
                line_start = source.rfind("\n", 0, offset) + 1
                line_end = source.find("\n", end)
                if not source[line_start:offset].strip() and not source[end:line_end if line_end != -1 else len(source)].strip():
                    value = "<SLASH>"
            tokens.append(_Token(kind, value, offset, end, line))
        line += source.count("\n", offset, end)
        offset = end
    return tokens, warnings


def _new_routine(name, local_name, kind, line, **metadata):
    return {
        "name": name, "local_name": local_name, "kind": kind, "line": line,
        "end_line": line, "declaration_only": False, "statements": [], "calls": [], "logic": [], "variables": [],
        **metadata,
    }


class _Extractor:
    def __init__(self, source):
        self.source = source
        self.tokens, self.warnings = _tokenize(source)
        self.limit = len(self.tokens)
        self.parens = {}
        stack = []
        for index, token in enumerate(self.tokens):
            if token.value == "(":
                stack.append(index)
            elif token.value == ")" and stack:
                self.parens[stack.pop()] = index
            elif token.value == "<SLASH>":
                stack.clear()

    def key(self, index):
        return self.tokens[index].value if 0 <= index < self.limit else ""

    def line(self, index):
        return self.tokens[min(max(index, 0), self.limit - 1)].line if self.limit else 1

    def warn(self, index, message):
        self.warnings.append({"line": self.line(index), "message": message})

    def text(self, start, end):
        if start >= end:
            return ""
        return self.source[self.tokens[start].start:self.tokens[end - 1].end]

    def identifier(self, index):
        return index < self.limit and self.tokens[index].kind in {"word", "quoted"}

    def name(self, index, end=None):
        if not self.identifier(index):
            return "", index
        limit = self.limit if end is None else end
        parts = [self.key(index)]
        index += 1
        while index + 1 < limit and self.key(index) == "." and self.identifier(index + 1):
            parts.append(self.key(index + 1))
            index += 2
        return ".".join(parts), index

    def seek(self, index, choices, stop=None):
        """Find a token outside parenthesized expressions."""
        limit = self.limit if stop is None else stop
        while index < limit:
            key = self.key(index)
            if key in choices or key == "<SLASH>":
                break
            index = self.parens.get(index, index) + 1
        return min(index, limit)

    def split_args(self, start, end):
        ranges = []
        while start < end:
            comma = self.seek(start, {","}, end)
            ranges.append((start, comma))
            start = comma + 1
        return ranges

    def logic(self, routine, kind, index, end=None, depth=0):
        end = index + 1 if end is None else end
        routine["logic"].append({"kind": kind, "line": self.line(index), "end_line": self.line(max(index, end - 1)),
                                 "detail": self.text(index, end), "depth": depth})

    def call(self, routine, name, index, kind, paren=None):
        arity = None if paren is not None else 0
        arguments = []
        if paren in self.parens:
            for start, end in self.split_args(paren + 1, self.parens[paren]):
                arguments.append(self.key(start) if self.key(start + 1) == "=>" else None)
            arity = len(arguments)
        routine["calls"].append({
            "name": name, "line": self.line(index), "kind": kind,
            "arity": arity, "argument_names": [name for name in arguments if name],
        })

    def expressions(self, routine, start, end):
        index = start
        while index < end:
            name, after_name = self.name(index, end)
            if not name:
                index += 1
                continue
            if (after_name < end and self.key(after_name) == "("
                    and name not in _CALL_KEYWORDS and name not in _BUILTINS
                    and self.key(index - 1) not in _OBJECT_PREFIXES):
                # The legacy outer join suffix (+) belongs to a column reference.
                if not (self.key(after_name + 1) == "+" and self.parens.get(after_name) == after_name + 2):
                    self.call(routine, name, index, "expression", after_name)
            index = after_name

    def statement(self, routine, start, end, *, depth=0, dynamic=False, sql=None):
        kind = self.key(start) if sql is None else (re.match(r"\s*([A-Za-z]+)", sql).group(1).upper() if re.match(r"\s*([A-Za-z]+)", sql) else "SQL")
        if kind == "WITH":
            kind = "SELECT"
        statement = {
            "sql": self.text(start, end) if sql is None else sql,
            "kind": kind, "line": self.line(start), "end_line": self.line(end - 1), "depth": depth,
        }
        if dynamic:
            statement["dynamic"] = True
        elif routine["variables"]:
            statement["plsql_variables"] = tuple(routine["variables"])
        routine["statements"].append(statement)
        if not dynamic:
            self.expressions(routine, start, end)

    def dynamic(self, routine, start, expression, end, depth):
        self.logic(routine, "DYNAMIC SQL", start, end, depth)
        pieces = []
        terminator = self.seek(expression, {"INTO", "BULK", "USING", "RETURNING", "RETURN"}, end)
        for index in range(expression, terminator):
            token = self.tokens[index]
            if (index - expression) % 2:
                if token.value != "||":
                    break
            elif token.kind == "string" and token.value.endswith("'"):
                first_quote = token.value.index("'")
                pieces.append(token.value[first_quote + 1:-1].replace("''", "'"))
            elif token.kind == "qquote" and token.value.endswith("'"):
                first_quote = token.value.index("'")
                pieces.append(token.value[first_quote + 2:-2])
            else:
                break
        else:
            if pieces and (terminator - expression) % 2:
                sql = "".join(pieces).strip()
                if re.match(r"(?i)^(?:BEGIN|DECLARE)\b", sql):
                    self.warn(start, "Dynamic PL/SQL block retained as logic. Its nested dependencies are not resolved.")
                elif sql:
                    self.statement(routine, start, end, depth=depth, dynamic=True, sql=sql)
                return
        self.warn(start, "Dynamic SQL is assembled at runtime. Its table dependencies cannot be determined from the source alone.")
        self.expressions(routine, expression, end)

    def cursor_declaration(self, routine, start, end):
        index = self.seek(start + 1, {"IS"}, end)
        if index + 1 < end and self.key(index + 1) in {"SELECT", "WITH"}:
            self.statement(routine, index + 1, end)

    def consume_end(self, index):
        """Consume END [label] ;, where the label can name a routine."""
        index += 1
        _, after_label = self.name(index)
        if self.key(after_label) == ";":
            return after_label + 1
        return index

    def recover_inline_slash(self, index, routine):
        """Keep parsing a pasted named routine when a slash interrupts it."""
        if self.key(index - 1) != ";" or self.key(index + 1) not in (
            (_SQL_START - {"CREATE"}) | _TRANSACTIONS | {"EXECUTE", "IF", "FOR", "WHILE"}
        ):
            return False
        # A matching END label proves this is still the same routine. Stop at
        # the next script boundary or CREATE so a separate unit stays intact.
        for position in range(index + 2, self.limit):
            key = self.key(position)
            if key in {"<SLASH>", "CREATE"}:
                return False
            if key == "END" and self.key(position + 1) == routine["local_name"] and self.key(position + 2) == ";":
                self.warn(index, "Ignored a standalone / inside the routine. Remove it before running this source as a script.")
                return True
        return False

    def body(self, routine, index, routines, nesting):
        stack = ["BEGIN"]
        # Keep the current branch at each nesting level. Reconstructing this
        # from line numbers afterwards loses ELSE and single-line IF blocks.
        controls = {}
        forall = None
        variable_scopes = {}
        index += 1
        while index < self.limit:
            key = self.key(index)
            if key == "<SLASH>":
                if self.recover_inline_slash(index, routine):
                    index += 1
                    continue
                break
            if key == "CREATE" and self.key(index + 1) in {"OR", "PACKAGE", "FUNCTION", "PROCEDURE", "EDITIONABLE", "NONEDITIONABLE"}:
                break
            end = index + 1
            depth = len(stack) - 1
            start_statement = len(routine["statements"])
            if key == "END":
                suffix = self.key(index + 1)
                if suffix in _BLOCK_END:
                    if stack and stack[-1] == suffix:
                        stack.pop()
                    else:
                        self.warn(index, f"Unexpected END {suffix}; recovered at the statement boundary.")
                    end = self.consume_end(index + 1)
                elif stack and stack[-1] == "CASE EXPRESSION":
                    stack.pop()
                else:
                    stack.pop()
                    if (start := variable_scopes.pop(len(stack), None)) is not None:
                        del routine["variables"][start:]
                    end = self.consume_end(index)
                    if not stack:
                        return end
                controls.pop(len(stack), None)
            elif key == "DECLARE":
                start = len(routine["variables"])
                end = self.declarations(routine, index + 1, routines, nesting)
                if self.key(end) == "BEGIN":
                    variable_scopes[len(stack)] = start
                else:
                    del routine["variables"][start:]
            elif key == "BEGIN":
                stack.append("BEGIN")
            elif key in {"IF", "ELSIF", "WHEN"}:
                tail = self.seek(index + 1, {"THEN", ";"})
                end = tail + 1 if self.key(tail) == "THEN" else tail
                if key == "IF":
                    stack.append("IF")
                self.logic(routine, key, index, end, depth)
                self.expressions(routine, index + 1, tail)
            elif key in {"ELSE", "EXCEPTION"}:
                self.logic(routine, key, index, depth=depth)
            elif key == "CASE":
                stack.append("CASE")
                when = self.seek(index + 1, {"WHEN", ";"})
                self.logic(routine, key, index, when, depth)
                self.expressions(routine, index + 1, when)
                end = when
            elif key in {"FOR", "WHILE", "LOOP", "FORALL"}:
                if key == "FORALL":
                    end = self.seek(index + 1, _SQL_START | {";"})
                elif key != "LOOP":
                    loop = self.seek(index + 1, {"LOOP", ";"})
                    if self.key(loop) == "LOOP":
                        for pos in range(index + 1, loop):
                            if self.key(pos) in {"SELECT", "WITH"} and self.parens.get(pos - 1, loop) < loop:
                                self.statement(routine, pos, self.parens[pos - 1], depth=depth)
                                break
                    self.expressions(routine, index + 1, loop) if not routine["statements"] or routine["statements"][-1]["line"] != self.line(index) else None
                    end = loop + 1 if self.key(loop) == "LOOP" else loop
                if key != "FORALL":
                    stack.append("LOOP")
                self.logic(routine, key, index, end, depth)
            elif key in _SQL_START:
                end = self.seek(index + 1, {";"})
                self.statement(routine, index, end, depth=depth)
            elif key == "EXECUTE" and self.key(index + 1) == "IMMEDIATE":
                end = self.seek(index + 2, {";"})
                self.dynamic(routine, index, index + 2, end, depth)
            elif key in _CURSOR_OPS:
                end = self.seek(index + 1, {";"})
                self.logic(routine, key, index, end, depth)
                if key == "OPEN":
                    for_index = self.seek(index + 1, {"FOR"}, end)
                    if for_index < end:
                        if self.key(for_index + 1) in {"SELECT", "WITH"}:
                            self.statement(routine, for_index + 1, end, depth=depth)
                        else:
                            self.dynamic(routine, index, for_index + 1, end, depth)
            elif key in _TRANSACTIONS or key in {"EXIT", "CONTINUE", "RAISE", "RETURN", "NULL", "GOTO", "PIPE"}:
                end = self.seek(index + 1, {";"})
                self.logic(routine, key, index, end, depth)
                self.expressions(routine, index + 1, end)
            elif key == "<<" or (key == "<" and self.key(index + 1) == "<"):
                end = self.seek(index + 1, {">"}) + 2
            elif key != ";":
                end = self.seek(index + 1, {";", "END"})
                if end > index + 1 and self.key(end) == "END" and any(self.key(pos) == "CASE" for pos in range(index, end)):
                    end = self.seek(end + 1, {";"})
                start = index + 1 if key == "CALL" else index
                name, after_name = self.name(start, end)
                suffix = self.key(after_name)
                if name and name not in _CALL_KEYWORDS and (after_name == end or (suffix == "(" and self.parens.get(after_name) == end - 1)):
                    self.call(routine, name, start, "statement", after_name if suffix == "(" else None)
                    self.expressions(routine, after_name + 1, end)
                elif start < end:
                    if self.seek(start, {":="}, end) < end:
                        self.logic(routine, "ASSIGN", start, end, depth)
                    self.expressions(routine, start, end)
            if len(routine["statements"]) > start_statement:
                active = [control for branch in controls.values() for control in branch]
                if forall:
                    active.append(forall)
                    forall = None
                if active:
                    for statement in routine["statements"][start_statement:]:
                        statement["controls"] = active
            if key in {"IF", "ELSIF", "ELSE", "WHEN", "CASE", "EXCEPTION", "FOR", "WHILE", "LOOP", "FORALL"}:
                field = routine["logic"][-1]
                caption = field["detail"]
                control = {"kind": key, "line": field["line"],
                           "text": caption if len(caption) <= 500 else caption[:499] + "…"}
                level = len(stack) - 1
                if key == "FORALL":
                    forall = control
                elif key in {"WHEN", "ELSE", "ELSIF"}:
                    # A later alternative runs only after the earlier ones
                    # were skipped. Keep bounded context even for huge CASEs.
                    prior = controls.get(level, [])
                    if prior and prior[-1]["kind"] in {"IF", "ELSIF", "WHEN"}:
                        prior = prior[:-1] + [{**prior[-1], "skipped": True}]
                    if len(prior) > 5:
                        prior = [prior[0], {"kind": "OMITTED", "line": prior[1]["line"],
                                           "text": "Earlier alternatives omitted…"}, *prior[-3:]]
                    controls[level] = prior + [control]
                else:
                    controls[level] = [control]
            index = max(index + 1, end)
        self.warn(index, f"Incomplete block for {routine['name']}.")
        return index

    def declarations(self, routine, index, routines, nesting):
        while index < self.limit and self.key(index) not in {"BEGIN", "END", "<SLASH>"}:
            key = self.key(index)
            if key in {"PROCEDURE", "FUNCTION"}:
                end = self.routine(index, index, routine["name"], routines, nesting + 1,
                                   outer_variables=routine["variables"])
            elif key in {"LANGUAGE", "EXTERNAL", "WRAPPED"}:
                break
            elif key == ";":
                end = index + 1
            else:
                end = self.seek(index + 1, {";", "BEGIN"})
                if key == "CURSOR":
                    self.cursor_declaration(routine, index, end)
                else:
                    if (index + 1 < end and self.identifier(index)
                            and key not in {"PRAGMA", "TYPE", "SUBTYPE"} and self.key(index + 1) != "EXCEPTION"):
                        routine["variables"].append(key)
                    assignment = self.seek(index + 1, {":=", "DEFAULT"}, end)
                    if assignment < end:
                        self.expressions(routine, assignment + 1, end)
                if self.key(end) == ";":
                    end += 1
            index = max(index + 1, end)
        return index

    def routine(self, start, kind_index, scope, routines, nesting=0, *, outer_variables=()):
        if nesting > _MAX_NESTING:
            self.warn(start, "Nested routine limit reached. Subsequent declarations may be incomplete.")
            return self.seek(start, {"<SLASH>"})
        name, after_name = self.name(kind_index + 1)
        if not name:
            self.warn(kind_index, "A procedure or function name is missing.")
            return kind_index + 1
        qualified_name = f"{scope}.{name}" if scope else name
        kind = self.key(kind_index)
        head_end = self.seek(after_name, _END_OF_HEADER)
        parameters = []
        if after_name in self.parens and self.parens[after_name] < head_end:
            for param_start, param_end in self.split_args(after_name + 1, self.parens[after_name]):
                parameters.append({
                    "name": self.key(param_start),
                    "optional": self.seek(param_start + 1, {"DEFAULT", ":="}, param_end) < param_end,
                    "declaration": self.text(param_start, param_end),
                })
        record = _new_routine(qualified_name, self.key(after_name - 1), kind, self.line(start),
                              signature=self.text(kind_index, head_end), parameters=parameters,
                              variables=[*outer_variables, *(parameter["name"] for parameter in parameters)],
                              parameter_count=len(parameters),
                              required_parameter_count=sum(not parameter["optional"] for parameter in parameters))
        routines.append(record)
        head_tail = self.key(head_end)
        if head_tail == ";":
            record["declaration_only"] = True
            end = head_end + 1
        elif head_tail in {"AS", "IS"}:
            index = self.declarations(record, head_end + 1, routines, nesting)
            if self.key(index) == "BEGIN":
                end = self.body(record, index, routines, nesting)
            elif self.key(index) in {"LANGUAGE", "EXTERNAL", "WRAPPED"}:
                end = self.seek(index, {";"})
                self.warn(index, f"No readable PL/SQL implementation for {qualified_name}.")
            else:
                end = index
                self.warn(start, f"No executable body located for {qualified_name}.")
        else:
            end = head_end
            self.warn(start, f"No readable PL/SQL body located for {qualified_name}.")
        record["end_line"] = self.line(max(start, end - 1))
        return end

    def package(self, start, index, units):
        is_body = self.key(index + 1) == "BODY"
        name, after_name = self.name(index + 1 + is_body)
        if not name:
            self.warn(index, "A package name is missing.")
            return index + 1
        header_end = self.seek(after_name, _END_OF_HEADER)
        unit = {"name": name, "kind": "PACKAGE BODY" if is_body else "PACKAGE", "line": self.line(start), "routines": []}
        units.append(unit)
        if self.key(header_end) in {"AS", "IS"}:
            init = _new_routine(f"{name}.<INITIALIZATION>", "<INITIALIZATION>", "INITIALIZATION", self.line(header_end))
            cursor = self.declarations({**init, "name": name}, header_end + 1, unit["routines"], 0)
            if self.key(cursor) == "BEGIN":
                init["line"] = self.line(cursor)
                end = self.body(init, cursor, unit["routines"], 0)
            elif self.key(cursor) == "END":
                end = self.consume_end(cursor)
            else:
                end = cursor
                self.warn(start, f"Incomplete package {name}.")
            if init["statements"] or init["calls"] or init["logic"] or self.key(cursor) == "BEGIN":
                init["end_line"] = self.line(max(cursor, end - 1))
                unit["routines"].append(init)
        else:
            end = header_end
            self.warn(start, f"No readable PL/SQL contents located for package {name}.")
        unit["end_line"] = self.line(max(start, end - 1))
        return end

    def extract(self):
        units = []
        cursor = 0
        while cursor < self.limit:
            start = cursor
            key = self.key(cursor)
            if key in {";", "<SLASH>"}:
                cursor += 1
                continue
            if key == "CREATE":
                cursor += 1
                if self.key(cursor) == "OR" and self.key(cursor + 1) == "REPLACE":
                    cursor += 2
                if self.key(cursor) in {"EDITIONABLE", "NONEDITIONABLE"}:
                    cursor += 1
                key = self.key(cursor)
            if key == "PACKAGE":
                end = self.package(start, cursor, units)
            elif key in _UNITS:
                routines = []
                end = self.routine(start, cursor, "", routines)
                if routines:
                    units.append({"name": routines[0]["name"], "kind": key, "line": self.line(start),
                                  "end_line": self.line(end - 1), "routines": routines})
            elif key in {"DECLARE", "BEGIN"}:
                name = f"<ANONYMOUS:{self.line(start)}>"
                routine = _new_routine(name, name, "ANONYMOUS", self.line(start))
                routines = [routine]
                begin = self.declarations(routine, cursor + 1, routines, 0) if key == "DECLARE" else cursor
                end = self.body(routine, begin, routines, 0) if self.key(begin) == "BEGIN" else begin
                routine["end_line"] = self.line(max(start, end - 1))
                units.append({"name": name, "kind": "ANONYMOUS", "line": routine["line"],
                              "end_line": routine["end_line"], "routines": routines})
            else:
                end = self.seek(cursor, {";", "<SLASH>", "CREATE"} if cursor != start else {";", "<SLASH>"})
            cursor = max(end, start + 1)
        if not units:
            self.warn(0, "No Oracle package, procedure, function, or anonymous PL/SQL block found.")
        return {"units": units, "warnings": self.warnings}


def parse_procedure_source(source: str) -> dict:
    """Return source-scoped routines, their SQL and calls, and recovery warnings."""
    return _Extractor(source).extract()
