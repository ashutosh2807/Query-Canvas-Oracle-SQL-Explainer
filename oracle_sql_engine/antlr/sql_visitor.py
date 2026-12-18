from oracle_sql_engine.antlr.PlSqlParser import PlSqlParser
from oracle_sql_engine.antlr.PlSqlParserVisitor import PlSqlParserVisitor


class SQLDependencyVisitor(PlSqlParserVisitor):

    def __init__(self, metadata=None, cache=None):

        self.metadata = metadata
        self.cache = cache

        self.operations = []
        self.source_tables = set()
        self.target_tables = set()

        self.target_column_lineage = {}
        self.bind_variables = set()

        self.scope_stack = []

        self.current_insert_table = None
        self.current_insert_columns = []

    # =====================================================
    # Scope Handling
    # =====================================================

    def push_scope(self):
        self.scope_stack.append({
            "aliases": {},
            "projections": []
        })

    def pop_scope(self):
        if self.scope_stack:
            self.scope_stack.pop()

    def current_scope(self):
        if not self.scope_stack:
            self.push_scope()
        return self.scope_stack[-1]

    # =====================================================
    # INSERT
    # =====================================================

    def visitInsert_statement(self, ctx):

        self.operations.append("INSERT")

        table_ref = ctx.general_table_ref()
        if table_ref:
            table = table_ref.getText().upper()
            self.target_tables.add(table)
            self.current_insert_table = table

        column_list = ctx.column_list()
        if column_list:
            self.current_insert_columns = [
                col.getText().upper()
                for col in column_list.column_name()
            ]

        return self.visitChildren(ctx)

    # =====================================================
    # SELECT BLOCK
    # =====================================================

    def visitQuery_block(self, ctx):

        self.push_scope()

        self.visitChildren(ctx)

        self._map_insert_columns()

        self.pop_scope()

        return None

    # =====================================================
    # SELECT LIST
    # =====================================================

    def visitSelected_list_element(self, ctx):

        columns = self._extract_columns(ctx)
        self.current_scope()["projections"].append(columns)

        return self.visitChildren(ctx)

    # =====================================================
    # TABLE NAME
    # =====================================================

    def visitTableview_name(self, ctx):
        table = ctx.getText().upper()
        self.source_tables.add(table)
        return self.visitChildren(ctx)

    # =====================================================
    # TABLE ALIAS
    # =====================================================

    def visitTable_alias(self, ctx):

        alias = ctx.getText().upper()
        parent = ctx.parentCtx

        if hasattr(parent, "tableview_name") and parent.tableview_name():
            table = parent.tableview_name().getText().upper()
            self.current_scope()["aliases"][alias] = table

        return self.visitChildren(ctx)

    # =====================================================
    # BIND VARIABLE
    # =====================================================

    def visitBind_variable(self, ctx):
        var = ctx.getText().upper()
        self.bind_variables.add(var)
        return self.visitChildren(ctx)

    # =====================================================
    # COLUMN EXTRACTION (REAL AST WALK)
    # =====================================================

    def _extract_columns(self, ctx):

        columns = []

        if isinstance(ctx, PlSqlParser.Column_nameContext):
            columns.append(ctx.getText().upper())

        for child in ctx.getChildren():
            try:
                columns.extend(self._extract_columns(child))
            except:
                pass

        return list(set(columns))

    # =====================================================
    # INSERT COLUMN MAPPING
    # =====================================================

    def _map_insert_columns(self):

        if not self.current_insert_table:
            return

        projections = self.current_scope()["projections"]

        for idx, target_col in enumerate(self.current_insert_columns):

            if idx < len(projections):
                key = f"{self.current_insert_table}.{target_col}"
                self.target_column_lineage[key] = projections[idx]

    # =====================================================
    # RESULT
    # =====================================================

    def get_result(self):

        return {
            "operations": list(set(self.operations)),
            "source_tables": sorted(self.source_tables),
            "target_tables": sorted(self.target_tables),
            "target_column_lineage": self.target_column_lineage,
            "bind_variables": sorted(self.bind_variables)
        }