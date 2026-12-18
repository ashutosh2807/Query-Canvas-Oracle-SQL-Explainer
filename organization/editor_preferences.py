from .models import DEFAULT_AUTOSAVE_DELAY, AutosaveMode, EditorPreferences


def get_editor_preferences(user):
    if user.is_authenticated and user.is_active:
        saved = EditorPreferences.objects.filter(user=user).values("mode", "delay_ms").first()
        if saved is not None:
            return saved
    return {"mode": AutosaveMode.OFF.value, "delay_ms": DEFAULT_AUTOSAVE_DELAY}
