from django.urls import path

from . import views


app_name = "drive"
urlpatterns = [
    path("", views.index, name="index"),
    path("api/entries/", views.entries, name="entries"),
    path("api/upload/", views.upload, name="upload"),
    path("api/transfer/", views.transfer, name="transfer"),
    path("api/transfers/<uuid:token>/", views.transfer_status, name="transfer_status"),
    path("api/transfers/<uuid:token>/cancel/", views.cancel_transfer, name="cancel_transfer"),
    path("api/delete/", views.delete_items, name="delete"),
    path("api/zip/", views.archive, name="archive"),
    path("api/entries/<uuid:entry_id>/", views.item, name="item"),
    path("api/entries/<uuid:entry_id>/text/", views.item_text, name="text"),
    path("api/entries/<uuid:entry_id>/versions/", views.item_versions, name="versions"),
    path("api/entries/<uuid:entry_id>/versions/<uuid:version_id>/", views.item_version, name="version"),
    path("api/entries/<uuid:entry_id>/versions/<uuid:version_id>/diff/", views.item_version_diff, name="version_diff"),
    path("api/entries/<uuid:entry_id>/preview/", views.item_preview, name="preview"),
    path("api/entries/<uuid:entry_id>/preview/file/", views.item_preview_file, name="preview_file"),
    path("api/entries/<uuid:entry_id>/preview/pdf-text/", views.item_preview_pdf_text, name="preview_pdf_text"),
    path("api/entries/<uuid:entry_id>/download/", views.item_download, name="download"),
    path("api/entries/<uuid:entry_id>/shares/", views.shares, name="shares"),
    path("api/entries/<uuid:entry_id>/shares/<uuid:share_id>/", views.revoke_share, name="revoke_share"),
]
