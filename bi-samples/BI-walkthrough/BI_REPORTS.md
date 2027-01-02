# BI Reports

Open **Applications → Business Intelligence**. Use the buttons at the lower right to move between **Data → Workbook → Design → Preview**. Saved reports open on the printed page if the recipient has access. Design is available while editing a report or personal view.

[Text box](bi-samples/16-text-box.png) · [Shapes](bi-samples/17-shape.png) · [Design tools](bi-samples/12-report-designer.png) · [Table and header](bi-samples/13-table-and-header.png) · [Image settings](bi-samples/14-image.png) · [Preview](bi-samples/15-report-preview.png) · [PDF](bi-samples/Treasury-layout.pdf) · [JPEG](bi-samples/Treasury-layout.jpg)

[Excel choices](bi-samples/11-excel-options.png) · [Formulas](bi-samples/Treasury-formulas.xlsx) · [Values only](bi-samples/Treasury-values.xlsx) · [Pivot example](bi-samples/Branch-pivot.xlsx)

The samples use fictional data. The default treasury example has three tables. The design screenshots show how you can customize that example. Replace the illustrative link before publishing.

### Earlier walkthrough screenshots

[Dataset library](bi-samples/01-data.png) · [Column cleaning](bi-samples/01-clean.png) · [Workbook](bi-samples/02-workbook.png) · [Page layout](bi-samples/03-designer.png) · [Report preview](bi-samples/04-report.png) · [Sample PDF](bi-samples/Treasury-report.pdf)

[Functions](bi-samples/05-functions.png) · [Pivot settings](bi-samples/06-pivot.png) · [Pivot results](bi-samples/07-pivot-results.png) · [Visual designer](bi-samples/08-visual-designer.png) · [Saved page](bi-samples/09-page-preview.png) · [Designed PDF](bi-samples/Treasury-designed.pdf) · [Cross-report join](bi-samples/10-join.png)

## Run locally

Use the project's activated Python environment. The web app and ETL worker use Node.js for saved workbook formulas. The runtime check below calculates a sample formula in both modes without connecting to Oracle. ReportLab creates the PDF and PDFium renders the preview and JPEG.

On Windows x64, run `python -m bi.node_runtime --bundle` once on an approved connected computer. To use the resulting copy offline, extract `dist/DATACanvas-node-v24.24.0-win-x64.zip` into the DATACanvas folder alongside `manage.py` on each server. The project checks the included executable and license before calculation. You can also set `DATACANVAS_NODE` in `.env` to an existing, approved Node.js executable. This setting takes priority over the portable runtime. Restart both services after changing runtimes.

```powershell
python -m pip install -r requirements.txt -r requirements-etl.txt
python manage.py migrate
python manage.py check_bi_runtime
python manage.py runserver
```

In a second terminal, activate the same environment and run the shared worker for Oracle, join and derived dataset jobs.

```powershell
python manage.py run_etl_worker
```

Both processes need the same application database and private `ETL_ARTIFACT_ROOT`. Back up the database and the `bi` subdirectory together. Each dataset version occupies a separate SQLite file. Monitor free space as versions accumulate. Deleting a dataset can break linked reports and historical versions.

## Recreate the treasury example

Sign in as a super-admin, BI admin or BI Data Steward. Choose **Create treasury example** to save your own editable report and two sample datasets. It works without Oracle. **Open regional example** opens a separate unsaved workbook. To build the treasury report yourself, follow the steps below.

### 1. Prepare two datasets

Open **Datasets → + New dataset**. Choose **Paste from spreadsheet**. Paste each tab-separated block into its own dataset, select **Load columns**, then choose types under **Columns** and select **Save dataset**.

For **R9 Hold**, set Records and Transactions to **Number**. Keep Report date as text for the displayed dates.

```text
Report date	Records	Transactions
21 Dec 2026	2	4232
22 Dec 2026	2343	1234
23 Dec 2026	12	3342
24 Dec 2026	23	435
25 Dec 2026	144	1510
26 Dec 2026	90	806
27 Dec 2026	125	1924
```

For **Nostro accounting**, set No. to **Number** so the account count works.

```text
No.	Account name	Currency
1	Atlantic Clearing	USD
2	Central Treasury	GBP
3	Meridian Trade	EUR
4	Pacific Settlement	JPY
5	Gulf Operations	AED
```

### 2. Assemble the workbook

1. Open **R9 Hold → Build report**. Name it **Treasury operations**. Double-click the first sheet tab to rename it **Detail**.
2. Select **Edit** beside R9 Hold. Set **Starting cell** to `A2` and apply changes. The title occupies row 2, headers occupy row 3 and records begin on row 4.
3. Select `J9`, then **Insert dataset → Nostro accounting**. Keep **Data rows** and confirm the starting cell. The account numbers now occupy `J11:J15`.
4. Use **Add sheet** to create **Summary**. Enter these headings in row 1 and the text and formulas in row 2.

