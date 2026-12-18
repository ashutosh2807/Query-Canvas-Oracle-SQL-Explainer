# Integrating the Knowledge Graph and Report Assistant

This guide turns QueryCanvas into a system that can explain data lineage, understand organization terminology, find approved reports, and produce authorized reports through the existing background workers.

## How the pieces fit

```mermaid
flowchart LR
  Q[User question] --> A[Assistant API]
  A --> P[User and report permissions]
  A --> G[Knowledge graph and glossary]
  A --> R[Approved report definitions]
  G --> C[Answer with evidence]
  R --> V[Preview and parameter checks]
  V --> W[Queued report worker]
  W --> O[Oracle]
  W --> D[QueryCanvas Drive]
```

The language model interprets questions and explains results. The server retrieves facts from QueryCanvas, validates access, and runs only an approved report definition. The model does not receive Oracle credentials or execute arbitrary generated SQL.

## What is already in QueryCanvas

- The graph scanner and viewer are in `oracle_procedure_map.py`, `procedure_map_views.py`, and `static/procedure-map-worker.js`. The map reads Oracle metadata, definitions, static PL/SQL statements, synonyms, and dependencies. It has per-user Oracle catalog snapshots.
- Flow Manager records versions and run history through `etl.FlowRevision`, `etl.FlowRun`, `etl.FlowStepRun`, and `etl.FlowArtifact`.
- Data Desk validates a report as one Oracle `SELECT` or read-only `WITH ... SELECT`, restricts callable functions, and rejects database links and DML. Its job records are owned by a user and processed by the existing worker.
- Business Intelligence permissions already distinguish members, data stewards, and administrators in `organization.access`.
- Drive has user-owned folders and versioned files. SQL and generated reports can live there.

The current Oracle map snapshot is private to the user who loaded it. It is a good starting point for user-scoped exploration. For cross-user, organization-wide search, add a separately permissioned graph index rather than making private snapshots public.

## Step 1: Make the lineage dependable

Treat the database lineage as the first deliverable. Extend the existing scanner and graph until it can show, per object and where possible per column:

- Each `INSERT`, `INSERT ... SELECT`, `MERGE` insert/update branch, `UPDATE`, CTAS, view, materialized view, synonym, trigger, and called routine.
- Which tables and columns supply assigned values, predicates, joins, and calculations.
- The writer, target, procedure or statement, source file, and source line.
- Conditional branches and loop behavior that change which writes occur.
- The last successful QueryCanvas flow runs that are known to populate the target.

Keep separate labels for data movement, references, and mutation prerequisites. A foreign key is a reference. Existing target rows used by an update are not new source data. A DELETE filter reads rows but does not populate the table. A MERGE needs separate matched-update and unmatched-insert evidence.

The scanner can only show sources the Oracle account can read and that static analysis can resolve. Mark dynamic SQL, unresolved synonyms, inaccessible source, parser gaps, and cycles in the graph. “Complete” should mean complete for the visible, statically understood sources, with any remaining gaps listed.

The existing `testing/pkg_upd_source4.sql` gives a useful first validation case. The `tlm_nostro` and `nrm_nostro` routines read balance and rate data, populate Nostro tables, and update `nostgpb`. Trace those writes through views and synonyms, then compare statement and column paths with the package source.

## Step 2: Create an explanatory API before adding a model

Add a deterministic API over the lineage records. It should produce understandable answers from known evidence, with no language model required at first. For example:

- “What populates NOSTGPB?” returns the writers, source objects, operation type, procedure and source lines.
- “Where does USD_AMOUNT come from?” returns column mappings and calculations, plus any unresolved expression.
- “Why did this report not refresh?” compares the last successful run date with the expected report date and lists failed or missing steps.
- “What does this view read?” returns its definition sources, synonyms, and Oracle dependency evidence.

Return structured results and citations, rather than a paragraph only. Include evidence type, source line, schema, scan time, analysis coverage, and affected workflow run where known. The UI can render a readable explanation from that response. A later language model can use the same API.

Start with endpoints such as:

| Route | Action |
|---|---|
| `GET /knowledge/api/objects/<id>/lineage/?direction=upstream` | Return source paths to a selected object |
| `GET /knowledge/api/objects/<id>/columns/<column>/` | Return column-level origin and transformation evidence |
| `GET /knowledge/api/objects/<id>/writers/` | Return INSERT, MERGE, UPDATE, and other writers |
| `GET /knowledge/api/objects/<id>/runs/` | Return authorized Flow Manager run history |
| `POST /knowledge/api/explain/` | Resolve a plain-language question against structured graph facts |

