# DATACanvas BI Reports

Open **Applications → Business Intelligence**. Use the buttons at the lower right to move between **Data → Workbook → Design → Preview**. Saved reports open on the printed page if the recipient has access. Design is available while editing a report or personal view.

## Start with a report layout

Open **Design → Layouts** to browse the [layout gallery](bi-samples/63-report-layouts.png). On a [small screen](bi-samples/65-compact-layouts.png), swipe along the layout names and scroll down for the settings. [Open the four-page sample PDF](bi-samples/Report-layouts.pdf) to see the printed output.

| Layout | Editable content |
| --- | --- |
| [Derivatives report](bi-samples/layout-rates.png) | Department headings, a portfolio date and two stacked tenor tables |
| [Customer exposure](bi-samples/layout-exposure.png) | Group headings for forwards, derivatives and totals, with a units banner |
| [Client letter](bi-samples/layout-letter.png) | Addressee, letter body, signatory, disclaimer and footer |
| [Outstanding trades](bi-samples/layout-trades.png) | A 16-column schedule and a separate summary table |
| Letter with trades | The letter and schedule together on two design pages |

1. **Choose placement.** Replace all design pages to use the template’s paper and margins. Insert after the current page or replace just that page to keep the existing page settings. If a schedule is too wide, switch to landscape or A3 under Page layout. Undo restores the previous layout.
2. **Set the date and logo.** Pick an existing date parameter or Today. Add your approved logo where available. Double-click text to edit headings and replace all bracketed letter and disclosure placeholders with approved wording.
3. **Connect each table.** Start blank, choose example rows or select a workbook table. The gallery uses fictional examples. Linking a table clears examples from the other slots. Link the trade schedule and its summary separately. Example totals are static. For a calculated summary, link a workbook range with formulas. Verify the column order, especially when several columns share a name. A different column count resets column-specific formatting.
4. **Choose Use layout.** The designer checks the layout against your workbook before inserting it.
5. **Adjust the headers.** Select a table and open [Format table → Column headings](bi-samples/64-grouped-columns.png). Add a group, name it and select the first and last columns it spans. Groups cannot overlap. Set column widths by relative weight. Printed continuation pages repeat the headings. Review the final pages in **Preview**, then save the report.

**Copy page** duplicates the current page including its data links. **Layouts → Save this design as a layout** keeps one page or the whole design in this browser for the signed-in account. Reusable layouts retain fixed text, headings, expressions and formatting. Review that text for private information. Manual rows are blanked, images become placeholders, link destinations are removed and workbook tables, fields and charts need fresh links. Clearing browser storage removes personal layouts. Saved reports remain on the server.

## Select, edit and format

Click once to select a frame, cell or page heading. Double-click a text box or heading to type. Double-click a manual table cell to edit its value. Double-click a linked table cell to format it. Change the linked data in **Workbook**. Right-click a frame or cell to [open Properties for that selection](bi-samples/53-table-properties.png). Right-click a page heading to open its page settings.

### Customize a title and move items between pages

1. **Make a title for just this page.** Select the title and choose **Replace with centered text box** in Properties. This hides the fixed title on all pages and puts an editable copy on the current design page. The date stays in place. Double-click the text box to type, drag its frame to reposition it and choose a font size from 6 to 48 pt in **Appearance**. You can also enable **Allow objects in the header** under **Page layout** to place your own objects there.
2. **Keep a common title instead.** Under **Header & footer → Title, colors & alignment**, choose **Center** and set **Title (pt)**. The title stays centered between the margins even with a date on the right. To hide it everywhere, select the fixed title and press **Delete**. The report keeps its name in the library.
3. **Move a table to page 2.** Click **Add page**, then return to **Page 1**. Drag the table's frame onto the **Page 2** tab and release when the tab highlights. The object keeps its position and workbook link. You can move several selected objects together, use **Move to page** in Properties, press **Esc** to cancel a drag or choose **Undo** after a move.
4. **Position the date.** Click the date once and choose **Move date into a text box** in Properties. The fixed date disappears from all page headers. Drag the new box anywhere on this page. Its date expression, font and date format stay editable. It repeats on continuation pages unless you turn off **Repeat on continuation pages**. Use `{date-1}` for yesterday or `{report_date-1}` for the day before the selected report date.

