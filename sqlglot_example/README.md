# Oracle report lineage example

The production model now lives in the project root as `oracle_model.py`.
`oracle_lineage.py` in this folder is a compatibility import retained for the
example CLI and older callers. Both entry points use the same Oracle AST model.

It models base tables, CTEs, derived tables, scalar/correlated subqueries,
recursive column dependencies across CTEs, filters, explicit joins, Oracle
legacy outer joins with `(+)`, `START WITH` / `CONNECT BY` hierarchy metadata,
Oracle hierarchy pseudocolumns (`LEVEL`, `CONNECT_BY_ISLEAF`,
`CONNECT_BY_ISCYCLE`), `UNION` / `UNION ALL` / `MINUS` / `INTERSECT`, grouping,
ordering, window partitions/orders, and `CASE` expressions.

Scalar SELECT outputs remain connected to the enclosing projection, and
correlated `EXISTS` and `NOT EXISTS` predicates are emitted as
`CORRELATED_EXISTS` / `CORRELATED_NOT_EXISTS` conditions (not incorrectly as
ordinary joins). The outer filter lists its correlated source columns and its
`subqueries` metadata, preserving `type: EXISTS` versus `type: NOT_EXISTS`.

When `SELECT *` reads from a CTE or derived table, its known output columns are
expanded into concrete report columns before recursive lineage is calculated.
For physical-table `*`, pass `schema` metadata if concrete expansion is needed.

Comma-style Oracle `FROM` sources are retained as `from_syntax` entries with
`syntax: COMMA_FROM`. They do not create redundant semantic join edges when
WHERE predicates already connect the sources. An actually unconnected comma
source is reported as `type: CROSS` with a `CROSS_JOIN` graph edge.

Each WHERE/HAVING/QUALIFY filter exposes `boolean_tree`, and query blocks also
have `where_boolean_tree` (and analogous HAVING/QUALIFY keys). The tree retains
the parsed `AND`, `OR`, and `NOT` nesting so a UI never needs to guess operator
precedence from a flat SQL string.

ORDER BY expressions resolve explicit SELECT aliases before table columns. An
alias order entry has `reference_type: SELECT_ALIAS`, `target_output`, and
`resolved_source_columns`; ordinary column orders have
`reference_type: COLUMN_EXPRESSION`.

Dependencies identify whether they come from a physical `COLUMN`, a `ROW` set,
or an `EXPRESSION`. In particular, `COUNT(*)` uses a `ROW` dependency (such as
`employees rows`), whereas `COUNT(e.salary)` uses the `employees.salary`
column dependency.

Every explicit, implicit, and Oracle legacy `(+)` join carries
`source_columns` and a `boolean_tree` for its predicate. A `join_condition`
graph node receives `JOIN_USES` edges from those individual dependencies,
while the normal table-to-table `JOIN` edge retains the overall relationship.

Legacy Oracle outer joins work with the marker on either side and inside
functions, for example `a.id = b.id(+)`, `a.id(+) = b.id`, and
`TRIM(a.id) = TRIM(b.id(+))`. The relation containing `(+)` is recorded as the
optional side. A predicate using `(+)` against only one source alias is not a
valid two-relation join and is returned with a resolution warning.

Additional marked predicates on the nullable side, such as
`a.id = b.id(+) AND b.status(+) = 'ACTIVE'`, are attached to that same legacy
join in `conditions` and `predicates`; they are not misclassified as WHERE
filters.

## Install and run

```powershell
pip install -r requirements.txt
python main.py query.sql --output lineage.json
```

Or call the module from your application:

```python
from oracle_lineage import analyze_oracle_sql, lineage_to_networkx

lineage = analyze_oracle_sql(report_sql)
if not lineage["success"]:
    raise ValueError(lineage["error"])

nodes = lineage["graph"]["nodes"]
edges = lineage["graph"]["edges"]
graph = lineage_to_networkx(lineage)  # optional NetworkX conversion

# Pre-resolved report output -> physical-source paths (including CTE columns)
salary_lineage = next(item for item in lineage["column_lineage"] if item["output"] == "salary")
```

`column_lineage[*].relation_paths` contains the compact path made only of
relation columns (for example `employees.salary → employee_hierarchy.salary →
employee_details.salary → report.salary`). The detailed `paths` additionally
includes query-projection and scalar-subquery output nodes (for example
`employees.salary → scalar_subquery.MAX(e3.salary) → report.maximum_salary`).

The `graph` format is:

```json
{
  "directed": true,
  "multigraph": true,
  "nodes": [{"id": "table:1", "kind": "table", "label": "CUSTOMERS"}],
  "edges": [{"id": "edge:1", "source": "table:1", "target": "query:1", "kind": "READS_FROM"}]
}
```

Useful node kinds are `table`, `cte`, `subquery`, `query_block`, `filter`,
`output_column`, and `result`. Important edge kinds are `READS_FROM`,
`PRODUCES`, `JOIN`, `FILTER_USES`, `FILTERS`, `DERIVES_FROM`, `SET_MEMBER`, and
`SCALAR_SUBQUERY`.

For hierarchical queries, the query block has a `hierarchy` member with
`start_with`, `connect_by`, `prior_columns`, `child_columns`, and hierarchy
pseudocolumns. It also identifies `SYS_CONNECT_BY_PATH`, `CONNECT_BY_ROOT`,
and `ORDER SIBLINGS BY` when present. The graph includes a `hierarchy` node and
`HIERARCHY_START_WITH`, `HIERARCHY_PRIOR`, and `HIERARCHY_CHILD` edges.

## Accuracy boundary

The graph is reliable for the SQL text supplied. A query alone cannot identify
which table owns an unqualified column such as `STATUS` when several sources
may contain it. Those references are clearly marked `ambiguous: true` instead
of being guessed. Pass Oracle metadata when available to improve it:

```python
schema = {
    "SALES.ORDERS": ["ORDER_ID", "CUSTOMER_ID", "STATUS"],
    "SALES.CUSTOMERS": ["CUSTOMER_ID", "NAME"],
}
lineage = analyze_oracle_sql(report_sql, schema=schema)
```

For UI rendering, use `summary.base_tables`, `summary.joins`, and
`summary.filters` for side panels; use `graph.nodes` and `graph.edges` for the
canvas. Keep `warnings` visible to users so ambiguity and unsupported SQL are
never silently presented as fact.
