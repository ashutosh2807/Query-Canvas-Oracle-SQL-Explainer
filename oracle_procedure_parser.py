"""Locate Oracle PL/SQL routines and static dependencies without executing code.

This extractor understands PL/SQL block structure and leaves SQL semantics to
the Oracle SQL analyzer. Runtime values and overloaded calls are not evaluated.
"""

from collections import defaultdict, deque
from dataclasses import dataclass
from itertools import count
import re

from oracle_dynamic_sql import DynamicSQL, MAX_SQL_PATHS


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
_MAX_GENERATED_BLOCKS = 3
_BLOCK_START = frozenset({"BEGIN", "DECLARE"})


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


def _generated_kind(text):
    """Ignore leading comments without dropping them from the SQL evidence."""
    tokens, issues = _tokenize(text)
    first = tokens[0].value if tokens else None
    if not issues and (first in _SQL_START or first in _BLOCK_START):
        return "SELECT" if first == "WITH" else first


def _new_routine(name, local_name, kind, line, **metadata):
    return {
        "name": name, "local_name": local_name, "kind": kind, "line": line,
        "end_line": line, "declaration_only": False, "statements": [], "calls": [], "logic": [], "variables": [],
        "_types": {},
        **metadata,
    }


def _trace_cursor_records(unit):
    """Follow whole rows through unambiguous, read-only parameters in one unit.

    A %ROWTYPE declaration describes shape only. A source path must start at
    an actual cursor and end at a field used in an INSERT VALUES expression.
    """
    routines = [r for r in unit["routines"] if not r["declaration_only"]]
    by_name = defaultdict(list)
    for routine in routines:
        for name in {routine["name"], routine["local_name"]}:
            by_name[name].append(routine)

    # Keys are local to one routine. A loop variable is identified by its
    # cursor location, so a later FOR loop may reuse the same name.
    forwards = defaultdict(list)
    paths = {}
    consumers = []

    def origin(caller, var, loops):
        if var not in loops:
            return (id(caller), var)
        cursor = loops[var]
        if not cursor:
            return None
        table, line, location = cursor
        key = (id(caller), location)
        paths[key] = (table, line, None)
        return key

    for caller in routines:
        for call in caller["calls"]:
            args = call.pop("_record_args", [])
            loops = call.pop("_loops", {})
            matches = by_name.get(call["name"], ())
            if not args or len(matches) != 1:
                continue
            target, = matches
            params = target.get("parameters", [])
            if not target.get("required_parameter_count", 0) <= call["arity"] <= len(params):
                continue
            for pos, name, var in args:
                param = next((p for p in params if p["name"] == name), None) if name else params[pos]
                if param and param.get("row_table"):
                    forwards[origin(caller, var, loops)].append(
                        ((id(target), param["name"]), param["row_table"], call["line"]))
        for statement in caller["statements"]:
            loops = statement.pop("_loops", {})
            for var in statement.pop("_record_fields", ()):
                consumers.append((statement, var, origin(caller, var, loops)))

    pending = deque(paths)
    while pending:
        key = pending.popleft()
        table = paths[key][0]
        for dest, expected, line in forwards.get(key, ()):
            if table == expected and dest not in paths:
                paths[dest] = (table, line, key)
                pending.append(dest)
    for statement, var, key in consumers:
        if key in paths:
            # One shortest path, with a predecessor per argument. Avoid
            # copying the full prefix at every hop of a long call chain.
            lines = []
            while key is not None:
                table, line, key = paths[key]
                lines.append(line)
            lines.reverse()
            statement.setdefault("record_inputs", []).append({"variable": var, "table": table, "lines": lines})


