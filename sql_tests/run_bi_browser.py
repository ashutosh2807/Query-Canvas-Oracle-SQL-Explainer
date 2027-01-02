"""Run Chrome BI tests against an isolated local database and private storage.

Run from the project root with python -m sql_tests.run_bi_browser. Set
DATACANVAS_PLAYWRIGHT_MODULE if playwright-core isn't in node_modules.
"""
import argparse
import os
from pathlib import Path
import secrets
from socketserver import ThreadingMixIn
import subprocess
import tempfile
import threading
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server


class Server(ThreadingMixIn, WSGIServer):
    # Chrome opens many connections for independent styles and scripts.
    request_queue_size = 64
    # Join request threads before removing the temporary database on Windows.
    daemon_threads = False

    def close_request(self, request):
        from django.db import connections
        try:
            connections.close_all()
        finally:
            super().close_request(request)


class Quiet(WSGIRequestHandler):
    def log_message(self, *args):
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", type=Path, help="Directory for synthetic report screenshots")
    suite = parser.add_mutually_exclusive_group()
    suite.add_argument("--studio", action="store_true", help="Test the four layers with a large synthetic ledger")
    suite.add_argument("--design", action="store_true", help="Test multipage authoring and inline editing")
    suite.add_argument("--pdf", action="store_true", help="Test background PDF export of a 620-page report")
    suite.add_argument("--charts", action="store_true", help="Test chart bindings, hover and preview")
    suite.add_argument("--layouts", action="store_true", help="Test reusable layouts and grouped headings")
    suite.add_argument("--shell", action="store_true", help="Test public pages, sign-in and workspace navigation")
    suite.add_argument("--data", action="store_true", help="Test source tracing and visual relationships")
    suite.add_argument("--wide", action="store_true", help="Test a 1,000-column dataset in Data and Workbook")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="datacanvas-bi-browser-") as directory:
        root = Path(directory).resolve()
        db = root / "test.sqlite3"
        os.environ.update(
            DJANGO_SETTINGS_MODULE="querycanvas.settings",
            DATABASE_URL="sqlite:///" + db.as_posix(),
            DEBUG="1", SECRET_KEY=secrets.token_hex(32), ALLOWED_HOSTS="127.0.0.1,localhost",
            DRIVE_STORAGE_ROOT=str(root / "drive"), DRIVE_RECOVERY_ROOT=str(root / "recovery"),
            ETL_ARTIFACT_ROOT=str(root / "etl"),
        )
        import django
        django.setup()
        from bi import node_runtime
        node = node_runtime.executable()
        node_runtime.verify_selected(node)
        from django.conf import settings
        from django.contrib.auth import get_user_model
        from django.contrib.staticfiles.handlers import StaticFilesHandler
        from django.core.management import call_command
        from django.core.wsgi import get_wsgi_application
        from django.db import connections
        from drive.models import WorkspaceAssignment
        from organization.access import issue_assignment
        from organization.models import Role, Section

        if Path(settings.DATABASES["default"]["NAME"]).resolve() != db:
            raise RuntimeError("Browser tests require an isolated database.")
        call_command("migrate", interactive=False, verbosity=0)
        password = secrets.token_hex(18)
        owner = get_user_model().objects.create_superuser("treasury", password=password)
        member = get_user_model().objects.create_user("staff", password=password)
        issue_assignment(owner, user=member, section=Section.BI, role=Role.MEMBER)
        WorkspaceAssignment.objects.create(member=member, supervisor=owner)
        if args.wide:
            from bi import ingest
            from bi.datasets import create_dataset
            data = [["REPORT_DATE", *(f"FIELD{i}" for i in range(2, 1000)), "BALANCE"]]
            for i in range(100):
                data.append(["2026-12-28", *range(2, 1000), 500 - i])
            create_dataset(owner, {"name": "R9HOLD", "source": {"kind": "matrix", "data": data}})
            ingest.available_profiles = lambda user: [{"id": "demo", "name": "Demo · Sample data"}]
            ingest.query = lambda user, source: data[:6]
        if args.studio or args.data:
            prepare_studio(owner, large=args.studio)
            # Isolate browser tests from any real Oracle profiles on this computer.
            from bi import ingest
            ingest.available_profiles = lambda user: [{"id": "demo", "name": "Demo · Sample data"}]
            ingest.query = sample_query
        connections.close_all()
        env = dict(os.environ, DATACANVAS_PROCEDURE_TEST_USER=owner.username,
                   DATACANVAS_PROCEDURE_TEST_PASSWORD=password, DATACANVAS_BI_READER=member.username)
        env.pop("BI_SHOTS", None)
        if args.pdf:
            env["DATACANVAS_BI_PDF"] = str(root / "large-report.pdf")
        if args.design:
            import xlsxwriter
            from zipfile import ZipFile
            workbook_path = root / "theme-sample.xlsx"
            with xlsxwriter.Workbook(workbook_path) as sample:
                sample.add_worksheet().write(0, 0, "Unrelated workbook text")
            with ZipFile(workbook_path) as workbook, ZipFile(workbook_path.with_suffix(".thmx"), "w") as theme:
                theme.writestr("theme/theme/theme1.xml", workbook.read("xl/theme/theme1.xml"))
            env["BI_THEME_SAMPLE"] = str(workbook_path)
        if args.studio or args.data:
            env["DATACANVAS_BI_STUDIO"] = "1"
        if args.screenshots:
            args.screenshots.mkdir(parents=True, exist_ok=True)
            env["BI_SHOTS"] = str(args.screenshots.resolve())
        handler = StaticFilesHandler(get_wsgi_application())
        with make_server("127.0.0.1", 0, handler, server_class=Server, handler_class=Quiet) as server:
            env["DATACANVAS_URL"] = f"http://127.0.0.1:{server.server_port}"
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            stopped = threading.Event()
            def report_worker():
                if args.pdf:
                    from bi import pdf_exports as queue
                else:
                    from bi import periods as queue
                first = True
                try:
                    while not stopped.wait(.25):
                        if key := queue.claim():
                            # Keep the first job active while Chrome checks that
                            # switching layers remains possible during export.
                            if args.pdf and first:
                                first = False
                                if stopped.wait(3):
                                    break
                            queue.process(key)
                finally:
                    connections.close_all()
            if args.studio or args.pdf:
                worker = threading.Thread(target=report_worker)
                worker.start()
            try:
                test = ("browser_bi_studio.test.cjs" if args.studio else
                        "browser_bi_pdf.test.cjs" if args.pdf else
                        "browser_bi_charts.test.cjs" if args.charts else
                        "browser_workspace_shell.test.cjs" if args.shell else
                        "browser_bi_layouts.test.cjs" if args.layouts else
                        "browser_bi_data.test.cjs" if args.data else
                        "browser_bi_wide.test.cjs" if args.wide else
                        "browser_bi_design.test.cjs" if args.design else "browser_bi.test.cjs")
                result = subprocess.run([node, "--test", "sql_tests/" + test], env=env)
            finally:
                stopped.set()
                if args.studio or args.pdf:
                    worker.join()
                server.shutdown()
                thread.join()
            if args.pdf and result.returncode == 0:
                verify_large_pdf(env["DATACANVAS_BI_PDF"])
            return result.returncode


