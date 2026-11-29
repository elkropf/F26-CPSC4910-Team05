from django.contrib.auth.views import PasswordResetConfirmView
from django.core.validators import validate_email
from django.core.management import call_command
from django.views.decorators.http import require_http_methods
import json

from django.contrib.auth import authenticate, login as auth_login, logout as auth_logout, update_session_auth_hash
from django.contrib.auth.hashers import make_password
from django.contrib.auth.password_validation import validate_password
from django.db import transaction
from django.http import Http404, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.template import loader
from django.urls import reverse
from django.views.decorators.csrf import csrf_protect, ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST

from .models import (Application, ApplicationStatus, BulkImportJob, Driver, DriverOrganization, Organization, Points, User, UserType, Sponsor, pointLog,)
from django.utils import timezone
from datetime import date, datetime, time, timedelta
from django.http import StreamingHttpResponse
from .bulk_import import (
    process_import_file,
    apply_weekly_points,
    weekly_reward_reason,
    ImportRowError
)
from django.db.models import Q
from .account_setup import send_account_setup_email
from django.http import FileResponse
from .audit import record_event
from django.core.paginator import Paginator
from .audit import can_view_audit_log, filter_audit_logs, csv_text
from django.core.exceptions import PermissionDenied, ValidationError
import csv
from .notifications import create_notification
from .models import notification
from .mfa import send_mfa_code
from .models import MfaChallenge
from django.contrib.auth.hashers import check_password

#Read JSON / form data from a request
def _request_data(request):
    """Read a JSON object or ordinary Django form data."""
    if request.content_type == "application/json":
        try:
            data = json.loads(request.body or "{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            return None

        if not isinstance(data, dict):
            return None

        return data

    return request.POST

#format user info for api
def _user_data(user):
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "user_type": user.user_type,
    }

# JSON authentication endpoints for the React frontend.

#set csrf cookie for React frontend
@require_GET
@ensure_csrf_cookie

#set csrf cookie for React frontend
def api_csrf(request):
    return JsonResponse({"detail": "CSRF cookie set."})

#register a new driver account
@require_POST
def api_register(request):
    data = _request_data(request)
    if data is None:
        return JsonResponse({"error": "Invalid JSON."}, status=400)

    username = str(data.get("username", "")).strip()
    password = str(data.get("password", ""))
    email = str(data.get("email", "")).strip()
    user_type = str(data.get("user_type", "")).strip()

    if not username or not password:
        return JsonResponse(
            {"error": "Username and password are required."},
            status=400,
        )

    if User.objects.filter(username__iexact=username).exists():
        return JsonResponse({"error": "Username already exists."}, status=409)

    try:
        validate_password(password)
    except ValidationError as error:
        return JsonResponse({"error": error.messages}, status=400)

    with transaction.atomic():
        user = User.objects.create_user(
            username=username,
            email=email,
            password=password,
            user_type=UserType.SPONSOR if user_type == "Sponsor" else UserType.DRIVER,
        )
        if user_type == "Sponsor":
            org = Organization.objects.get(organization_name="Test Organization")
            Sponsor.objects.create(user=user, organization=org)
        else:
            Driver.objects.create(user=user)
        record_event(
            action="user.registered",
            actor=user,
            record_type="user",
            record_id=user.id,
            description=f"New {user_type} account created with username '{username}'."
        )

    auth_login(request, user)
    return JsonResponse({"user": _user_data(user)}, status=201)

#authenticate and start new user sesssio
@require_POST
def api_login(request):
    data = _request_data(request)
    if data is None:
        return JsonResponse({"error": "Invalid JSON."}, status=400)

    username = str(data.get("username", "")).strip()
    password = str(data.get("password", ""))

    if not username or not password:
        return JsonResponse(
            {"error": "Username and password are required."},
            status=400,
        )

    user = authenticate(request, username=username, password=password)
    if user is None:
        record_event(
            action="user.login_failed",
            actor=None,
            record_type="user",
            record_id=None,
            description=f"Failed login attempt for username '{username}'."
        )
        return JsonResponse(
            {"error": "Invalid username or password."},
            status=401,
        )

    if not user.is_active:
        return JsonResponse({"error": "This account is inactive."}, status=403)

    if not user.email:
        return JsonResponse(
            {"error": "This account has no email address for sign-in verification."},
            status=400,
        )

    request.session.pop("mfa_challenge_id", None)
    challenge = send_mfa_code(user)
    request.session["mfa_challenge_id"] = challenge.id
    request.session["mfa_backend"] = user.backend

    return JsonResponse({"mfa_required": True}, status=202)

#verify MFA code and complete login
@require_POST
def api_verify_mfa(request):
    is_form = request.content_type == "application/x-www-form-urlencoded"

    def verification_error(message):
        if is_form:
            return render(
                request,
                "mfa_verify.html",
                {"error_message": message},
                status=400,
            )
        return JsonResponse({"error": message}, status=400)

    challenge_id = request.session.get("mfa_challenge_id")
    backend = request.session.get("mfa_backend")
    if not challenge_id or not backend:
        return verification_error("Start by signing in again.")

    data = _request_data(request)
    code = data.get("code") if data is not None else None
    if (
        not isinstance(code, str)
        or len(code) != 6
        or not code.isascii()
        or not code.isdigit()
    ):
        return verification_error("Enter a six-digit code.")

    with transaction.atomic():
        challenge = MfaChallenge.objects.select_for_update().filter(
            id=challenge_id,
        ).first()

        if (
            challenge is None
            or challenge.used_at is not None
            or challenge.expires_at <= timezone.now()
            or challenge.failed_attempts >= 5
            or not challenge.user.is_active
        ):
            return verification_error("Start by signing in again.")

        if not check_password(code, challenge.code_hash):
            challenge.failed_attempts += 1
            challenge.save(update_fields=["failed_attempts"])
            return verification_error("Incorrect code.")

        challenge.used_at = timezone.now()
        challenge.save(update_fields=["used_at"])
        user = challenge.user

    request.session.pop("mfa_challenge_id", None)
    request.session.pop("mfa_backend", None)
    auth_login(request, user, backend=backend)

    record_event(
        action="user.logged_in",
        actor=user,
        record_type="user",
        record_id=user.id,
        description=f"User '{user.username}' logged in.",
    )

    if is_form:
        homepage = {
            UserType.DRIVER: "accounts:driver_homepage",
            UserType.SPONSOR: "accounts:sponsor_homepage",
            UserType.ADMIN: "accounts:admin_homepage",
        }.get(user.user_type, "accounts:login_page")
        return HttpResponseRedirect(reverse(homepage))

    return JsonResponse({"user": _user_data(user)})

