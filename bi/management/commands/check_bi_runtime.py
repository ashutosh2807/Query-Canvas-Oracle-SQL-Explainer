"""Check the same formula engine and pipe modes that BI uses in production."""
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from bi import node_runtime, reporting


class Command(BaseCommand):
    help = "Verify BI workbook calculations for previews and the date range worker without using Oracle."

    def handle(self, **options):
        self.stdout.write(f"Node.js executable: {reporting._NODE[0]}")
        if reporting._NODE[0] == str(node_runtime.PORTABLE / "node.exe"):
            self.stdout.write(f"Using the portable Windows x64 runtime {node_runtime.VERSION}.")
        sample = {"data": [["Balance"], [10], [32]], "sheet": {"cells": {"B2": "=SUM(A2:A3)"}}, "book": {}}
        try:
            calculated = reporting.matrices(sample)
            with reporting.period_renderer() as renderer:
                daily = reporting.matrices(sample, renderer=renderer)
            if daily != calculated or calculated[0][1][1] != 42:
                raise CommandError("The BI engine returned an unexpected formula result.")
        except ValidationError as error:
            raise CommandError(" ".join(error.messages)) from None
        self.stdout.write(self.style.SUCCESS("BI preview and worker calculations passed."))
