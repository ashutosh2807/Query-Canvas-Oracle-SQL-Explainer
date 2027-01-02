"""Verify the rendered document, including the boundary between report layers."""

from io import BytesIO
import re
from shutil import which
from tempfile import TemporaryDirectory
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import Client, TestCase
from django.urls import reverse
from PIL import Image
import pypdfium2

from organization.access import issue_assignment
from organization.models import Role, Section

from . import datasets, node_runtime
from .views import SAMPLE


def page_texts(content):
    pages = []
    with pypdfium2.PdfDocument(content) as pdf:
        for page in pdf:
            text = page.get_textpage()
            pages.append(text.get_text_bounded())
            text.close()
            page.close()
    return pages


class PaginatedReportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.owner = users.create_superuser("publisher")
        cls.reader = users.create_user("recipient")
        cls.group = Group.objects.create(name="Regional managers")
        cls.reader.groups.add(cls.group)
        issue_assignment(cls.owner, user=cls.reader, section=Section.BI, role=Role.MEMBER)

    def setUp(self):
        self.client.force_login(self.owner)
        self.viewer = Client()
        self.viewer.force_login(self.reader)
        self.printer = reverse("bi:print")

    def post(self, client, url, payload, status=200):
        response = client.post(url, payload, content_type="application/json")
        self.assertEqual(response.status_code, status, response.content[:300])
        return response

    def publish(self, **options):
        body = {"name": "Treasury", "source": {"kind": "sample"}, "raw": SAMPLE, **options}
        report = self.post(self.client, reverse("bi:reports"), body).json()
        self.detail = reverse("bi:report", args=[report["id"]])
        self.access = reverse("bi:access", args=[report["id"]])
        return {"id": report["id"], "revision": report["revision"]}

    def grant(self, layer, **options):
        self.post(self.client, self.access, {
            "username": self.group.name, "group": True, "layers": layer, **options,
        })

    def test_page_grant_only_exposes_preview_until_download_is_enabled(self):
        request = self.publish()
        self.grant("page", customize=True)
        data = self.viewer.get(self.detail).json()
        self.assertFalse(data["customize"])
        self.assertFalse({"data", "sheet", "book", "page", "source", "rules"} & data.keys())
        preview = self.post(self.viewer, self.printer, request)
        self.assertIn("no-store", preview["Cache-Control"])
        self.assertEqual(preview["Content-Type"], "image/png")
        with Image.open(BytesIO(preview.content)) as image:
            self.assertEqual(image.format, "PNG")
            image.verify()
        for fmt in ("pdf", "jpeg"):
            self.post(self.viewer, self.printer, dict(request, format=fmt), 403)
        self.grant("page", download=True)
        jpeg = self.post(self.viewer, self.printer, dict(request, format="jpeg"))
        with Image.open(BytesIO(jpeg.content)) as image:
            self.assertEqual(image.format, "JPEG")
            image.verify()
        self.post(self.viewer, reverse("bi:export"), dict(request, format="xlsx"), 403)
        self.post(self.viewer, self.printer, dict(request, draft={"name": "Other"}), 403)
        self.reader.groups.clear()
        self.post(self.viewer, self.printer, request, 404)

    @skipUnless(which(node_runtime.executable()), "Server-side spreadsheet formulas require Node.js")
    def test_scoped_pdf_recalculates_formulas_after_filtering(self):
        request = self.publish(
            sheet={"cells": {"D1": "Margin", "D2": "=B2-C2", "E2": "North-only note"}},
            book={"sheets": [
                {"name": "Details"},
                {"name": "Totals", "sheet": {"cells": {"A1": "Revenue", "A2": "=SUM(Details!B2:B7)"}}},
            ]},
            page={"print": {"sections": [
                {"sheet": 0, "title": "Regional results"},
                {"sheet": 1, "title": "Summary", "position": "page"},
            ]}},
        )
        self.grant("page", download=True, scope={"column": "Region", "value": "West"})
        pdf = self.post(self.viewer, self.printer, dict(request, format="pdf"))
        details, totals = page_texts(pdf.content)
        self.assertIn("West", details)
        self.assertIn("44,600", details)
        self.assertNotIn("North", details)
        self.assertNotIn("East", details)
        self.assertIn("141,200", totals)

    def test_auto_adjust_reports_frames_to_the_editor_and_persists_for_readers(self):
        options = {"layout": "design", "autoAdjust": True, "items": [
            dict(kind="table", sheet=0, x=0, y=0, w=1000, h=5),
            dict(kind="label", x=0, y=0, w=400, h=55, text="Operations")
        ]}
        draft = dict(name="Preview", matrices=[SAMPLE], print=options)
        payload = dict(draft=draft, format="preview", interactive=True, page=1)
        response = self.post(self.client, self.printer, payload)
        preview = response.json()
        table, label = (preview["frames"][i] for i in ("0", "1"))
        self.assertGreaterEqual(table["y"], label["y"] + label["h"])
        self.assertEqual(table["rows"], len(SAMPLE)-1)
        self.assertEqual(len(preview["cells"]["0"]["y"]), table["shown"]+2)
        self.assertNotIn("X-Report-Cells", response)
        self.assertEqual(self.post(self.client, self.printer, dict(payload, interactive=False))["Content-Type"],
                         "image/png")
        request = self.publish(page={"print": options})
        self.grant("page")
        saved = self.post(self.viewer, self.printer, dict(request, format="preview", interactive=True))
        self.assertEqual(saved["Content-Type"], "image/png")
        self.assertEqual(saved["X-Page-Count"], response["X-Page-Count"])
        self.assertNotIn("X-Report-Cells", saved)

    def test_preview_chart_hover_respects_scope_and_download_permissions(self):
        chart = dict(kind="bar", sheet=0, chart="column", xColumn=0, yColumn=2, x=0, y=0, w=850, h=800)
        request = self.publish(page={"print": {"layout": "design", "items": [chart]}})
        self.grant("page", scope={"column": "Region", "value": "West"})
        regular = self.post(self.viewer, self.printer, request)
        self.assertEqual(regular["Content-Type"], "image/png")
        payload = dict(request, interactive=True)
        response = self.post(self.viewer, self.printer, payload)
        self.assertIn("no-store", response["Cache-Control"])
        info = response.json()
        self.assertTrue(info["png"].startswith("iVBOR"))
        self.assertEqual([(p["category"], p["series"], p["value"]) for p in info["points"]],
                         [("West", "Cost", "96,600")])
        self.post(self.viewer, self.printer, dict(payload, format="pdf"), 403)
        self.grant("sheet")
        self.post(self.viewer, self.printer, payload, 403)

    def test_sheet_grant_never_exposes_the_report_page(self):
        request = self.publish(page={"print": {"title": "Report-only title"}})
        self.grant("sheet", download=True, customize=True)
        data = self.viewer.get(self.detail).json()
        self.assertEqual(data["data"], SAMPLE)
        self.assertNotIn("page", data)
        for fmt in ("preview", "pdf", "jpeg"):
            self.post(self.viewer, self.printer, dict(request, format=fmt), 403)

    def test_invalid_page_and_revision_are_rejected_before_rendering(self):
        request = self.publish()
        for key in ("page", "version"):
            for value in (0, -1, {}, [], True, 1.5):
                with self.subTest(key=key, value=value):
                    self.post(self.client, self.printer, {**request, key: value}, 400)

    def test_browsing_saved_batches_respects_projection_scope_and_record_edits(self):
        self.enterContext(self.settings(ETL_ARTIFACT_ROOT=self.enterContext(TemporaryDirectory())))
        data = [["Region","ID","Private"],["West",1,"secret"],["East",2,"hidden"],["West",3,"hidden"]]
        key = datasets.create_dataset(self.owner, {
            "name": "Regions", "source": {"kind":"matrix","data":data},
        })["id"]
        block = {"id":key, "limit":1, "anchor":"A1", "title":"Detail", "columns":["Region","ID"], "paged":True}
        report = self.publish(source={"kind":"dataset"}, sheet={"cells":{"B3":"Corrected"}},
            book={"sheets":[{"name":"Detail","blocks":[block]},
                            {"name":"Summary","sheet":{"cells":{"A1":"Amount","A2":"=Detail!B3*2"}}}]},
            page={"print":{"sections":[{"sheet":0,"range":"A2:B3"},{"sheet":1}]}})
        url = reverse("bi:batch", args=[report["id"]])
        body = {**report,"windows":{"0":{"batch":2,"version":1}}}
        second = self.post(self.client,url,body).json()
        self.assertEqual(second["book"]["sheets"][0]["blocks"][0]["data"][1],["East",2])
        self.assertNotIn("B3",second["sheet"]["cells"])
        self.assertEqual(self.client.get(self.detail).json()["sheet"]["cells"]["B3"],"Corrected")
        self.post(self.client,url,dict(body,revision=0),409)
        for bad in ({"1":{"batch":2,"version":1}},{"0":{"batch":0,"version":1}},{"0":{"batch":2,"version":1,"id":key}}):
            self.post(self.client,url,dict(body,windows=bad),400)
        self.post(self.client,url,dict(body,windows={"0":{"batch":2,"version":2}}),409)
        self.grant("page",download=True,scope={"column":"Region","value":"West"})
        limited = self.post(self.viewer,url,body).json()
        self.assertFalse({"sheet","book","data","page","source","rules"} & limited.keys())
        self.assertEqual(limited["batches"][0]["total"],2)
        text, = page_texts(self.post(self.viewer,self.printer,dict(body,format="pdf")).content)
        self.assertIn("West",text)
        self.assertIn("6",text)
        self.assertNotIn("East",text)
        self.assertNotIn("hidden",text)

    def test_unpaged_summary_refresh_invalidates_preview_and_batch_but_not_saved_history(self):
        self.enterContext(self.settings(ETL_ARTIFACT_ROOT=self.enterContext(TemporaryDirectory())))
        source = {"kind": "matrix", "data": SAMPLE}
        detail, summary = [datasets.create_dataset(self.owner, {"name": name, "source": source})["id"]
                           for name in ("Regions", "Revenue")]
        report = self.publish(source={"kind": "dataset"}, book={"sheets": [
            {"name": "Detail", "blocks": [
                {"id": detail, "anchor": "A1", "title": "Sales", "limit": 1, "paged": True},
                {"id": summary, "anchor": "E1", "title": "Totals", "group": ["Region"],
                 "aggregation": "sum", "value": "Revenue"},
            ]},
        ]})
        self.grant("page", download=True, history=True)
        initial = self.viewer.get(self.detail).json()
        self.assertNotIn("book", initial)
        self.assertEqual([entry["key"] for entry in initial["batches"]], ["0"])
        body = {**report, "snapshotTag": initial["snapshotTag"], "windows": {"0": {"batch": 2, "version": 1}}}
        url = reverse("bi:batch", args=[report["id"]])
        self.assertEqual(self.post(self.viewer, url, body).json()["snapshotTag"], body["snapshotTag"])
        datasets.update_dataset(self.owner, summary, {
            "version": 1, "source": {"kind": "matrix", "data": SAMPLE[:2]},
        })
        self.post(self.viewer, url, body, 409)
        for fmt in ("preview", "pdf", "jpeg"):
            self.post(self.viewer, self.printer, dict(body, format=fmt), 409)
        latest = self.viewer.get(self.detail).json()["snapshotTag"]
        self.assertNotEqual(latest, body["snapshotTag"])
        self.post(self.viewer, self.printer, dict(body, snapshotTag=latest))
        self.post(self.viewer, self.printer, dict(body, version=1))
        self.grant("page", history=False)
        self.post(self.viewer, self.printer, dict(body, version=1), 403)

    def test_personal_preview_checks_unpaged_dataset_and_view_revisions(self):
        self.enterContext(self.settings(ETL_ARTIFACT_ROOT=self.enterContext(TemporaryDirectory())))
        key = datasets.create_dataset(self.owner, {"name": "Revenue", "source": {"kind": "matrix", "data": SAMPLE}})["id"]
        report = self.publish(source={"kind": "dataset"}, book={"sheets": [
            {"name": "Regions", "blocks": [{"id": key, "anchor": "A1", "title": "Sales"}]},
        ]})
        self.grant("all", customize=True)
        view = self.post(self.viewer, reverse("bi:personal", args=[report["id"]]),
                         {"name": "Mine", "revision": 1}).json()
        self.assertFalse(view["batches"])
        body = {**report, "view": view["view"]["id"], "viewRevision": 1, "snapshotTag": view["snapshotTag"]}
        self.post(self.viewer, self.printer, body)
        self.post(self.viewer, self.printer, dict(body, viewRevision=2), 409)
        datasets.update_dataset(self.owner, key, {
            "version": 1, "source": {"kind": "matrix", "data": SAMPLE[:2]},
        })
        self.post(self.viewer, self.printer, body, 409)

    def test_legacy_block_does_not_gain_access_to_unpublished_rows(self):
        self.enterContext(self.settings(ETL_ARTIFACT_ROOT=self.enterContext(TemporaryDirectory())))
        key = datasets.create_dataset(self.owner, {"name":"Sample","source":{"kind":"matrix","data":SAMPLE}})["id"]
        report = self.publish(source={"kind":"dataset"},book={"sheets":[{"name":"One","blocks":[
            {"id":key,"limit":1,"anchor":"A1","title":"First row only"}]}]})
        self.grant("all",download=True)
        self.assertEqual(self.viewer.get(self.detail).json()["batches"],[])
        body = {**report,"windows":{"0":{"batch":2,"version":1}}}
        self.post(self.viewer,reverse("bi:batch",args=[report["id"]]),body,403)
        self.post(self.viewer,self.printer,body,403)

    def test_literal_tables_on_two_sheets_keep_offsets_and_skip_the_formula_process(self):
        self.enterContext(self.settings(ETL_ARTIFACT_ROOT=self.enterContext(TemporaryDirectory())))
        key = datasets.create_dataset(self.owner, {
            "name": "Desk", "source": {"kind": "matrix", "data": [
                ["Region", "Code"], ["West", "=1+2"], ["East", "hidden"],
            ]},
        })["id"]
        table = {"id": key, "anchor": "B3", "title": "Regions", "columns": ["Region"]}
        codes = dict(table, anchor="F2", title="Codes", columns=["Code"])
        request = self.publish(source={"kind": "dataset"}, book={"sheets": [
            {"name": "Detail", "blocks": [table, codes]},
            {"name": "Labels", "blocks": [dict(codes, anchor="C6")]},
        ]}, page={"print": {"sections": [
            {"sheet": 0, "range": "B4:B6"},
            {"sheet": 0, "range": "F3:F5", "position": "beside"},
            {"sheet": 1, "range": "C7:C9", "position": "page"},
        ]}})
        self.grant("page", download=True, scope={"column":"Region", "value":"West"})
        with patch("bi.reporting.subprocess.run", side_effect=AssertionError("Unexpected formula evaluation")):
            content = self.post(self.viewer, self.printer, dict(request, format="pdf")).content
        first, second = page_texts(content)
        self.assertIn("West", first)
        for page in (first, second):
            self.assertIn("=1+2", page)
            self.assertNotIn("hidden", page)

    def test_snapshot_change_between_worksheets_aborts_publication(self):
        table = {"id":"40000000-0000-4000-8000-000000000000", "anchor":"B3", "title":"Sales"}
        book = {"sheets":[{"name":name, "blocks":[table]} for name in ("One","Two")]}
        results = [dict(data=SAMPLE, total=len(SAMPLE)-1, version=v) for v in (1, 2)]
        with patch("bi.datasets.read_dataset", side_effect=results):
            self.post(self.client, reverse("bi:reports"), {
                "name":"Sales", "source":{"kind":"dataset"}, "book":book,
            }, 409)

    def test_personal_view_position_includes_first_sheet_edits(self):
        self.enterContext(self.settings(ETL_ARTIFACT_ROOT=self.enterContext(TemporaryDirectory())))
        key = datasets.create_dataset(self.owner, {"name":"Sale","source":{"kind":"matrix","data":SAMPLE}})["id"]
        table = {"id":key, "anchor":"A1002", "title":"Sales"}
        request = self.publish(source={"kind":"dataset"}, book={"sheets":[{"name":"Data","blocks":[table]}]})
        self.grant("all", customize=True)
        url = reverse("bi:personal", args=[request["id"]])
        self.post(self.viewer, url, {"revision":1, "name":"Too wide", "sheet":{"cells":{"CV1":"Label"}}}, 400)

    @skipUnless(which(node_runtime.executable()), "Server-side spreadsheet formulas require Node.js")
    def test_linked_tables_are_scoped_and_limited_and_cannot_overlap(self):
        self.enterContext(self.settings(ETL_ARTIFACT_ROOT=self.enterContext(TemporaryDirectory())))
        key = datasets.create_dataset(self.owner, {
            "name": "Branch totals", "source": {"kind": "matrix", "data": SAMPLE},
        })["id"]
        block = {"id": key, "anchor": "A2", "limit": 1, "title": "Branch"}
        first = {"name": "Detail", "blocks": [block]}
        report = self.publish(
            source={"kind": "dataset"}, sheet={"cells": {"A4": "Private correction"}},
            book={"sheets": [first]}, page={"print": {"sections": [{"sheet": 0, "range": "A3:C4"}]}},
        )
        original = self.post(self.client, self.printer, dict(report, format="pdf"))
        self.assertIn("Partial data", page_texts(original.content)[0])
        self.grant("all", download=True)
        datasets.dataset_grants(self.owner, key, {"username": self.reader.username, "column": "Region", "value": "West"})
        scoped = self.viewer.get(self.detail).json()
        self.assertNotIn("A4", scoped["sheet"]["cells"])
        self.assertEqual(scoped["book"]["sheets"][0]["blocks"][0]["data"][1][0], "West")
        pdf = self.post(self.viewer, self.printer, dict(report, format="pdf"))
        self.assertIn("West", page_texts(pdf.content)[0])
        self.assertNotIn("Partial data", page_texts(pdf.content)[0])
        first["blocks"].append(dict(block, anchor="C4"))
        response = self.post(self.client, self.detail, {**report, "name": "Invalid", "book": {"sheets": [first]}}, 400)
        self.assertIn("overlap", response.json()["error"])

    def test_printing_old_versions_requires_history_and_current_revision(self):
        request = self.publish(page={"print": {"title": "First publication"}})
        self.post(self.client, self.detail, {"revision": 1, "name": "Latest publication"})
        self.grant("page", download=True)
        self.post(self.viewer, self.printer, request, 409)
        historical = dict(request, revision=2, version=1, format="pdf")
        self.post(self.viewer, self.printer, historical, 403)
        self.grant("page", download=True, history=True)
        pdf = self.post(self.viewer, self.printer, historical)
        text, = page_texts(pdf.content)
        self.assertIn("First publication", text)
        self.assertNotIn("Latest publication", text)

    def test_page_assets_and_links_on_later_pages(self):
        from base64 import b64encode
        logo = BytesIO()
        Image.new("RGB", (8, 4), "#007071").save(logo, "PNG")
        top = {"x":0, "y":0, "w":200, "h":80, "repeat":True}
        items = [
            {**top, "kind":"image", "src":"data:image/png;base64,"+b64encode(logo.getvalue()).decode(), "fit":"cover"},
            {**top, "x":220, "kind":"link", "text":"Reference", "url":"https://example.com/guide"},
            {**top, "kind":"table", "sheet":0, "y":100, "w":900, "h":200, "size":11,
             "spacing":"compact", "grid":True, "headerSize":12, "widths":[3,2]},
        ]
        draft = {"name":"Report", "matrices":[[["Group","Rows"]]+[[f"Row{i:02}",i] for i in range(32)]],
                 "print":{"items":items,"layout":"design","footer":"Review {page}","pageNumbers":False}}
        response = self.post(self.client, self.printer, {"draft":draft,"format":"pdf"})
        pages = page_texts(response.content)
        self.assertGreater(len(pages), 1)
        self.assertIn("Review 2",pages[1])
        self.assertNotIn("Page 2",pages[1])
        self.assertIn(b"/Subtype /Image", response.content)
        self.assertIn(b"https://example.com/guide", response.content)
        later = self.post(self.client,self.printer,{"draft":draft,"page":2})
        self.assertIn("https://example.com/guide",later["X-Report-Links"])
        self.assertEqual(int(later["X-Page-Count"]),len(pages))
        self.assertNotEqual(later.content,self.post(self.client,self.printer,{"draft":draft,"page":1}).content)
        for url in ("javascript:alert(1)","file:///a","//bad.test","https://user:secret@example.com/"):
            items[1]["url"] = url
            self.post(self.client,self.printer,{"draft":draft},400)
        items[1]["url"]="https://example.com/"
        items[0]["src"]="data:image/png;base64,aGVsbG8="
        self.post(self.client,self.printer,{"draft":draft},400)

    def test_offset_tables_repeat_headers_and_print_each_record_once(self):
        rows = [[None] * 11 for _ in range(90)]
        rows[2][:2] = ["Reference", "Count"]
        for i in range(80):
            rows[3+i][:2] = [f"REF{i:04}", 10]
        rows[9][9:] = ["Account", "Amount"]
        rows[10][9:] = ["Nostro", 42]
        rows[0][0] = "Outside range"
        draft = {"name": "Treasury", "matrices": [rows], "print": {"sections": [
            {"sheet": 0, "title": "R9 Hold", "range": "A3:B83", "total": True},
            {"sheet": 0, "title": "Accounts", "range": "J10:K11", "position": "beside"},
        ]}}
        pdf = self.post(self.client, self.printer, {"draft": draft, "format": "pdf"})
        pages = page_texts(pdf.content)
        self.assertGreater(len(pages), 1)
        self.assertEqual(int(pdf["X-Page-Count"]), len(pages))
        for number, text in enumerate(pages, 1):
            self.assertIn(f"Page {number}", text)
            self.assertIn("R9 Hold", text)
            self.assertIn("Reference", text)
            self.assertNotIn("Outside range", text)
        self.assertIn("Nostro", pages[0])
        self.assertNotIn("Nostro", "".join(pages[1:]))
        self.assertEqual(re.findall(r"REF\d{4}", "".join(pages)), [f"REF{i:04}" for i in range(80)])
        self.assertIn("Total", pages[-1])
        self.assertIn("800", pages[-1])
        self.post(self.client, self.printer, {"draft": draft, "page": len(pages) + 1}, 400)

    def test_designed_report_repeats_only_selected_items_and_paginates_tables(self):
        top = {"x": 0, "y": 0, "w": 500, "h": 90}
        items = [
            {**top, "kind": "box", "color": "#ebf3f2"},
            {**top, "kind": "label", "text": "Daily report {page}", "repeat": True},
            {**top, "kind": "line", "y": 100},
            {**top, "kind": "field", "cell": "C2", "sheet": 0, "format": "percent", "text": "Rate ", "x": 500},
            {**top, "kind": "table", "sheet": 0, "range": "A1:B24", "y": 120, "h": 350, "title": "Detail"},
            {**top, "kind": "bar", "sheet": 0, "range": "A1:B5", "y": 500, "h": 320, "title": "First four"},
        ]
        data = [["Branch", "Amount", "Rate"]] + [[f"Item{n:02d}", n-3, 0.1234] for n in range(1,24)]
        draft = {"name": "Design", "matrices": [data], "print": {"layout": "design", "items": items}}
        response = self.post(self.client, self.printer, {"format": "pdf", "draft": draft})
        pages = page_texts(response.content)
        self.assertGreater(len(pages), 1)
        for i, text in enumerate(pages, 1):
            self.assertIn("Daily report " + str(i), text)
            self.assertIn("Detail", text)
            self.assertEqual("Rate 12.34%" in text, i == 1)
            self.assertEqual("First four" in text, i == 1)
        self.assertIn("Item23", pages[-1])
        for altered in ({"x": -1}, {"h": 1001}, {"kind": "unknown"}, {"kind": "field", "sheet": 0, "cell": "NO"}):
            items[0] = {**top, "kind": "line", **altered}
            self.post(self.client, self.printer, {"draft": draft}, 400)

    @skipUnless(which(node_runtime.executable()), "Server-side spreadsheet formulas require Node.js")
    def test_design_field_bound_to_cross_sheet_lookup_and_scoped_data(self):
        request = self.publish(book={"sheets": [{"name": "Data"}, {"name": "Summary", "sheet": {
            "cells": {"A1": '=VLOOKUP(TRIM("  West  "),Data!A2:C7,2,FALSE)',
                      "B1": '=IFERROR(VLOOKUP("East",Data!A2:C7,2,FALSE),"Outside region")'}
        }}]}, page={"print": {"layout": "design", "items": [
            {"kind": "field", "x": 80, "y": 250, "w": 500, "h": 120, "sheet": 1, "cell": "A1"},
            {"kind": "field", "x": 80, "y": 450, "w": 500, "h": 120, "sheet": 1, "cell": "B1"},
        ]}})
        self.grant("page", download=True, scope={"column": "Region", "value": "West"})
        pdf = self.post(self.viewer, self.printer, dict(request, format="pdf"))
        page, = page_texts(pdf.content)
        self.assertIn("141,200", page)
        self.assertIn("Outside region", page)
        self.assertNotIn("86,300", page)