#end current user session
@require_POST
def api_logout(request):
    actor = request.user if request.user.is_authenticated else None

    if actor is not None:
        record_event(
            action="user.logged_out",
            actor=actor,
            record_type="user",
            record_id=actor.id,
            description=f"User '{actor.username}' logged out."
        )

    auth_logout(request)

    return JsonResponse({
        "detail": "Logged out successfully."
    })

#return currentuser signed in info

@require_GET
def api_current_user(request):
    if not request.user.is_authenticated:
        return JsonResponse({
            "authenticated": False
        }, status=401)

    admin = getattr(request, "view_as_admin", None)

    return JsonResponse({
        "authenticated": True,
        "user": _user_data(request.user),
        "impersonating": admin is not None,
        "admin_user": _user_data(admin) if admin else None
    })


@csrf_protect
@require_http_methods(["GET", "POST"])
def api_profile(request):
    if not request.user.is_authenticated:
        return JsonResponse(
            {"error": "Please log in."},
            status=401
        )

    user = request.user

    if request.method == "POST":
        data = _request_data(request)

        if data is None:
            return JsonResponse(
                {"error": "Invalid data."},
                status=400
            )

        if data.get("action") == "change_password":
            from django.contrib.auth.forms import PasswordChangeForm

            if getattr(request, "view_as_admin", None) is not None:
                return JsonResponse(
                    {"error": "Password changes are blocked during View-As."},
                    status=403
                )

            form = PasswordChangeForm(user, data)

            if not form.is_valid():
                errors = [
                    str(error)
                    for messages in form.errors.values()
                    for error in messages
                ]

                return JsonResponse(
                    {"error": " ".join(errors)},
                    status=400
                )

            with transaction.atomic():
                user = form.save()

                organization = None

                if user.user_type == UserType.SPONSOR:
                    sponsor = Sponsor.objects.filter(user=user).first()
                    if sponsor:
                        organization = sponsor.organization

                elif user.user_type == UserType.DRIVER:
                    membership = DriverOrganization.objects.filter(
                        driver__user=user
                    ).first()
                    if membership:
                        organization = membership.organization

                record_event(
                    action="user.password_changed",
                    actor=user,
                    organization=organization,
                    record_type="user",
                    record_id=user.id,
                    description="User changed their password."
                )

            update_session_auth_hash(request, user)

            return JsonResponse({
                "message": "Password changed successfully."
            })

        first_name = str(data.get("first_name", user.first_name)).strip()
        last_name = str(data.get("last_name", user.last_name)).strip()
        email = str(data.get("email", user.email)).strip()

        if getattr(request, "view_as_admin", None) is not None:
            if email != user.email:
                return JsonResponse(
                    {"error": "Email changes are blocked during View-As."},
                    status=403
                )

        if len(first_name) > 150 or len(last_name) > 150:
            return JsonResponse(
                {"error": "Name is too long."},
                status=400
            )

        if len(email) > 254:
            return JsonResponse(
                {"error": "Email is too long."},
                status=400
            )

        if email:
            try:
                validate_email(email)
            except ValidationError:
                return JsonResponse(
                    {"error": "Enter a valid email."},
                    status=400
                )

        user.first_name = first_name
        user.last_name = last_name
        user.email = email

        user.save(update_fields=[
            "first_name", "last_name", "email"
        ])

    return JsonResponse({
        "username": user.username,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "email": user.email,
        "can_change_password": not bool(
            getattr(request, "view_as_admin", None)
        )
    })


#list active sponsor organizations
@require_GET
def api_organizations(request):
    organizations = Organization.objects.filter(
        is_active=True
    ).order_by("organization_name")

    organization_list = []

    for organization in organizations:
        organization_list.append({
            "id": organization.id,
            "name": organization.organization_name,
            "description": organization.organization_description,
        })

    return JsonResponse({
        "organizations": organization_list
    })

#submit driver applicationto an org
@require_POST
def api_submit_application(request):
    if not request.user.is_authenticated:
        return JsonResponse({
            "error": "You must be logged in to apply."
        }, status=401)

    if request.user.user_type != UserType.DRIVER:
        return JsonResponse({
            "error": "Only drivers can submit applications."
        }, status=403)

    try:
        driver = request.user.driver
    except Driver.DoesNotExist:
        return JsonResponse({
            "error": "Driver profile not found."
        }, status=404)

    data = _request_data(request)

    if data is None:
        return JsonResponse({
            "error": "Invalid JSON."
        }, status=400)

    try:
        organization_id = int(data.get("organization_id"))
    except (TypeError, ValueError):
        return JsonResponse({
            "error": "A valid organization ID is required."
        }, status=400)

    try:
        organization = Organization.objects.get(
            id=organization_id,
            is_active=True
        )
    except Organization.DoesNotExist:
        return JsonResponse({
            "error": "Organization not found."
        }, status=404)
    if Application.objects.filter(
        driver=driver,
        organization=organization
    ).exists():
        return JsonResponse({
            "error": "You already applied to this organization."
        }, status=409)

    application = Application.objects.create(
        driver=driver,
        organization=organization,
        application_message=data.get("message", "")
    )
    record_event(
        action="application.submitted",
        actor=request.user,
        organization=organization,
        record_type="application",
        record_id=application.id,
        description=f"Driver {driver.id} ({driver.user.username}) submitted an application to organization {organization.id} ({organization.organization_name})."
    )

    return JsonResponse({
        "application": {
            "id": application.id,
            "organization": organization.organization_name,
            "status": application.application_status,
            "message": application.application_message,
        }
    }, status=201)

