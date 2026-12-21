from django.contrib import admin
from django.urls import include, path
from etl.views import dashboard as flow_manager

from querycanvas.session_activity import session_activity
from organization.views import access as legacy_organization_access
from procedure_views import procedure_analyze, procedure_containers, procedure_schemas, procedure_workbench
from procedure_map_views import procedure_map
from procedure_evidence_views import procedure_evidence
from views import (
    analyze_sql,
    business_intelligence,
    bi_reports_preview,
    dashboard,
    home,
    login_view,
    logout_view,
    manual_diagram,
    register_view,
    workflow_preview,
)


urlpatterns = [
    path("", home, name="home"),
    path("register", register_view, name="register"),
    path("login", login_view, name="login"),
    path("logout", logout_view, name="logout"),
    path("session/activity/", session_activity, name="session_activity"),
    path("dashboard", dashboard, name="dashboard"),
    path("diagram", manual_diagram, name="manual_diagram"),
    path("workflow", workflow_preview, name="workflow_preview"),
    path("bi-reports", bi_reports_preview, name="bi_reports_preview"),
    path("flow-manager/", flow_manager, name="flow_manager"),
    path("flow-manager/", include("etl.urls")),
    path("business-intelligence/", business_intelligence, name="business_intelligence"),
    path("procedures/", procedure_workbench, name="procedure_workbench"),
    path("procedures/schemas/", procedure_schemas, name="procedure_schemas"),
    path("procedures/containers/", procedure_containers, name="procedure_containers"),
    path("procedures/map/", procedure_map, name="procedure_map"),
    path("procedures/evidence/", procedure_evidence, name="procedure_evidence"),
    path("procedures/analyze/", procedure_analyze, name="procedure_analyze"),
    path("data-desk/", include("data_desk.urls")),
    path("settings/", include("organization.urls")),
    path("organization/access/", legacy_organization_access, name="legacy_organization_access"),
    path("drive/", include("drive.urls")),
    path("analyze-sql", analyze_sql, name="analyze_sql"),
    path("admin/", admin.site.urls),
]
