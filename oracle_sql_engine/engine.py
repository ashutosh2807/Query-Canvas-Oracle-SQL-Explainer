from antlr4 import InputStream, CommonTokenStream

from oracle_sql_engine.antlr.PlSqlLexer import PlSqlLexer
from oracle_sql_engine.antlr.PlSqlParser import PlSqlParser
from oracle_sql_engine.antlr.sql_visitor import SQLDependencyVisitor

from oracle_sql_engine.logic import LogicGenerator
from oracle_sql_engine.metadata import OracleMetadata
from oracle_sql_engine.lineage import LineageEngine
from oracle_sql_engine.column_lineage import ColumnLevelTracer
from oracle_sql_engine.cache import global_cache
from oracle_sql_engine.graph_builder import GraphBuilder
from oracle_sql_engine.profiler import Profiler


class OracleSQLEngine:

    def __init__(self, dsn, user, password, schema=None):

        self.metadata = OracleMetadata(
            dsn=dsn,
            user=user,
            password=password,
            schema=schema or user
        )

        self.cache = global_cache

    # =====================================================
    # INTERNAL PARSER
    # =====================================================

    def _parse_sql(self, sql: str):

        input_stream = InputStream(sql)
        lexer = PlSqlLexer(input_stream)
        token_stream = CommonTokenStream(lexer)
        parser = PlSqlParser(token_stream)

        tree = parser.sql_script()

        if parser.getNumberOfSyntaxErrors() > 0:
            raise ValueError("SQL contains syntax errors")

        return tree

    # =====================================================
    # SQL ANALYSIS
    # =====================================================

    def analyze_sql(self, sql: str):

        profiler = Profiler()

        try:
            profiler.start("parse")

            tree = self._parse_sql(sql)

            visitor = SQLDependencyVisitor(
                metadata=self.metadata,
                cache=self.cache
            )

            visitor.visit(tree)

            profiler.stop("parse")

            profiler.start("logic")

            parsed = visitor.get_result()

            logic = LogicGenerator().generate(parsed)

            profiler.stop("logic")

            graph = GraphBuilder().build_graph(parsed)

            return {
                "analysis": parsed,
                "logic": logic,
                "graph": graph,
                "performance": profiler.report()
            }

        except Exception as e:
            return {
                "error": str(e)
            }

    # =====================================================
    # OBJECT LINEAGE
    # =====================================================

    def get_object_lineage(self, object_name: str):

        lineage_engine = LineageEngine(self.metadata, self.cache)

        return {
            "object": object_name,
            "lineage": lineage_engine.get_full_lineage(object_name)
        }

    # =====================================================
    # COLUMN TRACE (PROCEDURE LEVEL)
    # =====================================================

    def trace_table_columns(self, table_name: str):

        tracer = ColumnLevelTracer(self.metadata, self.cache)

        return {
            "table": table_name,
            "column_trace": tracer.trace_table_columns(table_name)
        }