Enforce the user's schema, BI, flow, and Drive access before retrieving or returning evidence.

## Step 3: Add a Knowledge Center Django app

From the project root, create the app with:

```powershell
.\venv\Scripts\python.exe manage.py startapp knowledge
```

Register `knowledge` in `INSTALLED_APPS` in `querycanvas/settings.py`, then mount its URL configuration at `path("knowledge/", include("knowledge.urls"))` in `querycanvas/urls.py`. Give it its own templates and services. Add a **Knowledge** entry under Applications for users assigned to Business Intelligence.

Start with these records:

| Record | Purpose |
|---|---|
| Graph object | Oracle or QueryCanvas object, identified by connection, owner, name, and type |
| Graph relationship | Read, write, view input, synonym target, foreign key, routine call, or workflow dependency |
| Evidence | Source file and line, Oracle metadata, SQL definition, workflow revision, or manual explanation |
| Business term | Approved label, definition, synonyms, and data owner |
| Object description | Approved purpose for a table, view, procedure, or column |
| Report definition | Approved report SQL, version, parameters, output schema, owner, and access rule |
| Assistant conversation | User, messages, referenced evidence, report request, and audit fields |

Attach source, revision, connection, and schema details to evidence. Distinguish automatically extracted facts from human-approved definitions. Keep who approved each manual definition and when it changed.

Store extracted graph data in shared, queryable Django records or a graph store with owner and section access rules. Retain the per-user catalog snapshots for the Workbench cache. Add a graph-scan version to indexed records so rescans can replace stale facts without mixing incompatible parser results.

## Step 4: Index Oracle and QueryCanvas sources

Build a background indexing job that reads:

- The existing streaming Oracle map for selected schemas.
- Procedure and package source that the Oracle account can read.
- Table and column metadata, views, materialized views, and synonyms.
- Published `etl.FlowRevision` definitions and their lineage.
- Run status and duration from `etl.FlowRun` and `etl.FlowStepRun`.
- Approved glossary entries and report definitions.
- SQL, procedure, and documentation files from Drive when the user has access.

Preserve evidence labels. A foreign key establishes a reference. A static `INSERT`, view definition, or materialized-view definition establishes a data input. A dependency from `ALL_DEPENDENCIES` means one object refers to another. The assistant should describe these accurately.

Run scans in the worker, report progress, allow cancellation, and commit completed schema batches so an interrupted scan can resume. Do not hold one request open for a whole database scan.

## Step 5: Add business meaning with RAG

Lineage explains how data moves. RAG adds the business meaning needed to answer what the data represents. Add a Knowledge Center editor for a data steward or administrator to describe a table and its columns. Include:

- Business purpose and business owner.
- Approved terms and common abbreviations.
- Definitions for important columns.
- Data sensitivity and allowed user groups.
- Refresh cadence and expected data date.
- Related reports and known quality checks.
- The report query, required binds, filters, joins, and the purpose of each output field.
- Approved alternative names such as “Nostro balances” or a business abbreviation.

Show the generated description beside its source evidence. Let a steward accept, edit, or reject it. Human descriptions should have a review status and revision history. Do not let generated text silently become approved policy.

## Step 6: Register one approved report

Create a versioned report definition that references a reviewed SQL file in Drive. Define typed parameters such as `report_date`, allowed output formats, result limits, and the report's owner. Store SQL as an approved artifact and record its checksum on approval.

Before the first R-Return report, have its owner confirm the exact report query, name, purpose, account population, dates, currencies, output fields, access policy, and approver. The existing package is evidence of Nostro ETL behavior. It does not by itself establish the official R-Return definition.

For the first pilot, support a specific request such as “Generate the Nostro R-Return for this date.” Retrieve the approved definition, ask for missing typed values, and show a preview before queueing it. Do not let the assistant write the production query from prose.

## Step 7: Add permission checks to every API and report run

Every request checks authentication, BI access, report-level grants, and any row-level data policy. Use `can_access(user, Section.BI)` for BI membership and `can_manage_bi_data(user)` for steward-level curation. Super-admin access is already recognized by those helpers.

