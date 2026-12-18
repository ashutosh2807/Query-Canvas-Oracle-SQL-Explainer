"""Backward-compatible import for the unified Oracle SQL model."""

from oracle_model import OracleLineageAnalyzer, analyze_oracle_sql, lineage_to_networkx

__all__ = ["OracleLineageAnalyzer", "analyze_oracle_sql", "lineage_to_networkx"]

