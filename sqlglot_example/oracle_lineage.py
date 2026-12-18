"""Compatibility import for the Oracle lineage example package."""

from pathlib import Path
import sys

project_root = str(Path(__file__).resolve().parents[1])
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from oracle_model import OracleLineageAnalyzer, analyze_oracle_sql, lineage_to_networkx

__all__ = ["OracleLineageAnalyzer", "analyze_oracle_sql", "lineage_to_networkx"]