| A | B | C | D |
| --- | --- | --- | --- |
| Period | Total records | Transactions | Accounts |
| 21–27 Dec | `=SUM(Detail!B4:B10)` | `=SUM(Detail!C4:C10)` | `=COUNT(Detail!J11:J15)` |

Check for **2,739 records**, **13,483 transactions** and **5 accounts**. If a total is zero, check the numeric column types in the dataset.

### 3. Design the printed page

For automatic placement, open **Preview → Page layout** and set the orientation to **Landscape**. Select **Use workbook tables** to replace existing print ranges with the linked tables. Use **+ Table** for the summary. Each range starts with its column headers so they can repeat on subsequent pages.

| Table title | Sheet | Print range | Position | Sum numeric columns |
| --- | --- | --- | --- | --- |
| R9 Hold | Detail | `A3:C10` | Below previous | Yes |
| Nostro accounting | Detail | `J10:L15` | Beside previous | No |
| Weekly reconciliation | Summary | `A1:D2` | Below previous | No |

Select **Update preview** and **Save report**. Check print ranges and formula references after moving tables or refreshing a dataset that has grown.

## Build a custom page

1. Open **Design**. The first edit converts the automatic table ranges to movable frames. Choose **Header & footer** for titles, page numbers and recurring text. Use **Page layout** to change paper size, orientation and row spacing.
2. Choose **Heading** or **Text box**. Type a title such as “Weekly activity” and adjust font, wrap, alignment, padding, fill and border in **Properties**. Text can include `{date}` and `{page}`. Choose **Field**, select **Summary** and bind cell `C2` to display the recalculated transaction total.
3. Add a **Table** from the linked tables or specify a sheet and range. Adjust its font and frame. Choose **Chart** and set the range to `A3:B10` on **Detail**. Use one row of headings, a label column and one numeric column. Bar, column and line charts support up to 40 data rows. Pie charts take up to 12.
4. Use **Image** to place a PNG, JPEG or WebP file. Add a **Link** with an HTTP or HTTPS address. Add **Shape** or **Line** for separators and callouts. Images are stored with the report version.
5. Drag a frame to position it. Resize from an edge or corner. Use the object list to select overlapping frames. Use the arrow keys for fine movement or enter percentages in **Properties**. The frame limits how many rows fit before a new page starts. Tables repeat headings and other elements can repeat on every page.
6. Try **Undo** or **Redo**. **Use automatic layout** discards the custom layout after confirmation. Saved layouts can be recovered from **Versions**.

### 4. Preview and download

Choose **Preview** to check the server-rendered pages without guides. Change pages with the arrows or enter the page number. Try the zoom menu and check links. Choose **Save report** to publish. The **Download** menu respects the current grant.

- **PDF** includes all printed pages for the current data batches. **JPEG** captures the displayed page. To include a chart in these downloads, insert it in Design.
- **Excel · With formulas** exports the workbook sheets with supported formulas and their calculated results. In the treasury example, change `Detail!B4` from 2 to 102. With automatic calculation enabled, `Summary!B2` changes from 2,739 to 2,839. Newer functions may need a recent Excel version. If a formula cannot be exported, the error identifies the cell. Rebuild a generated pivot when a new category appears.
- **Excel · Values only** keeps the displayed results fixed. Excel downloads contain the sheets and data in the current batches. They do not include the printed page design or a live database connection.

### Download a long PDF

1. Select a batch, confirm the parameters in Preview and choose **Download → PDF**. Reports up to 50 printed pages normally download immediately. Larger exports go to the existing ETL worker. The export uses a snapshot of the selected data and layout.
2. Open **PDFs** to [watch the page count or cancel](bi-samples/pdf-running.png). Once queued, the report keeps running if you change layers or close the tab. You can have up to three active exports.
3. Return to BI Reports and choose **PDFs → Download PDF** when the job is [ready](bi-samples/pdf-ready.png). Completed files expire after six hours. Access is checked again on download. If a publication or permission changes, reopen the report and export again.

### Work with a wide table

1. Choose **Datasets → New dataset → Oracle table or view**. Pick the connection, owner and table. The Data layer displays 40 columns at a time. Search by field name to find a column anywhere in the table.
2. In **Columns**, use **Drop all**, search for a field and click **Keep matches**. Repeat for the fields you need. Changes apply to every matching field across column pages. Clear the search to review the selection before saving.
3. Choose **Build report**. Use **Edit binding** to select a different set of fields from the saved dataset. For example, a 1,000-column table starting at A1 fits 99 records per workbook batch plus its title and header. Selecting fewer fields leaves room for more records.
4. Automatic tables that exceed the paper width print in column groups with the first field repeated. In Design or with custom column formatting, choose a smaller range or wider paper to preserve the intended layout.

