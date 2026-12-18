"""
Mini Django - URL Configuration
================================

Maps URL paths to view functions.
"""

from views import (
    home,
    register_view,
    login_view,
    logout_view,
    dashboard,
    manual_diagram,
    workflow_preview,
    bi_reports_preview,
    analyze_sql1,
)

from core.admin import (
    admin_dashboard,
    admin_users,
    admin_user_detail,
    promote_to_staff,
    promote_to_superuser,
    delete_user,
    
)


urlpatterns = {

    # Public
    "/": home,
    "/register": register_view,
    "/login": login_view,
    "/logout": logout_view,
    "/workflow": workflow_preview,
    "/bi-reports": bi_reports_preview,

    # User
    "/dashboard": dashboard,
    "/diagram": manual_diagram,

    # Admin
    "/admin": admin_dashboard,
    "/admin/users": admin_users,
    "/admin/users/view": admin_user_detail,
    "/admin/users/promote-staff": promote_to_staff,
    "/admin/users/promote-super": promote_to_superuser,
    "/admin/users/delete": delete_user,

    #sql
    "/analyze-sql": analyze_sql1,
}