#list driver applications submitted by current user
@require_GET
def api_my_applications(request):
    if not request.user.is_authenticated:
        return JsonResponse({
            "error": "You must be logged in."
        }, status=401)

    if request.user.user_type != UserType.DRIVER:
        return JsonResponse({
            "error": "Only drivers can view this application list."
        }, status=403)

    try:
        driver = request.user.driver
    except Driver.DoesNotExist:
        return JsonResponse({
            "error": "Driver profile not found."
        }, status=404)

    applications = Application.objects.filter(
        driver=driver
    ).select_related("organization").order_by("-submission_date")

    view_org = getattr(request, "view_as_organization_id", None)

    if view_org is not None:
        applications = applications.filter(organization_id=view_org)

    application_list = []

    for application in applications:
        application_list.append({
            "id": application.id,
             "organization_id": application.organization_id,
            "organization": (
                application.organization.organization_name
                if application.organization_id is not None
                else None
            ),
            "status": application.application_status,
            "message": application.application_message,
            "submitted_at": application.submission_date,
            "reviewed_at": application.review_date,
        })

    return JsonResponse({
        "applications": application_list
    })

#list pending applications for the sponsor's organization
@require_GET
def api_sponsor_applications(request):
    if not request.user.is_authenticated:
        return JsonResponse({
            "error": "You must be logged in."
        }, status=401)

    if request.user.user_type != UserType.SPONSOR:
        return JsonResponse({
            "error": "Only sponsors can view pending applications."
        }, status=403)

    try:
        sponsor = request.user.sponsor
    except Sponsor.DoesNotExist:
        return JsonResponse({
            "error": "Sponsor profile not found."
        }, status=404)

    if sponsor.organization is None:
        return JsonResponse({
            "error": "Sponsor is not connected to an organization."
        }, status=400)

    applications = Application.objects.filter(
        organization=sponsor.organization,
        application_status=ApplicationStatus.PENDING
    ).select_related("driver__user").order_by("submission_date")

    application_list = []

    for application in applications:
        application_list.append({
            "id": application.id,
            "driver_id": application.driver.id,
            "username": application.driver.user.username,
            "message": application.application_message,
            "status": application.application_status,
            "submitted_at": application.submission_date,
        })

    return JsonResponse({
        "applications": application_list
    })

#approve / rehject and application and add approved membership
@require_POST
def api_review_application(request, application_id):
    if not request.user.is_authenticated:
        return JsonResponse({
            "error": "You must be logged in."
        }, status=401)

    if request.user.user_type != UserType.SPONSOR:
        return JsonResponse({
            "error": "Only sponsors can review applications."
        }, status=403)

    try:
        sponsor = request.user.sponsor
    except Sponsor.DoesNotExist:
        return JsonResponse({
            "error": "Sponsor profile not found."
        }, status=404)

    if sponsor.organization is None:
        return JsonResponse({
            "error": "Sponsor is not connected to an organization."
        }, status=400)

    data = _request_data(request)

    if data is None:
        return JsonResponse({
            "error": "Invalid JSON."
        }, status=400)

    new_status = str(data.get("status", "")).lower()
    rejection_reason = str(data.get("rejection_reason", "")).strip()

    if new_status not in [
        ApplicationStatus.APPROVED,
        ApplicationStatus.REJECTED
    ]:
        return JsonResponse({
            "error": "Status must be approved or rejected."
        }, status=400)

    if (
        new_status == ApplicationStatus.REJECTED
        and not rejection_reason
    ):
        return JsonResponse({
            "error": "A rejection reason is required."
        }, status=400)

    with transaction.atomic():
        try:
            application = Application.objects.select_for_update().get(
                id=application_id,
                organization=sponsor.organization,
            )
        except Application.DoesNotExist:
            return JsonResponse({
                "error": "Application not found."
            }, status=404)

        if application.application_status != ApplicationStatus.PENDING:
            return JsonResponse({
                "error": "This application has already been reviewed."
            }, status=409)

        if new_status == ApplicationStatus.APPROVED:
            driver = Driver.objects.select_for_update().get(
                id=application.driver_id
            )
            if DriverOrganization.objects.filter(
                driver=driver
            ).exclude(
                organization_id=application.organization_id
            ).exists():
                return JsonResponse({
                    "error": "Driver already belongs to another sponsor."
                }, status=409)
            DriverOrganization.objects.get_or_create(
                driver=driver,
                organization_id=application.organization_id,
            )

        application.application_status = new_status
        application.review_date = timezone.now()
        application.rejection_reason = (
            rejection_reason
            if new_status == ApplicationStatus.REJECTED
            else ""
        )
        application.save(update_fields=[
            "application_status",
            "review_date",
            "rejection_reason",
        ])
        record_event(
            action="application.status_changed",
            actor=request.user,
            organization=sponsor.organization,
            record_type="application",
            record_id=application.id,
            description=f"Application status changed to {new_status} for application {application.id}."
        )
        organization_name = application.organization.organization_name
        message = f"Your application to " f"{organization_name} " f"was {new_status}."

        if new_status == ApplicationStatus.REJECTED:
            message += f" Reason {rejection_reason}"

        create_notification(
            user=application.driver.user,
            notification_type="application",
            organization=application.organization,
            message=message,
        )

    return JsonResponse({
        "application": {
            "id": application.id,
            "status": application.application_status,
            "rejection_reason": application.rejection_reason,
            "reviewed_at": application.review_date,
        }
    })

