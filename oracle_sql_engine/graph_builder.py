class GraphBuilder:

    def build_graph(self, parsed):

        nodes = {}
        edges = []

        target_column_lineage = parsed.get("target_column_lineage", {})

        for target, sources in target_column_lineage.items():

            # Add target node
            self._add_node(nodes, target, node_type="COLUMN")

            if not sources:
                continue

            for source in sources:

                self._add_node(nodes, source, node_type="COLUMN")

                edges.append({
                    "from": source,
                    "to": target,
                    "type": "COLUMN_LINEAGE"
                })

        # Also include table-level nodes
        for table in parsed.get("source_tables", []):
            self._add_node(nodes, table, node_type="TABLE")

        for table in parsed.get("target_tables", []):
            self._add_node(nodes, table, node_type="TABLE")

        return {
            "nodes": list(nodes.values()),
            "edges": edges
        }

    # =====================================================
    # INTERNAL NODE ADDER
    # =====================================================

    def _add_node(self, nodes_dict, identifier, node_type):

        identifier = identifier.upper()

        if identifier in nodes_dict:
            return

        # Determine if column or table
        if identifier.count(".") >= 2:
            # OWNER.TABLE.COLUMN
            node_type = "COLUMN"
        elif identifier.count(".") == 1:
            # TABLE.COLUMN
            node_type = "COLUMN"
        else:
            node_type = "TABLE"

        nodes_dict[identifier] = {
            "id": identifier,
            "label": identifier,
            "type": node_type
        }