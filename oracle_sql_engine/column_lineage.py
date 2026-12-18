from antlr4 import InputStream, CommonTokenStream

from oracle_sql_engine.antlr.PlSqlLexer import PlSqlLexer
from oracle_sql_engine.antlr.PlSqlParser import PlSqlParser
from oracle_sql_engine.antlr.sql_visitor import SQLDependencyVisitor


class ColumnLevelTracer:

    def __init__(self, metadata, cache, max_depth=20):

        self.metadata = metadata
        self.cache = cache
        self.max_depth = max_depth

    # =====================================================
    # PUBLIC ENTRY
    # =====================================================

    def trace_table_columns(self, table_name):

        table_name = table_name.upper()

        procedures = self._find_procedures_populating(table_name)

        result = {}

        for proc in procedures:
            lineage = self._analyze_procedure(proc, table_name)

            if lineage:
                result[proc] = lineage

        return result

    # =====================================================
    # FIND PROCEDURES THAT WRITE TO TABLE
    # =====================================================

    def _find_procedures_populating(self, table_name):

        query = """
            SELECT DISTINCT owner, name
            FROM all_dependencies
            WHERE referenced_name = :table
        """

        rows = self.metadata._execute_query(
            query,
            {"table": table_name.upper()}
        )

        return [
            f"{r[0].upper()}.{r[1].upper()}"
            for r in rows
            if r[0] and r[1]
        ]

    # =====================================================
    # ANALYZE PROCEDURE SOURCE
    # =====================================================

    def _analyze_procedure(self, proc, target_table):

        # Cache check
        cached = self.cache.get_package(proc)
        if cached is not None:
            return cached

        try:
            owner, name = proc.split(".", 1)
        except ValueError:
            return None

        source = self.metadata.get_package_source(name)

        if not source:
            return None

        try:
            input_stream = InputStream(source)
            lexer = PlSqlLexer(input_stream)
            token_stream = CommonTokenStream(lexer)
            parser = PlSqlParser(token_stream)

            tree = parser.sql_script()

            if parser.getNumberOfSyntaxErrors() > 0:
                return None

            visitor = SQLDependencyVisitor(
                metadata=self.metadata,
                cache=self.cache
            )

            visitor.visit(tree)

            parsed = visitor.get_result()

            lineage = parsed.get("target_column_lineage", {})

            # Store in cache
            self.cache.cache_package(proc, lineage)

            return lineage

        except Exception:
            return None