#adjust drivers organization sepcific points and log change
@require_POST
def api_change_points(request, driver_id):
    if not request.user.is_authenticated:
        return JsonResponse({"error": "You must be logged in."}, status=401)

    if request.user.user_type != UserType.SPONSOR:
        return JsonResponse(
            {"error": "Only sponsors can change points."},
            status=403,
        )

    try:
        sponsor = request.user.sponsor
    except Sponsor.DoesNotExist:
        return JsonResponse(
            {"error": "Sponsor profile not found."},
            status=404,
        )

    if sponsor.organization is None:
        return JsonResponse(
            {"error": "Sponsor is not connected to an organization."},
            status=400,
        )

    data = _request_data(request)
    if data is None or not hasattr(data, "get"):
        return JsonResponse({"error": "Invalid request data."}, status=400)

    raw_points = data.get("points_changed")
    try:
        if isinstance(raw_points, bool) or not isinstance(raw_points, (int, str)):
            raise ValueError
        points_changed = int(raw_points)
    except (TypeError, ValueError):
        return JsonResponse(
            {"error": "Points changed must be a whole number."},
            status=400,
        )

    if not -2147483648 <= points_changed <= 2147483647:
        return JsonResponse(
            {"error": "Point adjustment is outside the allowed range."},
            status=400,
        )

    weekly = data.get("weekly_reward", False)

    if not isinstance(weekly, bool):
        return JsonResponse(
            {"error": "Invalid weekly reward option."},
            status=400
        )

    reason = (
        weekly_reward_reason()
        if weekly else data.get("reason", "")
    )
    if not isinstance(reason, str):
        return JsonResponse({"error": "Reason must be text."}, status=400)
    reason = reason.strip()

    if points_changed == 0:
        return JsonResponse(
            {"error": "Points changed cannot be zero."},
            status=400,
        )

    if not reason:
        return JsonResponse(
            {"error": "A reason is required."},
            status=400,
        )

    with transaction.atomic():
        try:
            driver = Driver.objects.select_for_update().get(
                id=driver_id,
                memberships__organization_id=sponsor.organization_id,
            )
        except Driver.DoesNotExist:
            return JsonResponse(
                {"error": "Driver not found in your organization."},
                status=404,
            )

        if weekly:
            if not request.user.is_active:
                return JsonResponse(
                    {"error": "Account is inactive."},
                    status=403
                )

            try:
                awarded = apply_weekly_points(
                    driver,
                    sponsor.organization,
                    points_changed,
                    reason,
                    getattr(request, "view_as_admin", None)
                    or request.user
                )
            except ImportRowError as exc:
                return JsonResponse(
                    {"error": str(exc)},
                    status=400
                )

            if not awarded:
                return JsonResponse(
                    {"error": "Driver already received this week's reward."},
                    status=409
                )

            balance = Points.objects.get(
                driver=driver,
                organization=sponsor.organization
            )

            return JsonResponse({
                "message": "Weekly performance reward awarded.",
                "driver_id": driver.id,
                "points_balance": balance.points_balance,
                "points_changed": points_changed,
                "reason": reason
            })

        balance, _ = Points.objects.select_for_update().get_or_create(
            driver=driver,
            organization=sponsor.organization,
        )

        new_balance = balance.points_balance + points_changed

        if new_balance < 0 or new_balance > 4294967295:
            return JsonResponse(
                {"error": "The resulting balance is outside the allowed range."},
                status=400,
            )

        balance.points_balance = new_balance
        balance.save()

        log = pointLog.objects.create(
            driver=driver,
            organization=sponsor.organization,
            changed_by_user=getattr(request, "view_as_admin", None) or request.user,
            points_changed=points_changed,
            action=reason,
        )
        record_event(
            action="points.adjusted",
            actor=request.user,
            organization=sponsor.organization,
            record_type="pointLog",
            record_id=log.id,
            description=f"Points changed by {points_changed} for driver {driver.id} ({driver.user.username}) in organization {sponsor.organization_id}. Reason: {reason}",
        )
        create_notification(
            user=driver.user,
            notification_type="points",
            organization=sponsor.organization,
            message=(
                f"{sponsor.organization.organization_name} changed"
                f"your points by {points_changed}. "
                f"Reason: {reason}. "
                f"New balance: {new_balance}. "
            )
        )


    return JsonResponse({
        "driver_id": driver.id,
        "points_balance": balance.points_balance,
        "points_changed": points_changed,
        "reason": log.action,
        "timestamp": log.timestamp,
    })

#return signed in drivers points balance
@require_GET
def api_my_points(request):
    if not request.user.is_authenticated:
        return JsonResponse(
            {"error": "You must be logged in."},
            status=401,
        )

    if request.user.user_type != UserType.DRIVER:
        return JsonResponse(
            {"error": "Only drivers can view their points here."},
            status=403,
        )

    try:
        driver = request.user.driver
    except Driver.DoesNotExist:
        return JsonResponse(
            {"error": "Driver profile not found."},
            status=404,
        )

    memberships = DriverOrganization.objects.filter(
        driver=driver,
    ).select_related("organization").order_by(
        "organization__organization_name", "organization_id"
    )

    balances = {
        balance.organization_id: balance
        for balance in Points.objects.filter(driver=driver)
    }

    organizations = []

    for membership in memberships:
        organization = membership.organization
        balance = balances.get(organization.id)

        organizations.append({
            "organization_id": organization.id,
            "organization": organization.organization_name,
            "points_balance": balance.points_balance if balance else 0,
            "last_updated": balance.last_updated if balance else None,
        })

    return JsonResponse({"organizations": organizations})

#drivers point change history
@require_GET
def api_my_point_history(request):
    if not request.user.is_authenticated:
        return JsonResponse(
            {"error": "You must be logged in."},
            status=401,
        )

    if request.user.user_type != UserType.DRIVER:
        return JsonResponse(
            {"error": "Only drivers can view their point history here."},
            status=403,
        )

    try:
        driver = request.user.driver
    except Driver.DoesNotExist:
        return JsonResponse(
            {"error": "Driver profile not found."},
            status=404,
        )

    logs = pointLog.objects.filter(
        driver=driver,
    ).select_related(
        "organization",
        "changed_by_user",
    ).order_by("-timestamp", "-id")

    view_org = getattr(request, "view_as_organization_id", None)

    if view_org is not None:
        logs = logs.filter(organization_id=view_org)

    organization_id = request.GET.get("organization_id")

    if organization_id is not None:
        try:
            organization_id = int(organization_id)
            if organization_id <= 0:
                raise ValueError
        except (TypeError, ValueError):
            return JsonResponse(
                {"error": "Organization ID must be a positive whole number."},
                status=400,
            )

        logs = logs.filter(organization_id=organization_id)

    history = [
        {
            "id": log.id,
            "organization_id": log.organization_id,
            "organization": log.organization.organization_name,
            "points_changed": log.points_changed,
            "reason": log.action,
            "changed_by": (
                log.changed_by_user.username
                if log.changed_by_user_id is not None
                else None
            ),
            "timestamp": log.timestamp,
        }
        for log in logs
    ]

    return JsonResponse({"history": history})