| [Movable title](bi-samples/design-centered-text-box.png) | [Page tabs](bi-samples/design-multiple-pages.png) |
| --- | --- |
| ![Centered text box selected with the font size set to 30 points](bi-samples/design-centered-text-box.png) | ![A two-page report with the first table selected](bi-samples/design-multiple-pages.png) |

### Fit long tables without overlapping other items

1. Open **Design** and turn on **Auto-adjust** below the ribbon. It applies to the entire report and saves with the layout. Leave it off for manual heights or intentional layering.
2. Drag the side handles to set the table width. Long names wrap within their columns. Each row gets the height it needs. Objects that share horizontal space move apart vertically. Turn the switch off to set heights manually.
3. Choose **Open Preview** when a table continues. Design shows the first part of each designed page. Preview and PDF repeat the headings and use the free space on following pages, finishing every table before starting the next designed page. A shorter frame never changes the workbook range.
4. If one row and its headings cannot fit on a page, widen the column, reduce the font size or move a repeating item. Check the selected **Batch** before downloading. PDF includes all its printed pages.

| [Auto-adjust a 1,000-row table](bi-samples/design-auto-adjust.png) | [Move the live date](bi-samples/design-movable-date.png) |
| --- | --- |
| ![Wrapped branch names and the number of pages available in Preview](bi-samples/design-auto-adjust.png) | ![A movable date with its expression and formatting in Properties](bi-samples/design-movable-date.png) |

**Clear formatting in Workbook.** Select the cells, then choose **Tx** on the Home ribbon. It removes manual styles and generated table colors, including the first row. Values, formulas and data links stay intact. Use **Undo** to restore the formatting. Both Excel download modes respect cleared styles.

### Work with several items

* In **Design**, hold **Ctrl** on Windows or **⌘** on Mac and click objects to add or remove them. **Shift-click** selects a range in the current page's object order. With the page focused, **Ctrl+A** selects all its objects. Drag the selection together, nudge it with the arrow keys, or use **Properties** to align it. Duplicate, Delete and Undo act on the whole selection. **Esc** clears it. [See a two-table selection](bi-samples/60-multiple-objects.png).
* In **Format table → Cells**, **Ctrl-click** or **⌘-click** picks separate cells. **Shift-click** selects a rectangle. You can also pick multiple row numbers or column letters. Choose a color, font or alignment once for the selection. [See separate cells formatted together](bi-samples/61-multiple-cells.png).
* Over the **Workbook** grid, a **Design** or **Preview** page, or the **Format table** preview, hold **Ctrl** or **⌘** and scroll to zoom around the pointer. Plain scrolling moves through the page. The **−** and **+** buttons work without a keyboard. With the surface focused, use **Ctrl+0** for the full page or 100% table or worksheet size. Zoom changes only what you see on screen.
* Click a section heading in **Properties**, **Table styles** or **My themes** to collapse it. Click it again to reopen the controls.

### Give each table its own theme

Try [Blue Opal](bi-samples/59-blue-opal.png) for a deep blue header, alternating pale blue rows and fine grid lines. The title, header, rows, totals and borders are editable. [See the result on the report page](bi-samples/62-opal-page.png).

To match only a few tables, **Ctrl-click** the tables on one page, choose **Format table**, pick a theme and press **Apply to selection**. The preview uses the last table you picked. Other tables keep their existing styles. [Compare the two pages of the sample PDF](bi-samples/Blue-Opal.pdf).

1. In **Design**, select **Nostro accounting** and choose **Format table → Themes**. You can also right-click a table and choose **Table themes & borders** in Properties.
2. Start with a gallery style or choose **Import Excel colors**. Select a standard, unencrypted `.xlsx` or `.thmx` with RGB accents. The browser reads its color palette locally. Choose an accent to create a starting style. Worksheet data, fonts and workbook formatting stay in the original file. [See the Excel palette](bi-samples/58-excel-colors.png).
3. Select **Title** for the table name, then **Headers** for the column names. Try a 16 pt title with a light background and 14 pt centered headers with white text on blue. Select **Rows** for alignment, padding, font and alternating fills. **Totals** styles the closing row when **Sum numeric columns** is enabled. [See the styling controls](bi-samples/55-table-themes.png) · [Phone layout](bi-samples/57-compact-themes.png)
4. Choose **Borders → Outside → Single** for one outline. Adjust its weight and color, or choose **All borders**, separators, a line under the headers, or **None**. [Border options](bi-samples/56-table-borders.png)
5. To reuse the settings, give them a name under **My themes** and choose **Save theme**. This saves up to 30 themes for your account in this browser. **Apply formatting** changes the current table. Tick **Use these theme settings on all … tables** to match tables across pages. Each table keeps its data, custom column names, cell overrides and conditional rules.
6. Choose **Save report**. The report includes the applied settings so other readers can see the same layout. [Compare two styles in the same PDF](bi-samples/Treasury-custom-page.pdf).

