from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET

from organization.access import can_manage
from organization.models import Section

from .views import flow_access


REPORT_DATE_SQL = "SELECT CAST(:p_repdt AS DATE) AS returned_date\nFROM DUAL"


@flow_access
@require_GET
def walkthrough(request):
    return render(request, "etl/walkthrough.html", {
        "section": "flow",
        "can_manage": can_manage(request.user, Section.FLOW),
        "report_date_sql": REPORT_DATE_SQL,
        "example_date": timezone.localdate(),
    })
