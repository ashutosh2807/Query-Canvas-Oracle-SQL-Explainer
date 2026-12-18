class LogicGenerator:

    def generate(self, parsed):

        if not parsed:
            return "No analysis available."

        lines = []

        operations = parsed.get("operations", [])
        source_tables = parsed.get("source_tables", [])
        target_tables = parsed.get("target_tables", [])
        target_column_lineage = parsed.get("target_column_lineage", {})
        bind_variables = parsed.get("bind_variables", [])

        # =====================================================
        # OPERATIONS
        # =====================================================

        if operations:
            lines.append("=== OPERATIONS DETECTED ===")
            for op in sorted(set(operations)):
                lines.append(f"- {op}")
            lines.append("")

        # =====================================================
        # TARGET TABLES
        # =====================================================

        if target_tables:
            lines.append("=== TARGET TABLES ===")
            for t in sorted(set(target_tables)):
                lines.append(f"- {t}")
            lines.append("")

        # =====================================================
        # SOURCE TABLES
        # =====================================================

        if source_tables:
            lines.append("=== SOURCE TABLES ===")
            for s in sorted(set(source_tables)):
                lines.append(f"- {s}")
            lines.append("")

        # =====================================================
        # COLUMN LINEAGE
        # =====================================================

        if target_column_lineage:
            lines.append("=== COLUMN LINEAGE (TARGET ← SOURCE) ===")

            for target_col in sorted(target_column_lineage.keys()):

                sources = target_column_lineage[target_col]

                if not sources:
                    lines.append(f"{target_col} ← [UNKNOWN]")
                    continue

                if isinstance(sources, list):
                    src_text = ", ".join(sorted(set(sources)))
                else:
                    src_text = str(sources)

                lines.append(f"{target_col} ← {src_text}")

            lines.append("")

        # =====================================================
        # BIND VARIABLES
        # =====================================================

        if bind_variables:
            lines.append("=== BIND VARIABLES DETECTED ===")
            for b in sorted(set(bind_variables)):
                lines.append(f"- {b}")
            lines.append("")

        # =====================================================
        # FALLBACK
        # =====================================================

        if not lines:
            return "No significant SQL logic detected."

        return "\n".join(lines)