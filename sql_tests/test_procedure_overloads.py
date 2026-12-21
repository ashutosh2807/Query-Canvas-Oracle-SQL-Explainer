from unittest import TestCase
from unittest.mock import patch

from oracle_procedure_lineage import analyze_procedure_workspace


def package(source, **options):
    body = f"PACKAGE BODY tasks AS {source} END tasks;"
    return analyze_procedure_workspace([{"name": "tasks.pkb", "owner": "OPS", "source": body}],
                                       schemas=["OPS"], **options)


class ProcedureOverloadTests(TestCase):
    def test_selects_only_the_real_writer_and_its_specification(self):
        result = analyze_procedure_workspace([
            {"name": "body.pkb", "source": """PACKAGE BODY publish AS
                PROCEDURE save(item NUMBER) IS BEGIN INSERT INTO amounts VALUES(item); END;
                PROCEDURE save(item VARCHAR2) IS BEGIN INSERT INTO labels VALUES(item); END;
            END;"""},
            {"name": "spec.pks", "source": """PACKAGE publish AS
                PROCEDURE save(item NUMBER);
                PROCEDURE save(item VARCHAR2);
            END;"""},
            {"name": "caller.prc", "source": """PROCEDURE run_job(v IN VARCHAR2) IS
                BEGIN publish.save(v); END;"""},
        ])
        number, text, _, _, caller = result["routines"]
        self.assertEqual(caller["calls"][0]["target_id"], text["id"])
        self.assertEqual(caller["transitive_writes"], ["LABELS"])
        self.assertEqual([entry["line"] for entry in number["locations"]], [2, 2])
        self.assertEqual([entry["line"] for entry in text["locations"]], [3, 3])
        self.assertFalse(result["diagnostics"])

    def test_named_arguments_defaults_and_function_context(self):
        result = package("""
            PROCEDURE emit(v NUMBER, n NUMBER DEFAULT 1) IS BEGIN NULL; END;
            PROCEDURE emit(n NUMBER, s VARCHAR2) IS BEGIN NULL; END;
            FUNCTION emit(v NUMBER) RETURN NUMBER IS BEGIN RETURN v; END;
            PROCEDURE run_job IS a NUMBER;
            BEGIN
                emit(a);
                emit(s => 'test', n => 3);
                a := emit(42);
            END;""")
        *targets, caller = result["routines"]
        self.assertEqual([c["target_id"] for c in caller["calls"]], [r["id"] for r in targets])
        self.assertFalse(result["diagnostics"])

    def test_nested_scopes_do_not_leak_shadowed_variables(self):
        result = package("""
            PROCEDURE put(v NUMBER) IS BEGIN NULL; END;
            PROCEDURE put(v CLOB) IS BEGIN NULL; END;
            PROCEDURE run_job(x NUMBER) IS
            BEGIN
                DECLARE x CLOB; BEGIN put(x); END;
                put(x);
                FOR x IN (SELECT * FROM src) LOOP put(x); END LOOP;
                put(x);
            END;""")
        number, clob, caller = result["routines"]
        self.assertEqual([c.get("target_id") for c in caller["calls"]],
                         [clob["id"], number["id"], None, number["id"]])
        self.assertEqual(caller["calls"][2]["resolution"], "ambiguous")

    def test_catalog_methods_constructors_and_supertypes_resolve_in_their_owner(self):
        result = package("""
            PROCEDURE put(v NUMBER) IS BEGIN NULL; END;
            PROCEDURE put(v element) IS BEGIN NULL; END;
            PROCEDURE put(v obj) IS BEGIN NULL; END;
            PROCEDURE run_job(x obj) IS
            BEGIN
                put(x.get_num);
                put(x.get_value(1));
                put(obj(x));
                put(text_element('test'));
                put(x.mixed(1));
            END;""", catalog_type_methods={
                "OTHER": [("OBJ", None, None, "GET_NUM", None, "VARCHAR2")],
                "OPS": [("ELEMENT", None, None, None, None, None),
                        ("OBJ", "OPS", "ELEMENT", "GET_NUM", None, "NUMBER"),
                        ("OBJ", "OPS", "ELEMENT", "GET_VALUE", "OPS", "ELEMENT"),
                        ("OBJ", "OPS", "ELEMENT", "MIXED", None, "NUMBER"),
                        ("OBJ", "OPS", "ELEMENT", "MIXED", "OPS", "ELEMENT"),
                        ("TEXT_ELEMENT", "OPS", "ELEMENT", None, None, None)],
            })
        number, parent, child, caller = result["routines"]
        calls = [c for c in caller["calls"] if c["name"] == "PUT"]
        self.assertEqual([c.get("target_id") for c in calls],
                         [number["id"], parent["id"], child["id"], parent["id"], None])
        self.assertEqual(calls[-1]["resolution"], "ambiguous")

    def test_unknown_values_remain_ambiguous_and_do_not_make_false_links(self):
        result = package("""
            PROCEDURE put(v VARCHAR2) IS BEGIN INSERT INTO a VALUES(v); END;
            PROCEDURE put(v NUMBER) IS BEGIN INSERT INTO b VALUES(v); END;
            PROCEDURE run_job(x master.col%TYPE) IS
            BEGIN put(x); put(NULL); put(unknown_fn(42)); END;""")
        self.assertEqual([d["code"] for d in result["diagnostics"]], ["call_ambiguous"] * 3)
        self.assertFalse(result["routines"][-1]["transitive_writes"])

    def test_external_language_and_runtime_sql_are_explicit_analysis_limits(self):
        result = analyze_procedure_workspace([{"name": "tasks.sql", "source": """
            FUNCTION ping RETURN NUMBER AS LANGUAGE JAVA NAME 'Tools.ping() return int';
            PROCEDURE run_job(stmt VARCHAR2) IS BEGIN EXECUTE IMMEDIATE stmt; END;
        """}])
        self.assertEqual([(d["code"], d["severity"]) for d in result["diagnostics"]],
                         [("external_implementation", "info"), ("dynamic_sql", "info")])

    def test_truncated_metadata_cannot_make_an_overloaded_method_look_unique(self):
        from sql_tests.test_oracle_procedure_catalog import ProcedureCatalogTests
        fixture = ProcedureCatalogTests()
        self.addCleanup(fixture.doCleanups)
        metadata, _, _ = fixture.oracle_fixture()
        metadata["REPORTS", "ALL_SOURCE"] = [("P", "PROCEDURE", 1, "PROCEDURE p IS BEGIN NULL; END;")]
        metadata["REPORTS", "ALL_TYPES"] = [
            ("OBJ", None, None, "GET_VALUE", None, "NUMBER"),
            ("OBJ", None, None, "GET_VALUE", None, "VARCHAR2"),
        ]
        import oracle_procedure_catalog as catalog
        with patch.object(catalog, "_MAX_TYPE_METHODS", 1):
            result = catalog.load_oracle_procedure_catalog("warehouse", ["REPORTS"])
            self.assertFalse(result["type_methods"])
        result = catalog.load_oracle_procedure_catalog("warehouse", ["REPORTS"])
        self.assertEqual(result["type_methods"]["REPORTS"], metadata["REPORTS", "ALL_TYPES"])
