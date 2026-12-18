from django.urls import path

from etl import connection_views

from . import account_views, views

app_name = "organization"

urlpatterns = [
    path("", views.settings, name="settings"),
    path("editor/", views.editor, name="editor"),
    path("storage/", views.storage, name="storage"),
    path("oracle/", connection_views.connections, name="oracle"),
    path("oracle/status/", connection_views.connection_status, name="oracle_status"),
    path("workspaces/", views.workspaces, name="workspaces"),
    path("storage/<int:owner_id>/", views.quota, name="quota"),
    path("access/", views.access, name="access"),
    path("accounts/", account_views.accounts, name="accounts"),
    path("accounts/<int:account_id>/status/", account_views.account_state, name="account_state"),
    path("accounts/groups/<int:group_id>/", account_views.group, name="group"),
]
