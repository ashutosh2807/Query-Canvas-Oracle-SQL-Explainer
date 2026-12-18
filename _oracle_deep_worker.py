"""Isolated fallback for SQLGlot's recursive parser and SQL generator."""

import json
import sys

from oracle_model import OracleLineageAnalyzer


def main() -> None:
    request = json.load(sys.stdin.buffer)
    sql = request["sql"]
    analyzer = OracleLineageAnalyzer(
        schema=request["schema"],
        oracle_catalog={(owner, table): columns for owner, table, columns in request.get("oracle_catalog", [])},
        plsql_variables=request.get("plsql_variables", ()),
    )
    # This worker handles one request and exits. The Django process keeps its
    # original settings even when the SQL is too deep or the worker times out.
    sys.setrecursionlimit(12_000)
    try:
        result = analyzer._analyze(
            sql,
            include_ast=request["include_ast"],
            include_lineage_paths=request["include_lineage_paths"],
        )
    except RecursionError:
        result = analyzer._parse_error(
            sql, ValueError("The Oracle analyzer could not process this depth of nesting.")
        )
    sys.stdout.buffer.write(json.dumps(result).encode("utf-8"))


if __name__ == "__main__":
    main()
