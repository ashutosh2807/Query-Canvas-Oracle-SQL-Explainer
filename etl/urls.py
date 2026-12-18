from django.urls import path

from . import help_views, views


app_name = "etl"

urlpatterns = [
    path("walkthrough/", help_views.walkthrough, name="walkthrough"),
    path("designer/new/", views.designer, name="designer_new"),
    path("designer/<uuid:flow_id>/", views.designer, name="designer"),
    path("runs/<uuid:run_id>/", views.run_detail, name="run"),
    path("runs/<uuid:run_id>/rerun/", views.run_rerun, name="run_rerun"),
    path("lineage/", views.catalog, name="catalog"),
    path("artifacts/<uuid:artifact_id>/download/", views.artifact_download, name="artifact"),
    path("api/flows/", views.flow_create, name="flow_create"),
    path("api/flows/<uuid:flow_id>/", views.flow_detail, name="flow_detail"),
    path("api/flows/<uuid:flow_id>/run/", views.run_create, name="run_create"),
    path("api/flows/<uuid:flow_id>/schedule/", views.schedule_edit, name="schedule"),
    path("api/flows/<uuid:flow_id>/lineage/", views.lineage, name="lineage"),
    path("api/flows/<uuid:flow_id>/compare/", views.compare, name="compare"),
    path("api/runs/<uuid:run_id>/", views.run_status, name="run_status"),
    path("api/runs/<uuid:run_id>/cancel/", views.run_cancel, name="run_cancel"),
    path("api/runs/<uuid:run_id>/reconcile/", views.run_reconcile, name="run_reconcile"),
    path("api/metadata/", views.metadata_create, name="metadata_create"),
    path("api/metadata/<uuid:job_id>/", views.metadata_status, name="metadata_status"),
]