Preview, PDF and JPEG use the report design. The daily rows Excel download includes the linked table's column headers and record formatting. Excel uses its nearest available border weight. The workbook download retains its own worksheet styles.

**Try two colors side by side**

1. Click the first data cell. Use the fill swatch in Properties or choose **More cell formatting** and pick Green.
2. Click the neighboring cell and pick Red. Use **Ctrl+B**, **Ctrl+I** or **Ctrl+U** for bold, italic or underline. Choose **Justify** for wrapped text. The last line of each paragraph stays left aligned.
3. Select a source cell, click **Format painter**, then click a destination cell. Its value stays in place. Escape cancels the painter. To copy a whole table style, select its frame outside the cells first. The ribbon painter also works between text boxes, links and fields.
4. In **Format table → Cells**, Shift-click to extend a selection or click a letter or row number to target the entire column or row. Use the arrows to move between cells and Page Up or Page Down to browse. **Clear formatting** removes overrides at the chosen level. Choose **Apply formatting** to keep your edits. [Desktop example](bi-samples/51-cell-styles.png) · [Phone layout](bi-samples/54-compact-cell-styles.png)

Cell formatting follows the position in the visible table. A cell overrides its row, and a row overrides its column. **Rules** take priority for conditional colors and emphasis. Use a rule when a warning should follow the data after sorting or changing dates. Format up to 10,000 cells individually per table, or use row and column settings for larger selections.

## Show a workbook value in a sentence

In **Design**, right-click a text box and use **+ Insert → Workbook cell** next to the text. Choose the worksheet and type the address, or select a typed value or formula from [the picker](bi-samples/52-workbook-cell.png). Choose **Insert cell**. The value updates from the current report workbook when it renders. For a standalone field, open **Workbook → Insert workbook cell** on the Design toolbar.

For example, type `Transactions {SHEET["Detail"].C11}` to show a total from the Detail sheet. The same syntax works in headings, footers and manually entered table cells. `{C11}` uses the first sheet unless a report parameter has that name. The alternate syntax `={DATASET["R9 Hold"].C11}` uses the worksheet containing the named table. C11 is an absolute worksheet address. If two tables have that name, choose a sheet explicitly. Empty cells print blank. Missing or ambiguous references show `#REF!`.

## Design a page with your own table

1. Open **Design → Add page**. Drag **Blank table** from the ribbon, or click it to insert a table. Double-click the table or select **Edit table cells** in Properties. Replace the shaded headings, type values, or paste a rectangular selection from Excel. Click **Apply table**. Select **Format table** to color rows or cells based on conditions. [See the cell editor](bi-samples/49-independent-table.png).
2. For a live table, open **Workbook** on the Design toolbar. Drag the named table or click it. The Treasury example uses **Nostro accounting** from the Detail sheet at `J10:L15`. Select a frame and check **Link workbook table** to confirm its source. Replacing a manual table with a workbook range discards its original cells. Use **Undo** to recover them.
3. Enter `{date-1}` in the top-right date field to print yesterday. Use `{date+7}` for a week after the print date. To use the date chosen in Parameters, enter `{report_date-1}` for a report date input such as `p_repdt`. An expression such as `[=FORMAT(report_date-1,"DD MMM YYYY")]` lets you set the format in a heading or cell.
4. Click the top or bottom line to choose its color, weight and style. Use **Page layout → Header & footer lines** to restore hidden lines or choose **Hide both lines**. Change the paper color, margins and header or footer heights in **Page layout**. Title, date, footer text and page number have independent visibility controls. Page settings apply to all pages. [See the layout controls](bi-samples/48-page-styling.png).
5. Click a frame once to select it. Use **Align to page**, **Move to page**, or the corner handles. **Delete** removes the selected frame. Inside a text editor, Delete edits the text. **Undo** restores a removed frame. Double-click to edit text or a manual table. Clear **Guides** to hide outlines while designing.
6. Choose **Save report**, then **Preview**. [View the result](bi-samples/50-custom-page.png) or [open the two-page PDF](bi-samples/Treasury-custom-page.pdf).