#report driver balance and history for sponsor's organization
@require_GET
def api_sponsor_point_tracking(request):
    if not request.user.is_authenticated:
        return JsonResponse(
            {"error": "You must be logged in."},
            status=401,
        )

    if request.user.user_type != UserType.SPONSOR:
        return JsonResponse(
            {"error": "Only sponsors can view this report."},
            status=403,
        )

    try:
        sponsor = request.user.sponsor
    except Sponsor.DoesNotExist:
        return JsonResponse(
            {"error": "Sponsor profile not found."},
            status=404,
        )

    if sponsor.organization_id is None:
        return JsonResponse(
            {"error": "Sponsor is not connected to an organization."},
            status=400,
        )

    drivers = Driver.objects.filter(
        memberships__organization_id=sponsor.organization_id,
    ).select_related("user").order_by("user__username")

    balances = dict(
        Points.objects.filter(
            organization_id=sponsor.organization_id,
        ).values_list("driver_id", "points_balance")
    )

    logs = pointLog.objects.filter(
        organization_id=sponsor.organization_id,
        driver__memberships__organization_id=sponsor.organization_id,
    ).select_related("changed_by_user").order_by("-timestamp", "-id")

    driver_id = request.GET.get("driver_id")
    start_date = request.GET.get("start_date")
    end_date = request.GET.get("end_date")

    if driver_id is not None:
        try:
            driver_id = int(driver_id)
            if driver_id <= 0:
                raise ValueError
        except (TypeError, ValueError):
            return JsonResponse(
                {"error": "Driver ID must be a positive whole number."},
                status=400,
            )

        drivers = drivers.filter(id=driver_id)

        if not drivers.exists():
            return JsonResponse(
                {"error": "Driver not found in your organization."},
                status=404,
            )

        logs = logs.filter(driver_id=driver_id)

    try:
        start = date.fromisoformat(start_date) if start_date else None
        end = date.fromisoformat(end_date) if end_date else None
    except ValueError:
        return JsonResponse(
            {"error": "Dates must use YYYY-MM-DD format."},
            status=400,
        )

    if start and end and start > end:
        return JsonResponse(
            {"error": "Start date must be on or before end date."},
            status=400,
        )

    current_timezone = timezone.get_current_timezone()

    if start:
        start_time = timezone.make_aware(
            datetime.combine(start, time.min),
            current_timezone,
        )
        logs = logs.filter(timestamp__gte=start_time)

    if end:
        try:
            next_day = end + timedelta(days=1)
        except OverflowError:
            return JsonResponse(
                {"error": "End date is outside the supported range."},
                status=400,
            )

        end_time = timezone.make_aware(
            datetime.combine(next_day, time.min),
            current_timezone,
        )
        logs = logs.filter(timestamp__lt=end_time)

    history_by_driver = {}

    for log in logs:
        history_by_driver.setdefault(log.driver_id, []).append({
            "id": log.id,
            "points_changed": log.points_changed,
            "reason": log.action,
            "changed_by": (
                log.changed_by_user.username
                if log.changed_by_user_id is not None
                else None
            ),
            "timestamp": log.timestamp,
        })

    return JsonResponse({
        "organization_id": sponsor.organization_id,
        "drivers": [
            {
                "driver_id": driver.id,
                "user_id": driver.user_id,
                "first_name": driver.user.first_name,
                "last_name": driver.user.last_name,
                "username": driver.user.username,
                "name": driver.user.get_full_name() or driver.user.username,
                "points_balance": balances.get(driver.id, 0),
                "history": history_by_driver.get(driver.id, []),
            }
            for driver in drivers
        ],
    })

#upload bulk-import file and stream line-numbered results
@require_POST
def api_bulk_import(request):
    if not request.user.is_authenticated:
        return JsonResponse(
            {"error": "You must be logged in."},
            status=401,
        )

    if request.user.user_type not in (
        UserType.SPONSOR,
        UserType.ADMIN,
    ):
        return JsonResponse(
            {"error": "Only sponsors and admins can import users."},
            status=403,
        )

    if request.user.user_type == UserType.SPONSOR:
        try:
            sponsor = request.user.sponsor
        except Sponsor.DoesNotExist:
            return JsonResponse(
                {"error": "Sponsor profile not found."},
                status=404,
            )

        if sponsor.organization_id is None:
            return JsonResponse(
                {"error": "Sponsor has no organization."},
                status=400,
            )

        if not sponsor.organization.is_active:
            return JsonResponse(
                {"error": "Your organization is inactive."},
                status=403,
            )

    uploaded_file = request.FILES.get("file")

    if uploaded_file is None:
        return JsonResponse(
            {"error": "Upload a file using the field named 'file'."},
            status=400,
        )

    if uploaded_file.size == 0:
        return JsonResponse(
            {"error": "The uploaded file is empty."},
            status=400,
        )

    job = BulkImportJob(
        uploaded_by=request.user,
        organization=(sponsor.organization
                    if request.user.user_type == UserType.SPONSOR
                    else None
                    ),
    )

    try:
        job.source_file.save(
            uploaded_file.name,
            uploaded_file,
            save=False,
        )
        job.save()

        record_event(
            action="bulk_import.submitted",
            actor=request.user,
            organization=job.organization,
            record_type="bulk_import_job",
            record_id=job.id,
            description=f"Bulk import job {job.id} submitted by user {request.user.id} ({request.user.username})."
        )

    except Exception:
        #remove the stored file if creating its job failed.
        if job.source_file.name:
            job.source_file.delete(save=False)
        raise

    # Process the new job using the existing import command.
    # This happens during the upload request (suitable for small files).
    try:
        call_command("process_bulk_import", job.id)
    except Exception:
        job.refresh_from_db()
        return JsonResponse({
            "job_id": job.id,
            "status": job.status,
            "error": "Processing could not finish. Check the Django server logs.",
        }, status=500)

    job.refresh_from_db()
    response = JsonResponse(
        {
            "job_id": job.id,
            "status": job.status,
            "processed_rows": job.processed_rows,
            "successful_rows": job.successful_rows,
            "failed_rows": job.failed_rows,
            "results_available": bool(job.result_file.name),
            "error": job.error_message,
            "detail": "File uploaded and processing finished.",
        },
    )
    response["Cache-Control"] = "no-store"
    return response