## Calculate and summarize

- Choose **Functions** or press **Shift+F3** to browse the bundled formula engine. In the formula bar, press **Tab** to complete a suggested name. Examples include `=TRIM(A2)`, `=VLOOKUP(2,Detail!J11:L15,2,FALSE)` and `=SUMIFS(C4:C10,B4:B10,">100")`. The browser and the PDF renderer use the same calculation engine. Some Excel functions and macros are unavailable.
- Select a table with its headings, choose **Group by** or **Pivot table** and select a measure. **Create sheet** builds formulas that update when values change. Rebuild the summary if the range grows or new categories appear. These commands operate on workbook cells. Use **Insert dataset** for aggregation across the entire stored dataset.
- Open **Datasets → + New dataset** and select a saved dataset as the source. Use **From report** to filter by report, then **Joins → + Add join** to find the second report and choose matching keys. The selectable list requires dataset reuse access. A page-only grant does not expose its sources. For SQL used directly in a report, first save it as a reusable dataset.

## Use Oracle or larger datasets

- Direct Oracle access requires BI author privileges, Flow Manager administrator access and an approved reporting profile. Choose **Oracle table or view** or **Oracle SQL** in **Datasets**. Use a read-only `SELECT` and **Find binds** for parameters. For small queries, **Data → Open SQL from Drive** can load a saved query.
- Choose **Joins** for up to four left or inner joins on equal keys. **Calculations** runs before **Columns**. Use **Columns** to rename, trim, convert or remove fields and **Filters** to restrict rows. **Refresh data** creates a new dataset version. Reload the report to see refreshed data.
- For totals over millions of rows, insert a **Grouped summary** or **Pivot table**. The server applies row permissions and filters before aggregation. A workbook formula sums only the cells placed on its sheet. Check the displayed row count before using a detail table for totals.

### Browse large reports

1. In **Workbook**, edit a linked table and choose **First row** and **Rows per batch**. Save the report. Owners can browse later batches. Enable **Let report readers browse later batches of matching rows** on each table that readers may page through. Row restrictions still apply.
2. In **Data**, choose a linked table by sheet and title. For tables with more results, use the top batch selector and arrows, or enter a batch number and press Enter. You can page each linked table independently. Save any edits first.
3. Switch to **Workbook** or **Preview** to see the selected data. Preview renders one printed page at a time. Its page number is relative to the selected batches. Later batches are read-only. **First batch** resets all tables and restores editing for authors. If the underlying version changes, reopen the report.

These screenshots show the final 100 records of a synthetic two-million-row dataset in [Data](bi-samples/18-ledger-data.png), [Workbook](bi-samples/19-ledger-workbook.png) and [Preview](bi-samples/20-ledger-preview.png).

| Scope | Limits |
| --- | --- |
| Quick query or pasted data | 10,000 data rows, 1,000 columns, 100,000 data cells and 4 MiB |
| Linked table | Up to 1,000 result rows and 4 MiB per page, up to 50 pivot categories |
| Workbook | 12 sheets and 12 linked tables in total, 8 MiB of linked results, 100,000 data cells per sheet |
| Printed report | 24 table or chart ranges, 48 custom objects, 4 MiB of layout settings including images. No fixed limit on printed PDF pages. |

For a wide table, choose A3 landscape or print fewer columns. The local development server is for testing. Measure refresh times, disk space and concurrent report use with representative data before deploying.

## Share and revise

- **Datasets → Access** grants **Preview only** or **Build reports and datasets**. A member with reuse permission can use **Derive dataset** or **Build report**. **Limit rows by** restricts the available records. Direct grants take priority over group grants. Dataset group grants combine permitted rows.
- **Share** on a saved report controls **All layers**, **Workbook only** or **Report only**. Report-only readers see Preview without workbook cells or editing controls. Choose downloads, past versions and personal views independently. Report-only access excludes personal views. SQL and bind values stay private. Review manually entered text before sharing. A record restriction needs a matching column on each linked source.
- Recipients need BI access. BI admins can share with groups. Other owners can share with members assigned to them. If multiple groups grant the same report, give the recipient a direct assignment.
- **New view** saves private edits over the owner's report. Revoking the grant deletes its personal views. Under **Versions**, owners can **Copy** an earlier report or **Restore** it as a new revision. Opening historical data still requires access to its underlying dataset versions.
