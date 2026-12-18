class LineageEngine:

    def __init__(self, metadata, cache, max_depth=50):
        self.metadata = metadata
        self.cache = cache
        self.max_depth = max_depth

    # =====================================================
    # PUBLIC: FULL UPSTREAM LINEAGE
    # =====================================================

    def get_full_lineage(self, object_name):

        object_name = object_name.upper()

        graph = {}
        visited = set()

        def build(obj, depth):

            if depth > self.max_depth:
                return

            if obj in visited:
                return

            visited.add(obj)

            # Cache check
            cached = self.cache.get_dependency(obj)
            if cached is not None:
                dependencies = cached
            else:
                dependencies = self.metadata.get_object_dependencies(obj)
                self.cache.cache_dependency(obj, dependencies)

            graph[obj] = sorted(dependencies)

            for dep in dependencies:
                build(dep, depth + 1)

        build(object_name, 0)

        return graph

    # =====================================================
    # OPTIONAL: DOWNSTREAM LINEAGE
    # =====================================================

    def get_downstream_lineage(self, object_name):

        object_name = object_name.upper()

        query = """
            SELECT owner, name
            FROM all_dependencies
            WHERE referenced_name = :name
        """

        rows = self.metadata._execute_query(
            query,
            {"name": object_name.split('.')[-1]}
        )

        return [
            f"{r[0].upper()}.{r[1].upper()}"
            for r in rows
        ]