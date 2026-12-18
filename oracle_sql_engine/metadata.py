import pip install cx-Oracle


class OracleMetadata:

    def __init__(self, dsn, user, password, schema=None):

        self.schema = schema.upper() if schema else None

        self.pool = cx_Oracle.SessionPool(
            user=user,
            password=password,
            dsn=dsn,
            min=2,
            max=20,
            increment=2,
            threaded=True,
            getmode=cx_Oracle.SPOOL_ATTRVAL_WAIT
        )

    # =====================================================
    # INTERNAL EXECUTION
    # =====================================================

    def _execute_query(self, query, params=None):

        connection = self.pool.acquire()

        try:
            cursor = connection.cursor()

            if params:
                cursor.execute(query, params)
            else:
                cursor.execute(query)

            rows = cursor.fetchall()

            cursor.close()
            return rows

        finally:
            self.pool.release(connection)

    # =====================================================
    # CROSS-SCHEMA DEPENDENCIES
    # =====================================================

    def get_object_dependencies(self, object_name):

        query = """
            SELECT referenced_owner, referenced_name
            FROM all_dependencies
            WHERE name = :name
        """

        rows = self._execute_query(
            query,
            {"name": object_name.upper()}
        )

        return [
            f"{r[0].upper()}.{r[1].upper()}"
            for r in rows
            if r[0] and r[1]
        ]

    # =====================================================
    # PACKAGE / PROCEDURE SOURCE
    # =====================================================

    def get_package_source(self, object_name):

        query = """
            SELECT text
            FROM all_source
            WHERE name = :name
            ORDER BY line
        """

        rows = self._execute_query(
            query,
            {"name": object_name.upper()}
        )

        return "".join([r[0] for r in rows])

    # =====================================================
    # VIEW SOURCE (OWNER SAFE)
    # =====================================================

    def get_view_source(self, owner, view_name):

        query = """
            SELECT text
            FROM all_views
            WHERE owner = :owner
              AND view_name = :view
        """

        rows = self._execute_query(
            query,
            {
                "owner": owner.upper(),
                "view": view_name.upper()
            }
        )

        return rows[0][0] if rows else None

    # =====================================================
    # TABLE COLUMNS
    # =====================================================

    def get_table_columns(self, owner, table_name):

        query = """
            SELECT column_name
            FROM all_tab_columns
            WHERE owner = :owner
              AND table_name = :table
        """

        rows = self._execute_query(
            query,
            {
                "owner": owner.upper(),
                "table": table_name.upper()
            }
        )

        return [r[0].upper() for r in rows]