import re

from django.http import JsonResponse, HttpResponseRedirect

from .audit import record_event, view_as_context
from .models import User, UserType, Sponsor, DriverOrganization


def sponsor_view_as_organization(actor, target):
    if target.user_type != UserType.DRIVER:
        return None

    sponsor = Sponsor.objects.filter(
        user=actor,
        organization__is_active=True
    ).first()

    if not sponsor:
        return None

    memberships = list(
        DriverOrganization.objects.filter(driver__user=target)
        .values_list("organization_id", flat=True)
    )

    if memberships != [sponsor.organization_id]:
        return None

    return sponsor.organization_id


class AdminViewAsMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        target_id = request.session.get("admin_view_as_target_id")

        if not target_id:
            legacy_path = request.path_info.startswith(
                ("/sponsor/setdriverview/", "/sponsor/removeview/")
            )

            if legacy_path or "view_user" in request.session:
                if (
                    request.user.is_authenticated
                    and request.user.user_type == UserType.SPONSOR
                ):
                    request.session.pop("view_user", None)
                    request.session["user_type"] = UserType.SPONSOR

                    if legacy_path:
                        return HttpResponseRedirect("/app/sponsor/drivers")

            return self.get_response(request)

        admin = request.user
        if (
            not admin.is_authenticated
            or not admin.is_active
            or admin.user_type not in (UserType.ADMIN, UserType.SPONSOR)
        ):
            request.session.pop("admin_view_as_target_id", None)
            return JsonResponse({"error": "Admin session is invalid."}, status=403)

        target = User.objects.filter(
            id=target_id,
            is_active=True,
            user_type__in=[UserType.DRIVER, UserType.SPONSOR],
        ).first()

        if target is None:
            request.session.pop("admin_view_as_target_id", None)
            return JsonResponse({"error": "Selected account is unavailable."}, status=403)

        if admin.user_type == UserType.SPONSOR:
            organization_id = sponsor_view_as_organization(admin, target)

            if organization_id is None:
                request.session.pop("admin_view_as_target_id", None)
                return JsonResponse(
                    {"error": "Driver is not in your organization."},
                    status=403
                )

            request.view_as_organization_id = organization_id

        request.view_as_admin = admin
        request.view_as_target = target

        path = request.path_info
        method = request.method
        stop_path = f"/api/{admin.user_type}/view-as/stop/"

        # Returning to Admin must run with the actual authenticated Admin user.
        if path == stop_path:
            if method != "POST":
                return JsonResponse({"error": "POST required."}, status=405)
            return self.get_response(request)

        # An acting Driver/Sponsor must never enter Admin-only endpoints.
        if path.startswith("/api/admin/"):
            return JsonResponse({"error": "Return to Admin first."}, status=403)

        # Allow viewing current session details and fetching the CSRF cookie,
        # but do not allow login/logout or account credential/profile changes.
        if path.startswith("/api/auth/") and path not in (
            "/api/auth/me/",
            "/api/auth/csrf/",
            "/api/auth/profile/",
        ):
            return JsonResponse({"error": "Authentication changes are blocked."}, status=403)

        # Do not mix the older server-rendered View-As mechanism into this one.
        if path.startswith(("/sponsor/setdriverview/", "/sponsor/removeview/")):
            return JsonResponse({"error": "Legacy View-As is unavailable."}, status=403)

        allowed_actions = [
            r"/api/auth/profile/",
            r"/api/notifications/\d+/read/",
            r"/api/notifications/preferences/update/",
        ]

        if target.user_type == UserType.DRIVER:
            allowed_actions += [
                r"/api/applications/submit/",
                r"/api/catalog/cart/add/",
                r"/api/catalog/cart/remove/\d+/",
                r"/api/catalog/cart/checkout/",
            ]
            allowed_actions.append(
                r"/api/catalog/orders/\d+/(?:cancel|update)/"
            )
        elif target.user_type == UserType.SPONSOR:
            allowed_actions += [
                r"/api/applications/\d+/review/",
                r"/api/drivers/\d+/points/change/",
                r"/api/catalog/ebay/add/",
                r"/api/catalog/products/\d+/approve/",
                r"/api/catalog/products/\d+/remove/",
                r"/api/sponsor/organization/",
                r"/api/sponsor/users/\d+/edit/",
                r"/api/sponsor/drivers/\d+/drop/",
                r"/api/users/bulk-import/",
                r"/api/users/\d+/setup/resend/",
            ]

        if admin.user_type == UserType.SPONSOR:
            allowed_actions = [
                r"/api/auth/profile/",
                r"/api/notifications/\d+/read/",
                r"/api/catalog/cart/add/",
                r"/api/catalog/cart/remove/\d+/",
                r"/api/catalog/cart/checkout/",
                r"/api/catalog/orders/\d+/(?:cancel|update)/",
            ]

            if method in ("GET", "HEAD", "OPTIONS"):
                allowed_reads = {
                    "/api/auth/me/",
                    "/api/auth/csrf/",
                    "/api/catalog/products/",
                    "/api/catalog/points/",
                    "/api/catalog/cart/",
                    "/api/catalog/orders/",
                    "/api/points/mine/",
                    "/api/points/history/",
                    "/api/auth/profile/",
                    "/api/about/",
                    "/api/notifications/",
                    "/api/notifications/preferences/",
                    "/api/organizations/",
                    "/api/applications/mine/",
                }

                if path not in allowed_reads:
                    if path == "/app" or path.startswith(("/app/", "/static/")):
                        return self.get_response(request)

                    return JsonResponse(
                        {"error": "Return to Sponsor to access this page."},
                        status=403
                    )

        is_write = method not in ("GET", "HEAD", "OPTIONS")

        if is_write and not (
            method == "POST" and any(re.fullmatch(pattern, path) for pattern in allowed_actions)
        ):
            return JsonResponse({
                "error": "This action is not permitted during Admin View-As."
            }, status=403)

        request.user = target
        token = view_as_context.set((admin, target))

        try:
            response = self.get_response(request)
            if is_write and response.status_code < 400:
                record_event(
                    action=f"{admin.user_type}.view_as_action",
                    actor=admin,
                    record_type="user",
                    record_id=target.id,
                    description=(
                        f"{admin.user_type.title()} {admin.username} performed {method} {path} "
                        f"as {target.username}."
                    ),
                )
            return response
        finally:
            view_as_context.reset(token)
