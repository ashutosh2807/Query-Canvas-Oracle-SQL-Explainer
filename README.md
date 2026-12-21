# QueryCanvas

QueryCanvas is a Django application for exploring SQL as interactive diagrams. Workbench parses submitted SQL locally. Its optional Oracle lookup reads table and column metadata from the database catalog.

## Run the application

Use Python 3.12 or later and install the project dependencies:

```powershell
python -m venv venv
venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python manage.py migrate
python manage.py import_legacy_users
python manage.py runserver
```

Open the local address printed by Django. The development address and port default to `HOST` and `PORT` in `.env`, or `127.0.0.1:8000` when those variables are absent.

The application uses Django's built-in authentication, sessions, messages, CSRF protection, password hashing, SQLite database, administrative site, WSGI entry point, and ASGI entry point. Existing accounts from the former JSON account store can be imported after database migrations with `python manage.py import_legacy_users`. The import command leaves existing Django users unchanged and verifies legacy password hashes through Django's password hasher. On a successful sign-in Django upgrades a legacy hash to its current password hasher.

The former custom asyncio server and its request framework are kept in `legacy_asyncio` as a reference archive. QueryCanvas no longer imports or starts them.

For an offline install, packages are in `django_offline_packages`. The bundled Django wheel is 5.2.11 (the online requirements currently pin 5.2.19):

```powershell
python -m pip install --no-index --find-links django_offline_packages Django==5.2.11 python-dotenv==1.0.1 sqlglot==29.0.1
```

For PDF previews on an offline installation, also obtain the Pillow and pypdfium2 wheels from `requirements.txt` for the destination operating system and Python version.

The analyzer accepts SQL in Oracle, PostgreSQL, MySQL, SQLite, SQL Server, and Snowflake dialects. It supports SELECT, set operations, DML, and CREATE TABLE or VIEW AS SELECT forms represented by the analysis model. Oracle analysis includes inline views, legacy outer joins, correlated subqueries, hierarchical queries, ROWNUM, and analytic expressions such as LAST_VALUE and PARTITION BY. For Oracle `CREATE INDEX` and `CREATE UNIQUE INDEX`, the graph links the source table to the index and shows the columns used in its key expressions. Analysis does not execute the statement. Unsupported syntax returns a diagnostic.

For wildcard expansion and column lineage, Flow Manager administrators and super-admins can select a configured connection under **Oracle metadata** in Workbench or in **Edit analyzed query**. The connection must have access to the referenced objects, including any schema-qualified tables or views. The web environment needs the Oracle driver from `requirements-etl.txt` and the same Oracle profile configuration used by the worker. For an environment-defined profile, provide its password environment variable to the web process as well. **SQL only** is the default.

## Oracle Procedure Workbench

Sign in as a QueryCanvas or Flow Manager section admin or a super-admin and open **Applications → Procedure Workbench**. Paste a routine or open several files from your computer or Drive. Save each edited file to Drive with **Ctrl+S**. Package specs (`.pks`), bodies (`.pkb`), and other supported PL/SQL extensions keep their file names. Drive updates keep the existing revision history.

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

Try these questions with the package in `testing/pkg_upd_source4.sql` and the default `TRREPS` schema.

| Question | What to look for |
| --- | --- |
| What populates TRREPS.EBRSUM? | Each write and its own source tables. Deletes are listed separately. |
| Trace TRREPS.NOSTGPB | A path through the local `TLM_NOSTRO` table back to `GGTRREPS.TLM_NOSTRO`. |
| What uses TRREPS.TLM_NOSTRO? | Direct SQL readers and downstream objects. |
| Where does NOSTRO_USD in NOSTGPB come from? | The matched MERGE assignment and the calculation using currency and USD amount. |
| Explain PKG_UPD_FROM_SOURCE5.TLM_NOSTRO | The routine's statements and their source lines. |

Follow a linked object to ask about it, use **Back** to return, or select **View graph**. In a detailed analysis, click a file and line to open the source. In a database map, **Inspect SQL from Oracle** looks up the selected statement or definition and checks that the source still matches the scan. Use **Refresh** once for older snapshots that lack this evidence.