def verify_large_pdf(path):
    import pypdfium2
    with pypdfium2.PdfDocument(path) as pdf:
        if len(pdf) != 620:
            raise AssertionError(f"Expected 620 pages in the browser download, found {len(pdf)}")
        for number, page in enumerate(pdf, 1):
            text = page.get_textpage()
            try:
                if f"BR{number:04d}" not in text.get_text_bounded():
                    raise AssertionError(f"Missing record on downloaded page {number}")
            finally:
                text.close()
                page.close()
    print("Verified all 620 pages of the browser download.")


def sample_query(user, source):
    from bi.ingest import validate_source
    from django.core.exceptions import ValidationError
    sql, values = validate_source(source)
    if " ".join(sql.lower().split()) != "select * from settlements where report_date = :p_repdt" or not values.get("p_repdt"):
        raise ValidationError("Use the settlement query for this fixture.")
    day = values["p_repdt"]
    return [["REPORT_DATE", "BRANCH", "AMOUNT"], [day.isoformat(), "Delhi", day.day * 90]]


def prepare_studio(owner, *, large=True):
    """A fixed-size fixture for testing the first and last batches without Oracle."""
    import sqlite3
    from contextlib import closing
    from bi.datasets import create_dataset
    from bi.example import treasury_report
    from bi.models import DatasetVersion, Report
    from bi.views import publish

    dataset = create_dataset(owner, {"name": "Ledger entries", "source": {"kind": "matrix", "data": [
        ["Entry", "Branch", "Currency", "Transactions", "Amount"], [1, "Delhi", "USD", 12, 220],
    ]}})
    version = DatasetVersion.objects.get(dataset_id=dataset["id"])
    with closing(sqlite3.connect(version.path)) as db, db:
        size = 2_000_000 if large else 10
        db.execute("""WITH RECURSIVE n(x) AS (VALUES(2) UNION ALL SELECT x+1 FROM n WHERE x < ?)
          INSERT INTO data SELECT x,
          CASE x%4 WHEN 0 THEN 'Delhi' WHEN 1 THEN 'Mumbai' WHEN 2 THEN 'Kolkata' ELSE 'Bengaluru' END,
          CASE x%3 WHEN 0 THEN 'USD' WHEN 1 THEN 'GBP' ELSE 'JPY' END, 12+x%40, (x*313)%31691 FROM n""", (size,))
    version.total = size
    version.save(update_fields=["total"])
    publish(Report(owner=owner), {
        "name": "Settlement ledger", "source": {"kind": "dataset"},
        "book": {"sheets": [
            {"name": "Entries", "blocks": [
                {"id": dataset["id"], "anchor": "A1", "title": "Ledger entries", "limit": 100, "paged": True},
            ]},
            {"name": "Batch total", "sheet": {"cells": {"A1": "Total", "A2": "=SUM(Entries!E3:E102)"}}},
        ]},
        "page": {"print": {"title": "Settlement ledger", "subtitle": "Transactions by branch / Illustrative data",
                           "sections": [{"sheet": 0, "range": "A2:E102", "title": "Ledger entries"}, {"sheet": 1}]}},
    })
    publish(Report(owner=owner), treasury_report(owner, []))
    daily = create_dataset(owner, {"name": "Daily settlements", "source": {"kind": "matrix", "data": [
        ["Report date", "Branch", "Currency", "Transactions", "Amount"],
        *[[f"2026-12-{day}", branch, "USD", day*3+i, 4200+day*100+i*74]
          for day in (21, 22, 23) for i, branch in enumerate(("Delhi", "Mumbai", "Chennai", "Pune", "Kolkata"))],
    ]}})
    publish(Report(owner=owner), {
        "name": "Daily settlements", "source": {"kind": "dataset"},
        "book": {"sheets": [
            {"name": "Settlements", "blocks": [
                {"id": daily["id"], "anchor": "A2", "title": "Branch activity", "limit": 100},
            ]},
            {"name": "Summary", "sheet": {"cells": {"A1": "Report date", "B1": "Transactions", "C1": "Amount",
                "A2": "=REPORTPARAM(\"p_repdt\")", "B2": "=SUM(Settlements!D4:D18)", "C2": "=SUM(Settlements!E4:E18)"}}},
        ]},
        "page": {"print": {"title": "Daily settlements", "subtitle": "Branch reconciliation    /    :p_repdt",
                           "footer": "Treasury    /    :p_repdt", "orientation": "landscape", "accent": "#175950",
                           "sections": [{"sheet": 0, "range": "A3:E8", "title": "Branch activity"},
                                        {"sheet": 1, "range": "A1:C2", "title": "Settlement totals"}]}},
    })


if __name__ == "__main__":
    raise SystemExit(main())
