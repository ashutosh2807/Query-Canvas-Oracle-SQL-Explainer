from time import time

from django.http import HttpResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST


@never_cache
@require_POST
def session_activity(request):
    if not request.user.is_authenticated:
        return HttpResponse(status=401)

    now = time()
    interval = min(30, request.session.get_expiry_age() / 4)
    last_renewal = request.session.get("last_activity_renewal", 0)
    if now - last_renewal >= interval:
        # Let Django renew the existing cookie and session as a regular save.
        request.session["last_activity_renewal"] = now
    return HttpResponse(status=204)