#resend setup instructions
@require_POST
def api_resend_account_setup(request, user_id):
    if not request.user.is_authenticated:
        return JsonResponse({"error": "You must be logged in."}, status=401)

    if request.user.user_type not in (UserType.ADMIN, UserType.SPONSOR):
        return JsonResponse({"error": "Access denied."}, status=403)

    users = User.objects.filter(
        id=user_id,
        is_active=True,
        user_type__in=[UserType.DRIVER, UserType.SPONSOR],
    )

    if request.user.user_type == UserType.SPONSOR:
        try:
            organization_id = request.user.sponsor.organization_id
        except Sponsor.DoesNotExist:
            return JsonResponse({"error": "Sponsor profile not found."}, status=404)

        if organization_id is None:
            return JsonResponse({"error": "Sponsor has no organization."}, status=400)

        users = users.filter(
            Q(driver__memberships__organization_id=organization_id)
            | Q(sponsor__organization_id=organization_id)
        )

    user = users.distinct().first()

    if user is None:
        return JsonResponse({"error": "Account not found."}, status=404)

    if user.has_usable_password():
        return JsonResponse(
            {"error": "Account setup is complete. Use password reset instead."},
            status=409,
        )

    if not user.email:
        return JsonResponse({"error": "Account has no email address."}, status=400)

    try:
        send_account_setup_email(user, request.build_absolute_uri("/"))
    except Exception:
        return JsonResponse(
            {"error": "Setup email could not be sent. Please try again later."},
            status=503,
        )
    record_event(
        action="user.account_setup_email_sent",
        actor=request.user,
        record_type="user",
        record_id=user.id,
        description=f"Account setup email resent to user {user.id} ({user.username})."
    )
    return JsonResponse({"detail": "Setup email submitted successfully."})

#list users notifications
@require_GET
def api_notifications(request):
    if not request.user.is_authenticated:
        return JsonResponse(
            {"error": "You must be logged in."},
            status=401,
        )

    notifications = notification.objects.filter(user=request.user).select_related("organization")

    view_org = getattr(request, "view_as_organization_id", None)

    if view_org is not None:
        notifications = notifications.filter(organization_id=view_org)

    unread_count = notifications.filter(is_read=False).count()

    paginator = Paginator(notifications, 25)
    page = paginator.get_page(request.GET.get("page",1))

    notification_list = []

    for item in page:
        organization_name = None

        if item.organization is not None:
            organization_name = item.organization.organization_name

        notification_list.append({
            "id": item.id,
            "type": item.notification_type,
            "message": item.message,
            "organization": organization_name,
            "organization_id": item.organization_id,
            "is_read": item.is_read,
            "created_at": item.created_at,
        })

    response = JsonResponse({
        "notifications": notification_list,
        "unread_count": unread_count,
        "page": page.number,
        "total_pages": paginator.num_pages,
    })
    response["Cache-Control"] = "no-store"
    return response

#signed-in user's notification preferences.
@require_GET
def api_notification_preferences(request):
    if not request.user.is_authenticated:
        return JsonResponse(
            {"error": "You must be logged in."},
            status=401,
        )

    return JsonResponse({
        "point_notifications": request.user.point_notifications,
        "order_notifications": request.user.order_notifications,
    })

#update signed-in user's notification preferences.
@require_POST
def api_update_notification_preferences(request):
    if not request.user.is_authenticated:
        return JsonResponse(
            {"error": "You must be logged in."},
            status=401,
        )

    data = _request_data(request)

    if data is None:
        return JsonResponse({"error": "Invalid JSON."}, status=400)

    fields = ["point_notifications", "order_notifications"]
    changes = {}

    for field in fields:
        if field in data:
            if not isinstance(data[field], bool):
                return JsonResponse(
                    {"error": f"{field} must be true or false."},
                    status=400,
                )

            changes[field] = data[field]

    if not changes:
        return JsonResponse(
            {"error": "Provide a point or order notification preference."},
            status=400,
        )

    for field, value in changes.items():
        setattr(request.user, field, value)

    request.user.save(update_fields=list(changes))

    return JsonResponse({
        "point_notifications": request.user.point_notifications,
        "order_notifications": request.user.order_notifications,
    })

@require_POST
def api_notification_read(request, notification_id):
    if not request.user.is_authenticated:
        return JsonResponse({"error": "You must be logged in."}, status=401)

    alerts = notification.objects.filter(
        id=notification_id,
        user=request.user,
    )

    view_org = getattr(request, "view_as_organization_id", None)

    if view_org is not None:
        alerts = alerts.filter(organization_id=view_org)

    alert = alerts.first()

    if alert is None:
        return JsonResponse({"error": "Notification not found."}, status=404)

    alert.is_read = True
    alert.save(update_fields=["is_read"])

    return JsonResponse({"id": alert.id, "is_read": alert.is_read})

# Existing server-rendered pages.

#main page
def main_page(request):
    if request.user.is_authenticated:
        if request.user.user_type == UserType.ADMIN:
            return admin_homepage(request)
        elif request.user.user_type == UserType.SPONSOR:
            return sponsor_homepage(request)
        else:
            return driver_homepage(request)

    template = loader.get_template("main_page.html")
    return HttpResponse(template.render())

#display application form
def app_page(request):
    template = loader.get_template("application.html")
    context = {
        "organization": Organization.objects.order_by("-id"),
    }
    if 'view_user' in request.session:
        context['view_as'] = 2 if request.user.user_type == UserType.SPONSOR else 1

    return HttpResponse(template.render(context, request))

#placeholder legacy application search page
def apply(request):
    raise Http404("Not implemented yet")

#placwehokder for legacy application submision
def app_status(request):
    template = loader.get_template("app_status.html")
    context = {
        "show_search": True,
    }
    if 'view_user' in request.session:
        context['view_as'] = 2 if request.user.user_type == UserType.SPONSOR else 1

    return HttpResponse(template.render(context, request))

#look up for application for driver
@require_GET
def check_status(request):
    if not request.user.is_authenticated:
        return HttpResponseRedirect(reverse("accounts:login_page"))

    driver_impersonate = 'user_type' in request.session and request.session['user_type'] == 'driver'
    if request.user.user_type != UserType.DRIVER and not driver_impersonate:
        return HttpResponse("Only drivers can check application status.", status=403)

    try:
        application_id = int(request.GET.get("app_id", ""))
    except (TypeError, ValueError):
        application_id = None

    if 'view_user' in request.session:
        user_object = Driver.objects.get(pk=request.session['view_user']).user
    else:
        user_object = request.user
    application = Application.objects.filter(
        id=application_id,
        driver__user=user_object,
    ).first()

    context = {
        "show_search": True,
    }
    if 'view_user' in request.session:
        context['view_as'] = 2 if request.user.user_type == UserType.SPONSOR else 1
    if application is None:
        context['error_message'] = "Could not find that application in your account."
        return render(
            request,
            "app_status.html",
            context,
        )

    context['app_number'] = application.id
    context['app_stat'] = application.application_status
    return render(
        request,
        "app_status.html",
        context,
    )

#django login form with csrf protection
def login_page(request):
    return render(request, "login.html")

