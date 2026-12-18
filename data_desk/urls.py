from django.urls import path

from . import views


app_name = "data_desk"
urlpatterns = [
    path("", views.index, name="index"),
    path("plan/", views.plan, name="plan"),
    path("binds/", views.bind_names, name="bind_names"),
    path("preview/", views.preview, name="preview"),
    path("target/", views.target, name="target"),
    path("jobs/", views.jobs, name="jobs"),
    path("jobs/<uuid:job_id>/", views.job, name="job"),
    path("jobs/<uuid:job_id>/cancel/", views.cancel, name="cancel"),
    path("jobs/<uuid:job_id>/retry/", views.retry, name="retry"),
    path("jobs/<uuid:job_id>/files/<int:file_index>/", views.download, name="download"),
    path("jobs/<uuid:job_id>/files/<int:file_index>/drive/", views.save_file, name="save_file"),
    path("workflows/", views.workflows, name="workflows"),
    path("workflows/<uuid:workflow_id>/", views.workflow, name="workflow"),
]