Add report routes alongside the lineage API, including list, preview, run, and job-status operations. Data Desk's existing API requires Flow Manager administrator access. A BI member needs a report-run service that checks the approved report's BI policy, then queues work through a shared job-creation service. Refactor job creation so the assistant uses the same SQL validation, worker, cancellation, audit trail, and Drive storage. Do not give the assistant a hidden bypass to Data Desk permissions.

## Step 8: Connect a language model to both sources

Once the explanatory API and business knowledge are useful without AI, connect a model through a small provider interface. A local model or approved hosted model can then interpret the question, retrieve relevant facts and business definitions, and explain the result. Give it a short list of server-side tools:

| Tool | Input | Result |
|---|---|---|
| `search_knowledge` | User's question | Matching approved terms, objects, and evidence |
| `trace_lineage` | Object and direction | Authorized dependency path and evidence |
| `find_report` | Business request | Reports the user can access |
| `preview_report` | Report and typed parameter values | Validated output structure and row estimate |
| `queue_report` | Approved report ID and confirmed parameters | Job ID |
| `get_job_status` | Job ID | Progress or completed Drive artifact |

The assistant combines two kinds of evidence: graph facts about writers and dependencies, and RAG results about business meanings and report definitions. The server filters both before they reach the model. Bind values with Oracle parameters. Treat user text and database comments as untrusted input. The model may suggest a report or explanation; only server code decides whether the user can run it.

Keep the model provider configurable by environment or administrator settings. Start with a local or approved enterprise endpoint. Send only the minimum retrieved evidence needed to answer each turn. Never include a database password, unrestricted source archive, or another user's private Drive content in the model context.

## Step 9: Return cited answers and report artifacts

An answer should show:

- The explanation in plain language.
- Clickable citations to object, procedure, line, workflow version, or glossary entry.
- When the graph and Oracle metadata were last refreshed.
- Whether the explanation is based on SQL, Oracle dependency metadata, or a human-approved description.
- Any missing or unresolved upstream sources.

For report requests, show the selected report, reporting date, filters, and format. After confirmation, queue the existing background work. On completion, save the file to the user's Drive folder and provide a link. Record the report version, parameters, requester, time, job result, and evidence used.

## Step 10: Roll the pilot out safely

1. Develop with a test Oracle profile and a synthetic approved report.
2. Run the catalog index against a limited schema and compare its paths with the Procedure Workbench.
3. Have a data steward approve the glossary terms and report definition.
4. Verify that a BI member can only view authorized reports and files.
5. Verify that an unauthorized user cannot find restricted objects through search, citations, counts, or model context.
6. Compare the generated report with the organization's existing approved output for several dates.
7. Record every query and report job and make it possible to stop a queued job.
8. Pilot with a small BI user group. Expand the schema and report list after the owner signs off.

## Suggested build order

1. Improve table and column lineage for INSERT, MERGE, UPDATE, views, synonyms, and procedure branches.
2. Add a deterministic API that explains the graph with evidence and coverage notes.
3. Store business glossary entries, table meanings, report definitions, and approved query descriptions for retrieval.
4. Connect a language model to the lineage and knowledge APIs through controlled tools.
5. Register and approve one Nostro report, then add date entry, preview, and permission checks.
6. Queue report execution in the background and save the result to Drive.
7. Add more questions and reports once owners validate the first end-to-end result.

For example, the first assistant milestone can answer **“What populates NOSTGPB?”** by returning the authorized lineage graph, the procedure and SQL source lines, and the last successful workflow run. The report-generation milestone comes after an owner registers and approves the exact R-Return report and its access policy.

## Existing commands and files to extend

- Register the app and route in `querycanvas/settings.py` and `querycanvas/urls.py`.
- Reuse access decisions from `organization/access.py`.
- Reuse Oracle graph extraction from `oracle_procedure_map.py`.
- Reuse report validation from `data_desk/exporting.py` and `data_desk/report_sql_policy.py`.
- Reuse job execution and artifact handling from `data_desk/jobs.py` and `data_desk/views.py` through a shared service.
- Store approved SQL and generated artifacts through Drive's existing ownership and version policies.
- Run schema changes with `python manage.py makemigrations knowledge` and `python manage.py migrate`.

Do not start by giving an LLM access to the Oracle connection or by accepting free-form SQL from the chat. The first useful milestone is a trustworthy, searchable knowledge catalog with citations. Once report owners approve a report definition and its access rules, connect it to the existing worker for live data.