#process form and redirect by role
@require_POST
def login(request):
    """Legacy template login route; the React frontend should use api_login."""
    username = request.POST.get("user_in", "")
    password = request.POST.get("pass_in", "")
    user = authenticate(request, username=username, password=password)

    if user is None:
        record_event(
                    action="user.login_failed",
                    actor=None,
                    record_type="user",
                    record_id=None,
                    description=f"Failed login attempt for username '{username}'."
                )
        return render(
            request,
            "login.html",
            {"error_message": "Username and password do not match."},
        )

    if not user.is_active or not user.email:
        return render(request, "login.html", {
            "error_message": "This account cannot use email verification.",
        }, status=400)

    request.session.pop("mfa_challenge_id", None)
    request.session.pop("mfa_backend", None)

    challenge = send_mfa_code(user)
    request.session["mfa_challenge_id"] = challenge.id
    request.session["mfa_backend"] = user.backend

    return render(request, "mfa_verify.html")

#display django registration form
def register_page(request):
    return render(request, "register.html")

#process django registration form and create new driver account
@csrf_protect
def register(request):
    """Legacy template registration route; the React frontend should use api_register."""
    username = request.POST.get("user_in", "").strip()
    password = request.POST.get("pass_in", "")
    user_type = request.POST.get("user_type", "")

    if not username or not password or not user_type:
        return render(
            request,
            "register.html",
            {"error_message": "Username and password are required."},
        )

    if User.objects.filter(username__iexact=username).exists():
        return render(
            request,
            "register.html",
            {"error_message": "Username already exists. Are you trying to log in?"},
        )

    try:
        validate_password(password)
    except ValidationError as error:
        return render(
            request,
            "register.html",
            {"error_message": " ".join(error.messages)},
        )

    with transaction.atomic():
        user = User.objects.create_user(
            username=username,
            password=password,
            user_type=UserType.SPONSOR if user_type == "Sponsor" else UserType.DRIVER,
        )
        if user_type == "Sponsor":
            org = Organization.objects.get(organization_name="Test Organization")
            Sponsor.objects.create(user=user, organization=org)
        else:
            Driver.objects.create(user=user)

    auth_login(request, user)
    link = "accounts:sponsor_homepage" if user_type == "Sponsor" else "accounts:driver_homepage"
    return HttpResponseRedirect(reverse(link))

@csrf_protect
@require_POST
def change_password(request):
    return HttpResponseRedirect(
        reverse("accounts:password_change_page")
    )


class AuditedPasswordResetConfirmView(PasswordResetConfirmView):
    def form_valid(self, form):
        with transaction.atomic():
            response = super().form_valid(form)

            record_event(
                action="user.password_reset",
                actor=form.user,
                record_type="user",
                record_id=form.user.id,
                description="Password reset successfully.",
            )

        return response


#display role specific homepage for driver, sponsor, or admin
def _role_homepage(request, required_role, template_name):
    if not request.user.is_authenticated:
        return HttpResponseRedirect(reverse("accounts:login_page"))

    if request.user.user_type != required_role and not 'view_user' in request.session:
        return HttpResponse("You do not have access to this page.", status=403)

    context = { }
    if 'view_user' in request.session:
        user_object = Sponsor.objects.get(pk=request.session['view_user']).user if request.session['user_type'] == 'sponsor' else Driver.objects.get(pk=request.session['view_user']).user
        user_name = user_object.username
        context["view_as"] = 2 if request.user.user_type == UserType.SPONSOR else 1
    else:
        user_name = request.user.username
    context["username"] = user_name

    return render(
        request,
        template_name,
        context,
    )

#display driver homepage
@require_GET
def driver_homepage(request):
    return _role_homepage(
        request, UserType.DRIVER, "driver_home.html"
    )

#displat sponsor homepage
@require_GET
def sponsor_homepage(request):
    return _role_homepage(
        request, UserType.SPONSOR, "sponsor_home.html"
    )

#display admin homepage
@require_GET
def admin_homepage(request):
    return _role_homepage(
        request, UserType.ADMIN, "admin_home.html"
    )

#display sponsor list of drivers
def org_driver_list_page(request):
    if not request.user.is_authenticated:
        return JsonResponse({"error": "You are not logged in."}, status=401)
    if request.user.user_type != UserType.SPONSOR and not 'view_user' in request.session:
        return JsonResponse({"error": "You must be a sponsor to perform this."}, status=403)
    if 'view_user' in request.session:
        sponsor = Sponsor.objects.get(pk=request.session['view_user'])
    else:
        try:
            sponsor = request.user.sponsor
        except Sponsor.DoesNotExist:
            return JsonResponse({
                "error": "Sponsor profile not found."
            }, status=404)

    driver_orgs = DriverOrganization.objects.filter(organization=sponsor.organization)
    drivers = []
    for d in driver_orgs:
        drivers.append(d.driver)
    template = loader.get_template('sponsor_driver_list.html')
    context = {
        'drivers': drivers,
    }
    if 'view_user' in request.session:
        context['view_as'] = 1
    return HttpResponse(template.render(context, request))

def set_driver_view(request, driver):
    if not request.user.is_authenticated:
        return JsonResponse({"error": "You are not logged in."}, status=401)
    if request.user.user_type != UserType.SPONSOR and not 'view_user' in request.session:
        return JsonResponse({"error": "You must be a sponsor to perform this."}, status=403)
    if 'view_user' in request.session:
        sponsor = Sponsor.objects.get(pk=request.session['view_user'])
    else:
        try:
            sponsor = request.user.sponsor
        except Sponsor.DoesNotExist:
            return JsonResponse({
                "error": "Sponsor profile not found."
            }, status=404)

    if 'view_user' in request.session:
        return JsonResponse({"error": "You are already in a view-as state."}, status=403)

    request.session['view_user'] = driver
    request.session['user_type'] = 'driver'
    return HttpResponseRedirect(reverse('accounts:driver_homepage'))

def remove_view_as(request):
    if not request.user.is_authenticated:
        return JsonResponse({"error": "You are not logged in."}, status=401)
    if request.user.user_type != UserType.SPONSOR:
        return JsonResponse({"error": "You must be a sponsor to perform this."}, status=403)
    try:
        sponsor = request.user.sponsor
    except Sponsor.DoesNotExist:
        return JsonResponse({"error": "Sponsor profile not found."}, status=404)

    del request.session['view_user']
    del request.session['user_type']
    return HttpResponseRedirect(reverse('accounts:sponsor_homepage'))

