from django.urls import path

from . import group_views, help_views, schedule_views, views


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
    path("api/flows/<uuid:flow_id>/schedule/run/", schedule_views.schedule_run, name="schedule_run"),
    path("api/schedules/preview/", schedule_views.schedule_preview, name="schedule_preview"),
    path("api/jobs/priorities/", schedule_views.job_priorities, name="job_priorities"),
    path("api/overview/", schedule_views.overview, name="overview"),
    path("groups/", group_views.groups_board, name="groups"),
    path("group-runs/<uuid:run_id>/", group_views.group_run_page, name="group_run"),
    path("api/groups/", group_views.groups_collection, name="groups_list"),
    path("api/groups/<uuid:group_id>/", group_views.group_detail, name="group_detail"),
    path("api/groups/<uuid:group_id>/edit/", group_views.group_edit, name="group_edit"),
    path("api/groups/<uuid:group_id>/schedule/", group_views.group_schedule, name="group_schedule"),
    path("api/groups/<uuid:group_id>/delete/", group_views.group_delete, name="group_delete"),
    path("api/groups/<uuid:group_id>/run/", group_views.group_run_create, name="group_run_create"),
    path("api/group-runs/<uuid:run_id>/", group_views.group_run_status, name="group_run_status"),
    path("api/group-runs/<uuid:run_id>/cancel/", group_views.group_run_cancel, name="group_run_cancel"),
    path("api/group-runs/<uuid:run_id>/resume/", group_views.group_run_resume, name="group_run_resume"),
    path("api/flows/<uuid:flow_id>/lineage/", views.lineage, name="lineage"),
    path("api/flows/<uuid:flow_id>/compare/", views.compare, name="compare"),
    path("api/runs/<uuid:run_id>/", views.run_status, name="run_status"),
    path("api/runs/<uuid:run_id>/cancel/", views.run_cancel, name="run_cancel"),
    path("api/runs/<uuid:run_id>/reconcile/", views.run_reconcile, name="run_reconcile"),
    path("api/metadata/", views.metadata_create, name="metadata_create"),
    path("api/metadata/<uuid:job_id>/", views.metadata_status, name="metadata_status"),
]
