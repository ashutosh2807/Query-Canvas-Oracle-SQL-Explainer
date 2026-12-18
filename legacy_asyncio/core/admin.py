"""
Mini Django - Admin System
==========================

Provides a minimal admin panel with:

- Dashboard
- User listing
- User detail view
- Promote to staff
- Promote to superuser
- Delete user

Only accessible to:
- is_staff (dashboard + listing)
- is_superuser (critical actions)

"""

from core.decorators import login_required
from core.response import HttpResponse, redirect
from core.auth import load_users, save_users
from core.messages import add_message


# =========================================================
# Helper Permission Checks
# =========================================================

def _require_staff(request):
    if not request.user.is_authenticated:
        return redirect("/login")

    if not request.user.is_staff:
        return HttpResponse("<h1>403 Forbidden - Staff Only</h1>", status=403)

    return None


def _require_superuser(request):
    if not request.user.is_authenticated:
        return redirect("/login")

    if not request.user.is_superuser:
        return HttpResponse("<h1>403 Forbidden - Superuser Only</h1>", status=403)

    return None


# =========================================================
# Admin Dashboard
# =========================================================

@login_required
def admin_dashboard(request):
    permission_error = _require_staff(request)
    if permission_error:
        return permission_error

    html = f"""
    <h1>Admin Dashboard</h1>
    <p>Welcome {request.user.username}</p>

    <ul>
        <li><a href="/admin/users">Manage Users</a></li>
        <li><a href="/">Back to Site</a></li>
    </ul>
    """

    return HttpResponse(html)


# =========================================================
# User List
# =========================================================

@login_required
def admin_users(request):
    permission_error = _require_staff(request)
    if permission_error:
        return permission_error

    users = load_users()

    rows = ""
    for username, data in users.items():
        rows += f"""
        <tr>
            <td>{username}</td>
            <td>{data.get("is_staff", False)}</td>
            <td>{data.get("is_superuser", False)}</td>
            <td>
                <a href="/admin/users/view?username={username}">View</a>
            </td>
        </tr>
        """

    html = f"""
    <h1>User Management</h1>
    <table border="1" cellpadding="8">
        <tr>
            <th>Username</th>
            <th>Staff</th>
            <th>Superuser</th>
            <th>Actions</th>
        </tr>
        {rows}
    </table>

    <br>
    <a href="/admin">Back</a>
    """

    return HttpResponse(html)


# =========================================================
# View Single User
# =========================================================

@login_required
def admin_user_detail(request):
    permission_error = _require_staff(request)
    if permission_error:
        return permission_error

    username = request.GET.get("username")
    if not username:
        return HttpResponse("<h1>User not specified</h1>", status=400)

    users = load_users()
    user = users.get(username)

    if not user:
        return HttpResponse("<h1>User not found</h1>", status=404)

    html = f"""
    <h1>User: {username}</h1>

    <p>Staff: {user.get("is_staff", False)}</p>
    <p>Superuser: {user.get("is_superuser", False)}</p>

    <h3>Actions</h3>

    <ul>
        <li><a href="/admin/users/promote-staff?username={username}">Promote to Staff</a></li>
        <li><a href="/admin/users/promote-super?username={username}">Promote to Superuser</a></li>
        <li><a href="/admin/users/delete?username={username}">Delete User</a></li>
    </ul>

    <br>
    <a href="/admin/users">Back to Users</a>
    """

    return HttpResponse(html)


# =========================================================
# Promote to Staff
# =========================================================

@login_required
def promote_to_staff(request):
    permission_error = _require_superuser(request)
    if permission_error:
        return permission_error

    username = request.GET.get("username")
    users = load_users()

    if username in users:
        users[username]["is_staff"] = True
        save_users(users)
        add_message(request, f"{username} promoted to staff.")

    return redirect("/admin/users")


# =========================================================
# Promote to Superuser
# =========================================================

@login_required
def promote_to_superuser(request):
    permission_error = _require_superuser(request)
    if permission_error:
        return permission_error

    username = request.GET.get("username")
    users = load_users()

    if username in users:
        users[username]["is_superuser"] = True
        users[username]["is_staff"] = True
        save_users(users)
        add_message(request, f"{username} promoted to superuser.")

    return redirect("/admin/users")


# =========================================================
# Delete User
# =========================================================

@login_required
def delete_user(request):
    permission_error = _require_superuser(request)
    if permission_error:
        return permission_error

    username = request.GET.get("username")
    users = load_users()

    if username in users:
        del users[username]
        save_users(users)
        add_message(request, f"{username} deleted.")

    return redirect("/admin/users")