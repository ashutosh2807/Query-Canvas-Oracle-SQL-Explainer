from django.db.models import BigIntegerField, Sum
from django.db.models.functions import Cast

from .definition import DML_KINDS
from .models import FlowStepRun


def affected_rows_by_run(run_ids):
    """Total the row counts Oracle reported for each run's own DML blocks."""
    totals = (
        FlowStepRun.objects.filter(run_id__in=run_ids, kind__in=DML_KINDS, detail__has_key="row_count")
        .order_by().values("run_id")
        .annotate(total=Sum(Cast("detail__row_count", BigIntegerField())))
    )
    return {row["run_id"]: row["total"] for row in totals}
