from django.conf import settings
from django.core.files.uploadhandler import FileUploadHandler, StopUpload
from django.http import JsonResponse
from django.utils.deprecation import MiddlewareMixin


MAX_UPLOAD_FILES = 64
MAX_MULTIPART_OVERHEAD = 1024 ** 2


class DriveUploadLimit(FileUploadHandler):
    def __init__(self, request):
        super().__init__(request)
        self.bytes_received = 0
        self.file_count = 0

    def stop(self, message, status=413):
        self.request.drive_upload_error = (message, status)
        raise StopUpload(connection_reset=True)

    def new_file(self, *args, **kwargs):
        super().new_file(*args, **kwargs)
        self.file_count += 1
        if self.file_count > MAX_UPLOAD_FILES:
            self.stop(f"Choose at most {MAX_UPLOAD_FILES} files per upload.", 400)

    def receive_data_chunk(self, raw_data, start):
        self.bytes_received += len(raw_data)
        if start + len(raw_data) > settings.DRIVE_MAX_UPLOAD_BYTES:
            self.stop("A file exceeds the individual upload size limit.")
        if self.bytes_received > settings.DRIVE_MAX_UPLOAD_BATCH_BYTES:
            self.stop("These files exceed the upload batch size limit.")
        return raw_data

    def file_complete(self, file_size):
        return None


class DriveUploadLimitsMiddleware(MiddlewareMixin):
    def process_view(self, request, view, view_args, view_kwargs):
        if (request.resolver_match.view_name != "drive:upload"
                or request.method != "POST" or request.content_type != "multipart/form-data"):
            return None
        try:
            content_length = int(request.META.get("CONTENT_LENGTH") or 0)
        except (TypeError, ValueError):
            content_length = 0
        if content_length > settings.DRIVE_MAX_UPLOAD_BATCH_BYTES + MAX_MULTIPART_OVERHEAD:
            response = JsonResponse({"error": "This request exceeds the upload batch size limit."}, status=413)
            response["Cache-Control"] = "private, no-store"
            return response
        request.upload_handlers.insert(0, DriveUploadLimit(request))
        return None
