<h1 align="center">
  <img src="docs/walkthrough/datacanvas.svg" width="100%" alt="DATACanvas — Trace a report back to its SQL">
</h1>

<p align="center">
  <a href="#run-the-application"><strong>Run locally</strong></a> &nbsp; · &nbsp;
  <a href="#interactive-walkthrough"><strong>Take the tour</strong></a> &nbsp; · &nbsp;
  <a href="#compare-a-full-year"><strong>Try a chart</strong></a> &nbsp; · &nbsp;
  <a href="BI_REPORTS.md"><strong>BI guide</strong></a> &nbsp; · &nbsp;
  <a href="#reference"><strong>Reference</strong></a>
</p>

**DATACanvas is a self-hosted workspace for Oracle SQL and PL/SQL.** Trace a number back to its source columns, schedule the ETL jobs that populate your tables and build interactive BI reports.

| [SQL map](#trace-the-sql) | [Lineage](#find-the-source) | [BI charts](#compare-a-full-year) |
| :--- | :--- | :--- |
| [![SQL map of two tables joining to produce five result columns](docs/walkthrough/query-map-dark.png)](docs/walkthrough/query-map-dark.png) | [![Procedure Workbench tracing the tables that feed DAILY_REPORT](docs/walkthrough/table-lineage.png)](docs/walkthrough/table-lineage.png) | [![Daily revenue, target and cost with February 29 highlighted](bi-samples/chart-year-preview.png)](bi-samples/chart-year-preview.png) |
| Follow a column | Find the writer | Compare dates |

> **Try it without Oracle.** View the [sample PDF](docs/examples/branch-report.pdf) or download the [Excel workbook](docs/examples/branch-formulas.xlsx). After [local setup](#run-the-application), you can analyze the sample SQL and PL/SQL and edit the example reports using fictional data.

## Interactive walkthrough

**Why did Delhi miss its target when the team finished ahead?** On 21 December, Delhi settled **4,465** against a target of **4,500**. The five branches together finished **560 above target**. Follow the calculation from the query to the printed page.

**[1 · Map the SQL](#trace-the-sql)** → **[2 · Find the writer](#find-the-source)** → **[3 · Check the report](#build-a-daily-report)** → **[4 · Compare dates](#compare-a-full-year)** → **[5 · Automate the work](#manage-daily-work)**

Expand the steps below for screenshots, sample files and answers. To follow along in the app, sign in with your local superuser account.

### Trace the SQL

<a href="docs/walkthrough/query-map.png">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/walkthrough/query-map-dark.png">
    <img src="docs/walkthrough/query-map.png" alt="DATACanvas maps two source tables, their inner join and a calculation to five result columns. Open the full-size map.">
  </picture>
</a>

Read the [map](docs/walkthrough/query-map.png) from left to right. The two tables join on `branch_id`. **Compute** calculates the difference. **Project** lists the five columns the query returns.

<details>
<summary><strong>Try it · Turn four lines of SQL into this map</strong></summary>

Open **Workbench**, choose **Oracle** and leave **Oracle metadata** on **SQL only** if the option appears. Paste the [sample query](docs/examples/branch-activity.sql) and select **Build query map**. Django parses the statement without executing it.

```sql
SELECT s.report_date, b.branch_name, s.settled, b.target,
       s.settled - b.target AS difference
FROM settlements s
JOIN branches b ON b.branch_id = s.branch_id
```

[![Workbench with the sample query, SQL only selected and the Build query map button below the editor.](docs/walkthrough/workbench.png)](docs/walkthrough/workbench.png)

Use **+** on a card to inspect it. **ER diagram** shows the relationship between the two tables. **Fit** brings the whole map into view.

</details>

<details>
<summary><strong>Check your answer · Which two output columns use the settled amount?</strong></summary>

Choose **Trace a column → settlements → settled → Expand matches**. Follow the highlighted path with **Next use**.

[![The column trace highlights settled in both the original column and the difference calculation.](docs/walkthrough/column-trace.png)](docs/walkthrough/column-trace.png)

The amount appears directly in `settled` and contributes to `difference`. For Delhi, **4,465 − 4,500 = −35**. The report marks a negative difference as **Review**.

</details>

### Find the source

The query starts at `SETTLEMENTS`. **Procedure Workbench** shows how that table gets its rows.

1. Open [branch-lineage.sql](docs/examples/branch-lineage.sql) and use GitHub’s **Download raw file** button.
2. In **Applications → Procedure Workbench → Open local files**, select the file and choose **Analyze workspace**.
3. Search **Tables** for `DAILY_REPORT` and press <kbd>Enter</kbd>. Choose **Hide details → Fit** to see both upstream levels.

<details>
<summary><strong>Reveal the graph · What feeds DAILY_REPORT?</strong></summary>

[![RAW_PAYMENTS feeds LOAD_SETTLEMENTS and then SETTLEMENTS. BUILD_DAILY reads SETTLEMENTS and BRANCHES to write DAILY_REPORT.](docs/walkthrough/table-lineage.png)](docs/walkthrough/table-lineage.png)

`LOAD_SETTLEMENTS` sums payments by branch. `BUILD_DAILY` joins those totals to the targets in `BRANCHES`. **No writer found** means the loaded file doesn't explain who populated that source.

</details>

<details>
<summary><strong>Ask the explainer · Where does DIFFERENCE in DAILY_REPORT come from?</strong></summary>

Open **Lineage explainer**, enter the question above and select **Explain**. The answer shows both source columns. Select **branch-lineage.sql · line 14** to read the matching insert.

[![Lineage explainer shows the expression s.settled minus b.target and links to line 14 of the example.](docs/walkthrough/column-answer.png)](docs/walkthrough/column-answer.png)

[Try four more questions](#lineage-explainer) · [Explore a live Oracle catalog](#oracle-procedure-workbench)

</details>

### Build a daily report

Open **Applications → Business Intelligence → Try a daily report** and confirm your private copy. **Branch targets · Example** includes its own December 2026 data. You can start here without loading either SQL file.

[![Branch settlements for 21 December. Delhi and Chennai need review, while all five branches together are 560 over target.](docs/walkthrough/dec-21.png)](docs/walkthrough/dec-21.png)

Use the four tabs at the lower right of the app. Open each step below to follow the **same five rows** through the report.

<details>
<summary><strong>1 · Data</strong> — Which records are included?</summary>

Set **Settlement date** to **21 December 2026** and choose **Apply**. The **Data sources** panel lists the six columns used by **Branch results**. Find Delhi and compare its **Settled** and **Target** values.

[![Data shows five branches for one date, with six selected source columns on the right.](docs/walkthrough/data.png)](docs/walkthrough/data.png)

[See how to bind a date to your own query](BI_REPORTS.md#change-one-date-across-the-whole-report)

</details>

<details>
<summary><strong>2 · Workbook</strong> — How does the total reach 25,860?</summary>

Select **Summary** at the bottom of the workbook, then select **B2**. The formula bar shows `=SUM(Branches!C3:C7)`. Those five cells hold the settled amounts. **D2** subtracts the combined target of 25,300.

[![Workbook showing the Summary sheet with B2 selected and the SUM formula for the five branches.](docs/walkthrough/workbook.png)](docs/walkthrough/workbook.png)

**Try it in Excel.** [Download the workbook with formulas](docs/examples/branch-formulas.xlsx). Change **Branches!C3** from 4,465 to 4,500. After recalculation, **Summary!B2** should be 25,895 and **Summary!D2** should be 595.

</details>

<details>
<summary><strong>3 · Design</strong> — Why are some rows red?</summary>

Select **Results by branch** once. In **Properties**, open **Conditional formatting**. Negative differences get a red row and **Review** status. Zero or positive differences get a green row and **On target** status. The colors come from the formatting rules. The status text comes from the dataset.

[![Designer with the linked Branch results table selected and two conditional formatting rules in Properties.](docs/walkthrough/design.png)](docs/walkthrough/design.png)

Double-click a heading to edit it. For a custom title, click the title once and choose **Replace with centered text box**. Set its font size in **Properties**. To rearrange the report, add a page and [drag a table to its page tab](BI_REPORTS.md#customize-a-title-and-move-items-between-pages).

Turn on [**Auto-adjust**](BI_REPORTS.md#fit-long-tables-without-overlapping-other-items) to wrap long names, keep objects apart and carry rows onto additional pages with repeated headings. To position a live date, select it and choose **Move date into a text box**.

| [Center and style a title](BI_REPORTS.md#customize-a-title-and-move-items-between-pages) | [Build a multipage report](BI_REPORTS.md#start-with-a-report-layout) |
| --- | --- |
| [![A centered 30-point text box and its formatting controls](bi-samples/design-centered-text-box.png)](bi-samples/design-centered-text-box.png) | [![Page tabs above the report designer and a selected table ready to move](bi-samples/design-multiple-pages.png)](bi-samples/design-multiple-pages.png) |

</details>

<details>
<summary><strong>4 · Preview</strong> — What changes on 22 December?</summary>

Change **Settlement date** to **22 December 2026** and choose **Apply**. Delhi is now 210 above target. Mumbai and Kolkata need review. The layout and saved default date stay the same.

[![Preview for 22 December with updated status labels and daily totals.](docs/walkthrough/dec-22.png)](docs/walkthrough/dec-22.png)

| Daily totals | [21 Dec](docs/walkthrough/dec-21.png) | [22 Dec](docs/walkthrough/dec-22.png) |
| --- | ---: | ---: |
| Settled | 25,860 | 25,475 |
| Target | 25,300 | 25,300 |
| Difference | +560 | +175 |

Choose **Reset** to return to the saved date. For all 31 days, start the [worker](#oracle-flow-manager) and choose **Date range → Full month → Run period**. [Inspect the monthly preview](bi-samples/47-monthly-example.png) or [open the daily rows in Excel](bi-samples/Branch-targets.xlsx).

</details>

[Open the finished PDF](docs/examples/branch-report.pdf) · [Try the Excel formulas](docs/examples/branch-formulas.xlsx) · [Learn about sharing and revisions](BI_REPORTS.md#share-and-revise)

### Compare a full year

A single day tells you whether a branch missed its target. A line chart shows whether the gap is unusual. This separate example uses **366 days of fictional revenue, target and cost data**.

[![Three series on the same date axis with the leap-day spike highlighted in Preview.](bi-samples/chart-year-preview.png)](bi-samples/chart-year-preview.png)

<details>
<summary><strong>Try it · Recreate the chart and inspect the February spike</strong></summary>

1. Open [daily-performance.tsv](docs/examples/daily-performance.tsv), choose **Raw** and copy the text, including the headings.
2. In **Applications → Business Intelligence**, choose **Open regional example** for an unsaved draft. In **Workbook**, select **A1** and paste. The four columns should occupy `A1:D367`.
3. In **Design**, remove the example table from the page and select **Chart → Line**. Enter `A1:D367` as the range. Set **X axis** to **REPORT_DATE** and **Y axis** to **Revenue**.
4. Choose **Add series** twice for **Target** and **Cost**. In **Preview**, hover over the spike or focus the chart and use the arrow keys.

[![Chart setup with REPORT_DATE on X and three color-coded value columns.](bi-samples/chart-year-design.png)](bi-samples/chart-year-design.png)

On **29 February 2024**, revenue reached **949**, against a target of **502** and a cost of **332**. Press <kbd>Home</kbd> or <kbd>End</kbd> to jump to the first or last date.

</details>

If your Oracle query returns one day at a time, enable **Plot every day in Date range** and save the report. Choose **Preview → Date range → Full year → Run period**. The [worker](#oracle-flow-manager) runs the query for each day. [Compare series and group repeated dates](BI_REPORTS.md#compare-a-year-of-daily-figures).

### Manage daily work

<details>
<summary><strong>Drive</strong> — What changed in the saved query?</summary>

Choose **Save SQL to Drive**. Open the saved file in **Drive → Edit file**, add `ORDER BY difference` on a new line and press <kbd>Ctrl</kbd> + <kbd>S</kbd>. Open **Version history → Changes** to compare the two versions. The example below also filters by report date.

[![Drive compares versions 1 and 2 and highlights the new ORDER BY difference line.](docs/walkthrough/drive-history.png)](docs/walkthrough/drive-history.png)

</details>

<details>
<summary><strong>Flow Manager</strong> — How would the two procedures become a daily job?</summary>

In **Applications → Flow Manager → New workflow**, the two **Insert** blocks represent the two writes in the example. The first totals the payments and the second produces the report. Both use the workflow’s `:p_repdt` report date.

[![An unpublished workflow with Roll up payments followed by Build daily report, sharing a single date input.](docs/walkthrough/flow-manager.png)](docs/walkthrough/flow-manager.png)

This is an unpublished design. Running a workflow can change Oracle data. Use real, approved tables and [configure a test connection](#oracle-flow-manager) before running your own version.

</details>

<details>
<summary><strong>Data Desk</strong> — How do I export a month into one workbook?</summary>

In **Applications → Data Desk → Export reports**, use a read-only query with a date filter such as `WHERE s.report_date = :p_repdt`. Choose **From / To dates**, map `:p_repdt` to **Report date** and choose **One consolidated file**. **Preview file tree** shows the planned output.

[![Data Desk with a December date range, one consolidated file and p_repdt mapped to the report date.](docs/walkthrough/data-desk.png)](docs/walkthrough/data-desk.png)

The screenshot shows the setup. To run an export, use a configured Oracle connection, a query for tables you can read, and the worker. For the reverse direction, **Import data** lets you preview a file and map its columns to an Oracle table. [Read the Data Desk guide](#oracle-data-desk).

</details>

## Reference

| I want to… | Open |
| --- | --- |
| Set up a local workspace | [Installation](#run-the-application) · [Settings](#settings) · [Tests](#verify-the-application) |
| Understand SQL and procedures | [SQL analysis](#sql-analysis) · [Oracle catalogs](#oracle-procedure-workbench) · [Lineage questions](#lineage-explainer) |
| Create diagrams and manage files | [Designer](#using-images-in-a-flowchart) · [Drive and access](#drive-and-access) · [Recovery](#drive-recovery) |
| Prepare and share a report | [BI reports](#bi-reports) · [Visual guide](BI_REPORTS.md) · [Sample layouts](bi-samples/Report-layouts.pdf) |
| Automate database work | [Flow Manager and worker](#oracle-flow-manager) · [Data Desk imports and exports](#oracle-data-desk) |

[Back to the walkthrough](#interactive-walkthrough)

## Run the application

Use **Python 3.12+**. Server-side BI formulas also use **Node.js** on the web and worker hosts. Windows x64 users can [prepare a portable copy](#portable-nodejs-for-bi-reports) with one command. People viewing reports only need a browser. Keep your database, `.env`, real SQL and recovery files private.

**1. Install the web app and worker dependencies**

```powershell
git clone https://github.com/ashutosh2807/DataCanvas.git
Set-Location DataCanvas
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-etl.txt
```

**2. Configure a new workspace**

The following command creates `.env` from [.env.example](.env.example) with a random local secret. It leaves an existing configuration untouched.

```powershell
@'
from pathlib import Path
import secrets

if not Path(".env").exists():
    template = Path(".env.example").read_text(encoding="utf-8")
    config = template.replace("replace-this-with-a-long-random-secret", secrets.token_hex(48))
    Path(".env").write_text(config, encoding="utf-8")
'@ | .\.venv\Scripts\python.exe -
.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py createsuperuser
```

**3. Start the web app**

```powershell
.\.venv\Scripts\python.exe manage.py runserver
```

With the example configuration, open [127.0.0.1:8220](http://127.0.0.1:8220/) and sign in. If you changed `HOST` or `PORT`, follow the address Django prints. Keep `DEBUG=True` for local development only.

**4. Start the background worker in a second terminal**

From the same project directory, run the worker for Oracle connection checks, scheduled workflows, Data Desk transfers, BI datasets and date range runs.

```powershell
.\.venv\Scripts\python.exe manage.py run_etl_worker
```

Both processes must use the same database and keys. To connect Oracle, open **Settings → Oracle connections**, save a profile and wait for **Live**. [Configure profiles and workflow permissions](#oracle-flow-manager).

### Portable Node.js for BI reports

If your server already has an approved Node.js installation, skip the setup command and run the check below. On **Windows x64**, you can keep the formula runtime inside the DATACanvas folder without a system installer, PATH changes, npm or a separate Node service.

From the project folder on a connected computer, run the following once.

```powershell
.\.venv\Scripts\python.exe -m bi.node_runtime --bundle
```

This downloads the official [Node.js Windows x64 archive](https://nodejs.org/dist/v24.24.0/), checks it against the [published SHA-256 digest](https://nodejs.org/dist/v24.24.0/SHASUMS256.txt), and keeps only `node.exe` and `LICENSE`. The web app and worker never download a runtime on startup.

**For an offline server**, transfer `dist/DATACanvas-node-v24.24.0-win-x64.zip` through your approved software distribution process. From the server's project root, extract it alongside `manage.py` on each host.

```powershell
Expand-Archive -LiteralPath .\DATACanvas-node-v24.24.0-win-x64.zip -DestinationPath .
```

If IT supplies the original Node.js archive instead, run `python -m bi.node_runtime --archive .\node-v24.24.0-win-x64.zip` in the activated environment. Keep the runtime directory writable only by trusted administrators. The generated `runtime` and `dist` folders are excluded from Git.

**Verify the installation** under the web and worker accounts after configuring `.env`. Restart both services if they are already running.

```powershell
.\.venv\Scripts\python.exe manage.py check_bi_runtime
```

The check prints the selected executable and tests a formula in both preview and worker mode. An explicit `DATACANVAS_NODE` path in `.env` takes priority, followed by the project runtime on Windows, PATH and the standard Windows installation folders. Use a managed Node.js installation on Linux and macOS. When upgrading DATACanvas, rerun the check and prepare the matching runtime if the pinned version changed.

<details>
<summary><strong>Linux and macOS</strong></summary>

Use `python3 -m venv .venv` and replace `.\.venv\Scripts\python.exe` with `.venv/bin/python` in the commands above. For a new configuration, copy `.env.example` to `.env` and replace the placeholder `SECRET_KEY` with the output of `.venv/bin/python -c "import secrets; print(secrets.token_hex(48))"`. Preserve an existing `.env`.

</details>

<details>
<summary><strong>Install without internet access</strong></summary>

The bundled `django_offline_packages` directory contains older wheels and only part of the current dependencies. On a connected machine with the same operating system, architecture and Python version as the target, download the required wheels.

```powershell
python -m pip download --only-binary=:all: --dest wheelhouse -r requirements.txt -r requirements-etl.txt
```

Transfer the project, `wheelhouse`, Python and your chosen BI runtime to the offline machine. Create the virtual environment, run the following command in place of the online install, then continue with step 2.

```powershell
.\.venv\Scripts\python.exe -m pip install --no-index --find-links wheelhouse -r requirements.txt -r requirements-etl.txt
```

</details>

<details>
<summary><strong>Migrate legacy accounts</strong></summary>

After the database migrations, run `python manage.py import_legacy_users` in the activated virtual environment. The importer leaves existing Django users unchanged. Django upgrades legacy password hashes on successful sign-in. The former server in `legacy_asyncio` remains available for reference.

</details>

## SQL analysis

Workbench parses SQL on the Django server. Optional Oracle metadata lookup reads table and column definitions from the database catalog. [Try the sample query](#trace-the-sql).

The analyzer accepts SQL in Oracle, PostgreSQL, MySQL, SQLite, SQL Server, and Snowflake dialects. It supports SELECT, set operations, DML, and CREATE TABLE or VIEW AS SELECT forms represented by the analysis model. Oracle analysis includes inline views, legacy outer joins, correlated subqueries, hierarchical queries, ROWNUM, and analytic expressions such as LAST_VALUE and PARTITION BY. For Oracle `CREATE INDEX` and `CREATE UNIQUE INDEX`, the graph links the source table to the index and shows the columns used in its key expressions. Analysis does not execute the statement. Unsupported syntax returns a diagnostic.

For wildcard expansion and column lineage, Flow Manager administrators and super-admins can select a configured connection under **Oracle metadata** in Workbench or in **Edit analyzed query**. The connection must have access to the referenced objects, including any schema-qualified tables or views. The web environment needs the Oracle driver from `requirements-etl.txt` and the same Oracle profile configuration used by the worker. For an environment-defined profile, provide its password environment variable to the web process as well. **SQL only** is the default.

## Oracle Procedure Workbench

Sign in as a DATACanvas or Flow Manager section admin or a super-admin and open **Applications → Procedure Workbench**. Paste a routine or open several files from your computer or Drive. Save each edited file to Drive with **Ctrl+S**. Package specs (`.pks`), bodies (`.pkb`), and other supported PL/SQL extensions keep their file names. Drive updates keep the existing revision history.

**Analyze workspace** indexes open files without connecting to Oracle. Unqualified names use the first selected schema, or `TRREPS` if no selection has been made. Open-file analysis supports up to 100 files and 4 MiB total, with a 1 MiB limit per file.

Flow Manager admins and super-admins can also analyze the live Oracle catalog.

**Generated SQL** appears in the table lineage, routine flow and lineage explainer. For example, a procedure that sets `v_sql := 'insert into daily_report select id from ' || v_source` and calls `EXECUTE IMMEDIATE v_sql` shows a path from each known `v_source` to `DAILY_REPORT`. Select a dynamic statement to see its reconstructed text and assignment lines. In a database map, use **Inspect SQL from Oracle** to fetch the text. The analyzer reads the source without executing the SQL.

The analyzer also follows `OPEN ... FOR`, `DBMS_SQL.PARSE`, common string operations, simple branches and unchanged SQL passed through unambiguous helper procedures in the same unit. It tracks up to eight alternatives. Runtime input appears as a placeholder such as `:qc_dynamic_1`. If a table name depends on that value, the graph omits the unknown name.

For a generated `BEGIN … END` or `DECLARE … BEGIN … END` block, each identifiable SQL statement gets its own graph step. Select a step to see its position inside the generated block. The source links take you to the original procedure. For example, analyze the following as a local SQL file and search for `DAILY_REPORT` in **Lineage explainer**.

```sql
CREATE OR REPLACE PROCEDURE build_daily IS
  job_text CLOB := q'[BEGIN
    INSERT INTO stage_orders(id) SELECT id FROM raw_orders;
    INSERT INTO daily_report(id) SELECT id FROM stage_orders;
  END;]';
BEGIN
  EXECUTE IMMEDIATE job_text;
END;
/
```

The graph traces `RAW_ORDERS → STAGE_ORDERS → DAILY_REPORT`. The analyzer follows up to three levels of generated blocks. Check **Diagnostics** for deeper nesting, unresolved runtime SQL, or calls to local routines declared inside generated blocks. Refresh older catalogs to include the new analysis.

To combine containers, pick your saved Oracle connection, open **Containers & PDBs**, choose **Select all** or specific containers, then click **Use selection → Load catalog**. The database map includes all visible non-system schemas in those containers. Search for `PDB.SCHEMA.OBJECT` to distinguish names shared by multiple containers. Each scan checks access before reusing cached schema data. Closed or inaccessible PDBs are listed as skipped. The workbench only switches its own Oracle session and never opens a PDB. Database links remain visible as remote references. The graph does not infer links based on matching object names.

Choose **Containers & PDBs → Connection default** for individual schema selection and procedure details.

1. Select an **Oracle connection** and open **Schemas**. Pick individual owners or click **Select all** to include every visible application schema, even on other pages or outside the search results. Oracle-maintained owners are hidden by default. The working schema stays available even if Oracle marks it as maintained, except for SYS and SYSTEM. Use **Include system schemas** to opt in, or **Reload list** after access changes.
2. Click **Use selection**. The browser remembers the selection for each user and connection. **Select all** chooses **Database map**. Click **Load catalog** to start scanning. The map streams each owner's catalog and builds one graph in a browser worker. You can search while it loads, cancel a scan, and reuse completed schemas on the next load. **Refresh** reads the selected owners again. Snapshots are private to the user and connection. System-inclusive scans use separate snapshots.
3. Use **Schemas**, **Object types** or **All objects** for an overview. Find a table, view, materialized view or synonym with the search field. **Direct** includes references such as foreign keys. **Upstream** traces data inputs and lists the earliest known sources. Select a source to see one shortest path, then click a numbered step to zoom in. **Downstream** shows consumers. Procedure and package traces show references and membership. Large views group objects at low zoom and limit the number of links drawn in one frame. The inspector and search use the full loaded index.

For example, a path could start at `STAGING.PAYMENTS`, pass through a synonym, a view and a materialized view, and end at a procedure's INSERT into `REPORTS.DAILY_TOTALS`. The map distinguishes direct SQL inputs from dictionary relationships. It follows visible static statements and definitions. A missing writer, unresolved alias or remote database link marks the end of available evidence. Runtime-generated SQL and sources the connection cannot read can leave gaps. Check **scan notes** for skipped definitions or parser limitations. Source units over 1 MiB and view definitions over 100,000 bytes retain dictionary evidence only.

For source inspection, set **Load as** to **Procedure details**. This view shares limits of 256 source objects, 8 MiB of source and 1 MiB per object across the selection. **Load catalog** reuses the saved snapshot for the same set of owners, even if selected in another order. A failed refresh leaves the previous snapshot available. Connection or credential changes require a fresh scan. Stored source opens read-only. Use **Save copy to Drive** to edit a copy.

In **Table lineage**, choose a table, view, materialized view, or synonym. The graph follows table writes, view inputs, and synonym targets across the selected schemas. For example, selecting both `REPORTS` and `STAGING` lets you trace a write to `REPORTS.TOTALS` back through `STAGING.TOTALS` to its own inputs. Tracing stops at an unselected schema, a database link, or an object whose writer is absent from the analyzed sources. Choose a write or arrow to inspect SQL, source lines, and catalog evidence. **Routine flow** and **Call graph** provide the context for individual procedures. **Diagnostics** lists analysis limits, runtime-generated SQL, and source the parser could only partially read. Catalog coverage depends on the objects and definitions visible to the Oracle account.

The **Tables** sidebar searches tables and shows their known write counts. Select a table or use **Trace this table** on an upstream node to refocus the graph. The back control returns to the previous table. Source links reveal the PL/SQL editor at the selected line. Use **Sources** for open files or **Routines** for individual procedures.

### Lineage explainer

In **Applications → Procedure Workbench**, open PL/SQL files and select **Analyze workspace**, or select schemas and **Load catalog**. For thousands of tables, choose **Load as → Database map** before loading, even for a single schema. It streams the catalog in batches and keeps the graph in a browser worker. Open **Lineage explainer** in either **Procedure details** or **Database map**. Select an object on the left or type a question. Use the schema name to distinguish objects with the same name.

Try these questions with [branch-lineage.sql](docs/examples/branch-lineage.sql) from the [walkthrough](#find-the-source). Use **Analyze workspace** with just this file open.

| Question | What to look for |
| --- | --- |
| What populates DAILY_REPORT? | One insert by `BUILD_DAILY` that reads `SETTLEMENTS` and `BRANCHES`. |
| Trace DAILY_REPORT | Two paths, one from `RAW_PAYMENTS` through `SETTLEMENTS` and one from `BRANCHES`. |
| What uses SETTLEMENTS? | The reader `BUILD_DAILY` and its downstream table `DAILY_REPORT`. |
| Where does DIFFERENCE in DAILY_REPORT come from? | The expression `s.settled - b.target` and its source columns. |
| Explain BUILD_DAILY | The insert statement and a link to its source line. |

Follow a linked object to ask about it, use **Back** to return, or select **View graph**. In a detailed analysis, click a file and line to open the source. In a database map, **Inspect SQL from Oracle** looks up the selected statement or definition and checks that the source still matches the scan. Use **Refresh** once for older snapshots that lack this evidence.

Answers use a fixed set of question patterns and the loaded source code. No AI service is required. The explainer never executes the analyzed SQL. A path shows one shortest known route to each visible starting point. Unavailable definitions, SQL supplied at runtime, external code and unselected schemas can leave gaps. A possible write does not prove that it ran.

For a cursor such as `FOR r IN (SELECT * FROM master WHERE active = 1)`, the explainer can follow the row through matching read-only `master%ROWTYPE` parameters in the same package to an `INSERT ... VALUES` statement. The cursor section shows the read and call line numbers. A parameter declaration alone does not establish a data source. When visible Oracle column metadata is available, SQL inspection expands wildcards and pairs values in an implicit INSERT with columns in dictionary order. Unmatched values remain unpaired when the counts differ or metadata is incomplete.

## Oracle Data Desk

Open **Applications → Data Desk** as a Flow Manager administrator or super-admin. Select a connection configured in **Settings → Oracle connections**. The [ETL worker](#oracle-flow-manager) runs Data Desk transfers alongside Flow Manager workflows. **Query files in Drive** opens your personal query folder.

- **Export reports** runs a batch of read-only Oracle queries. **From / To dates** executes the query once per calendar day, including the end date. **One consolidated file** writes results in date order with one set of headings. You can also choose one file per day or one sheet per day in an Excel workbook. Preview the output folder tree before queueing. Choose Excel, CSV, TXT, or JSON and package the folders into a ZIP.
- **Multi-year exports** can span more than 366 days. Choose **One consolidated file** to keep the entire range in one workbook. Data Desk starts a new worksheet only when another row needs space. With **Include headings** on, each sheet holds 1,048,575 data rows plus the repeated headings. With headings off, all 1,048,576 rows hold data. Daily sheets keep their date and add a suffix such as `2024-02-29_2` when they fill up.
- **Batch limits** apply to output files and size. A job can produce up to 1,000 report files, with 512 MiB available for all published files including the optional ZIP. For longer ranges use one workbook or one sheet per day. A multi-year range still runs the query once for each date.
- **Import SQL folder** scans a local folder and loads its `.sql` files into the batch. The selected folder and its subfolders become the relative output paths in the file preview and ZIP. Use the pencil beside a query to rename the report and its output file, or use **×** to remove the query from the batch. A batch can contain up to 50 queries.
- In **Bind variables**, choose **Find binds in SQL** or **Add bind**. For example, set `:p_repdt` to **Report date** and `:p_input` to **Fixed value → Number** with value `1`. Oracle receives each day's report date as a `DATE` and reuses `1` wherever `:p_input` appears. Mark identifier values such as `00017` as **Text** to preserve the leading zeros. **Report date column** can add the day's date as the first output column or hide report-date columns. Saved workflows that use two date binds for one execution still run in **Two date binds (one run)** mode.
- **Import data** previews an Excel or delimited file from your computer or Drive. Choose the worksheet and header row, or combine numbered sections with repeated headings. Load the destination table's Oracle columns and map your input fields. For wide files, the preview shows 50 source columns at a time. You can filter the destination columns or page through them in groups of 25. Your mappings stay selected across pages and filters. The worker validates values and inserts rows in one transaction.
- **Saved workflows** retain report definitions, dates, file settings, and import mappings. Save and edit SQL in Drive for revision history. A saved report batch uses its saved SQL snapshot. Reopen a Drive query to use newer SQL. Import workflows reuse the settings and mapping with a source file you choose for that run.
- **Jobs** shows progress and cancellation, links to finished files, and an export re-run action. Downloads expire after seven days. Save a file to Drive to keep it under your storage quota.

Data Desk accepts one read-only `SELECT` per report query. The worker revalidates SQL and starts a read-only Oracle transaction. For shared deployments, use a dedicated Oracle reporting account with `READ` on approved tables and vetted views. Set `DATA_DESK_REPORT_PROFILES` to the comma-separated profile names available for exports. An empty setting allows any configured production profile.

Excel uses streaming local workbook generation by default. To use the supplied package, set `ORACLE_EXCEL_PACKAGE` to the owner and package, such as `REPORTS.PKG_EXCEL`, in the web and worker environment. Add `REPORTS.PKG_EXCEL.QUERY_TO_BLOB`, `REPORTS.PKG_EXCEL.QUERY_TO_EXCEL`, and `REPORTS.PKG_EXCEL.OBJECT_TO_BLOB` to the connection's approved routines. Give that account access to the package and report objects. In **File options**, select **Oracle PKG_EXCEL**. For a table, view, materialized view, or local synonym, choose **Oracle object** under **Report source** and enter its owner and name. Use `PUBLIC` as the owner of a public synonym. Data Desk resolves synonyms and verifies access to the target before exporting it. Use **File options** to set the sheet name, date format, auto filter, and table style. Data Desk keeps the workbook's package styling when it can use the returned workbook directly. Combining results or changing the output columns rebuilds the workbook.

For other vetted wrappers, use `ORACLE_EXCEL_FUNCTION` and optionally `ORACLE_RANGE_EXCEL_FUNCTION` and approve their schema-qualified names. Configure fixed values and signatures using `ORACLE_EXCEL_ARGUMENTS` and `ORACLE_RANGE_EXCEL_ARGUMENTS`. Report authors can also supply JSON argument templates with export tokens such as `$sql`, `$date`, `$from_date`, and `$to_date`.

In **Jobs**, choose **Delete** to remove a finished transfer and its generated Data Desk files. Copies previously saved to Drive stay available there.

## Settings

Copy `.env.example` to `.env` when setting up a new environment, then set a unique `SECRET_KEY`, `ALLOWED_HOSTS`, and a SQLite `DATABASE_URL`. Use `DEBUG=False` outside local development. The analysis stays read-only and does not use the configured Django database to execute SQL.

## Interface

The landing page, sign-in, registration and public previews use `templates/public_base.html`, `static/brand.css` and `static/brand.js`. Fonts resolve locally. The interactive workspaces keep their compact header and full-height editors. All screens share the Forest, Navy, Dusty Purple and Midnight themes.

## Application sections and Drive

Open **Workbench** for SQL analysis and **Designer** for diagrams. Both can open a local file or choose a compatible file from an accessible folder in Drive. Signed-in users can save their work to Drive and still open older browser saves. The **Applications** menu shows Procedure Workbench, Flow Manager, Data Desk and Business Intelligence according to your access.

### BI reports

To build a report from an existing layout, open **Applications → Business Intelligence**, edit a report and choose **Design → Layouts**. The [layout gallery](bi-samples/63-report-layouts.png) includes Derivatives report, Customer exposure, Client letter, Outstanding trades and a two-page Letter with trades. [View the four-page sample PDF](bi-samples/Report-layouts.pdf).

Pick a report date, add an optional logo and link each table to your workbook. The designer checks the layout before inserting it. Use [Column headings](bi-samples/64-grouped-columns.png) to group related columns and adjust their widths. Example totals are fixed values. Link a workbook formula range for calculated totals.

**Save this design as a layout** stores a page or the whole design in this browser for your account. Review fixed text for private information before saving. When reusing a layout, add the images and reconnect the workbook items.

Open **Applications → Business Intelligence → Try a daily report** for a private, editable sample. Choose **Preview → Date range → Full month → Run period** to combine daily tables using the ETL worker. Select a table in **Design → Format table** to edit its column headings and conditional colors. [See the monthly example](bi-samples/47-monthly-example.png) or [open the daily rows in Excel](bi-samples/Branch-targets.xlsx).

**Create treasury example** demonstrates linked datasets. The [BI walkthrough](BI_REPORTS.md) covers Data, Workbook, Design and Preview, including how to [choose chart axes and inspect values](BI_REPORTS.md#choose-chart-columns), page through a large dataset and download Excel with formulas or values only. See the [example report](bi-samples/Treasury-layout.pdf) or [download the walkthrough and samples](bi-samples/BI-walkthrough.zip).

To [compare a year of daily figures](BI_REPORTS.md#compare-a-year-of-daily-figures), choose **Design → Chart → Line**, set the date column and use **Add series** for each metric. Hover over any date to read all values together. [View the leap-year example](bi-samples/chart-year-preview.png).

### Wide tables and long PDFs

Start in **BI Reports → Datasets** for Oracle tables with hundreds of fields. [Search and select columns](BI_REPORTS.md#work-with-a-wide-table) across up to 1,000 fields, then page through the rows in Workbook. The data grid displays 40 columns at a time.

Choose **Download → PDF** for every printed page in the current batch. Beyond 50 pages, the ETL worker generates the PDF while you keep working. Open **PDFs** to [check progress](bi-samples/pdf-running.png), cancel a job or [download the finished report](bi-samples/pdf-ready.png) within six hours. There is no fixed PDF page limit.

### Troubleshoot an office installation

- Run `python manage.py check_bi_runtime` under each service account. If the runtime is missing, [prepare the portable copy](#portable-nodejs-for-bi-reports) or set `DATACANVAS_NODE` in `.env` to the full path of your approved executable. Restart both services. See [browser checks](BI_REPORTS.md#browser-verification).
- If switching apps returns **HTTP 405**, note the method, URL path and request ID. Match the ID to the application log to see which view rejected the method. If the response lacks `X-DataCanvas-Request-ID`, check the reverse proxy and server logs too. App pages accept GET and HEAD. Session renewal uses POST to `/session/activity/`. After signing back in, review unsaved work before retrying an action.

### Using images in a flowchart

Open **Designer**, **Edit flow** or **Edit ER**. Choose **Elements → Image** to pick one or more files, drop them onto the canvas or into a layout, or paste a screenshot with **Ctrl+V**. Signed-in users can use **Drive** beside **Image** to choose an image they can download. A batch is selected together and can be undone in one action.

Drag the corner handle to resize. Double-click the image to rotate, flip, adjust brightness, contrast or saturation, or choose **Fill and crop** and drag the preview to frame a detail. Use **Caption / legend** for visible text. **Replace image** keeps the same connectors and layout position. **Reset adjustments** restores the framing and colors of the current image. Choose **Save changes** to apply the edits.

The browser embeds an optimized copy of each PNG, JPEG, WebP or GIF in the diagram. A file can be up to 20 MiB. Animated files use one frame. Copies are scaled to at most 1,600 pixels on the longest side and may be compressed further. The original file stays unchanged. Cropping is reversible, so anyone with the editable diagram can recover the uncropped copy. Use a permanently redacted source for private material.

**Export JSON** keeps an editable copy. PNG, JPG and PDF downloads include the rendered images. Browser drafts share the browser's storage quota, and Drive accepts diagrams up to 8 MiB including image data.

## Oracle Flow Manager

Flow Manager members can inspect workflows, dependencies, and run logs. Flow Manager section administrators and super-admins can publish revisions, schedule runs, execute, test, and reconcile uncertain outcomes. The Workbench remains a SQL analysis tool.

Install the Oracle, credential encryption, and Excel libraries in the same virtual environment as the web app and worker.

```powershell
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: -r requirements-etl.txt
.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py run_etl_worker
```

Run the ETL worker in a separate process from the Django server, using the same application database. One worker process runs both job pools concurrently. Optional `--workers` sets workflow and metadata slots (default 4) and `--data-workers` sets Data Desk transfer slots (default 3), so long exports leave workflow slots available. The SQLite database holds published definitions, the durable queues, report dates, logs, and the Oracle column metadata cache. Oracle performs the SQL operations. Keep the SQLite file on a local disk suitable for concurrent access. Set `ETL_ARTIFACT_ROOT` to a private directory with sufficient disk capacity when storing output files. Back it up with the application database.

Open **Settings → Oracle connections** as a Flow Manager administrator or super-admin. Flow Manager administrators can add profiles and edit or delete profiles they created. Super-admins can manage all saved profiles, including profiles created before ownership was tracked. Open **Edit** to update a profile or **Delete** to review and confirm removal. Profiles with published workflow references, saved Data Desk workflows, test links, or active jobs are protected from deletion. Server-managed environment profiles are configured in the server environment.

Enter an Oracle address in `host:port/service` format, the account, password, and approved routines. Saving queues a read-only check. **Live** shows a recent successful worker check. **Offline** shows a failed check, and **Status expired** means the worker needs to report a fresh result.

The web app encrypts passwords saved in Settings. Both processes need the same `ETL_ORACLE_SECRET_KEY`, or the same Django `SECRET_KEY` when no separate key is set. Keep that key separate from database backups. Once a published workflow or another connection references a profile, use a new profile for a different database address or account. Active jobs also pin the profile's target until they finish. You can rotate the saved password in place.

Existing `ETL_ORACLE_PROFILES` configurations continue to work and can be checked in Settings. Use them for addresses that require a connect descriptor or naming alias. Use a dedicated nonproduction service or schema for Test and verify its grants prevent production writes. Approved routine lists control explicit function and procedure blocks. Oracle grants also govern what pasted SQL, triggers, and called routines can do.

```dotenv
ETL_ORACLE_PROFILES='{"reporting":{"dsn":"oracle.example:1521/REPORTS","user":"ETL_RUNNER","password_env":"ETL_REPORTING_PASSWORD","routines":["APP.AS_XLSX.FUNCTION_NAME"],"test_profile":"reporting-test"},"reporting-test":{"dsn":"oracle-test.example:1521/REPORTS","user":"ETL_TEST","password_env":"ETL_REPORTING_TEST_PASSWORD","routines":["APP.AS_XLSX.FUNCTION_NAME"],"test_only":true}}'
```

For environment profiles, set the named password variables on the worker. The web process needs the profile configuration for the profile picker and Test validation. Set `ETL_ORACLE_CLIENT_LIB_DIR` to an installed Oracle Instant Client directory if the deployment uses Thick mode. Optional per-profile `call_timeout_ms` and `max_blob_bytes` limit calls and returned BLOBs. The default BLOB limit is 32 MiB per output and 64 MiB total per run.

1. Open **Applications → Flow Manager → New workflow**. Choose a profile and declare the flow parameters. An input named `p_repdt` receives the chosen report date. OUT and INOUT values appear in the run details. Step output variables and `_row_count` can feed later SQL binds or decisions.
2. Add SQL, decision, loop, Commit, subflow, or note blocks. For a guided INSERT, load the destination columns and map them to flow variables or a source query. To produce a workbook, add a Function block, enter the actual approved `SCHEMA.AS_XLSX.FUNCTION_NAME`, supply arguments in the function's signature order, choose BLOB, and enter the output filename. The completed run offers the file for download. Procedure blocks support positional inputs and one trailing OUT value.
3. Publish and choose **Run & schedule**. Test uses the isolated connection and rolls back ordinary DML. Review whether approved routines commit internally before using them in Test. A schedule follows the [banking calendar](#schedules-on-the-banking-calendar): how often, which days it may run, whether to skip holidays, the start time in a named time zone, repeats during the day, and automatic tries. **Preview the next runs** shows the dates before saving. Saving pins the schedule to the current published revision. The worker catches up persisted missed occurrences when it restarts.
4. The **Flow Manager** page has five tabs. **Overview** is the [dashboard](#overview-dashboard) with graphs. **Run timeline** shows each job's latest attempt for the selected report date and the step a failed run stopped at. **History** opens earlier attempts and **Re-run** repeats the latest attempt's published revision, report date, inputs, and mode. A repeatable load should use a suitable `MERGE` key or another way to prevent duplicate inserts. **Jobs** lists every published job with its schedule, next run and overall order. **Job groups** links to the [job board](#job-groups-and-the-job-board). **Recent** reopens workflows you last visited.

Run details show the rows Oracle reports for the run's own SQL write blocks. An `INSERT … SELECT` can complete with zero affected rows when the source query finds no matches for the report date. Enable **Require at least one affected row** on a write block that must change data. The block fails before its optional commit if it affects zero rows. The in-app **Walkthrough** includes a read-only example that returns the selected date from Oracle.

Each attempt retains its revision, queue time, execution time, step status, row counts, and files. Child flows reuse a successful production run for the same revision, report date, and typed inputs. A Commit is required before calling a child after parent writes. Oracle commits and child workflow effects that completed earlier remain durable after a later failure.

Independent workflows can run across worker slots. Flows reading or writing common tables are sequenced when one writes, and opaque routine calls reserve their Oracle profile until completion. Use Oracle grants and operational controls for synonyms, triggers, database links, or other dependencies invisible to SQL analysis. A run with an uncertain Oracle outcome blocks conflicting work until a Flow Manager administrator records reconciliation. Running cancellation takes effect at a step boundary, so the configured Oracle call timeout also governs responsiveness during a single long statement.

### Schedules on the banking calendar

A bank's "monthly" is the month end and its "yearly" is 31 March, so the schedule form starts from those meanings and lets you change any part of the rule. The same form is used for a job's schedule and for a job group's schedule.

| How often | Runs on | You can change it to |
| --- | --- | --- |
| Daily | Every working day | Choose the weekdays, Saturdays and Sundays it may run |
| Weekly | Friday | Any weekday |
| Fortnightly | Every other Friday, counted from a first-run date | Any weekday and any first-run date |
| Monthly | The last day of the month | The 1st, the last or first working day, a weekday such as the last Friday, or any date from 1 to 31 |
| Quarterly | The last day of March, June, September and December | The same day choices and any set of months |
| Half yearly | The last day of March and September | The same day choices and any set of months |
| Yearly | 31 March, the financial year end | Any date of any one month or set of months |
| Every N days | A fixed day count from a first-run date | Any count and first-run date |

**Which days it may run** sets the weekdays (Monday to Friday by default), whether every Saturday or Sunday counts, and which Saturdays of the month are working Saturdays (1st, 3rd and 5th by default). **When the date is a closed day** chooses whether a closed day is skipped or the run moves to the next or the previous working day. Period-end jobs default to running earlier (previous working day); a plain daily job defaults to skipping.

**Holidays**: tick **Do not run on holidays** and name the table in the database, for example `REPORTING.HOLIDAY_MASTER`, its date column (`HOLIDAY_DATE` by default), the description column (`DESCRIPTION`), and the Oracle connection that can read it. Choose whether a holiday is skipped or the run moves to the next or the previous working day. The worker reads that table once a day with a read-only query and keeps a copy in the application database, so pages never wait on Oracle for holidays. Holiday names appear on the run calendar and in the schedule preview. When the table cannot be read, jobs run without holiday checks and the job's schedule shows a warning.

**Start time** is a local clock time in a named time zone, with a **report date offset** in days: a job with offset −1 processes the previous business day. A run's business (report) date stays the calendar date of the occurrence even when a closed day or a holiday moves the run.

**Repeat during the day** runs the job continuously after the start time, every N minutes until a time of day. **If the job fails** sets the number of tries (1 to 10) and the minutes between tries. A try repeats the failed attempt's revision, report date and inputs. After the last try the job is marked as needing a manual run on the Overview tab, where **Run now** queues it again. A later successful or queued run for the same report date cancels a pending retry.

**Preview the next runs** calls the same engine the worker uses, so what the preview shows is what will be queued, including holiday shifts.

### Job groups and the job board

A **job group** is an ordered chain of jobs that run one after another, such as an end-of-day sequence or a month-end reporting chain. Open **Flow Manager → Job board**. Drag a job from **Jobs not in a group** into a group, or between the cards of a group, to set where it runs. Each group has a name, a description, and a rule when a job fails: **stop the group** (the remaining jobs are skipped) or **continue with the next job**. A group can have its own schedule, so the whole chain starts on its dates. **Run now** starts a chain at once.

The group-run page lists every job with its status, start and end time, the step it failed at and a link to its run. While the chain runs the page refreshes itself. **Cancel** stops the chain and asks the running job to stop. After the chain stops with a job unfinished, **Resume from this job** continues from the first job that did not succeed without repeating the finished jobs. Groups with run history cannot be deleted; untick their schedule to stop them.

**Overall job order** on the board decides which job runs first when several jobs are waiting in the queue. Drag the jobs into the order you want; lower numbers run first. It is also shown as **Order** on the Jobs tab. Groups with a lower **Group order** are scheduled first.

### Overview dashboard

**Flow Manager → Overview** shows the last 7, 14, 30 or 90 days at a glance: jobs and groups, what is running and queued, the success rate, the average runtime of successful runs, and how many jobs need a manual run. Below the cards: **Runs per day** stacked by outcome, **Outcome mix**, **Runtime of the busiest jobs**, **Where runs fail** (the steps with the most failures), **Scheduled runs** for the next 14 days with holiday markers, and a **Jobs** table with each job's group, schedule, next run, last run, retry state and **Run now** for a job that needs a manual run. The overview refreshes every 15 seconds and reads only the application database, so it stays fast while the worker runs Oracle jobs.

### When a job fails

Every failed run records the step it stopped at. The run page opens on the failed step and shows **Failed at step X of Y** with the Oracle error. The run timeline puts the same line under the job, the Overview's **Where runs fail** ranks the steps that fail most, and a group-run page marks the job that stopped a chain. Each try is shown as `try N`, so a job that failed three times is easy to tell from a job that failed once.

## Drive and access

Run `python manage.py migrate` to create the organization and Drive tables. Open **Settings → Access policies** to manage section roles and temporary assignments. Super-admins can assign roles to accounts or groups. Section admins can assign lower roles to individuals in their own section. Assignments can expire, and delegated access ends when the authority that issued it ends. A BI data steward can read, edit, and download BI files. Use **Share** on a file or folder in Drive to set its individual access policy.

**Settings → Users & groups** lets super-admins enable or disable member accounts, create groups, and manage who belongs to them. **Settings → Workspace** provides theme choices and account details.

**All files** is a single Drive root for every application. SQL saves start in `/queries/<username>` and canvas saves start in `/usr_data/<username>`. You can choose any folder where you have write access. Analyzed canvas diagrams reopen from Drive in Designer. SQL imported into a workflow block becomes part of the published revision. To use edits made later in Drive, load the updated SQL and publish again.

Super-admins and active section admins can read all managed account folders. In **Settings → Workspace access**, an admin can assign a supervisor to read and download from a user’s managed folders. The folders and their files remain under the user’s ownership. Existing Drive files keep their paths, IDs, and access rules.

Ctrl-click or Command-click toggles individual rows, Shift-click selects a range, and Escape clears the selection. Use **Copy**, **Move**, **Download ZIP**, or **Delete** on the selection. The Delete key opens the same confirmation. Drag items onto a folder to move them, or hold Ctrl or Command to copy them. A folder move requires the same owner at the destination. Copies count toward the destination owner's quota.

Use **Upload folder** to preserve relative paths, or drop folders onto Drive. Drive lists skipped files and sends supported files in batches of up to 64. The default limits are 512 folders, 100 MiB per file, and 250 MiB per batch. Directory drops can include empty folders when the browser supplies those entries. SQLite files are checked and stored as downloads.

Uploads, copies, and moves appear under **Transfers**. Keep the Drive tab open while browsing other folders or working in another tab. Transfers wait for the network to return and check whether the last batch already saved before continuing. Choose **Retry** for a transfer that needs attention or **Cancel** to stop it. Completed batches stay in Drive.

Select a file to preview it. PDF zoom and fit controls float along the bottom of the viewer, and matching words are highlighted on the rendered page. Use **Find** or Ctrl+F in PDFs and text previews, **Copy page text** or **Copy text**, and **Share** to manage access. PDF search uses embedded text and covers up to 200 pages, with limits on extracted text and highlight rectangles. Images also support zoom and fit. Office previews show content summaries. ZIP previews let you open folders, follow breadcrumbs, and find entries in the current folder without extracting files.

For writable code and text, choose **Edit file** in the preview. Use **Save**, Ctrl+S, or Command+S to save in place. **Settings → Editor** lets you enable autosave after a configurable delay, when leaving the text field, or when switching tabs or windows. Autosave defaults to off. If someone saves a newer version first, Drive keeps your edits in the editor so you can copy them before reloading.

**Version history** shows the author and time of each saved revision. Choose a version to compare it with its predecessor or read and copy its saved text. Manual saves and autosave use the same history. A file created before version tracking gets a baseline on its first content change, with the original author listed as unavailable. By default, Drive keeps up to 25 versions per file, including the current one, and up to 128 MiB of older versions per owner. The oldest archived revisions expire as these limits are reached.

Use **Graph history** on a Query Flow or ER tab to compare any two published versions of that view. The side-by-side diagrams highlight added, removed, and modified objects. Select a change to focus the views and inspect its properties. DATACanvas keeps up to 20 versions and 24 MiB per view in the browser. Workflow Designer diagrams saved to Drive have a **Graph changes** tab in their file's **Version history**.

ZIP and Office uploads share a 300 MiB expanded-data limit across the batch. Drive also checks archive entry counts, paths, compression ratios, sizes and checksums. Upload nested archives separately so each archive can be checked.

The default antivirus configuration detects Windows Defender on Windows or ClamAV on the system path. Set `DRIVE_AV_ENGINE` and `DRIVE_AV_EXECUTABLE` to configure the scanner explicitly. Uploads are blocked when the scanner cannot complete the check. See [.env.example](.env.example) for the scanner and size-limit settings.

File contents are stored in `.querycanvas-drive` or the private directory configured by `DRIVE_STORAGE_ROOT`. Back up that directory with the database. Super-admins can set account limits under **Settings → Storage** using the preset slider, a custom MiB or GiB amount, or exact bytes. The default is **5 GiB per owner** through `DRIVE_DEFAULT_QUOTA_BYTES`. Uploads into a shared folder count toward its owner's quota.

### Drive recovery

Drive keeps a separate copy of every new upload, edit and copy in `~/.querycanvas/drive-recovery` under the account running Django. Set `DRIVE_RECOVERY_ROOT` to an absolute, private directory to use another location. Use the same settings and service account for web processes and maintenance commands. Keep both directories out of public web roots. Allow space for a second copy of current files and retained revisions. Recovery files contain private data and are readable by accounts with filesystem access.

Opening a missing file restores it automatically after checking its identity, byte count and SHA-256 checksum. An existing file is never overwritten by recovery. A failed recovery write stops a new save. Deleting a file in Drive or expiring a revision retires its recovery copy after the database commit.

Run these commands from the project directory with the app's Python environment.

```powershell
# Audit current files and archived revisions without making changes.
python manage.py check_drive_storage

# Check only the current files.
python manage.py check_drive_storage --current-only

# Create missing recovery copies from existing files whose contents you trust.
python manage.py check_drive_storage --protect-existing

# Rebuild missing primary files from verified recovery copies.
python manage.py check_drive_storage --repair
```

An unresolved file causes a nonzero exit status. If two existing copies differ, preserve both for review. If both are missing, restore from an independent backup. Back up the SQLite database and file directories together while writes are paused. Store the backup on separate storage to cover disk failure, loss of database records and intentional deletions.

## Verify the application

Activate the project environment with `.\.venv\Scripts\Activate.ps1` or `source .venv/bin/activate`. Run the Django suites for BI Reports, SQL Workbench, access management, Drive, Flow Manager and Data Desk from the project folder.

```powershell
python manage.py test bi sql_tests organization drive etl data_desk --noinput
```

See [BI browser verification](BI_REPORTS.md#browser-verification) for the designer and report layout checks.

### Phase 1 checks

Run the Django and layout tests from the project folder.

```powershell
python manage.py test sql_tests organization drive
node --test sql_tests/er_layout.test.cjs sql_tests/layout_dividers.test.cjs sql_tests/board_storage.test.cjs
```

For the browser checks, leave Django running locally and use Node.js 20+ and Chrome. Install the browser driver into a temporary directory.

```powershell
$browserDeps = Join-Path $env:TEMP 'datacanvas-browser-deps'
npm.cmd install --prefix $browserDeps playwright-core@1.51.1
$env:DATACANVAS_PLAYWRIGHT_MODULE = Join-Path $browserDeps 'node_modules\playwright-core'
$env:DATACANVAS_URL = 'http://127.0.0.1:8220'
node --test --test-concurrency=1 sql_tests/browser_phase1.test.cjs sql_tests/browser_canvas_stress.test.cjs
```

Adjust `DATACANVAS_URL` to the port printed by Django. The browser checks use temporary browser profiles and test SQL.

Run `node --test --test-concurrency=1 sql_tests/browser_drive_editors.test.cjs sql_tests/browser_drive_directory.test.cjs sql_tests/browser_drive_folder_upload.test.cjs` against an isolated local test server with a configured antivirus scanner. The tests register accounts and write test files. Use a separate SQLite database and Drive directory, and run migrations before starting that server. Set `DATACANVAS_TEST_SCANNER=1` to include clean uploads, folder uploads, and uploaded-file previews.

---

[Back to the tour](#interactive-walkthrough) · [Local setup](#run-the-application) · [BI guide](BI_REPORTS.md) · [Reference](#reference)