Manual tables are part of the page design. They appear in PDF and JPEG and remain fixed during a date-range run. The Excel workbook and daily rows exports contain workbook data. A manual table supports 100 rows and up to 24 columns depending on paper width. Use a linked table for larger datasets. Manual text and cell values are visible to anyone who can see the page, so keep restricted data in workbook tables with access rules.

## Turn a daily report into a date range

**Try it with sample data.** Choose **Try a daily report** in the report list and confirm the creation of a private copy. The example includes five branches for every day of December 2026. In **Preview**, choose **Date range → Full month → Run period**. Expect 155 branch rows and 31 daily totals. In **Design**, select the first table and open **Format table** to change the target rules. [Monthly report](bi-samples/47-monthly-example.png) · [Download example](bi-samples/Branch-targets.xlsx)

1. Open the latest saved report in **Preview**. You need a published **Date** or **Date and time** input and at least one visible report table. For a new report, follow [Change one date across the whole report](#change-one-date-across-the-whole-report) first.
2. Choose **Date range** and the date to change each day. **Full month** and **Full year** use the selected report date. **Last 5 years** ends on that date. You can also type your own start and end dates. Apply other filters before starting.
3. Choose **Run period**. Both dates count. The worker runs the saved logic once per day and recalculates each workbook. Each table gets a leading `REP-DATE` for the loop date, followed by its original columns, including any `REPORT_DATE`. A day with no detail rows contributes no invented detail. Summary tables can still have totals for that day. Charts with **Plot every day in Date range** enabled span the whole period, even when the detail table is split into batches. Text, standalone fields and other charts use the last day.
4. Use **Batch** to see more results and **Page** to move within a batch. **Download daily rows · Excel** includes every batch of the visible report tables, with one worksheet per table and additional sheets for Excel overflow. It includes calculated values. To download granular rows, place a detail table in the report and enable browsing later batches on that linked table. Publishing only summaries shares only summaries. PDF covers the current batch and JPEG captures one page.
5. Choose **Single day** to return to the original report, **Cancel** to stop work, or **Refresh** to fetch fresh rows. Repeating a run can reuse results for six hours. A changed publication, dataset version, parameter or access rule can require a new run. Prior versions and personal views use single-day mode.

[Preview a three-day run](bi-samples/41-period-preview.png) · [Open the sample daily rows](bi-samples/Daily-rows.xlsx)

## Set up the report and its appearance

1. In **Data**, check the [source and column panel](bi-samples/data-sources.png). To join two saved datasets, open **Datasets → Relationships**, choose a dataset and use **Add join**. Click the matching columns or drag one to the other. An inner join keeps matching pairs. A left join also keeps unmatched rows from the left. Check whether a key repeats on both sides before summing money or counts. [Example with two joins](bi-samples/data-chain.png).
2. In **Workbook**, select a cell and choose **Trace source** to check where it came from. Select a formula cell or range with headings and choose **Name selection**. Give it a recognizable name. In **Design**, drag that item from **Workbook** onto the page to [show a linked value](bi-samples/42-workbook-field.png). Use **Add page** to create another page. Reorder pages with the arrows. Large tables automatically continue on additional printed pages.
3. Double-click the title, subtitle, date, footer or page number to type directly on the page. **Header & footer** offers Classic, Banner and Formal styles along with individual controls. To show a period once, set the range text to `From {from} to {to}` and replace the subtitle. Hide the range if your own text already identifies the dates. [Heading controls](bi-samples/44-header-style.png).
4. In a text box or heading, try `[=report_date-1]` for yesterday relative to a report date named `p_repdt`. A display name such as Settlement date also works as `[=FORMAT(settlement_date-1,"DD MMM YYYY")]` when it identifies one input. Try `[=MONTHEND(report_date)]` or `[=UPPER(TRIM(branch))]` for a text input named branch.
5. Select a table and choose **Format table**. Under **Column headings**, rename Amount to Net value for this printout. Under **Rules**, select that column and try **Positive / negative**. Change the limits to 6450 and choose whether to color the cell or the entire row. In [this example](bi-samples/45-conditional-formatting.png), values above 6450 are green and values below it are red. Exactly 6450 retains its original color. Use **At least** if the boundary should be green. The first matching rule for each cell wins. You can reorder the rules or reset them.
6. Choose **Apply formatting**, check [Preview](bi-samples/46-formatted-preview.png), then **Save report**. These changes affect the rendered document and the daily rows download. The standard Excel workbook keeps its source headings, formulas and cell styles. Review column rules after rearranging the source columns.
7. As the owner, open **Share → Table and field visibility**. Select a workbook item, then choose everyone with report access, only named people, or everyone except named people. These rules narrow existing grants. Review other tables that independently contain the same data and any manually entered text before sharing. [Visibility controls](bi-samples/43-table-access.png).

## Change one date across the whole report

Use **Data → Parameters → Display name** to give a reader a label such as **Settlement date**. Choose **Save report & apply**. A blank display name gives `:p_repdt` the label **Report date**, including in existing reports. The [parameter bar](bi-samples/38-parameter-alias.png) and insertion menus show the friendly name. Keep the original bind name in SQL, worksheet formulas and report text. When several tables share the same parameter, they share its display name too.

1. In **Data → Query**, choose an approved Oracle reporting connection. Paste the following read-only example. It creates no database objects.

   ```sql
   SELECT report_date, branch, amount
   FROM (
       SELECT DATE '2026-12-21' report_date, 'Delhi' branch, 100 amount FROM dual
       UNION ALL
       SELECT DATE '2026-12-22', 'Mumbai', 150 FROM dual
   )
   WHERE report_date = :p_repdt
   ```

2. Click **Find binds**. Set `:p_repdt` to **Date** with a default of 21 December 2026. Check **Report input**, then **Run query** and **Save report**. This lets readers supply a different date to the published statement. Leave private values unchecked. Text, Number and Date and time are also available. Date and time uses local wall-clock values without a timezone conversion. [See the SQL controls](bi-samples/37-sql-report-input.png).
3. For a table or reusable dataset, use **Data → Parameters**. Choose a column such as **Report date**, enter `:p_repdt`, choose the data type and default, then **Save report & apply**. Use **Add mapping** to bind the same name, type and default to another table. Each linked table filters rows before grouping, pivoting and paging. Choose a column from the saved dataset, including columns omitted from a summary. [Column mapping](bi-samples/31-report-parameters.png) · [Filtered data](bi-samples/32-parameter-data.png).
4. In **Workbook → Formulas → Insert parameter**, select the name and press Enter. A blank cell uses `=REPORTPARAM("p_repdt")`. For a caption use `Settlements for :p_repdt`. The value is formatted text. Use a reference to that cell inside a larger formula. [Workbook example](bi-samples/33-parameter-workbook.png).
5. In **Design**, select a text box or open **Header & footer**. Insert a parameter at the cursor or type `:p_repdt` in a heading, subtitle or footer. The built-in `{date}` is the print date. [Designer example](bi-samples/34-parameter-design.png).
6. Save edits, change the date in the shared bar, then press **Apply**. The report returns to the first batch with the new rows. Readers retain their access restrictions. **Reset** restores the published defaults. Each tab keeps its own selection without changing the report revision. Compare the sample for [22 December](bi-samples/35-parameter-preview.png) and [23 December](bi-samples/36-parameter-next-day.png).

The sample exports for 22 December contain 340 transactions totaling 32,740. The [PDF](bi-samples/Daily-settlements.pdf) and both workbooks use the same selected date. [Excel with formulas](bi-samples/Daily-formulas.xlsx) keeps calculations such as SUM editable. The report parameter itself becomes the displayed text, so Excel needs no custom function. [Excel with values](bi-samples/Daily-values.xlsx) contains the results alone.

### How a run uses data

The default SQL result comes from the saved report. Applying another SQL value runs the author's validated SELECT with native Oracle binds. Page changes and printing reuse that result for up to ten minutes through Django's cache. Apply again after expiration or eviction. Configure a shared private Django cache when running multiple web processes. Historical versions do not execute new SQL. Linked dataset parameters filter their published snapshots. Use **Refresh data** in Datasets to ingest newer Oracle rows.

### Workspace controls

- **Data** has a [column profile and batch search](bi-samples/22-studio-data.png) and [column transformations](bi-samples/25-studio-columns.png). Header sorting and row search only change the current preview. Use dataset filters or a report parameter for published filters.
- **Workbook** includes [Home](docs/walkthrough/workbook.png), [Formulas](bi-samples/26-studio-formulas.png), [Data](bi-samples/27-studio-tables.png) and View. Use Ctrl+F1 to fold the ribbon. Compare [the last batch](bi-samples/23-studio-ledger.png) with [its last printed page](bi-samples/24-studio-last-page.png).
- **Design** includes a [ruler, snap and properties pane](bi-samples/28-studio-designer.png). Toggle Properties for space on a [laptop](bi-samples/30-studio-laptop.png). Undo and redo remain available after returning from [Preview](bi-samples/29-studio-preview.png). Focus mode hides navigation until you press Escape.

### Earlier walkthrough screenshots

These examples show earlier versions of the workspace. Use the controls above for the current DATACanvas interface.

[Text box](bi-samples/16-text-box.png) · [Shapes](bi-samples/17-shape.png) · [Design tools](bi-samples/12-report-designer.png) · [Table and header](bi-samples/13-table-and-header.png) · [Image settings](bi-samples/14-image.png) · [Preview](bi-samples/15-report-preview.png) · [PDF](bi-samples/Treasury-layout.pdf) · [JPEG](bi-samples/Treasury-layout.jpg)

[Excel choices](bi-samples/11-excel-options.png) · [Formulas](bi-samples/Treasury-formulas.xlsx) · [Values only](bi-samples/Treasury-values.xlsx) · [Pivot example](bi-samples/Branch-pivot.xlsx)

The samples use fictional data. The default treasury example has three tables. The design screenshots show how you can customize that example. Replace the illustrative link before publishing.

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
3. Choose **Workbook** to insert a linked table or **Blank table** for your own cells. Adjust its font and frame. To [add a chart](#choose-chart-columns), use **Design → Chart** and choose the table and axes in **Chart setup**.
4. Use **Image** to place a PNG, JPEG or WebP file. Add a **Link** with an HTTP or HTTPS address. Add **Shape** or **Line** for separators and callouts. Images are stored with the report version.
5. Drag a frame to position it. Resize from an edge or corner. Use the object list to select overlapping frames. Use the arrow keys for fine movement or enter percentages in **Properties**. The frame limits how many rows fit before a new page starts. Tables repeat headings and other elements can repeat on every page.
6. Try **Undo** or **Redo**. **Reset layout** discards the custom layout after confirmation. Saved layouts can be recovered from **Versions**.

### Choose chart columns

1. Select **Design → Chart**. The **Properties** pane opens with the workbook table, chart type and column choices. Select a table by name, choose **Whole worksheet**, or enter a custom range with the headings in its first row. To include calculated columns beside a linked table, extend the range to include them.
2. In the treasury example, use **Detail** and `A3:C10`. Choose **Line**, set **X axis** to **A · Report date**, and **Y axis** to **C · Transactions**. The chart skips column B. A horizontal bar chart places categories on Y and values on X. Pie and donut charts use slice labels and nonnegative values.
3. Keep **One point per row** for daily figures. To combine repeated labels in the selected workbook rows, choose **Sum**, **Average**, **Count nonempty**, **Minimum** or **Maximum**. For totals over an entire large dataset, build a grouped summary in Workbook first. Use **Add series** to compare up to eight value columns on one scale. Line, area, column and horizontal bar charts support up to 10,000 categories within the workbook limits. Printed pie and donut charts take one series and up to 12 slices.
4. Hover over a mark or a slice's legend entry in Design or Preview to see its value. In Preview, press **Tab** to focus a chart and the arrow keys to step through points. **Escape** dismisses the tooltip. PDF and JPEG retain the chart as static artwork.

![Choosing Region and Cost from a three-column table, with the North value highlighted](bi-samples/chart-setup.png)

For a separate interactive dashboard, open **Preview → Charts** as an editor. Choose a worksheet and add a chart. The widget settings let you choose columns, grouping and number format. Place a chart on the Design page to include it in the printed report.

### Compare a year of daily figures

![A leap year of daily Revenue, Target and Cost with all three readings for February 29](bi-samples/chart-year-preview.png)

1. If the workbook already contains a year of data, select the headings and rows in date order. For example, use `A1:D367` for 366 days with **REPORT_DATE**, **Revenue**, **Target** and **Cost**. The axis uses workbook order. For a paged dataset, make sure the selected batch or summary includes all the dates you need.
2. Open **Design → Chart** and choose **Line**. Set **X axis** to **REPORT_DATE** and **Y axis** to **Revenue**. Choose **Add series** twice and select **Target** and **Cost**. [See the setup panel](bi-samples/chart-year-design.png). If several rows share a date, choose a summary such as **Sum** to calculate each column separately.
3. If the query returns **one day per run**, enable **Plot every day in Date range**, save the report and choose **Preview → Date range → Full year → Run period**. The worker uses the loop date for each day. This option starts enabled for new charts with a recognized date heading. Existing charts keep their prior behavior until you enable it. A chart-only period downloads the plotted data in Excel. Reports with detail tables keep their granular table export.
4. Hover anywhere across the plot to compare that day's values. In Preview, focus the chart and use the arrow keys for one step, Page Up or Page Down for 30 steps, or Home and End for the first and last dates. The page spaces axis captions to fit and leaves gaps for missing readings.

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
| Printed report | 100 designed pages, 48 objects including up to 24 tables or charts per designed page, 480 objects per report, 20 color rules per table, 4 MiB of layout settings including images. No fixed limit on printed PDF pages. |
| Date range | Up to 3,660 days and 2 GiB of combined row data. Each preview batch contains up to 500 rows or 4 MiB per table. Each day retains the source limits. |

Run migrations when deploying. Start the web service and the existing `python manage.py run_etl_worker` service with the same database, private artifact storage and `SECRET_KEY`. Each worker has a separate slot for PDF generation and one for date ranges. It stores files under `ETL_ARTIFACT_ROOT/bi-pdfs` and `ETL_ARTIFACT_ROOT/bi-periods` and removes expired results during routine maintenance. Available memory and disk space still constrain large jobs.

For a wide table, choose A3 landscape or print fewer columns. The local development server is for testing. Measure refresh times, disk space and concurrent report use with representative data before deploying.

## Share and revise

- **Datasets → Access** grants **Preview only** or **Build reports and datasets**. A member with reuse permission can use **Derive dataset** or **Build report**. **Limit rows by** restricts the available records. Direct grants take priority over group grants. Dataset group grants combine permitted rows.
- **Share** on a saved report controls **All layers**, **Workbook only** or **Report only**. Report-only readers see Preview without workbook cells or editing controls. Choose downloads, past versions and personal views independently. Report-only access excludes personal views. Published parameter names, types and defaults are visible to readers. Source SQL and private binds stay with the owner. Review manually entered text before sharing. A record restriction needs a matching column on each linked source.
- Recipients need BI access. BI admins can share with groups. Other owners can share with members assigned to them. If multiple groups grant the same report, give the recipient a direct assignment.
- **New view** saves private edits over the owner's report. Revoking the grant deletes its personal views. Under **Versions**, owners can **Copy** an earlier report or **Restore** it as a new revision. Opening historical data still requires access to its underlying dataset versions.

## Browser verification

Install Playwright Core for Node.js and Chrome. From the project root in the activated Python environment run the following. The runner uses a separate SQLite database and synthetic reports. The Studio test uses a simulated Oracle response and a two-million-row local ledger.

```powershell
python -m sql_tests.run_bi_browser
python -m sql_tests.run_bi_browser --shell
python -m sql_tests.run_bi_browser --design
python -m sql_tests.run_bi_browser --charts
python -m sql_tests.run_bi_browser --wide
python -m sql_tests.run_bi_browser --pdf
python -m sql_tests.run_bi_browser --layouts --screenshots "$env:TEMP/bi-layouts"
python -m sql_tests.run_bi_browser --studio --screenshots "$env:TEMP/bi-screenshots"
node --test sql_tests/browser_bi_sheet.test.cjs sql_tests/browser_bi_books.test.cjs
```
