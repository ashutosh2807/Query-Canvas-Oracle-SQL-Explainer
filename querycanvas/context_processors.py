"""Navigation reflects the same section access used by Django views."""

from organization.access import can_analyze_procedures, manageable_sections, visible_sections


def application_sections(request):
    managed = manageable_sections(request.user)
    return {
        "visible_sections": visible_sections(request.user),
        "manageable_sections": managed,
        "show_procedure_workbench": can_analyze_procedures(request.user, managed),
    }