Answers use a fixed set of question patterns and the loaded source code. No AI service is required. The explainer never executes the analyzed SQL. A path shows one shortest known route to each visible starting point. Unavailable definitions, SQL supplied at runtime, external code and unselected schemas can leave gaps. A possible write does not prove that it ran.

For a cursor such as `FOR r IN (SELECT * FROM master WHERE active = 1)`, the explainer can follow the row through matching read-only `master%ROWTYPE` parameters in the same package to an `INSERT ... VALUES` statement. The cursor section shows the read and call line numbers. A parameter declaration alone does not establish a data source. When visible Oracle column metadata is available, SQL inspection expands wildcards and pairs values in an implicit INSERT with columns in dictionary order. Unmatched values remain unpaired when the counts differ or metadata is incomplete.

## Oracle Data Desk

Open **Applications → Data Desk** as a Flow Manager administrator or super-admin. Select a connection configured in **Settings → Oracle connections**. The [ETL worker](#oracle-flow-manager) runs Data Desk transfers alongside Flow Manager workflows. **Query files in Drive** opens your personal query folder.

- **Export reports** runs a batch of read-only Oracle queries. **From / To dates** executes the query once per calendar day, including the end date. **One consolidated file** writes results in date order with one set of headings. You can also choose one file per day or one sheet per day in an Excel workbook. Preview the output folder tree before queueing. Choose Excel, CSV, TXT, or JSON and package the folders into a ZIP.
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

## Application sections and Drive

Open **Workbench** for SQL analysis and **Designer** for diagrams. Both can open a local file or choose a compatible file from an accessible folder in Drive. Signed-in users can save their work to Drive and still open older browser saves. The **Applications** menu opens Flow Manager and the Business Intelligence workspace.

### Using images in a flowchart

Open **Designer**, **Edit flow** or **Edit ER**. Choose **Elements → Image** to pick one or more files, drop them onto the canvas or into a layout, or paste a screenshot with **Ctrl+V**. Signed-in users can use **Drive** beside **Image** to choose an image they can download. A batch is selected together and can be undone in one action.

Drag the corner handle to resize. Double-click the image to rotate, flip, adjust brightness, contrast or saturation, or choose **Fill and crop** and drag the preview to frame a detail. Use **Caption / legend** for visible text. **Replace image** keeps the same connectors and layout position. **Reset adjustments** restores the framing and colors of the current image. Choose **Save changes** to apply the edits.

The browser embeds an optimized copy of each PNG, JPEG, WebP or GIF in the diagram. A file can be up to 20 MiB. Animated files use one frame. Copies are scaled to at most 1,600 pixels on the longest side and may be compressed further. The original file stays unchanged. Cropping is reversible, so anyone with the editable diagram can recover the uncropped copy. Use a permanently redacted source for private material.

**Export JSON** keeps an editable copy. PNG, JPG and PDF downloads include the rendered images. Browser drafts share the browser's storage quota, and Drive accepts diagrams up to 8 MiB including image data.

## Oracle Flow Manager

Flow Manager members can inspect workflows, dependencies, and run logs. Flow Manager section administrators and super-admins can publish revisions, schedule runs, execute, test, and reconcile uncertain outcomes. The Workbench remains a SQL analysis tool.

Install the Oracle, credential encryption, and Excel libraries in the same virtual environment as the web app and worker.

```powershell
.\venv\Scripts\python.exe -m pip install --only-binary=:all: -r requirements-etl.txt
.\venv\Scripts\python.exe manage.py migrate
.\venv\Scripts\python.exe manage.py run_etl_worker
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
3. Publish and choose **Run & schedule**. Test uses the isolated connection and rolls back ordinary DML. Review whether approved routines commit internally before using them in Test. Daily schedules use a named time zone and a calendar-day report-date offset. Saving a schedule pins it to the current published revision. The worker catches up persisted missed occurrences when it restarts.
4. **Run timeline** shows each workflow's latest attempt for the selected report date. **History** opens its earlier attempts. **Re-run** repeats the latest attempt's published revision, report date, inputs, and mode. A repeatable load should use a suitable `MERGE` key or another way to prevent duplicate inserts. **Recent** reopens workflows you last visited.

Run details show the rows Oracle reports for the run's own SQL write blocks. An `INSERT … SELECT` can complete with zero affected rows when the source query finds no matches for the report date. Enable **Require at least one affected row** on a write block that must change data. The block fails before its optional commit if it affects zero rows. The in-app **Walkthrough** includes a read-only example that returns the selected date from Oracle.

Each attempt retains its revision, queue time, execution time, step status, row counts, and files. Child flows reuse a successful production run for the same revision, report date, and typed inputs. A Commit is required before calling a child after parent writes. Oracle commits and child workflow effects that completed earlier remain durable after a later failure.

Independent workflows can run across worker slots. Flows reading or writing common tables are sequenced when one writes, and opaque routine calls reserve their Oracle profile until completion. Use Oracle grants and operational controls for synonyms, triggers, database links, or other dependencies invisible to SQL analysis. A run with an uncertain Oracle outcome blocks conflicting work until a Flow Manager administrator records reconciliation. Running cancellation takes effect at a step boundary, so the configured Oracle call timeout also governs responsiveness during a single long statement.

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

Use **Graph history** on a Query Flow or ER tab to compare any two published versions of that view. The side-by-side diagrams highlight added, removed, and modified objects. Select a change to focus the views and inspect its properties. QueryCanvas keeps up to 20 versions and 24 MiB per view in the browser. Workflow Designer diagrams saved to Drive have a **Graph changes** tab in their file's **Version history**.

ZIP and Office uploads share a 300 MiB expanded-data limit across the batch. Drive also checks archive entry counts, paths, compression ratios, sizes and checksums. Upload nested archives separately so each archive can be checked.

The default antivirus configuration detects Windows Defender on Windows or ClamAV on the system path. Set `DRIVE_AV_ENGINE` and `DRIVE_AV_EXECUTABLE` to configure the scanner explicitly. Uploads are blocked when the scanner cannot complete the check. See [.env.example](.env.example) for the scanner and size-limit settings.

File contents are stored in `.querycanvas-drive` or the private directory configured by `DRIVE_STORAGE_ROOT`. Back up that directory with the database. Super-admins can set account limits under **Settings → Storage** using the preset slider, a custom MiB or GiB amount, or exact bytes. The default is **5 GiB per owner** through `DRIVE_DEFAULT_QUOTA_BYTES`. Uploads into a shared folder count toward its owner's quota.

## Verify Phase 1

Run the Django and layout tests from the project folder:

```powershell
python manage.py test sql_tests organization drive
node --test sql_tests/er_layout.test.cjs sql_tests/layout_dividers.test.cjs sql_tests/board_storage.test.cjs
```

For the browser checks, leave Django running locally and use Node.js 20+ and Chrome. Install the browser driver into a temporary directory:

```powershell
$browserDeps = Join-Path $env:TEMP 'querycanvas-browser-deps'
npm.cmd install --prefix $browserDeps playwright-core@1.51.1
$env:QUERYCANVAS_PLAYWRIGHT_MODULE = Join-Path $browserDeps 'node_modules\playwright-core'
$env:QUERYCANVAS_URL = 'http://127.0.0.1:8000'
node --test --test-concurrency=1 sql_tests/browser_phase1.test.cjs sql_tests/browser_canvas_stress.test.cjs
```

Adjust `QUERYCANVAS_URL` to the port printed by Django. The browser checks use temporary browser profiles and test SQL.

Run `node --test --test-concurrency=1 sql_tests/browser_drive_editors.test.cjs sql_tests/browser_drive_directory.test.cjs sql_tests/browser_drive_folder_upload.test.cjs` against an isolated local test server with a configured antivirus scanner. The tests register accounts and write test files. Use a separate SQLite database and Drive directory, and run migrations before starting that server. Set `QUERYCANVAS_TEST_SCANNER=1` to include clean uploads, folder uploads, and uploaded-file previews.
"# Query-Canvas-Oracle-SQL-Explainer" 