#show import progresse
@require_GET
def api_bulk_import_status(request, job_id):
    if not request.user.is_authenticated:
        return JsonResponse(
            {"error": "You must be logged in."},
            status=401,
        )

    if request.user.user_type not in (
        UserType.SPONSOR,
        UserType.ADMIN,
    ):
        return JsonResponse(
            {"error": "Access denied."},
            status=403,
        )

    job = BulkImportJob.objects.filter(
        id=job_id,
        uploaded_by=request.user,
    ).first()

    if job is None:
        return JsonResponse(
            {"error": "Import job not found."},
            status=404,
        )

    response = JsonResponse({
        "job_id": job.id,
        "status": job.status,
        "processed_rows": job.processed_rows,
        "successful_rows": job.successful_rows,
        "failed_rows": job.failed_rows,
        "error": job.error_message,
        "created_at": job.created_at,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
        "results_available": bool(job.result_file.name),
    })
    response["Cache-Control"] = "no-store"
    return response

#download bulk import results file
@require_GET
def api_bulk_import_results(request, job_id):
    if not request.user.is_authenticated:
        return JsonResponse(
            {"error": "You must be logged in."},
            status=401,
        )

    if request.user.user_type not in (
        UserType.SPONSOR,
        UserType.ADMIN,
    ):
        return JsonResponse(
            {"error": "Access denied."},
            status=403,
        )

    job = BulkImportJob.objects.filter(
        id=job_id,
        uploaded_by=request.user,
    ).first()

    if job is None:
        return JsonResponse(
            {"error": "Import job not found."},
            status=404,
        )

    if job.status not in (
        BulkImportJob.Status.COMPLETED,
        BulkImportJob.Status.FAILED,
    ) or not job.result_file.name:
        return JsonResponse(
            {"error": "Results are not available yet."},
            status=409,
        )

    try:
        result_file = job.result_file.open("rb")
    except FileNotFoundError:
        return JsonResponse(
            {"error": "The results file could not be found."},
            status=404,
        )

    response = FileResponse(
        result_file,
        as_attachment=True,
        filename=f"bulk-import-{job.id}-results.ndjson",
        content_type="application/x-ndjson",
    )
    response["Cache-Control"] = "no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response

#show audit logs wiht filters and pagination
def api_audit_logs(request):
    try:
        logs = can_view_audit_log(request.user)
    except PermissionDenied:
        return JsonResponse({"Error":" You cannot view these logs"}, status=403)

    try:
        logs = filter_audit_logs(logs, request.GET)
    except ValueError:
        return JsonResponse({"Error":" Check user ID and date filters"}, status=400)

    paginator = Paginator(logs, 50)
    page = paginator.get_page(request.GET.get("page", 1))
    log_list = []
    for log in page:
        username = None
        if log.user is not None:
            username = log.user.username

        log_list.append({
            "id": log.id,
            "username": username,
            "actor_role": log.actor_role,
            "action": log.action,
            "organization_id": log.organization_id,
            "record_type": log.record_type,
            "record_id": log.record_id,
            "description": log.description,
            "timestamp": log.timestamp,
        })

    response = JsonResponse({
        "logs": log_list,
        "page": page.number,
        "total_pages": paginator.num_pages,
        "total_logs": paginator.count,
    })
    response["Cache-Control"] = "no-store"
    return response

#download logs matching filters
@require_GET
def api_audit_logs_download(request):
    if not request.user.is_authenticated:
        return JsonResponse({"Error" : "You need to be logged in"}, status=401)
    try:
        logs = can_view_audit_log(request.user)
        logs = filter_audit_logs(logs, request.GET)
    except PermissionDenied:
        return JsonResponse({"error":"Access denied"}, status=403)
    except ValueError:
        return JsonResponse({"error":"Check your filters"}, status=400)

    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="audit-logs.csv"'
    response["Cache-Control"] = "no-store"

    writer = csv.writer(response)
    writer.writerow(["ID", "Username", "Action", "Organization ID", "Record Type", "Record ID", "Description", "Timestamp (UTC)"])

    for log in logs.iterator():
        username = ""
        if log.user is not None:
            username = log.user.username

        writer.writerow([
            log.id,
            csv_text(username),
            csv_text(log.action),
            log.organization_id,
            csv_text(log.record_type),
            log.record_id,
            csv_text(log.description),
            log.timestamp.isoformat(),
        ])
    return response

from django.contrib.auth.views import PasswordResetView as DjangoPasswordResetView


class ReactResetMixin:
    def wants_json(self):
        return "application/json" in self.request.headers.get("Accept", "")

    def form_invalid(self, form):
        if self.wants_json():
            errors = [
                str(error)
                for messages in form.errors.values()
                for error in messages
            ]

            return JsonResponse(
                {"error": " ".join(errors)},
                status=400
            )

        return super().form_invalid(form)

    def form_valid(self, form):
        response = super().form_valid(form)

        if self.wants_json():
            return JsonResponse({"success": True})

        return response


from django import forms
from django.contrib.auth.forms import PasswordResetForm


class UsernamePasswordResetForm(PasswordResetForm):
    email = None

    username = forms.CharField(max_length=150)

    def get_users(self, username):
        users = User.objects.filter(
            username=username,
            is_active=True
        )

        for user in users:
            if user.email and user.has_usable_password():
                yield user

    def save(self, *args, **kwargs):
        self.cleaned_data["email"] = self.cleaned_data["username"]
        return super().save(*args, **kwargs)


class ReactPasswordResetView(ReactResetMixin, DjangoPasswordResetView):
    form_class = UsernamePasswordResetForm

    def get(self, request, *args, **kwargs):
        return HttpResponseRedirect("/app/forgot-password")


class ReactPasswordResetConfirmView(
    ReactResetMixin,
    AuditedPasswordResetConfirmView
):
    def render_to_response(self, context, **response_kwargs):
        valid = bool(context.get("validlink"))

        if self.wants_json():
            if self.request.method == "POST":
                return JsonResponse(
                    {"error": "Invalid or expired reset link."},
                    status=400
                )

            return JsonResponse({"valid": valid})

        if self.request.method == "GET":
            uid = self.kwargs["uidb64"] if valid else "invalid"

            return HttpResponseRedirect(
                f"/app/reset-password/{uid}"
            )

        return super().render_to_response(
            context, **response_kwargs
        )