class _Extractor:
    def __init__(self, source, *, parent=None):
        self.source = source
        self.tokens, self.warnings = _tokenize(source)
        self.limit = len(self.tokens)
        # Cap output growth independently of the source and SQL analysis limits.
        self.dynamic_budget = parent.dynamic_budget if parent else 2_000_000
        self.block_depth = parent.block_depth + 1 if parent else 0
        self.sites = parent.sites if parent else count(1)
        self.has_dynamic = any(token.value in {"EXECUTE", "OPEN", "DBMS_SQL"} for token in self.tokens)
        self.local_procedures = {self.key(i + 1) for i, token in enumerate(self.tokens)
                                 if token.value == "PROCEDURE"} if self.has_dynamic else set()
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

    def declared_type(self, start, end):
        while start < end and self.key(start) in {"IN", "OUT", "NOCOPY", "CONSTANT"}:
            start += 1
        if start >= end:
            return None
        name, after = self.name(start, end)
        # An anchored type needs column or row metadata, not the table name.
        if not name or (after < end and self.key(after) == "%"):
            return None
        return name

    def argument_type(self, routine, start, end, sql):
        """Capture only simple, statically typed arguments at this call site."""
        if start >= end:
            return None
        first = self.key(start)
        if start + 1 == end:
            if self.tokens[start].kind in {"string", "qquote"}:
                return "VARCHAR2"
            if first in {"TRUE", "FALSE"}:
                return "BOOLEAN"
            if first in {"SYSDATE", "CURRENT_DATE"}:
                return "DATE"
            # Inside SQL a column may take precedence over a PL/SQL variable.
            if self.identifier(start) and not sql:
                return routine["_types"].get(first)
        if (self.tokens[end - 1].end - self.tokens[start].start <= 42
                and re.fullmatch(r"[+-]?\d+(?:\.\d+)?", self.text(start, end))):
            return "NUMBER"
        if not sql and self.identifier(start):
            name, tail = self.name(start, end)
            called = self.parens.get(tail) == end - 1
            if first in routine["_types"]:
                if tail == start + 3 and (tail == end or called):
                    return ("member", routine["_types"][first], self.key(start + 2))
            elif called:
                # Only confirmed Oracle object constructors supply a type.
                return ("constructor", name, None)
        return None

    def call(self, routine, name, index, kind, paren=None, *, sql=False):
        arity = None if paren is not None else 0
        arguments = []
        records = []
        sql_args = []
        if paren in self.parens:
            for start, end in self.split_args(paren + 1, self.parens[paren]):
                formal = self.key(start) if self.key(start + 1) == "=>" else None
                if formal:
                    start += 2
                if kind == "statement" and start + 1 == end and self.identifier(start):
                    records.append((len(arguments), formal, self.key(start)))
                if kind == "statement" and name.rsplit(".", 1)[-1] in self.local_procedures:
                    for text, info in routine["_dynamic"].resolve(start, end):
                        if statement_kind := _generated_kind(text):
                            sql_args.append((len(arguments), formal, text, statement_kind, info))
                arguments.append((formal, self.argument_type(routine, start, end, sql)))
            arity = len(arguments)
        routine["calls"].append({
            "name": name, "line": self.line(index), "kind": kind,
            "arity": arity, "argument_names": [name for name, _ in arguments if name],
            "_arguments": arguments,
            **({"member": True} if "." in name and self.key(index) in routine["variables"] else {}),
            **({"chained": True} if self.key(index - 1) == "." and self.key(index - 2) == ")" else {}),
            **({"_record_args": records} if records else {}),
            **({"_sql_args": sql_args} if sql_args else {}),
        })

    def expressions(self, routine, start, end, *, sql=False):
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
                    self.call(routine, name, index, "expression", after_name, sql=sql)
            index = after_name

    def statement(self, routine, start, end, *, depth=0, generated_kind=None, sql=None):
        kind = generated_kind or self.key(start)
        if kind == "WITH":
            kind = "SELECT"
        statement = {
            "sql": self.text(start, end) if sql is None else sql,
            "kind": kind, "line": self.line(start), "end_line": self.line(end - 1), "depth": depth,
        }
        if generated_kind:
            statement["dynamic"] = True
        elif routine["variables"]:
            statement["plsql_variables"] = tuple(routine["variables"])
        if kind == "INSERT" and not generated_kind:
            values = self.seek(start + 1, {"VALUES", "SELECT", "WITH"}, end)
            if values < end and self.key(values) == "VALUES":
                # Skip subqueries, where the qualifier can be a table alias.
                fields = set()
                for i in range(values + 1, end):
                    if self.key(i) == "SELECT":
                        fields.clear()
                        break
                    if self.identifier(i) and self.key(i + 1) == "." and self.identifier(i + 2) and self.key(i - 1) != ".":
                        fields.add(self.key(i))
                if fields:
                    statement["_record_fields"] = sorted(fields)
        routine["statements"].append(statement)
        if not generated_kind:
            self.expressions(routine, start, end, sql=True)

    def dynamic(self, routine, start, expression, end, depth):
        terminator = self.seek(expression, {"INTO", "BULK", "USING", "RETURNING", "RETURN"}, end)
        variants = routine["_dynamic"].resolve(expression, terminator)
        unknown = []
        candidates = []
        for sql, info in variants:
            first = _generated_kind(sql)
            if info["unresolved"]:
                unknown.extend(info["unresolved"])
            if not first or (self.key(start) == "OPEN" and first != "SELECT"):
                if not info["unresolved"]:
                    unknown.append(info["expression"])
                continue
            candidates.append((first, sql, info))
        if not candidates and self.key(start) != "OPEN":
            self.logic(routine, "DYNAMIC SQL", start, end, depth)
        for number, (first, sql, info) in enumerate(candidates, 1):
            self.statement(routine, start, end, depth=depth, generated_kind=first, sql=sql)
            routine["statements"][-1]["dynamic_sql"] = {**info, "variant": number, "variants": len(candidates)}
        if routine["_dynamic"].limited:
            self.warn(start, "Dynamic SQL reached the analysis limit. Some inputs could not be followed.")
            self.warnings[-1]["code"] = "dynamic_sql"
        if (not candidates and terminator == expression + 1 and
                self.key(expression) in self.input_names(routine)):
            # A helper can get the entire SQL text from another routine.
            # Fill in callers after seeing all definitions in this unit.
            routine["statements"].append({"_parameter": self.key(expression), "line": self.line(start),
                                          "end_line": self.line(end - 1), "depth": depth,
                                          "_cursor": self.key(start) == "OPEN",
                                          "_logic": id(routine["logic"][-1])})
        if unknown or not variants:
            inputs = ", ".join(dict.fromkeys(unknown)) or "expression limit"
            self.warn(start, f"Dynamic SQL is assembled at runtime. Check {inputs[:320]} for the remaining SQL. "
                             "Only identifiable objects are included in lineage.")
            self.warnings[-1]["code"] = "dynamic_sql"
        self.expressions(routine, expression, end)

    @staticmethod
    def input_names(routine):
        return {p["name"] for p in routine.get("parameters", ())
                if not re.search(r"\bOUT\b", p["declaration"], re.I)} - routine["_dynamic"].shadowed

    def trace_sql_arguments(self, unit):
        """Follow SQL forwarded unchanged through unambiguous local IN arguments."""
        by_name = defaultdict(list)
        for routine in unit["routines"]:
            if routine["kind"] == "PROCEDURE" and not routine["declaration_only"]:
                for name in {routine["name"], routine["local_name"]}:
                    by_name[name].append(routine)
        forwards = defaultdict(list)
        pending = deque()
        for caller in unit["routines"]:
            inputs = self.input_names(caller)
            for call in caller["calls"]:
                args = call.pop("_sql_args", ())
                matches = by_name.get(call["name"], ())
                if len(matches) != 1 or call["kind"] != "statement" or call.get("member"):
                    continue
                target, = matches
                parameters = target["parameters"]
                if not target["required_parameter_count"] <= call["arity"] <= len(parameters):
                    continue
                if not set(call["argument_names"]).issubset(p["name"] for p in parameters):
                    continue
                for pos, formal, name in call.get("_record_args", ()):
                    if name in inputs:
                        parameter = formal or parameters[pos]["name"]
                        forwards[id(caller), name].append(((id(target), parameter), call["line"]))
                for pos, formal, sql, kind, info in args:
                    parameter = formal or parameters[pos]["name"]
                    info = {**info, "expression": parameter, "caller": caller["name"], "call_line": call["line"],
                            "lines": sorted(set(info["lines"] + [call["line"]]))}
                    pending.append(((id(target), parameter), sql, kind, info))
        passed = defaultdict(dict)
        while pending:
            key, sql, kind, info = pending.popleft()
            values = passed[key]
            # One shortest path per origin and template. Cyclic calls cannot
            # repeatedly add the same SQL or consume every alternative.
            origin = (info["caller"], info["call_line"], sql, tuple(info["unresolved"]))
            if origin in values or len(values) >= MAX_SQL_PATHS:
                continue
            values[origin] = (sql, kind, info)
            for dest, line in forwards.get(key, ()):
                if len(info["lines"]) >= 48:
                    continue
                pending.append((dest, sql, kind, {**info, "expression": dest[1],
                                                  "lines": sorted(set(info["lines"] + [line]))}))
        for routine in unit["routines"]:
            expanded = []
            resolved = set()
            for site in routine["statements"]:
                if "_parameter" not in site:
                    expanded.append(site)
                    continue
                values = passed[id(routine), site.pop("_parameter")].values()
                cursor = site.pop("_cursor")
                logic = site.pop("_logic")
                if cursor:
                    values = [value for value in values if value[1] == "SELECT"]
                for i, (sql, kind, info) in enumerate(values, 1):
                    self.dynamic_budget -= len(sql)
                    if self.dynamic_budget < 0:
                        break
                    if not cursor:
                        resolved.add(logic)
                    expanded.append({**site, "kind": kind, "sql": sql, "dynamic": True,
                                     "dynamic_sql": {**info, "variant": i, "variants": len(values)}})
            routine["statements"] = expanded
            if resolved:
                routine["logic"] = [item for item in routine["logic"] if id(item) not in resolved]

    def expand_blocks(self, routine):
        """Replace generated anonymous blocks with their executable statements."""
        result = []
        for step in routine["statements"]:
            info = step.get("dynamic_sql")
            if not info:
                result.append(step)
                continue
            if info["variant"] == 1:
                site = next(self.sites)
            if info["variants"] > 1:
                info["branch_path"] = [[site, info["variant"], info["variants"]]]
            if step["kind"] not in _BLOCK_START:
                result.append(step)
                continue
            result.extend(self.block_statements(routine, step, info))
        routine["statements"] = result

    def block_statements(self, routine, step, info):
        line = step["line"]

        def warn(reason):
            self.warnings.append({"line": line, "code": "dynamic_sql",
                                  "message": "Dynamic PL/SQL block " + reason})

        if self.block_depth >= _MAX_GENERATED_BLOCKS or self.dynamic_budget < len(step["sql"]):
            warn("reached the nested analysis limit.")
            return
        self.dynamic_budget -= len(step["sql"])
        child = _Extractor(step["sql"], parent=self)
        parsed = child.extract()
        self.dynamic_budget = child.dynamic_budget
        # Do not recover additional top-level statements or a truncated block
        # as though they belonged to the same EXECUTE IMMEDIATE.
        if (len(parsed["units"]) != 1 or parsed["units"][0]["kind"] != "ANONYMOUS"
                or child.anonymous_end != child.limit or child.key(child.limit - 1) != ";"
                or any(note.get("code") != "dynamic_sql" for note in parsed["warnings"])):
            warn("could not be parsed as a single complete block.")
            return
        # Report each distinct cause at the real execution line. Repeating
        # the same prefix at each nesting level can obscure the root cause.
        for message in dict.fromkeys(note["message"] for note in parsed["warnings"]):
            self.warnings.append({"line": line, "code": "dynamic_sql", "message": message})
        main, *locals_ = parsed["units"][0]["routines"]
        # A local declaration is not proof its body ran. Do not resolve a
        # call to that name as a similarly named routine in the parent.
        local_names = {r["local_name"] for r in locals_}
        for call in main["calls"]:
            if call["name"] in local_names:
                warn("calls a local routine whose effects could not be confirmed.")
            elif not info["unresolved"]:
                routine["calls"].append({**call, "line": line})
        for index, inner in enumerate(main["statements"], 1):
            nested = inner.get("dynamic_sql", {})
            if info["unresolved"] and nested.get("unresolved"):
                warn("contains overlapping runtime inputs. The inner SQL could not be traced.")
                continue
            meta = {**info, "block_index": index, "block_lines": [inner["line"], *nested.get("block_lines", ())]}
            if nested.get("unresolved"):
                meta.update(resolution="partial", unresolved=nested["unresolved"])
            if nested.get("branch_path"):
                meta.update(variant=nested["variant"], variants=nested["variants"],
                            branch_path=[*info.get("branch_path", ()), *nested["branch_path"]])
            # Inner coordinates are relative to the generated text. All actual
            # file links must point back to the original execution site.
            controls = [*step.get("controls", ())]
            for control in inner.get("controls", ()):
                controls.append({**control, "line": line,
                                 "block_lines": [control["line"], *control.get("block_lines", ())]})
            if inner.get("record_inputs"):
                inner["record_inputs"] = [{**record, "lines": [line]} for record in inner["record_inputs"]]
            yield {**inner, "line": line, "end_line": step["end_line"],
                   "depth": step["depth"] + 1 + inner.get("depth", 0), "controls": controls,
                   "dynamic": True, "dynamic_sql": meta}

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
        strings = routine.get("_dynamic")
        stack = ["BEGIN"]
        loops = {}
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
            start_call = len(routine["calls"])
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
                    end = self.consume_end(index)
                    if not stack:
                        return end
                if (scope := variable_scopes.pop(len(stack), None)) is not None:
                    start, routine["_types"] = scope
                    del routine["variables"][start:]
                if strings:
                    strings.finish(len(stack))
                controls.pop(len(stack), None)
                loops.pop(len(stack), None)
            elif key == "DECLARE":
                if strings:
                    strings.enter_scope(len(stack))
                start = len(routine["variables"])
                outer = routine["_types"].copy()
                end = self.declarations(routine, index + 1, routines, nesting)
                if self.key(end) == "BEGIN":
                    variable_scopes[len(stack)] = (start, outer)
                else:
                    del routine["variables"][start:]
                    routine["_types"] = outer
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
                    if key == "FOR" and self.identifier(index + 1):
                        if self.key(index + 1) in routine["_types"]:
                            variable_scopes[len(stack) - 1] = len(routine["variables"]), routine["_types"].copy()
                            routine["_types"][self.key(index + 1)] = None
                        cursor = None
                        # Accept only a whole row from one named relation.
                        if ([self.key(i) for i in range(index + 2, index + 7)] == ["IN", "(", "SELECT", "*", "FROM"]
                                and self.parens.get(index + 3) == loop - 1):
                            table, tail = self.name(index + 7, loop - 1)
                            if (table and self.key(tail) in {")", "WHERE", "ORDER"}
                                    and self.seek(tail, {"UNION", "MINUS", "INTERSECT"}, loop - 1) == loop - 1):
                                cursor = (table, self.line(index + 4), index)
                        loops[len(stack) - 1] = (self.key(index + 1), cursor)
                self.logic(routine, key, index, end, depth)
            elif key in _SQL_START:
                end = self.seek(index + 1, {";"})
                self.statement(routine, index, end, depth=depth)
                if strings and key in {"SELECT", "WITH"}:
                    strings.invalidate_into(index, end)
            elif key == "EXECUTE" and self.key(index + 1) == "IMMEDIATE":
                end = self.seek(index + 2, {";"})
                self.dynamic(routine, index, index + 2, end, depth)
                strings.invalidate_into(index, end)
            elif key in _CURSOR_OPS:
                end = self.seek(index + 1, {";"})
                self.logic(routine, key, index, end, depth)
                if strings and key == "FETCH":
                    strings.invalidate_into(index, end)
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
                    if name in {"DBMS_SQL.PARSE", "SYS.DBMS_SQL.PARSE"} and after_name in self.parens:
                        args = self.split_args(after_name + 1, self.parens[after_name])
                        if len(args) > 1:
                            arg, stop = next(((a, b) for a, b in args if self.key(a) == "STATEMENT"
                                              and self.key(a + 1) == "=>"), args[1])
                            self.dynamic(routine, start, arg + (2 if self.key(arg + 1) == "=>" else 0), stop, depth)
                    elif strings and after_name in self.parens:
                        strings.call(name, after_name, start)
                    self.expressions(routine, after_name + 1, end)
                elif start < end:
                    if self.seek(start, {":="}, end) < end:
                        self.logic(routine, "ASSIGN", start, end, depth)
                        if strings and after_name == start + 1 and suffix == ":=":
                            strings.assign(name, after_name + 1, end, self.line(start))
                    self.expressions(routine, start, end)
            if loops:
                for item in routine["calls"][start_call:] + routine["statements"][start_statement:]:
                    if "_record_args" in item or "_record_fields" in item:
                        item["_loops"] = dict(loops.values())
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
                if strings and key != "FORALL":
                    strings.start(key, level)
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
                                   outer_variables=routine["variables"], outer_types=routine["_types"],
                                   outer_strings=routine.get("_dynamic"))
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
                        routine["_types"][key] = self.declared_type(index + 1, end)
                        if strings := routine.get("_dynamic"):
                            strings.declare(key)
                            init = self.seek(index + 1, {":=", "DEFAULT"}, end)
                            if init < end:
                                strings.assign(key, init + 1, end, self.line(index),
                                               constant=self.key(index + 1) == "CONSTANT")
                            elif routine["_types"][key] in {"VARCHAR", "VARCHAR2", "NVARCHAR2", "CLOB", "NCLOB"}:
                                strings.initialize_null(key, self.line(index))
                    assignment = self.seek(index + 1, {":=", "DEFAULT"}, end)
                    if assignment < end:
                        self.expressions(routine, assignment + 1, end)
                if self.key(end) == ";":
                    end += 1
            index = max(index + 1, end)
        return index

    def routine(self, start, kind_index, scope, routines, nesting=0, *, outer_variables=(), outer_types=(), outer_strings=None):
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
                    "type": self.declared_type(param_start + 1, param_end),
                    "optional": self.seek(param_start + 1, {"DEFAULT", ":="}, param_end) < param_end,
                    "declaration": self.text(param_start, param_end),
                })
                type_start = param_start + 1 + (self.key(param_start + 1) == "IN")
                table, tail = self.name(type_start, param_end)
                if table and tail + 2 == param_end and self.key(tail) == "%" and self.key(tail + 1) == "ROWTYPE":
                    parameters[-1]["row_table"] = table
        record = _new_routine(qualified_name, self.key(after_name - 1), kind, self.line(start),
                              signature=self.text(kind_index, head_end), parameters=parameters,
                              variables=[*outer_variables, *(parameter["name"] for parameter in parameters)],
                              _types={**dict(outer_types), **{p["name"]: p["type"] for p in parameters}},
                              parameter_count=len(parameters),
                              required_parameter_count=sum(not parameter["optional"] for parameter in parameters))
        if self.has_dynamic:
            record["_dynamic"] = DynamicSQL(self, outer_strings, parameters)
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
                if self.key(index) == "LANGUAGE" and self.key(index + 1) in {"JAVA", "C"}:
                    language = {"JAVA": "Java", "C": "C"}[self.key(index + 1)]
                    self.warn(index, f"{qualified_name} calls {language} code. Its internal SQL is outside PL/SQL analysis.")
                    self.warnings[-1].update(code="external_implementation", language=language)
                else:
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
            if self.has_dynamic:
                init["_dynamic"] = DynamicSQL(self)
            cursor = self.declarations({**init, "name": name}, header_end + 1, unit["routines"], 0)
            if not is_body:
                unit["public_variables"] = tuple(init["variables"])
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
                if self.has_dynamic:
                    routine["_dynamic"] = DynamicSQL(self)
                begin = self.declarations(routine, cursor + 1, routines, 0) if key == "DECLARE" else cursor
                end = self.body(routine, begin, routines, 0) if self.key(begin) == "BEGIN" else begin
                self.anonymous_end = end
                routine["end_line"] = self.line(max(start, end - 1))
                units.append({"name": name, "kind": "ANONYMOUS", "line": routine["line"],
                              "end_line": routine["end_line"], "routines": routines})
            else:
                end = self.seek(cursor, {";", "<SLASH>", "CREATE"} if cursor != start else {";", "<SLASH>"})
            cursor = max(end, start + 1)
        if not units:
            self.warn(0, "No Oracle package, procedure, function, or anonymous PL/SQL block found.")
        for unit in units:
            if self.has_dynamic:
                self.trace_sql_arguments(unit)
                for routine in unit["routines"]:
                    self.expand_blocks(routine)
            _trace_cursor_records(unit)
            for routine in unit["routines"]:
                routine.pop("_dynamic", None)
                routine.pop("_types", None)
        return {"units": units, "warnings": self.warnings}


def parse_procedure_source(source: str) -> dict:
    """Return source-scoped routines, their SQL and calls, and recovery warnings."""
    return _Extractor(source).extract()
