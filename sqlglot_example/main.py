"""Small CLI wrapper for oracle_lineage.analyze_oracle_sql.

Usage:
    python main.py query.sql --output lineage.json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from oracle_lineage import analyze_oracle_sql


def main() -> int:
    parser = argparse.ArgumentParser(description="Build an Oracle SQL lineage graph")
    parser.add_argument("sql_file", type=Path, help="UTF-8 SQL file containing one SELECT statement")
    parser.add_argument("--output", "-o", type=Path, default=Path("sql_lineage.json"))
    parser.add_argument("--include-ast", action="store_true", help="Include SQLGlot AST in JSON")
    arguments = parser.parse_args()

    sql = arguments.sql_file.read_text(encoding="utf-8")
    lineage = analyze_oracle_sql(sql, include_ast=arguments.include_ast)
    arguments.output.write_text(json.dumps(lineage, indent=2, ensure_ascii=False), encoding="utf-8")

    if lineage["success"]:
        summary = lineage["summary"]
        print(
            f"Lineage written to {arguments.output}: "
            f"{summary['base_table_count']} tables, {summary['join_count']} joins, "
            f"{summary['filter_count']} filters."
        )
        return 0

    print(f"Lineage extraction failed: {lineage['error']}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
