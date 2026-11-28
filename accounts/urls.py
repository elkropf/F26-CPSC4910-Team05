
from django.urls import path, reverse_lazy
from django.contrib.auth.views import PasswordResetView, PasswordResetDoneView

from . import views
from . import admin_api
from . import final_reports

app_name = "accounts"

urlpatterns = [
    path(
        "api/admin/drivers/<int:driver_id>/drop/",
        admin_api.drop_driver,
        {"actor_role": "admin"},
        name="admin_drop_driver",
    ),

    path(
        "api/sponsor/users/<int:user_id>/edit/",
        admin_api.edit_user,
        {"actor_role": "sponsor"},
        name="sponsor_edit_driver",
    ),
    path(
        "api/sponsor/drivers/<int:driver_id>/drop/",
        admin_api.drop_driver,
        name="sponsor_drop_driver",
    ),

    path(
        "api/sponsor/organization/",
        admin_api.edit_organization,
        {"actor_role": "sponsor"},
        name="sponsor_organization",
    ),

    path(
        "api/sponsor/view-as/<int:user_id>/start/",
        admin_api.start_view_as,
        {"actor_role": "sponsor"},
        name="sponsor_start_view_as",
    ),
    path(
        "api/sponsor/view-as/stop/",
        admin_api.stop_view_as,
        {"actor_role": "sponsor"},
        name="sponsor_stop_view_as",
    ),

    path("", views.main_page, name="main_page"),

    path(
        "passwordchange/sent/",
        PasswordResetDoneView.as_view(
            template_name="password_change.html",
            extra_context={"sent": True},
        ),
        name="password_reset_done",
    ),


    # Required sponsor/admin sales reports and invoices
    path(
        "api/reports/options/",
        final_reports.report_options,
        name="final_report_options",
    ),
    path(
        "api/reports/<str:kind>/",
        final_reports.final_report,
        name="final_report",
    ),

    # JSON authentication API for React
    path("api/auth/csrf/", views.api_csrf, name="api_csrf"),
    path("api/auth/register/", views.api_register, name="api_register"),
    path("api/auth/login/", views.api_login, name="api_login"),
    path("api/auth/mfa/verify/", views.api_verify_mfa, name="api_verify_mfa"),
    path("api/auth/logout/", views.api_logout, name="api_logout"),
    path("api/auth/me/", views.api_current_user, name="api_current_user"),
    path("api/auth/profile/", views.api_profile),

    # Organizations
    path(
        "api/organizations/",
        views.api_organizations,
        name="api_organizations",
    ),

    # Bulk import organizations, drivers, and sponsors
    path(
        "api/users/bulk-import/",
        views.api_bulk_import,
        name="api_bulk_import",
    ),

    # Driver applications
    path(
        "api/applications/submit/",
        views.api_submit_application,
        name="api_submit_application",
    ),
    path(
        "api/applications/mine/",
        views.api_my_applications,
        name="api_my_applications",
    ),
    path(
        "api/applications/pending/",
        views.api_sponsor_applications,
        name="api_sponsor_applications",
    ),
    path(
        "api/applications/<int:application_id>/review/",
        views.api_review_application,
        name="api_review_application",
    ),

    # Sponsor point changes
    path(
        "api/drivers/<int:driver_id>/points/change/",
        views.api_change_points,
        name="api_change_points",
    ),

    # Sponsor point tracking
    path(
        "api/points/sponsor/",
        views.api_sponsor_point_tracking,
        name="api_sponsor_point_tracking",
    ),

    # Notifications
    path(
        "api/notifications/",
        views.api_notifications,
        name="api_notifications",
    ),
    path(
        "api/notifications/preferences/",
        views.api_notification_preferences,
        name="api_notification_preferences",
    ),
    path(
        "api/notifications/preferences/update/",
        views.api_update_notification_preferences,
        name="api_update_notification_preferences",
    ),
    path(
        "api/notifications/<int:notification_id>/read/",
        views.api_notification_read,
        name="api_notification_read",
    ),

    # Driver points
    path(
        "api/points/mine/",
        views.api_my_points,
        name="api_my_points",
    ),
    path(
        "api/points/history/",
        views.api_my_point_history,
        name="api_my_point_history",
    ),

    # Application pages
    path("apply/", views.app_page, name="app_page"),
    path("applying/", views.apply, name="apply"),
    path("appstatus/", views.app_status, name="app_status_page"),
    path("appstatus/check/", views.check_status, name="app_status"),

    # Existing template authentication
    path("login/", views.login_page, name="login_page"),
    path("loggingin/", views.login, name="login"),
    path("register/", views.register_page, name="register_page"),
    path("registering/", views.register, name="register"),
    path(
        "passwordchange/",
        views.ReactPasswordResetView.as_view(
            template_name="password_change.html",
            email_template_name="password_reset_email.txt",
            subject_template_name="password_reset_subject.txt",
            success_url=reverse_lazy("accounts:password_reset_done"),
        ),
        name="password_change_page",
    ),
    path(
        "changepassword/",
        views.change_password,
        name="change_password",
    ),

    #existing home pages
    path("driverhome/", views.driver_homepage, name="driver_homepage"),
    path("sponsorhome/", views.sponsor_homepage, name="sponsor_homepage"),
    path("adminhome/", views.admin_homepage, name="admin_homepage"),

    #sponsor view-as driver
    path("sponsor/listdrivers/", views.org_driver_list_page, name="org_driver_list_page"),
    path("sponsor/setdriverview/<int:driver>/", views.set_driver_view, name="set_driver_view"),
    path("sponsor/removeview/", views.remove_view_as, name="remove_view_as"),

    # Temporary password for emailed account setup
    path(
        "account/setup/<uidb64>/<token>/",
        views.ReactPasswordResetConfirmView.as_view(
            template_name="account_setup.html",
            success_url=reverse_lazy("accounts:login_page"),
        ),
        name="account_setup",
    ),

    # Resend imported user's account setup
    path(
        "api/users/<int:user_id>/setup/resend/",
        views.api_resend_account_setup,
        name="api_resend_account_setup",
    ),

    # Bulk import status and results
    path(
        "api/users/bulk-import/<int:job_id>/",
        views.api_bulk_import_status,
        name="api_bulk_import_status",
    ),
    path(
        "api/users/bulk-import/<int:job_id>/results/",
        views.api_bulk_import_results,
        name="api_bulk_import_results",
    ),

    # Audit logs
    path(
        "api/audit-logs",
        views.api_audit_logs,
        name="api_audit_logs",
    ),
    path(
        "api/audit-logs/download/",
        views.api_audit_logs_download,
        name="api_audit_logs_download",
    ),

    # =====================================
    # ADMIN API
    # =====================================

    # Admin dashboard
    path(
        "api/admin/overview/",
        admin_api.overview,
        name="admin_overview",
    ),

    # List drivers, sponsors, and admins
    path(
        "api/admin/directory/",
        admin_api.directory,
        name="admin_directory",
    ),

    # Create sponsor accounts
    path(
        "api/admin/sponsors/create/",
        admin_api.create_sponsor,
        name="admin_create_sponsor",
    ),

    # Create admin accounts
    path(
        "api/admin/admins/create/",
        admin_api.create_admin,
        name="admin_create_admin",
    ),

    # Update sponsor fee
    path(
        "api/admin/sponsors/<int:sponsor_id>/fee/",
        admin_api.update_fee,
        name="admin_update_fee",
    ),

    # Assign driver to sponsor
    path(
        "api/admin/drivers/<int:driver_id>/assign/",
        admin_api.assign_driver,
        name="admin_assign_driver",
    ),

    # Preview user accounts
    path(
        "api/admin/preview/<str:role>/<int:user_id>/",
        admin_api.preview,
        name="admin_preview",
    ),

    # Reset driver password
    path(
        "api/admin/drivers/<int:driver_id>/reset-password/",
        admin_api.send_driver_reset,
        name="admin_reset_driver_password",
    ),

    # Activate or deactivate user
    path(
        "api/admin/users/<int:user_id>/status/",
        admin_api.account_status,
        name="admin_account_status",
    ),

    # Delete user account
    path(
        "api/admin/users/<int:user_id>/delete/",
        admin_api.delete_account,
        name="admin_delete_account",
    ),

    # Generate CSV reports
    path(
        "api/admin/reports/<str:kind>/",
        admin_api.report_csv,
        name="admin_reports",
    ),

    path(
        "api/admin/users/<int:user_id>/edit/",
        admin_api.edit_user,
        name="admin_edit_user",
    ),

    path(
        "api/admin/organizations/<int:organization_id>/edit/",
        admin_api.edit_organization,
        name="admin_edit_organization",
    ),


    path(
        "api/admin/view-as/<int:user_id>/start/",
        admin_api.start_view_as,
        name="admin_start_view_as",
    ),

    path(
        "api/admin/view-as/stop/",
        admin_api.stop_view_as,
        name="admin_stop_view_as",
    ),



]
