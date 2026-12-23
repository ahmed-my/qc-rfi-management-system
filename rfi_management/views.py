from io import BytesIO
import os

from datetime import date, timedelta
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Border, Side, Alignment
from openpyxl.utils import get_column_letter
from django.http import FileResponse, Http404, HttpResponse

from django.contrib import messages
from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import SetPasswordForm, PasswordChangeForm
from django.contrib.auth.models import User
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.db import transaction, IntegrityError

from django.db.models import Count, Max, Q, Sum, OuterRef, Subquery

from .forms import (
    LoginForm,
    QCSetPasswordForm,
    QCUserCreationForm,
    QCUserEditForm,
    RFIRegistrationForm,
    RFIAssignmentForm,
    InspectionForm,
    ItemResultForm,
    StartInspectionForm,
    PunchListCreateForm,
    PunchItemCreateForm,
    RFIRenewalForm,
    ReturnToSupervisorForm,
    ClientSignedRFIForm,
)

from .models import (
    RFI,
    UserProfile,
    Assignment,
    Inspection,
    ItemResult,
    PunchList,
    PunchItem,
    RFIHistory,
    Document,
    RFIRenewal,
    ClientSignedRFI,
)

def inspector_can_access_rfi(rfi, user):
    """
    An inspector can access an RFI if:
    1. The inspector registered it personally, or
    2. A supervisor/admin currently assigned it to them.
    """

    if rfi.created_by_id == user.id:
        return True

    return Assignment.objects.filter(
        rfi=rfi,
        inspector=user,
        unassigned_at__isnull=True,
    ).exists()

def login_view(request):
    """
    Handle user login.

    Only users with an active QC profile are allowed
    to access the QC RFI Management System.
    """

    if request.user.is_authenticated:
        return redirect("dashboard")

    if request.method == "POST":
        form = LoginForm(request, data=request.POST)

        if form.is_valid():
            username = form.cleaned_data.get("username")
            password = form.cleaned_data.get("password")

            user = authenticate(
                request,
                username=username,
                password=password,
            )

            if user is not None:

                profile = getattr(user, "profile", None)

                if profile is None:
                    messages.error(
                        request,
                        "Your account does not have a QC profile.",
                    )
                    return redirect("login")

                if not profile.is_active_qc:
                    messages.error(
                        request,
                        "Your QC access is currently inactive. "
                        "Please contact an administrator.",
                    )
                    return redirect("login")

                login(request, user)

                return redirect("dashboard")

        messages.error(
            request,
            "Invalid username or password.",
        )

    else:
        form = LoginForm()

    return render(
        request,
        "rfi_management/login.html",
        {"form": form},
    )



@login_required
def dashboard_view(request):
    """
    Display the dashboard according to the user's QC role.
    """

    profile = getattr(request.user, "profile", None)

    if profile is None:
        messages.error(
            request,
            "Your account does not have a QC profile.",
        )
        logout(request)
        return redirect("login")

    if not profile.is_active_qc:
        messages.error(
            request,
            "Your QC access is inactive.",
        )
        logout(request)
        return redirect("login")

    context = {
        "profile": profile,
    }

    if profile.role in [
    UserProfile.Role.OWNER,
    UserProfile.Role.ADMIN,
    ]:
        context["total_users"] = User.objects.count()

        context["supervisor_count"] = UserProfile.objects.filter(
            role=UserProfile.Role.SUPERVISOR
        ).count()

        context["inspector_count"] = UserProfile.objects.filter(
            role=UserProfile.Role.INSPECTOR
        ).count()

    elif profile.role == UserProfile.Role.CLIENT:
        signed_rfis = ClientSignedRFI.objects.filter(
            client=request.user
        )

        current_time = timezone.now()

        context["total_signed_rfis"] = signed_rfis.count()

        context["signed_rfis_this_month"] = signed_rfis.filter(
            recorded_at__year=current_time.year,
            recorded_at__month=current_time.month,
        ).count()

        context["latest_signed_rfi"] = signed_rfis.order_by(
            "-recorded_at"
        ).first()

    if profile.role in [
        UserProfile.Role.OWNER,
        UserProfile.Role.ADMIN,
        UserProfile.Role.SUPERVISOR,
        UserProfile.Role.INSPECTOR,
    ]:

        if profile.role == UserProfile.Role.INSPECTOR:
            dashboard_rfis = RFI.objects.filter(
                Q(created_by=request.user)
                | Q(
                    assignments__inspector=request.user,
                    assignments__unassigned_at__isnull=True,
                )
            ).distinct()
        else:
            dashboard_rfis = RFI.objects.all()

        status_counts = {
            status: dashboard_rfis.filter(status=status).count()
            for status, label in RFI.Status.choices
        }

        context["rfi_status_cards"] = [
            {
                "status": status,
                "label": (
                    "Closed with PL"
                    if status == RFI.Status.AWAITING_PUNCH
                    else label
                ),
                "count": status_counts.get(status, 0),
            }
            for status, label in RFI.Status.choices
        ]

        context["rfi_status_counts"] = status_counts

        context["rfi_total"] = dashboard_rfis.count()

        context["rfi_ongoing"] = (
            status_counts.get(RFI.Status.ASSIGNED, 0)
            + status_counts.get(RFI.Status.UNDER_INSPECTION, 0)
        )

        if profile.role == UserProfile.Role.INSPECTOR:
            context["inspector_total_rfis"] = dashboard_rfis.count()

            context["inspector_pending_rfis"] = (
                status_counts.get(RFI.Status.ASSIGNED, 0)
                + status_counts.get(RFI.Status.RECEIVED, 0)
                + status_counts.get(RFI.Status.SCHEDULED, 0)
            )

            context["inspector_under_inspection_rfis"] = status_counts.get(
                RFI.Status.UNDER_INSPECTION, 0
            )

            overdue_statuses = [
                RFI.Status.RECEIVED,
                RFI.Status.UNASSIGNED,
                RFI.Status.ASSIGNED,
                RFI.Status.SCHEDULED,
                RFI.Status.UNDER_INSPECTION,
                RFI.Status.FOLLOW_UP,
                RFI.Status.OVERDUE,
            ]

            context["inspector_overdue_rfis"] = dashboard_rfis.filter(
                status__in=overdue_statuses,
                current_planned_end__lt=timezone.localdate(),
            ).count()

            context["inspector_returned_rfis"] = status_counts.get(
                RFI.Status.RETURNED, 0
            )

            context["inspector_awaiting_punch_rfis"] = status_counts.get(
                RFI.Status.AWAITING_PUNCH, 0
            )

            context["inspector_closed_rfis"] = status_counts.get(
                RFI.Status.CLOSED, 0
            )

            context["inspector_recent_rfis"] = (
                dashboard_rfis
                .select_related("created_by")
                .order_by("-created_at")[:5]
            )

        elif profile.role == UserProfile.Role.SUPERVISOR:
            # A Supervisor's dashboard is based on the Inspectors
            # explicitly linked to that Supervisor's profile.
            inspectors = UserProfile.objects.filter(
                role=UserProfile.Role.INSPECTOR,
                is_active_qc=True,
                user__is_active=True,
                supervisor=profile,
            ).select_related("user").order_by(
                "user__first_name",
                "user__last_name",
            )

            inspector_workload = []

            for inspector_profile in inspectors:
                inspector = inspector_profile.user

                assigned_rfis = RFI.objects.filter(
                    Q(created_by=inspector)
                    | Q(
                        assignments__inspector=inspector,
                        assignments__unassigned_at__isnull=True,
                    )
                ).distinct()

                inspector_workload.append({
                    "inspector": inspector,
                    "total": assigned_rfis.count(),
                    "overdue": assigned_rfis.filter(
                        status=RFI.Status.OVERDUE
                    ).count(),
                    "assigned": assigned_rfis.filter(
                        status=RFI.Status.ASSIGNED
                    ).count(),
                    "under_inspection": assigned_rfis.filter(
                        status=RFI.Status.UNDER_INSPECTION
                    ).count(),
                    "awaiting_punch": assigned_rfis.filter(
                        status=RFI.Status.AWAITING_PUNCH
                    ).count(),
                    "closed": assigned_rfis.filter(
                        status=RFI.Status.CLOSED
                    ).count(),
                })

            context["inspector_workload"] = inspector_workload

    return render(
        request,
        "rfi_management/dashboard.html",
        context,
    )

def build_inspector_workload_excel(
    inspectors, start_date=None, end_date=None
):
    """Build an Excel workbook containing inspector summaries and RFI details."""

    workbook = Workbook()

    summary_ws = workbook.active
    summary_ws.title = "Inspector Summary"

    details_ws = workbook.create_sheet("RFI Details")

    header_fill = PatternFill(
        fill_type="solid",
        fgColor="14243A",
    )
    header_font = Font(
        bold=True,
        color="FFFFFF",
    )
    header_alignment = Alignment(
        horizontal="center",
        vertical="center",
        wrap_text=True,
    )

    # -------------------------
    # Worksheet 1: Summary
    # -------------------------
    status_choices = list(RFI.Status.choices)

    summary_headers = [
        "Inspector Name",
        "Username",
        "Total RFIs",
    ] + [label for value, label in status_choices]

    summary_ws.append(summary_headers)

    # -------------------------
    # Worksheet 2: RFI Details
    # -------------------------
    detail_headers = [
        "Inspector Name",
        "Username",
        "RFI Number",
        "Date Received",
        "Original Planned Start",
        "Original Planned End",
        "Current Planned Start",
        "Current Planned End",
        "Current Status",
    ]

    details_ws.append(detail_headers)

    for inspector_profile in inspectors:
        inspector = inspector_profile.user

        inspector_name = (
            inspector.get_full_name().strip()
            or inspector.username
        )

        inspector_rfis = RFI.objects.filter(
            Q(created_by=inspector)
            | Q(
                assignments__inspector=inspector,
                assignments__unassigned_at__isnull=True,
            )
        ).distinct()

        # Apply reporting period using Date Received.
        if start_date and end_date:
            inspector_rfis = inspector_rfis.filter(
                date_received__gte=start_date,
                date_received__lte=end_date,
            )

        inspector_rfis = inspector_rfis.order_by("rfi_number")

        # Count RFIs by status without double-counting.
        status_counts = dict(
            inspector_rfis
            .order_by()
            .values("status")
            .annotate(total=Count("id"))
            .values_list("status", "total")
        )

        total_rfis = sum(status_counts.values())

        summary_row = [
            inspector_name,
            inspector.username,
            total_rfis,
        ] + [
            status_counts.get(status, 0)
            for status, label in status_choices
        ]

        summary_ws.append(summary_row)

        # Add individual RFI records.
        for rfi in inspector_rfis:
            details_ws.append([
                inspector_name,
                inspector.username,
                rfi.rfi_number,
                rfi.date_received,
                rfi.original_planned_start,
                rfi.original_planned_end,
                rfi.current_planned_start,
                rfi.current_planned_end,
                rfi.get_status_display(),
            ])

    # -------------------------
    # Apply worksheet formatting
    # -------------------------
    for worksheet in [summary_ws, details_ws]:
        worksheet.freeze_panes = "A2"
        worksheet.auto_filter.ref = worksheet.dimensions
        worksheet.row_dimensions[1].height = 35

        for cell in worksheet[1]:
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = header_alignment

        for column_cells in worksheet.columns:
            column_letter = get_column_letter(
                column_cells[0].column
            )

            max_length = max(
                (
                    len(str(cell.value))
                    for cell in column_cells
                    if cell.value is not None
                ),
                default=0,
            )

            worksheet.column_dimensions[column_letter].width = min(
                max(max_length + 3, 14),
                40,
            )

    # Format date columns in the RFI Details worksheet.
    for row in details_ws.iter_rows(min_row=2):
        for cell in row[3:8]:
            cell.number_format = "dd mmm yyyy"

    return workbook


@login_required
def inspector_workload_view(request):
    """Allow Admins and Supervisors to inspect QC Inspector workloads."""

    profile = getattr(request.user, "profile", None)

    if (
        profile is None
        or profile.role not in [
            UserProfile.Role.OWNER,
            UserProfile.Role.ADMIN,
            UserProfile.Role.SUPERVISOR,
        ]
        or not profile.is_active_qc
    ):
        messages.error(
            request,
            "You do not have permission to access inspector workloads.",
        )
        return redirect("dashboard")

    # Export Excel report for all active QC Inspectors.
    if request.GET.get("export") == "excel":

        period = request.GET.get("period", "").lower()

        if period not in ["daily", "weekly", "monthly", "custom"]:
            return HttpResponse(
                "Invalid reporting period.",
                status=400,
            )

        try:
            if period == "custom":
                start_date = date.fromisoformat(
                    request.GET.get("start_date", "")
                )
                end_date = date.fromisoformat(
                    request.GET.get("end_date", "")
                )

                if start_date > end_date:
                    return HttpResponse(
                        "Start date cannot be later than end date.",
                        status=400,
                    )

                period_label = "Custom Date Range"

            else:
                selected_date = date.fromisoformat(
                    request.GET.get("date", "")
                )

                if period == "daily":
                    start_date = selected_date
                    end_date = selected_date
                    period_label = "Daily"

                elif period == "weekly":
                    start_date = selected_date - timedelta(
                        days=selected_date.weekday()
                    )
                    end_date = start_date + timedelta(days=6)
                    period_label = "Weekly"

                else:
                    start_date = selected_date.replace(day=1)

                    if selected_date.month == 12:
                        next_month = date(
                            selected_date.year + 1, 1, 1
                        )
                    else:
                        next_month = date(
                            selected_date.year,
                            selected_date.month + 1,
                            1,
                        )

                    end_date = next_month - timedelta(days=1)
                    period_label = "Monthly"

        except (ValueError, TypeError):
            return HttpResponse(
                "Please provide valid reporting dates.",
                status=400,
            )

        # Determine the reporting scope.
        scope = request.GET.get("scope", "all").lower()

        if scope == "selected":
            selected_inspector_id = request.GET.get(
                "inspector", ""
            ).strip()

            if not selected_inspector_id:
                return HttpResponse(
                    "Please select a QC Inspector first.",
                    status=400,
                )

            try:
                selected_inspector_id = int(selected_inspector_id)
            except ValueError:
                return HttpResponse(
                    "Invalid QC Inspector selected.",
                    status=400,
                )

            all_active_inspectors = UserProfile.objects.filter(
                role=UserProfile.Role.INSPECTOR,
                is_active_qc=True,
                user__is_active=True,
                user_id=selected_inspector_id,
            ).select_related("user")

            if not all_active_inspectors.exists():
                return HttpResponse(
                    "The selected QC Inspector is not active or does not exist.",
                    status=404,
                )

        elif scope == "all":
            all_active_inspectors = UserProfile.objects.filter(
                role=UserProfile.Role.INSPECTOR,
                is_active_qc=True,
                user__is_active=True,
            ).select_related("user").order_by(
                "user__first_name",
                "user__last_name",
                "user__username",
            )

        else:
            return HttpResponse(
                "Invalid reporting scope.",
                status=400,
            )

        if profile.role == UserProfile.Role.SUPERVISOR:
            all_active_inspectors = all_active_inspectors.filter(
                supervisor=profile
            )

        workbook = build_inspector_workload_excel(
            all_active_inspectors,
            start_date=start_date,
            end_date=end_date,
        )

        output = BytesIO()
        workbook.save(output)
        output.seek(0)

        response = HttpResponse(
            output.getvalue(),
            content_type=(
                "application/vnd.openxmlformats-officedocument."
                "spreadsheetml.sheet"
            ),
        )

        scope_label = (
            "selected_inspector"
            if scope == "selected"
            else "all_inspectors"
        )

        filename = (
            f"qc_workload_{scope_label}_{period}_"
            f"{start_date:%Y%m%d}_{end_date:%Y%m%d}.xlsx"
        )

        response["Content-Disposition"] = (
            f'attachment; filename="{filename}"'
        )

        return response
    
    inspectors = UserProfile.objects.filter(
        role=UserProfile.Role.INSPECTOR,
        is_active_qc=True,
        user__is_active=True,
    )

    if profile.role == UserProfile.Role.SUPERVISOR:
        inspectors = inspectors.filter(
            supervisor=profile
        )

    inspectors = inspectors.select_related("user").order_by(
        "user__first_name",
        "user__last_name",
        "user__username",
    )

    search_query = request.GET.get("q", "").strip()
    selected_inspector_id = request.GET.get("inspector", "").strip()

    if search_query:
        inspectors = inspectors.filter(
            Q(user__first_name__icontains=search_query)
            | Q(user__last_name__icontains=search_query)
            | Q(user__username__icontains=search_query)
        )

    selected_profile = None
    assigned_rfis = RFI.objects.none()
    status_cards = []

    if selected_inspector_id:
        selected_profile = inspectors.filter(
            user_id=selected_inspector_id
        ).first()

        if selected_profile:
            selected_inspector = selected_profile.user

            assigned_rfis = RFI.objects.filter(
                Q(created_by=selected_inspector)
                | Q(
                    assignments__inspector=selected_inspector,
                    assignments__unassigned_at__isnull=True,
                )
            ).distinct()

            assigned_rfis = assigned_rfis.order_by(
                "-date_received",
                "-created_at",
            )

            status_cards = [
                {
                    "status": status,
                    "label": (
                        "Closed with PL"
                        if status == RFI.Status.AWAITING_PUNCH
                        else label
                    ),
                    "count": assigned_rfis.filter(
                        status=status
                    ).count(),
                }
                for status, label in RFI.Status.choices
            ]

    context = {
        "inspectors": inspectors,
        "search_query": search_query,
        "selected_inspector": (
            selected_profile.user if selected_profile else None
        ),
        "assigned_rfis": assigned_rfis,
        "status_cards": status_cards,
        "assigned_rfi_total": assigned_rfis.count(),
    }

    return render(
        request,
        "rfi_management/inspector_workload.html",
        context,
    )


@login_required
def user_list_view(request):
    """
    Display users according to the logged-in user's QC role.

    Owner: all accounts.
    Admin: Supervisors and Inspectors.
    Supervisor: only their own Inspectors.
    """

    profile = getattr(request.user, "profile", None)

    if (
        profile is None
        or not profile.is_active_qc
        or profile.role not in [
            UserProfile.Role.OWNER,
            UserProfile.Role.ADMIN,
            UserProfile.Role.SUPERVISOR,
        ]
    ):
        messages.error(
            request,
            "You do not have permission to access user management.",
        )
        return redirect("dashboard")

    users = User.objects.select_related("profile")

    if profile.role == UserProfile.Role.ADMIN:
        users = users.filter(
            profile__role__in=[
                UserProfile.Role.SUPERVISOR,
                UserProfile.Role.INSPECTOR,
            ]
        )

    elif profile.role == UserProfile.Role.SUPERVISOR:
        users = users.filter(
            profile__role=UserProfile.Role.INSPECTOR,
            profile__supervisor=profile,
        )

    users = users.order_by(
        "first_name",
        "last_name",
        "username",
    )

    return render(
        request,
        "rfi_management/user_list.html",
        {
            "users": users,
            "profile": profile,
        },
    )

@login_required
def user_create_view(request):
    """
    Create a new user according to the creator's QC role.

    Owner: can create Admin, Supervisor, Inspector and Client.
    Admin: can create Supervisor and Inspector.
    Supervisor: can create Inspectors under their supervision.
    """

    profile = getattr(request.user, "profile", None)

    if (
        profile is None
        or not profile.is_active_qc
        or profile.role not in [
            UserProfile.Role.OWNER,
            UserProfile.Role.ADMIN,
            UserProfile.Role.SUPERVISOR,
        ]
    ):
        messages.error(
            request,
            "You do not have permission to create users.",
        )
        return redirect("dashboard")

    if request.method == "POST":
        form = QCUserCreationForm(
            request.POST,
            creator_role=profile.role,
        )

        if form.is_valid():

            allowed_roles = {
                UserProfile.Role.OWNER: [
                    UserProfile.Role.ADMIN,
                    UserProfile.Role.SUPERVISOR,
                    UserProfile.Role.INSPECTOR,
                    UserProfile.Role.CLIENT,
                ],
                UserProfile.Role.ADMIN: [
                    UserProfile.Role.SUPERVISOR,
                    UserProfile.Role.INSPECTOR,
                ],
                UserProfile.Role.SUPERVISOR: [
                    UserProfile.Role.INSPECTOR,
                ],
            }

            selected_role = form.cleaned_data["role"]

            if selected_role not in allowed_roles.get(
                profile.role, []
            ):
                messages.error(
                    request,
                    "You are not permitted to create this account type.",
                )
                return redirect("dashboard")

            with transaction.atomic():

                user = User.objects.create_user(
                    username=form.cleaned_data["username"],
                    password=form.cleaned_data["password"],
                    first_name=form.cleaned_data["first_name"],
                    last_name=form.cleaned_data["last_name"],
                )

                UserProfile.objects.create(
                    user=user,
                    role=selected_role,
                    is_active_qc=form.cleaned_data["is_active_qc"],
                    supervisor=(
                        profile
                        if profile.role == UserProfile.Role.SUPERVISOR
                        and selected_role == UserProfile.Role.INSPECTOR
                        else form.cleaned_data.get("supervisor")
                        if selected_role == UserProfile.Role.INSPECTOR
                        else None
                    ),
                )

            messages.success(
                request,
                (
                    f"User '{user.get_full_name()}' "
                    "was created successfully."
                ),
            )

            if profile.role == UserProfile.Role.SUPERVISOR:
                return redirect("dashboard")

            return redirect("user_list")

    else:
        form = QCUserCreationForm(
            creator_role=profile.role,
        )

    return render(
        request,
        "rfi_management/user_create.html",
        {
            "form": form,
        },
    )

@login_required
def user_edit_view(request, user_id):
    """
    Edit an existing user's details, role, Supervisor assignment
    and QC access according to the logged-in user's role.
    """

    editor_profile = getattr(request.user, "profile", None)

    if (
        editor_profile is None
        or not editor_profile.is_active_qc
        or editor_profile.role not in [
            UserProfile.Role.OWNER,
            UserProfile.Role.ADMIN,
            UserProfile.Role.SUPERVISOR,
        ]
    ):
        messages.error(
            request,
            "You do not have permission to edit users.",
        )
        return redirect("dashboard")

    user = get_object_or_404(
        User.objects.select_related("profile"),
        pk=user_id,
    )

    target_profile = getattr(user, "profile", None)

    if target_profile is None:
        messages.error(
            request,
            "The selected user does not have a QC profile.",
        )
        return redirect("user_list")

    # Enforce account-management boundaries.
    if editor_profile.role == UserProfile.Role.ADMIN:
        if target_profile.role not in [
            UserProfile.Role.SUPERVISOR,
            UserProfile.Role.INSPECTOR,
        ]:
            messages.error(
                request,
                "You are not permitted to edit this account.",
            )
            return redirect("user_list")

    elif editor_profile.role == UserProfile.Role.SUPERVISOR:
        if (
            target_profile.role != UserProfile.Role.INSPECTOR
            or target_profile.supervisor_id != editor_profile.id
        ):
            messages.error(
                request,
                "You can only edit Inspectors under your supervision.",
            )
            return redirect("dashboard")

    is_self = user.pk == request.user.pk

    # Prevent an Admin or Supervisor from editing their own account
    # through this user-management page.
    if (
        is_self
        and editor_profile.role != UserProfile.Role.OWNER
    ):
        messages.error(
            request,
            "You cannot edit your own account through this page.",
        )
        return redirect("dashboard")

    if request.method == "POST":
        form = QCUserEditForm(
            request.POST,
            user_instance=user,
            profile_instance=target_profile,
            editor_role=editor_profile.role,
        )

        if form.is_valid():

            selected_role = form.cleaned_data["role"]

            # Recheck role permissions before saving.
            allowed_roles = {
                UserProfile.Role.OWNER: [
                    UserProfile.Role.ADMIN,
                    UserProfile.Role.SUPERVISOR,
                    UserProfile.Role.INSPECTOR,
                    UserProfile.Role.CLIENT,
                ],
                UserProfile.Role.ADMIN: [
                    UserProfile.Role.SUPERVISOR,
                    UserProfile.Role.INSPECTOR,
                ],
                UserProfile.Role.SUPERVISOR: [
                    UserProfile.Role.INSPECTOR,
                ],
            }

            # An existing Owner account cannot be demoted here.
            if target_profile.role == UserProfile.Role.OWNER:
                selected_role = UserProfile.Role.OWNER

            elif selected_role not in allowed_roles.get(
                editor_profile.role, []
            ):
                messages.error(
                    request,
                    "You are not permitted to assign this account type.",
                )
                return redirect("user_list")

            # Determine the Inspector's Supervisor.
            if selected_role == UserProfile.Role.INSPECTOR:

                if editor_profile.role == UserProfile.Role.SUPERVISOR:
                    selected_supervisor = editor_profile

                else:
                    selected_supervisor = form.cleaned_data.get(
                        "supervisor"
                    )

                if selected_supervisor is None:
                    form.add_error(
                        "supervisor",
                        "An Inspector must be assigned to a Supervisor.",
                    )

            else:
                selected_supervisor = None

            if not form.errors:

                with transaction.atomic():

                    user.first_name = form.cleaned_data["first_name"]
                    user.last_name = form.cleaned_data["last_name"]
                    user.username = form.cleaned_data["username"]

                    user.save(
                        update_fields=[
                            "first_name",
                            "last_name",
                            "username",
                        ]
                    )

                    # Keep an Owner's role unchanged.
                    if target_profile.role != UserProfile.Role.OWNER:
                        target_profile.role = selected_role

                    target_profile.supervisor = selected_supervisor
                    target_profile.is_active_qc = (
                        form.cleaned_data["is_active_qc"]
                    )

                    target_profile.save(
                        update_fields=[
                            "role",
                            "supervisor",
                            "is_active_qc",
                        ]
                    )

                messages.success(
                    request,
                    (
                        f"User '{user.get_full_name()}' "
                        "was updated successfully."
                    ),
                )

                if editor_profile.role == UserProfile.Role.SUPERVISOR:
                    return redirect("dashboard")

                return redirect("user_list")

    else:
        form = QCUserEditForm(
            initial={
                "first_name": user.first_name,
                "last_name": user.last_name,
                "username": user.username,
                "role": target_profile.role,
                "supervisor": target_profile.supervisor,
                "is_active_qc": target_profile.is_active_qc,
            },
            user_instance=user,
            profile_instance=target_profile,
            editor_role=editor_profile.role,
        )

    return render(
        request,
        "rfi_management/user_edit.html",
        {
            "form": form,
            "user_obj": user,
            "profile": target_profile,
            "is_self": is_self,
        },
    )


@login_required
def user_password_view(request, user_id):
    """
    Change another user's password.

    OWNER: Can change passwords for all accounts.
    ADMIN: Can change passwords for Supervisors and Inspectors.
    SUPERVISOR: Can change passwords for their own Inspectors.
    """

    editor_profile = getattr(request.user, "profile", None)

    if (
        editor_profile is None
        or not editor_profile.is_active_qc
        or editor_profile.role not in [
            UserProfile.Role.OWNER,
            UserProfile.Role.ADMIN,
            UserProfile.Role.SUPERVISOR,
        ]
    ):
        messages.error(
            request,
            "You do not have permission to change user passwords.",
        )
        return redirect("dashboard")

    user = get_object_or_404(
        User.objects.select_related("profile"),
        pk=user_id,
    )

    target_profile = getattr(user, "profile", None)

    if target_profile is None:
        messages.error(
            request,
            "The selected user does not have a QC profile.",
        )
        return redirect("user_list")

    # Prevent users from changing their own password here.
    if user.pk == request.user.pk:
        messages.error(
            request,
            "Use the normal account password-change process "
            "to change your own password.",
        )
        return redirect("user_list")

    # ADMIN can manage Supervisors and Inspectors only.
    if editor_profile.role == UserProfile.Role.ADMIN:
        if target_profile.role not in [
            UserProfile.Role.SUPERVISOR,
            UserProfile.Role.INSPECTOR,
        ]:
            messages.error(
                request,
                "You can only change passwords for Supervisors "
                "and Inspectors.",
            )
            return redirect("user_list")

    # SUPERVISOR can manage only their own Inspectors.
    elif editor_profile.role == UserProfile.Role.SUPERVISOR:
        if (
            target_profile.role != UserProfile.Role.INSPECTOR
            or target_profile.supervisor_id != editor_profile.id
        ):
            messages.error(
                request,
                "You can only change passwords for Inspectors "
                "assigned to you.",
            )
            return redirect("user_list")

    if request.method == "POST":
        form = QCSetPasswordForm(
            user,
            request.POST,
        )

        if form.is_valid():
            form.save()

            messages.success(
                request,
                (
                    f"The password for '{user.get_full_name()}' "
                    "was changed successfully."
                ),
            )

            return redirect("user_list")

    else:
        form = QCSetPasswordForm(user)

    return render(
        request,
        "rfi_management/user_password.html",
        {
            "form": form,
            "user_obj": user,
        },
    )


@login_required
def client_signed_rfi_list_view(request):
    """Display signed RFI records belonging to the logged-in client."""

    profile = getattr(request.user, "profile", None)

    if profile is None or profile.role != UserProfile.Role.CLIENT:
        messages.error(
            request,
            "You do not have permission to access this page."
        )
        return redirect("dashboard")

    records = ClientSignedRFI.objects.filter(
        client=request.user
    ).order_by("-recorded_at")

    summary = records.aggregate(
        total_items=Sum("number_of_items_inspected"),
        latest_submission=Max("recorded_at"),
    )

    context = {
        "records": records,
        "total_signed_rfis": records.count(),
        "total_items_inspected": summary["total_items"] or 0,
        "latest_submission": summary["latest_submission"],
    }

    return render(
        request,
        "rfi_management/client_signed_rfi_list.html",
        context,
    )


@login_required
def client_signed_rfi_export_view(request):
    """Export the logged-in client's signed RFI records to Excel."""

    profile = getattr(request.user, "profile", None)

    if profile is None or profile.role != UserProfile.Role.CLIENT:
        messages.error(
            request,
            "You do not have permission to access this page."
        )
        return redirect("dashboard")

    period = request.GET.get("period", "").lower()
    selected_date_text = request.GET.get("date", "")

    if period not in ["daily", "weekly", "monthly"]:
        return HttpResponse(
            "Invalid reporting period.",
            status=400,
        )

    try:
        selected_date = date.fromisoformat(selected_date_text)
    except (ValueError, TypeError):
        return HttpResponse(
            "Please provide a valid reporting date.",
            status=400,
        )

    # Determine the reporting period.
    if period == "daily":
        start_date = selected_date
        end_date = selected_date
        period_label = "Daily"

    elif period == "weekly":
        start_date = selected_date - timedelta(
            days=selected_date.weekday()
        )
        end_date = start_date + timedelta(days=6)
        period_label = "Weekly"

    else:
        start_date = selected_date.replace(day=1)

        if selected_date.month == 12:
            next_month = date(selected_date.year + 1, 1, 1)
        else:
            next_month = date(
                selected_date.year,
                selected_date.month + 1,
                1,
            )

        end_date = next_month - timedelta(days=1)
        period_label = "Monthly"

    # Retrieve only this client's records within the selected period.
    records = ClientSignedRFI.objects.filter(
        client=request.user,
        recorded_at__date__gte=start_date,
        recorded_at__date__lte=end_date,
    ).order_by("recorded_at")

    total_records = records.count()

    total_items = (
        records.aggregate(
            total=Sum("number_of_items_inspected")
        )["total"] or 0
    )

    # Create the Excel workbook.
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "Signed RFI Records"

    # Colours.
    navy = "17365D"
    blue = "2563EB"
    light_blue = "E8EFFA"
    white = "FFFFFF"
    grey = "64748B"

    # Report heading.
    worksheet.merge_cells("A1:F1")
    worksheet["A1"] = "CLIENT SIGNED RFI REPORT"
    worksheet["A1"].font = Font(
        name="Arial",
        size=16,
        bold=True,
        color=white,
    )
    worksheet["A1"].fill = PatternFill(
        "solid",
        fgColor=navy,
    )
    worksheet["A1"].alignment = Alignment(
        horizontal="center",
        vertical="center",
    )
    worksheet.row_dimensions[1].height = 32

    # Reporting information.
    worksheet.merge_cells("A2:F2")
    worksheet["A2"] = (
        f"{period_label} Report | "
        f"{start_date:%d %b %Y} - {end_date:%d %b %Y}"
    )
    worksheet["A2"].font = Font(
        name="Arial",
        size=11,
        bold=True,
        color=navy,
    )
    worksheet["A2"].alignment = Alignment(
        horizontal="center",
    )

    worksheet.merge_cells("A3:F3")
    worksheet["A3"] = f"Client: {request.user.get_full_name() or request.user.username}"
    worksheet["A3"].font = Font(
        name="Arial",
        size=10,
        color=grey,
    )

    # Summary section.
    worksheet["A5"] = "Total Signed RFIs"
    worksheet["B5"] = total_records
    worksheet["C5"] = "Total Items Inspected"
    worksheet["D5"] = total_items

    for cell in ["A5", "C5"]:
        worksheet[cell].font = Font(
            bold=True,
            color=white,
        )
        worksheet[cell].fill = PatternFill(
            "solid",
            fgColor=blue,
        )

    for cell in ["B5", "D5"]:
        worksheet[cell].font = Font(
            bold=True,
            color=navy,
        )
        worksheet[cell].fill = PatternFill(
            "solid",
            fgColor=light_blue,
        )

    # Table headings.
    headers = [
        "S/N",
        "RFI Number",
        "RFI Activity",
        "Items Inspected",
        "Date Recorded",
        "Signed Copy",
    ]

    header_row = 7

    for column, heading in enumerate(headers, start=1):
        cell = worksheet.cell(
            row=header_row,
            column=column,
            value=heading,
        )
        cell.font = Font(
            bold=True,
            color=white,
        )
        cell.fill = PatternFill(
            "solid",
            fgColor=navy,
        )
        cell.alignment = Alignment(
            horizontal="center",
            vertical="center",
            wrap_text=True,
        )

    # Populate records.
    for index, record in enumerate(records, start=1):
        row = header_row + index

        values = [
            index,
            record.rfi_number,
            record.rfi_activity,
            record.number_of_items_inspected,
            timezone.localtime(record.recorded_at).strftime(
                "%d %b %Y, %I:%M %p"
            ),
            "Attached" if record.signed_copy else "No attachment",
        ]

        for column, value in enumerate(values, start=1):
            cell = worksheet.cell(
                row=row,
                column=column,
                value=value,
            )
            cell.alignment = Alignment(
                vertical="top",
                wrap_text=True,
            )

            if index % 2 == 0:
                cell.fill = PatternFill(
                    "solid",
                    fgColor="F4F7FB",
                )

        worksheet.cell(row=row, column=1).alignment = Alignment(
            horizontal="center",
            vertical="top",
        )
        worksheet.cell(row=row, column=4).alignment = Alignment(
            horizontal="center",
            vertical="top",
        )

    # Column widths.
    column_widths = {
        "A": 8,
        "B": 32,
        "C": 55,
        "D": 18,
        "E": 25,
        "F": 20,
    }

    for column, width in column_widths.items():
        worksheet.column_dimensions[column].width = width

    worksheet.row_dimensions[header_row].height = 30

    # Freeze table headings and enable filters.
    worksheet.freeze_panes = "A8"
    worksheet.auto_filter.ref = (
        f"A{header_row}:F{header_row + total_records}"
    )

    # Add borders.
    thin_border = Border(
        bottom=Side(
            style="thin",
            color="DCE4EF",
        )
    )

    for row in worksheet.iter_rows(
        min_row=header_row,
        max_row=header_row + total_records,
        min_col=1,
        max_col=6,
    ):
        for cell in row:
            cell.border = thin_border

    # Prepare Excel download.
    output = BytesIO()
    workbook.save(output)
    output.seek(0)

    filename = (
        f"signed_rfi_{period}_"
        f"{start_date:%Y%m%d}_{end_date:%Y%m%d}.xlsx"
    )

    response = HttpResponse(
        output.getvalue(),
        content_type=(
            "application/vnd.openxmlformats-officedocument."
            "spreadsheetml.sheet"
        ),
    )

    response["Content-Disposition"] = (
        f'attachment; filename="{filename}"'
    )

    return response

@login_required
def client_signed_rfi_file_view(request, pk):
    """Allow a client to view only their own uploaded signed RFI."""

    profile = getattr(request.user, "profile", None)

    if profile is None or profile.role != UserProfile.Role.CLIENT:
        raise Http404("File not found.")

    record = get_object_or_404(
        ClientSignedRFI,
        pk=pk,
        client=request.user,
    )

    if not record.signed_copy:
        raise Http404("File not found.")

    return FileResponse(
        record.signed_copy.open("rb"),
        as_attachment=False,
        filename=record.signed_copy.name.split("/")[-1],
    )


@login_required
def client_signed_rfi_create_view(request):
    """Allow a client to record an RFI they have signed."""

    profile = getattr(request.user, "profile", None)

    if profile is None or profile.role != UserProfile.Role.CLIENT:
        messages.error(request, "You do not have permission to access this page.")
        return redirect("dashboard")

    if request.method == "POST":
        form = ClientSignedRFIForm(
            request.POST,
            request.FILES,
        )

        if form.is_valid():
            record = form.save(commit=False)
            record.client = request.user
            record.save()

            messages.success(
                request,
                "Your signed RFI has been recorded successfully.",
            )

            return redirect("client_signed_rfi_list")

    else:
        form = ClientSignedRFIForm()

    return render(
        request,
        "rfi_management/client_signed_rfi_form.html",
        {
            "form": form,
        },
    )


@login_required
def logout_view(request):
    """
    Log the current user out.
    """

    logout(request)

    return redirect("login")

@login_required
def rfi_list_view(request):
    """
    Display registered RFIs with search by:
    - RFI number or internal reference
    - Current QC inspector's name
    """

    profile = getattr(request.user, "profile", None)

    if profile is None:
        messages.error(
            request,
            "Your account does not have a QC profile.",
        )
        return redirect("login")

    if profile.role not in [
        UserProfile.Role.OWNER,
        UserProfile.Role.ADMIN,
        UserProfile.Role.SUPERVISOR,
        UserProfile.Role.INSPECTOR,
    ]:
        messages.error(
            request,
            "You do not have permission to access the RFI register.",
        )
        return redirect("dashboard")

    query = request.GET.get("q", "").strip()
    result_filter = request.GET.get("result", "").strip()
    status_filter = request.GET.get("status", "").strip()

    rfis = RFI.objects.select_related(
        "created_by"
    ).order_by(
        "-date_received",
        "-created_at",
    )

    # OWNER and ADMIN can view all RFIs.
    if profile.role == UserProfile.Role.SUPERVISOR:

        # Latest assignment determines the responsible Inspector.
        # If no assignment exists, use the registering Inspector.
        latest_assignment = Assignment.objects.filter(
            rfi=OuterRef("pk")
        ).order_by(
            "-assigned_at",
            "-pk"
        )

        rfis = rfis.annotate(
            latest_assignment_id=Subquery(
                latest_assignment.values("pk")[:1]
            ),
            latest_assignment_supervisor_id=Subquery(
                latest_assignment.values(
                    "inspector__profile__supervisor_id"
                )[:1]
            )
        ).filter(
            Q(latest_assignment_supervisor_id=profile.id)
            | (
                Q(latest_assignment_id__isnull=True)
                & Q(created_by__profile__supervisor=profile)
            )
        )

    elif profile.role == UserProfile.Role.INSPECTOR:

        rfis = rfis.filter(
            ~Q(status=RFI.Status.RETURNED_TO_SUPERVISOR)
        ).filter(
            Q(created_by=request.user)
            | Q(
                assignments__inspector=request.user,
                assignments__unassigned_at__isnull=True,
            )
        ).distinct()

    if status_filter in dict(RFI.Status.choices):
        rfis = rfis.filter(status=status_filter)
    elif status_filter == "ONGOING":
        rfis = rfis.filter(
            status__in=[
                RFI.Status.ASSIGNED,
                RFI.Status.UNDER_INSPECTION,
            ]
        )

    if query:
        rfis = rfis.filter(
            Q(rfi_number__icontains=query)
            | Q(internal_reference__icontains=query)
            | Q(
                assignments__inspector__first_name__icontains=query,
                assignments__unassigned_at__isnull=True,
            )
            | Q(
                assignments__inspector__last_name__icontains=query,
                assignments__unassigned_at__isnull=True,
            )
            | Q(
                assignments__inspector__username__icontains=query,
                assignments__unassigned_at__isnull=True,
            )
        ).distinct()

    # Filter RFIs by recorded inspection outcome or item result.
    result_filters = {
        "ACCEPTED": Q(
            inspections__overall_result="ACCEPTED"
        ),
        "PARTIALLY_ACCEPTED": Q(
            inspections__overall_result="PARTIALLY_ACCEPTED"
        ),
        "ITEM_NOT_READY": Q(
            inspections__item_results__result_type="FAILED",
            inspections__item_results__result_code="1",
        ),
        "ITEM_NOT_INSPECTABLE": Q(
            inspections__item_results__result_type="FAILED",
            inspections__item_results__result_code="2",
        ),
        "INSPECTION_FAILED": Q(
            inspections__item_results__result_type="FAILED",
            inspections__item_results__result_code="3",
        ),
        "TIME_CONSTRAINT": Q(
            inspections__item_results__result_type="FAILED",
            inspections__item_results__result_code="4",
        ),
        "NCR": Q(
            inspections__item_results__result_type="FAILED",
            inspections__item_results__result_code="5",
        ),
    }

    if result_filter in result_filters:
        rfis = rfis.filter(result_filters[result_filter]).distinct()

    return render(
        request,
        "rfi_management/rfi_list.html",
        {
            "rfis": rfis,
            "search_query": query,
            "rfi_count": rfis.count(),
            "result_filter": result_filter,
            "status_filter": status_filter,
        },
    )

@login_required
def rfi_create_view(request):
    """
    Register a new RFI or identify an existing RFI returned
    to its responsible Supervisor.
    """

    profile = getattr(request.user, "profile", None)

    if profile is None:
        messages.error(request, "Your account does not have a QC profile.")
        return redirect("login")

    if profile.role not in [
        UserProfile.Role.OWNER,
        UserProfile.Role.ADMIN,
        UserProfile.Role.SUPERVISOR,
        UserProfile.Role.INSPECTOR,
    ]:
        messages.error(request, "You do not have permission to register RFIs.")
        return redirect("dashboard")

    returned_rfi = None

    if request.method == "POST":
        submitted_number = request.POST.get("rfi_number", "").strip()

        existing_rfi = (
            RFI.objects.filter(
                rfi_number__iexact=submitted_number
            ).first()
            if submitted_number else None
        )

        if existing_rfi:
            if existing_rfi.status in [
                RFI.Status.RETURNED_TO_SUPERVISOR,
                RFI.Status.RETURNED,
            ]:

                # Process direct takeover only when explicitly requested.
                if request.POST.get("action") == "takeover_returned_rfi":

                    if (
                        profile.role != UserProfile.Role.INSPECTOR
                        or not profile.is_active_qc
                    ):
                        messages.error(
                            request,
                            "Only an active QC Inspector can take over "
                            "a returned RFI."
                        )
                        return redirect("rfi_create")

                    try:
                        with transaction.atomic():

                            locked_rfi = RFI.objects.select_for_update().get(
                                pk=existing_rfi.pk
                            )

                            if locked_rfi.status not in [
                                RFI.Status.RETURNED_TO_SUPERVISOR,
                                RFI.Status.RETURNED,
                            ]:

                                messages.error(
                                    request,
                                    "This RFI is no longer awaiting takeover."
                                )
                                return redirect(
                                    "rfi_detail",
                                    rfi_id=locked_rfi.id
                                )

                            # Identify which type of returned RFI is being taken over.
                            was_returned_to_construction = (
                                    locked_rfi.status == RFI.Status.RETURNED
                                )

                            latest_assignment = (
                                locked_rfi.assignments
                                .select_related(
                                    "inspector__profile__supervisor"
                                )
                                .order_by("-assigned_at", "-pk")
                                .first()
                            )

                            if latest_assignment:
                                previous_inspector_profile = getattr(
                                    latest_assignment.inspector,
                                    "profile",
                                    None
                                )
                            else:
                                previous_inspector_profile = getattr(
                                    locked_rfi.created_by,
                                    "profile",
                                    None
                                )

                            responsible_supervisor = (
                                previous_inspector_profile.supervisor
                                if (
                                    previous_inspector_profile
                                    and previous_inspector_profile.role
                                    == UserProfile.Role.INSPECTOR
                                )
                                else None
                            )

                            if (
                                not responsible_supervisor
                                or responsible_supervisor.role
                                != UserProfile.Role.SUPERVISOR
                            ):
                                messages.error(
                                    request,
                                    "The responsible Supervisor could not "
                                    "be identified."
                                )
                                return redirect(
                                    "rfi_detail",
                                    rfi_id=locked_rfi.id
                                )

                            if profile.supervisor_id != responsible_supervisor.id:
                                messages.error(
                                    request,
                                    "You cannot take over this RFI because "
                                    "it is not under your Supervisor."
                                )
                                return redirect(
                                    "rfi_detail",
                                    rfi_id=locked_rfi.id
                                )

                            if Assignment.objects.filter(
                                rfi=locked_rfi,
                                unassigned_at__isnull=True
                            ).exists():
                                messages.error(
                                    request,
                                    "This RFI already has an active assignment."
                                )
                                return redirect(
                                    "rfi_detail",
                                    rfi_id=locked_rfi.id
                                )

                            Assignment.objects.create(
                                rfi=locked_rfi,
                                inspector=request.user,
                                assigned_by=request.user,
                                reason=(
                                    "Physical handover after return to construction."
                                    if was_returned_to_construction
                                    else "Direct takeover of returned RFI by "
                                        "an eligible Inspector."
                                )
                            )

                            if was_returned_to_construction:
                                locked_rfi.overall_result = ""

                            locked_rfi.status = RFI.Status.ASSIGNED

                            locked_rfi.save(
                                update_fields=[
                                    "overall_result",
                                    "status",
                                    "updated_at",
                                ]
                            )

                            RFIHistory.objects.create(
                                rfi=locked_rfi,
                                user=request.user,
                                action=(
                                    "PHYSICAL_HANDOVER_AFTER_CONSTRUCTION_RETURN"
                                    if was_returned_to_construction
                                    else "RETURNED_RFI_TAKEN_OVER"
                                ),
                                description=(
                                    f"RFI physically handed over and taken over by "
                                    f"{request.user.get_full_name() or request.user.username}. "
                                    f"Responsible Supervisor: "
                                    f"{responsible_supervisor.user.get_full_name() or responsible_supervisor.user.username}."
                                )
                            )

                        messages.success(
                            request,
                            f"RFI {existing_rfi.rfi_number} has been "
                            "successfully assigned to you."
                        )

                        return redirect(
                            "rfi_detail",
                            rfi_id=existing_rfi.id
                        )

                    except IntegrityError:
                        messages.error(
                            request,
                            "This RFI has already been assigned. "
                            "Please refresh and check its current status."
                        )
                        return redirect("rfi_create")

                returned_rfi = existing_rfi

                # Do not bind or validate the registration form.
                # This prevents duplicate-number validation errors.
                form = RFIRegistrationForm(
                    initial={"date_received": timezone.localdate()}
                )

            else:
                messages.warning(
                    request,
                    f"RFI {existing_rfi.rfi_number} is already registered. "
                    "Please check the existing record."
                )
                return redirect("rfi_detail", rfi_id=existing_rfi.id)

        else:
            form = RFIRegistrationForm(request.POST)

            if form.is_valid():
                rfi = form.save(commit=False)

                rfi.created_by = request.user
                rfi.current_planned_start = rfi.original_planned_start
                rfi.current_planned_end = rfi.original_planned_end
                rfi.status = RFI.Status.RECEIVED

                rfi.save()

                messages.success(
                    request,
                    f"RFI {rfi.internal_reference} registered successfully."
                )

                return redirect("rfi_detail", rfi_id=rfi.id)

    else:
        form = RFIRegistrationForm(
            initial={"date_received": timezone.localdate()}
        )

    return render(
        request,
        "rfi_management/rfi_create.html",
        {
            "form": form,
            "returned_rfi": returned_rfi,
        },
    )


@login_required
def rfi_detail_view(request, rfi_id):
    """
    Display the details of a registered RFI.
    """

    profile = getattr(request.user, "profile", None)

    if profile is None:
        messages.error(
            request,
            "Your account does not have a QC profile.",
        )
        return redirect("login")

    if profile.role not in [
        UserProfile.Role.OWNER,
        UserProfile.Role.ADMIN,
        UserProfile.Role.SUPERVISOR,
        UserProfile.Role.INSPECTOR,
    ]:
        messages.error(
            request,
            "You do not have permission to view RFIs.",
        )
        return redirect("dashboard")

    rfi_queryset = (
        RFI.objects
        .select_related("created_by")
        .prefetch_related(
            "assignments__inspector",
            "assignments__assigned_by",
        )
    )

    if profile.role == UserProfile.Role.SUPERVISOR:

        latest_assignment = Assignment.objects.filter(
            rfi=OuterRef("pk")
        ).order_by(
            "-assigned_at",
            "-pk",
        ).values(
            "inspector__profile__supervisor_id"
        )[:1]

        rfi_queryset = rfi_queryset.annotate(
            latest_assignment_supervisor=Subquery(latest_assignment)
        ).filter(
            Q(latest_assignment_supervisor=profile.id)
            | (
                Q(latest_assignment_supervisor__isnull=True)
                & Q(created_by__profile__supervisor=profile)
            )
        )

    elif profile.role == UserProfile.Role.INSPECTOR:

        rfi_queryset = rfi_queryset.filter(
            ~Q(status=RFI.Status.RETURNED_TO_SUPERVISOR)
        ).filter(
            Q(created_by=request.user)
            | Q(
                assignments__inspector=request.user,
                assignments__unassigned_at__isnull=True,
            )
        ).distinct()

    rfi = get_object_or_404(
        rfi_queryset,
        pk=rfi_id,
    )

    assignments = rfi.assignments.order_by("-assigned_at")

    active_assignment = next(
        (
            assignment
            for assignment in assignments
            if assignment.unassigned_at is None
        ),
        None,
    )

    active_inspection = (
        rfi.inspections
        .filter(
            inspector=request.user,
            overall_result="",
        )
        .order_by("-inspection_number")
        .first()
    )

    inspections = (
        rfi.inspections
        .select_related("inspector")
        .prefetch_related("punch_lists")
        .order_by("-inspection_number")
    )

    history = rfi.history.select_related("user").all()

    return render(
        request,
        "rfi_management/rfi_detail.html",
        {
            "rfi": rfi,
            "assignments": assignments,
            "active_assignment": active_assignment,
            "active_inspection": active_inspection,
            "inspections": inspections,
            "history": history,
        },
    )


@login_required
def rfi_assign_view(request, rfi_id):
    """
    Assign an RFI to an active QC Inspector.

    OWNER and ADMIN can assign to any active Inspector.
    SUPERVISOR can assign only to their own Inspectors.

    An RFI can only have one active assignment at a time.
    """

    profile = getattr(request.user, "profile", None)

    if (
        profile is None
        or not profile.is_active_qc
        or profile.role not in [
            UserProfile.Role.OWNER,
            UserProfile.Role.ADMIN,
            UserProfile.Role.SUPERVISOR,
        ]
    ):
        messages.error(
            request,
            "You do not have permission to assign RFIs.",
        )
        return redirect("dashboard")

    rfi = get_object_or_404(RFI, pk=rfi_id)

    # Returned RFIs can only be reassigned by the
    # current Supervisor of the previously assigned Inspector.
    if rfi.status in [
        RFI.Status.RETURNED_TO_SUPERVISOR,
        RFI.Status.RETURNED,
    ]:

        latest_assignment = (
            rfi.assignments
            .select_related("inspector__profile__supervisor")
            .order_by("-assigned_at", "-pk")
            .first()
        )

        if latest_assignment:
            inspector_profile = getattr(
                latest_assignment.inspector,
                "profile",
                None,
            )
        else:
            inspector_profile = getattr(
                rfi.created_by,
                "profile",
                None,
            )

        responsible_supervisor = (
            inspector_profile.supervisor
            if (
                inspector_profile
                and inspector_profile.role == UserProfile.Role.INSPECTOR
            )
            else None
        )

        if (
            responsible_supervisor is None
            or responsible_supervisor.role != UserProfile.Role.SUPERVISOR
        ):
            messages.error(
                request,
                "The responsible Supervisor could not be established. "
                "Please contact the QC Administrator."
            )
            return redirect("rfi_detail", rfi_id=rfi.id)

        if request.user.id != responsible_supervisor.user_id:
            messages.error(
                request,
                "Only the Supervisor responsible for the previously "
                "assigned Inspector can reassign this returned RFI."
            )
            return redirect("rfi_detail", rfi_id=rfi.id)


    # Check whether the RFI already has an active assignment.
    active_assignment = (
        Assignment.objects
        .filter(
            rfi=rfi,
            unassigned_at__isnull=True,
        )
        .select_related("inspector")
        .first()
    )

    if active_assignment:
        inspector_name = (
            active_assignment.inspector.get_full_name()
            or active_assignment.inspector.username
        )

        messages.warning(
            request,
            (
                f"RFI {rfi.internal_reference} is already assigned "
                f"to {inspector_name}. "
                "It cannot be assigned to another inspector while "
                "the current assignment is active."
            ),
        )

        return redirect(
            "rfi_detail",
            rfi_id=rfi.id,
        )

    if request.method == "POST":
        form = RFIAssignmentForm(
            request.POST,
            assigner_profile=profile,
        )

        if form.is_valid():

            inspector = form.cleaned_data["inspector"]
            reason = form.cleaned_data["reason"]

            was_returned_to_construction = (
                rfi.status == RFI.Status.RETURNED
            )

            with transaction.atomic():

                Assignment.objects.create(
                    rfi=rfi,
                    inspector=inspector,
                    assigned_by=request.user,
                    reason=reason,
                )

                if was_returned_to_construction:

                    rfi.overall_result = ""

                    RFIHistory.objects.create(
                        rfi=rfi,
                        user=request.user,
                        action="REASSIGNED_AFTER_CONSTRUCTION_RETURN",
                        description=(
                            f"RFI reassigned to "
                            f"{inspector.get_full_name() or inspector.username}. "
                            f"Reason: {reason or 'Not specified'}."
                        ),
                    )

                rfi.status = RFI.Status.ASSIGNED

                rfi.save(
                    update_fields=[
                        "overall_result",
                        "status",
                        "updated_at",
                    ]
                )

            messages.success(
                request,
                f"RFI {rfi.internal_reference} assigned successfully.",
            )

            return redirect(
                "rfi_detail",
                rfi_id=rfi.id,
            )

    else:
        form = RFIAssignmentForm(
            assigner_profile=profile,
        )

    return render(
        request,
        "rfi_management/rfi_assign.html",
        {
            "rfi": rfi,
            "form": form,
        },
    )


@login_required
def rfi_reassign_view(request, rfi_id):
    """
    Reassign an RFI while preserving its previous assignment history.

    OWNER and ADMIN can reassign to any active Inspector.
    SUPERVISOR can reassign only to Inspectors under their supervision.
    """

    profile = getattr(request.user, "profile", None)

    if (
        profile is None
        or not profile.is_active_qc
        or profile.role not in [
            UserProfile.Role.OWNER,
            UserProfile.Role.ADMIN,
            UserProfile.Role.SUPERVISOR,
        ]
    ):
        messages.error(
            request,
            "You do not have permission to reassign RFIs.",
        )
        return redirect("rfi_list")

    rfi = get_object_or_404(RFI, pk=rfi_id)

    active_assignment = (
        Assignment.objects
        .filter(rfi=rfi, unassigned_at__isnull=True)
        .select_related("inspector")
        .first()
    )

    if active_assignment is None:
        messages.warning(
            request,
            "This RFI has no active assignment. Use Assign RFI instead.",
        )
        return redirect("rfi_assign", rfi_id=rfi.id)

    # Do not change the responsible Inspector during an ongoing inspection.
    if rfi.inspections.filter(overall_result="").exists():
        messages.error(
            request,
            "This RFI has an inspection in progress. "
            "Complete or resolve that inspection before reassigning it.",
        )
        return redirect("rfi_detail", rfi_id=rfi.id)

    # Only active QC Inspectors can receive assignments.
    eligible_inspectors = UserProfile.objects.filter(
        role=UserProfile.Role.INSPECTOR,
        is_active_qc=True,
        user__is_active=True,
    )

    # A Supervisor can only reassign to Inspectors under their supervision.
    if profile.role == UserProfile.Role.SUPERVISOR:
        eligible_inspectors = eligible_inspectors.filter(
            supervisor=profile
        )

    eligible_inspectors = eligible_inspectors.select_related(
        "user"
    ).order_by(
        "user__first_name",
        "user__last_name",
        "user__username",
    )

    if request.method == "POST":
        inspector_id = request.POST.get("inspector")
        reason = request.POST.get("reason", "").strip()

        try:
            new_profile = eligible_inspectors.get(
                user_id=inspector_id
            )
        except (
            UserProfile.DoesNotExist,
            ValueError,
            TypeError,
        ):
            messages.error(
                request,
                "Select a valid Inspector under your permitted "
                "assignment scope.",
            )
            return render(
                request,
                "rfi_management/rfi_reassign.html",
                {
                    "rfi": rfi,
                    "active_assignment": active_assignment,
                    "eligible_inspectors": eligible_inspectors,
                },
            )

        new_inspector = new_profile.user

        if new_inspector.pk == active_assignment.inspector_id:
            messages.warning(
                request,
                "The selected Inspector is already assigned to this RFI.",
            )
            return redirect("rfi_reassign", rfi_id=rfi.id)

        with transaction.atomic():

            # Close the existing assignment; do not delete it.
            active_assignment.unassigned_at = timezone.now()
            active_assignment.save(
                update_fields=["unassigned_at"]
            )

            # Create a new assignment to preserve the audit trail.
            Assignment.objects.create(
                rfi=rfi,
                inspector=new_inspector,
                assigned_by=request.user,
                reason=reason or (
                    f"Reassigned from "
                    f"{active_assignment.inspector.get_full_name() or active_assignment.inspector.username}"
                ),
            )

            RFIHistory.objects.create(
                rfi=rfi,
                user=request.user,
                action="RFI_REASSIGNED",
                description=(
                    f"Assignment changed from "
                    f"{active_assignment.inspector.get_full_name() or active_assignment.inspector.username} "
                    f"to {new_inspector.get_full_name() or new_inspector.username}. "
                    f"Reason: {reason or 'No reason provided.'}"
                ),
            )

            # Do not reopen or reset RFIs that have progressed
            # to a later workflow status.
            if rfi.status in [
                RFI.Status.RECEIVED,
                RFI.Status.UNASSIGNED,
                RFI.Status.ASSIGNED,
                RFI.Status.SCHEDULED,
                RFI.Status.OVERDUE,
            ]:
                rfi.status = RFI.Status.ASSIGNED
                rfi.save(
                    update_fields=["status", "updated_at"]
                )

        messages.success(
            request,
            f"{rfi.internal_reference} was reassigned successfully.",
        )
        return redirect("rfi_detail", rfi_id=rfi.id)

    return render(
        request,
        "rfi_management/rfi_reassign.html",
        {
            "rfi": rfi,
            "active_assignment": active_assignment,
            "eligible_inspectors": eligible_inspectors,
        },
    )

@login_required
def rfi_delete_view(request, rfi_id):
    """
    Allow administrators to delete an RFI only when it has no
    inspection or punch-list records.
    """

    profile = getattr(request.user, "profile", None)

    if profile is None or profile.role not in [
        UserProfile.Role.OWNER,
        UserProfile.Role.ADMIN,
    ]:
        messages.error(
            request,
            "Only the Owner or an Administrator can delete RFIs.",
        )
        return redirect("rfi_list")

    rfi = get_object_or_404(RFI, pk=rfi_id)

    # Protect operational history and relationships.
    has_inspections = rfi.inspections.exists()
    has_punch_lists = rfi.punch_lists.exists()

    if request.method == "POST":
        if has_inspections or has_punch_lists:
            messages.error(
                request,
                "This RFI cannot be deleted because it has inspection "
                "or punch-list records. Preserve the record and correct "
                "its assignment instead.",
            )
            return redirect("rfi_detail", rfi_id=rfi.id)

        reference = rfi.internal_reference
        contractor_number = rfi.rfi_number

        # The confirmation page submits POST; GET never deletes.
        rfi.delete()

        messages.success(
            request,
            f"RFI {reference} ({contractor_number}) was deleted.",
        )
        return redirect("rfi_list")

    return render(
        request,
        "rfi_management/rfi_delete_confirm.html",
        {
            "rfi": rfi,
            "has_inspections": has_inspections,
            "has_punch_lists": has_punch_lists,
        },
    )

@login_required
def inspector_rfi_list_view(request):
    """
    Show RFIs currently assigned to the logged-in inspector.
    Search by RFI number/internal reference and inspection result.
    """

    profile = getattr(request.user, "profile", None)

    if profile is None:
        messages.error(
            request,
            "Your account does not have a QC profile.",
        )
        return redirect("login")

    if profile.role != UserProfile.Role.INSPECTOR:
        messages.error(
            request,
            "Only QC Inspectors can access their assigned RFIs.",
        )
        return redirect("dashboard")

    search_query = request.GET.get("q", "").strip()
    result_filter = request.GET.get("result", "").strip()
    status_filter = request.GET.get("status", "").strip()

    latest_inspection = Inspection.objects.filter(
        rfi=OuterRef("pk")
    ).order_by("-inspection_number")

    assigned_rfis = (
        RFI.objects.filter(
            Q(created_by=request.user)
            | Q(
                assignments__inspector=request.user,
                assignments__unassigned_at__isnull=True,
            )
        )
        .select_related("created_by")
        .annotate(
            latest_start_time=Subquery(
                latest_inspection.values("start_time")[:1]
            )
        )
        .distinct()
        .order_by(
            "current_planned_start",
            "rfi_number",
        )
    )

    if status_filter == "OVERDUE":
        overdue_statuses = [
            RFI.Status.RECEIVED,
            RFI.Status.UNASSIGNED,
            RFI.Status.ASSIGNED,
            RFI.Status.SCHEDULED,
            RFI.Status.UNDER_INSPECTION,
            RFI.Status.FOLLOW_UP,
            RFI.Status.OVERDUE,
        ]

        assigned_rfis = assigned_rfis.filter(
            status__in=overdue_statuses,
            current_planned_end__lt=timezone.localdate(),
        )

    elif status_filter in dict(RFI.Status.choices):
        assigned_rfis = assigned_rfis.filter(
            status=status_filter
        )

    elif status_filter == "ONGOING":
        assigned_rfis = assigned_rfis.filter(
            status__in=[
                RFI.Status.ASSIGNED,
                RFI.Status.UNDER_INSPECTION,
            ]
        )

    elif status_filter == "PENDING":
        assigned_rfis = assigned_rfis.filter(
            status__in=[
                RFI.Status.ASSIGNED,
                RFI.Status.RECEIVED,
                RFI.Status.SCHEDULED,
            ]
        )

    else:
        status_filter = ""

    # Search by contractor RFI number or internal reference.
    if search_query:
        assigned_rfis = assigned_rfis.filter(
            Q(rfi_number__icontains=search_query)
            | Q(internal_reference__icontains=search_query)
        )

    # Filter by recorded inspection result.
    result_filters = {
        "ACCEPTED": Q(
            inspections__overall_result="ACCEPTED"
        ),
        "PARTIALLY_ACCEPTED": Q(
            inspections__overall_result="PARTIALLY_ACCEPTED"
        ),
        "ITEM_NOT_READY": Q(
            inspections__item_results__result_type="FAILED",
            inspections__item_results__result_code="1",
        ),
        "ITEM_NOT_INSPECTABLE": Q(
            inspections__item_results__result_type="FAILED",
            inspections__item_results__result_code="2",
        ),
        "INSPECTION_FAILED": Q(
            inspections__item_results__result_type="FAILED",
            inspections__item_results__result_code="3",
        ),
        "TIME_CONSTRAINT": Q(
            inspections__item_results__result_type="FAILED",
            inspections__item_results__result_code="4",
        ),
        "NCR": Q(
            inspections__item_results__result_type="FAILED",
            inspections__item_results__result_code="5",
        ),
    }

    if result_filter in result_filters:
        assigned_rfis = assigned_rfis.filter(
            result_filters[result_filter]
        ).distinct()
    else:
        result_filter = ""

    return render(
        request,
        "rfi_management/inspector_rfi_list.html",
        {
            "rfis": assigned_rfis,
            "search_query": search_query,
            "result_filter": result_filter,
            "rfi_count": assigned_rfis.count(),
            "status_filter": status_filter,
        },
    )

@login_required
def start_inspection_view(request, rfi_id):
    """
    Start a new inspection for an RFI.

    Only the QC Inspector currently assigned to the RFI
    can start the inspection.

    The inspection date must fall within the RFI's
    current Inspection Planned Period.
    """

    profile = getattr(request.user, "profile", None)

    if profile is None:
        messages.error(
            request,
            "Your account does not have a QC profile.",
        )
        return redirect("login")

    if profile.role != UserProfile.Role.INSPECTOR:
        messages.error(
            request,
            "Only QC Inspectors can start inspections.",
        )
        return redirect("dashboard")

    rfi = get_object_or_404(RFI, pk=rfi_id)

    if not inspector_can_access_rfi(rfi, request.user):
        messages.error(
            request,
            "You are not authorized to inspect this RFI.",
        )
        return redirect("inspector_rfi_list")

    active_inspection = (
        rfi.inspections
        .filter(
            overall_result="",
        )
        .order_by("-inspection_number")
        .first()
    )

    if active_inspection:
        messages.warning(
            request,
            (
                f"Inspection #{active_inspection.inspection_number} "
                f"for RFI {rfi.internal_reference} "
                "is already in progress."
            ),
        )

        return redirect(
            "inspection_detail",
            inspection_id=active_inspection.id,
        )

    if rfi.status not in [
        RFI.Status.RECEIVED,
        RFI.Status.ASSIGNED,
        RFI.Status.SCHEDULED,
    ]:

        messages.error(
            request,
            (
                f"RFI {rfi.internal_reference} cannot be started "
                f"while its status is "
                f"{rfi.get_status_display()}."
            ),
        )

        return redirect(
            "rfi_detail",
            rfi_id=rfi.id,
        )

    today = timezone.localdate()

    if today > rfi.current_planned_end:
        if rfi.status != RFI.Status.OVERDUE:
            rfi.status = RFI.Status.OVERDUE
            rfi.save(
                update_fields=[
                    "status",
                    "updated_at",
                ]
            )

        messages.error(
            request,
            (
                f"The Inspection Planned Period for "
                f"RFI {rfi.internal_reference} has expired. "
                "A supervisor must renew the inspection period "
                "before inspection can begin."
            ),
        )

        return redirect(
            "rfi_detail",
            rfi_id=rfi.id,
        )

    if request.method == "POST":

        form = StartInspectionForm(
            request.POST,
            rfi=rfi,
        )

        if form.is_valid():

            last_inspection = (
                rfi.inspections
                .order_by("-inspection_number")
                .first()
            )

            if last_inspection:
                next_inspection_number = (
                    last_inspection.inspection_number + 1
                )
            else:
                next_inspection_number = 1

            inspection = Inspection.objects.create(
                rfi=rfi,
                inspection_number=next_inspection_number,
                inspector=request.user,
                inspection_date=form.cleaned_data[
                    "inspection_date"
                ],
                start_time=form.cleaned_data[
                    "start_time"
                ],
            )

            rfi.status = RFI.Status.UNDER_INSPECTION
            rfi.save(
                update_fields=[
                    "status",
                    "updated_at",
                ]
            )

            messages.success(
                request,
                (
                    f"Inspection #{inspection.inspection_number} "
                    f"started for RFI {rfi.internal_reference}."
                ),
            )

            return redirect(
                "inspection_detail",
                inspection_id=inspection.id,
            )

    else:

        form = StartInspectionForm(
            rfi=rfi,
            initial={
                "inspection_date": today,
            },
        )

    return render(
        request,
        "rfi_management/start_inspection.html",
        {
            "rfi": rfi,
            "form": form,
        },
    )

@login_required
def rfi_renew_period_view(request, rfi_id):
    profile = getattr(request.user, "profile", None)

    if profile is None or profile.role != UserProfile.Role.INSPECTOR:
        messages.error(request, "Only QC Inspectors can renew an RFI period.")
        return redirect("dashboard")

    rfi = get_object_or_404(RFI, pk=rfi_id)

    if not inspector_can_access_rfi(rfi, request.user):
        messages.error(request, "You are not authorized to update this RFI.")
        return redirect("inspector_rfi_list")

    if rfi.status != RFI.Status.OVERDUE:
        messages.error(request, "Only overdue RFIs can have their period renewed.")
        return redirect("rfi_detail", rfi_id=rfi.id)

    if request.method == "POST":
        form = RFIRenewalForm(request.POST)

        if form.is_valid():
            new_start = form.cleaned_data["new_start"]
            new_end = form.cleaned_data["new_end"]
            reason = form.cleaned_data["reason"]


            if new_end < timezone.localdate():
                form.add_error(
                    "new_end",
                    "The planned end date cannot be in the past."
                )
            else:
                with transaction.atomic():
                    # Preserve the original period before updating the RFI.
                    previous_start = rfi.current_planned_start
                    previous_end = rfi.current_planned_end

                    RFIRenewal.objects.create(
                        rfi=rfi,
                        previous_start=previous_start,
                        previous_end=previous_end,
                        new_start=new_start,
                        new_end=new_end,
                        renewed_by=request.user,
                        reason=reason,
                    )

                    rfi.current_planned_start = new_start
                    rfi.current_planned_end = new_end
                    rfi.status = RFI.Status.SCHEDULED
                    rfi.save(update_fields=[
                        "current_planned_start",
                        "current_planned_end",
                        "status",
                        "updated_at",
                    ])

                    RFIHistory.objects.create(
                        rfi=rfi,
                        user=request.user,
                        action="INSPECTION_PERIOD_RENEWED",
                        description=(
                            f"Previous period: {previous_start} to "
                            f"{previous_end}. New period: {new_start} to "
                            f"{new_end}. Reason: {reason}"
                        ),
                    )

                messages.success(request, "The inspection period has been renewed.")
                return redirect("rfi_detail", rfi_id=rfi.id)
    else:
        form = RFIRenewalForm()

    return render(
        request,
        "rfi_management/rfi_renew_period.html",
        {"rfi": rfi, "form": form},
    )


@login_required
def rfi_return_to_supervisor_view(request, rfi_id):
    profile = getattr(request.user, "profile", None)

    if profile is None or profile.role != UserProfile.Role.INSPECTOR:
        messages.error(request, "Only QC Inspectors can return an RFI to the supervisor.")
        return redirect("dashboard")

    rfi = get_object_or_404(RFI, pk=rfi_id)

    if not inspector_can_access_rfi(rfi, request.user):
        messages.error(request, "You are not authorized to update this RFI.")
        return redirect("inspector_rfi_list")

    if rfi.status != RFI.Status.OVERDUE:
        messages.error(request, "Only overdue RFIs can be returned to the supervisor.")
        return redirect("rfi_detail", rfi_id=rfi.id)

    if request.method == "POST":
        form = ReturnToSupervisorForm(request.POST)

        if form.is_valid():
            reason = form.cleaned_data["reason"]

            with transaction.atomic():

                # Close the returning Inspector's active assignment.
                Assignment.objects.filter(
                    rfi=rfi,
                    inspector=request.user,
                    unassigned_at__isnull=True,
                ).update(
                    unassigned_at=timezone.now()
                )

                # Update the RFI status.
                rfi.status = RFI.Status.RETURNED_TO_SUPERVISOR
                rfi.save(update_fields=["status", "updated_at"])

                # Preserve the return event and its reason.
                RFIHistory.objects.create(
                    rfi=rfi,
                    user=request.user,
                    action="RETURNED_TO_SUPERVISOR",
                    description=reason,
                )

            messages.success(request, "The RFI has been returned to the supervisor.")
            return redirect("rfi_detail", rfi_id=rfi.id)
    else:
        form = ReturnToSupervisorForm()

    return render(
        request,
        "rfi_management/rfi_return_to_supervisor.html",
        {"rfi": rfi, "form": form},
    )


@login_required
def inspection_detail_view(request, inspection_id):
    """
    Display and update an inspection.

    Only the QC Inspector assigned to the RFI can
    record the inspection result.
    """

    profile = getattr(request.user, "profile", None)

    if profile is None:
        messages.error(
            request,
            "Your account does not have a QC profile.",
        )
        return redirect("login")

    if profile.role != UserProfile.Role.INSPECTOR:
        messages.error(
            request,
            "Only QC Inspectors can record inspection results.",
        )
        return redirect("dashboard")

    inspection = get_object_or_404(
        Inspection.objects.select_related(
            "rfi",
            "inspector",
        ),
        pk=inspection_id,
    )

    if (
        inspection.inspector_id != request.user.id
        or not inspector_can_access_rfi(inspection.rfi, request.user)
    ):
        messages.error(
            request,
            "You do not have permission to modify this inspection.",
        )
        return redirect("inspector_rfi_list")

    # Do not allow an inspection that already has a final result
    # to be edited as if it were still in progress.
    if inspection.overall_result:
        messages.info(
            request,
            (
                f"Inspection #{inspection.inspection_number} "
                "has already been completed."
            ),
        )
        return redirect(
            "rfi_detail",
            rfi_id=inspection.rfi.id,
        )

    # Load all items belonging to this RFI.
    rfi_items = inspection.rfi.items.all().order_by("item_number")

    # Load any results already recorded for this inspection.
    existing_results = {
        result.rfi_item_id: result
        for result in inspection.item_results.all()
    }

    # Prepare one Done/Failed form for each RFI item.
    item_forms = []

    for item in rfi_items:
        existing_result = existing_results.get(item.id)

        initial = {
            "done_code": "",
            "failed_code": "",
            "remarks": "",
        }

        if existing_result:
            if existing_result.result_type == ItemResult.ResultType.DONE:
                initial["done_code"] = existing_result.result_code

            elif existing_result.result_type == ItemResult.ResultType.FAILED:
                initial["failed_code"] = existing_result.result_code

            initial["remarks"] = existing_result.remarks

        item_form = ItemResultForm(
            request.POST if request.method == "POST" else None,
            prefix=f"item_{item.id}",
            initial=initial,
        )

        item_forms.append({
            "item": item,
            "form": item_form,
        })

    if request.method == "POST":

        form = InspectionForm(
            request.POST,
            instance=inspection,
        )


        main_form_valid = form.is_valid()

        item_forms_valid = True

        for item_form_data in item_forms:
            if not item_form_data["form"].is_valid():
                item_forms_valid = False
        if main_form_valid and item_forms_valid:

            with transaction.atomic():

                inspection = form.save()

                if inspection.overall_result in [
                    Inspection.ExecutionResult.ACCEPTED,
                    Inspection.ExecutionResult.ACCEPTED_WITH_PUNCH_LIST,
                    Inspection.ExecutionResult.PARTIALLY_ACCEPTED,
                    Inspection.ExecutionResult.RETURNED,
                ]:
                    inspection.completed_at = timezone.now()
                    inspection.save(update_fields=["completed_at"])

                for item_form_data in item_forms:
                    item = item_form_data["item"]
                    item_form = item_form_data["form"]

                    done_code = item_form.cleaned_data["done_code"]
                    failed_code = item_form.cleaned_data["failed_code"]
                    remarks = item_form.cleaned_data["remarks"]

                    if done_code:
                        ItemResult.objects.update_or_create(
                            inspection=inspection,
                            rfi_item=item,
                            defaults={
                                "result_type": ItemResult.ResultType.DONE,
                                "result_code": done_code,
                                "remarks": remarks,
                            },
                        )

                    elif failed_code:
                        ItemResult.objects.update_or_create(
                            inspection=inspection,
                            rfi_item=item,
                            defaults={
                                "result_type": ItemResult.ResultType.FAILED,
                                "result_code": failed_code,
                                "remarks": remarks,
                            },
                        )

                    else:
                        ItemResult.objects.filter(
                            inspection=inspection,
                            rfi_item=item,
                        ).delete()

            result = inspection.overall_result

            if result == Inspection.ExecutionResult.ACCEPTED:

                inspection.rfi.overall_result = (
                    RFI.OverallResult.COMPLETED
                )
                inspection.rfi.status = RFI.Status.CLOSED

                inspection.rfi.save(
                    update_fields=[
                        "overall_result",
                        "status",
                        "updated_at",
                    ]
                )

                messages.success(
                    request,
                    (
                        f"Inspection #{inspection.inspection_number} "
                        f"for RFI {inspection.rfi.internal_reference} "
                        "was accepted. The RFI has been closed."
                    ),
                )

            
            elif result in [
                Inspection.ExecutionResult.PARTIALLY_ACCEPTED,
                Inspection.ExecutionResult.ACCEPTED_WITH_PUNCH_LIST,
            ]:

                with transaction.atomic():

                    inspection.rfi.overall_result = (
                        RFI.OverallResult.COMPLETED_WITH_PUNCH
                    )
                    inspection.rfi.status = (
                        RFI.Status.AWAITING_PUNCH
                    )

                    inspection.rfi.save(
                        update_fields=[
                            "overall_result",
                            "status",
                            "updated_at",
                        ]
                    )

                    # Check whether a punch list already exists.
                    punch_list = (
                        PunchList.objects
                        .filter(inspection=inspection)
                        .first()
                    )

                    # Automatically create a draft punch list
                    # if one does not already exist.
                    if punch_list is None:
                        punch_list = PunchList(
                            rfi=inspection.rfi,
                            inspection=inspection,
                            date_created=timezone.localdate(),
                            status=PunchList.Status.DRAFT,
                            remarks="",
                            created_by=request.user,
                        )
                        punch_list.save()

                if result == Inspection.ExecutionResult.ACCEPTED_WITH_PUNCH_LIST:
                    result_message = "was accepted with a punch list."
                else:
                    result_message = "was partially accepted."

                messages.success(
                    request,
                    (
                        f"Inspection #{inspection.inspection_number} "
                        f"{result_message} "
                        f"Punch list {punch_list.punch_list_number} "
                        "is available for management."
                    ),
                )

                return redirect(
                    "punch_list_detail",
                    punch_list_id=punch_list.id,
                )

            elif result == Inspection.ExecutionResult.REJECTED:

                inspection.rfi.overall_result = (
                    RFI.OverallResult.REJECTED
                )
                inspection.rfi.status = RFI.Status.FOLLOW_UP

                inspection.rfi.save(
                    update_fields=[
                        "overall_result",
                        "status",
                        "updated_at",
                    ]
                )

                messages.warning(
                    request,
                    (
                        f"Inspection #{inspection.inspection_number} "
                        f"for RFI {inspection.rfi.internal_reference} "
                        "was rejected. Follow-up action is required."
                    ),
                )

            elif result == Inspection.ExecutionResult.POSTPONED:

                inspection.rfi.overall_result = (
                    RFI.OverallResult.PENDING
                )
                inspection.rfi.status = RFI.Status.SCHEDULED

                inspection.rfi.save(
                    update_fields=[
                        "overall_result",
                        "status",
                        "updated_at",
                    ]
                )

                messages.info(
                    request,
                    (
                        f"Inspection #{inspection.inspection_number} "
                        f"for RFI {inspection.rfi.internal_reference} "
                        "was postponed. The RFI has been returned "
                        "to scheduled status."
                    ),
                )

            elif result == Inspection.ExecutionResult.RETURNED:

                with transaction.atomic():

                    rfi = inspection.rfi

                    # Update the RFI's current status and overall result.
                    rfi.overall_result = RFI.OverallResult.RETURNED
                    rfi.status = RFI.Status.RETURNED

                    rfi.save(
                        update_fields=[
                            "overall_result",
                            "status",
                            "updated_at",
                        ]
                    )

                    # Close the active assignment for this Inspector.
                    Assignment.objects.filter(
                        rfi=rfi,
                        inspector=request.user,
                        unassigned_at__isnull=True,
                    ).update(
                        unassigned_at=timezone.now()
                    )

                    # Record the return event in RFI Activity History.
                    RFIHistory.objects.create(
                        rfi=rfi,
                        user=request.user,
                        action="RETURNED_TO_CONSTRUCTION",
                        description=(
                            f"Inspection #{inspection.inspection_number} "
                            f"returned to Construction. "
                            f"Reason: {inspection.get_return_reason_display()}. "
                            f"Remarks: {inspection.remarks or 'None provided'}"
                        ),
                    )

                messages.warning(
                    request,
                    (
                        f"Inspection #{inspection.inspection_number} "
                        f"for RFI {rfi.internal_reference} "
                        "was returned to Construction. "
                        "The active Inspector assignment has been closed."
                    ),
                )

            elif result == Inspection.ExecutionResult.CANCELLED:

                inspection.rfi.overall_result = (
                    RFI.OverallResult.RETURNED
                )
                inspection.rfi.status = RFI.Status.RETURNED

                inspection.rfi.save(
                    update_fields=[
                        "overall_result",
                        "status",
                        "updated_at",
                    ]
                )

                messages.warning(
                    request,
                    (
                        f"Inspection #{inspection.inspection_number} "
                        f"for RFI {inspection.rfi.internal_reference} "
                        "was cancelled. The RFI has been returned."
                    ),
                )

            return redirect(
                "rfi_detail",
                rfi_id=inspection.rfi.id,
            )

    else:

        form = InspectionForm(
            instance=inspection,
        )

    return render(
        request,
        "rfi_management/inspection_detail.html",
        {
            "inspection": inspection,
            "rfi": inspection.rfi,
            "form": form,
            "item_forms": item_forms,
        },
    )


@login_required
def punch_list_detail_view(request, punch_list_id):
    profile = getattr(request.user, "profile", None)

    if profile is None:
        messages.error(
            request,
            "Your account does not have a QC profile."
        )
        return redirect("login")

    punch_list = get_object_or_404(
        PunchList.objects.select_related(
            "rfi",
            "inspection",
            "created_by",
        ).prefetch_related("items"),
        pk=punch_list_id,
    )

    if profile.role not in [
        UserProfile.Role.OWNER,
        UserProfile.Role.ADMIN,
        UserProfile.Role.SUPERVISOR,
        UserProfile.Role.INSPECTOR,
    ]:
        messages.error(
            request,
            "You do not have permission to view this punch list."
        )
        return redirect("dashboard")

    if profile.role == UserProfile.Role.INSPECTOR:
        if (
            punch_list.inspection.inspector_id != request.user.id
            or not inspector_can_access_rfi(punch_list.rfi, request.user)
        ):
            messages.error(
                request,
                "You are not authorized to access this punch list."
            )
            return redirect("inspector_rfi_list")

    # Get all signed Punch List documents, newest first.
    signed_documents = (
        punch_list.uploaded_documents.filter(
            document_type=Document.DocumentType.SIGNED_PUNCH_LIST
        ).order_by("-uploaded_at", "-pk")
    )

    # Identify the current signed document.
    current_signed_document = signed_documents.filter(
        superseded_by__isnull=True
    ).first()

    return render(
        request,
        "rfi_management/punch_list_detail.html",
        {
            "punch_list": punch_list,
            "rfi": punch_list.rfi,
            "inspection": punch_list.inspection,
            "items": punch_list.items.all(),
            "can_add_items": (
                punch_list.status == PunchList.Status.DRAFT
            ),
            "signed_documents": signed_documents,
            "current_signed_document": current_signed_document,
        },
    )



@login_required
def punch_list_signed_upload_view(request, punch_list_id):
    profile = getattr(request.user, "profile", None)

    if profile is None:
        messages.error(
            request,
            "Your account does not have a QC profile."
        )
        return redirect("login")

    allowed_roles = [
        UserProfile.Role.OWNER,
        UserProfile.Role.ADMIN,
        UserProfile.Role.SUPERVISOR,
        UserProfile.Role.INSPECTOR,
    ]

    if profile.role not in allowed_roles:
        messages.error(
            request,
            "You do not have permission to upload signed punch lists."
        )
        return redirect("dashboard")

    punch_list = get_object_or_404(
        PunchList.objects.select_related(
            "rfi",
            "inspection",
            "inspection__inspector",
        ),
        pk=punch_list_id,
    )

    # Apply the same inspector authorization as the detail view.
    if profile.role == UserProfile.Role.INSPECTOR:
        if (
            punch_list.inspection.inspector_id != request.user.id
            or not inspector_can_access_rfi(punch_list.rfi, request.user)
        ):
            messages.error(
                request,
                "You are not authorized to access this punch list."
            )
            return redirect("inspector_rfi_list")

    if request.method != "POST":
        return redirect(
            "punch_list_detail",
            punch_list_id=punch_list.id,
        )

    # Identify the current signed document.
    current_document = (
        punch_list.uploaded_documents.filter(
            document_type=Document.DocumentType.SIGNED_PUNCH_LIST,
            superseded_by__isnull=True,
        )
        .order_by("-uploaded_at", "-pk")
        .first()
    )

    is_replacement = current_document is not None

    # Initial upload is allowed only while the punch list is Draft.
    if not is_replacement and punch_list.status != PunchList.Status.DRAFT:
        messages.error(
            request,
            "A signed document can only be uploaded while the punch list is in Draft status."
        )
        return redirect(
            "punch_list_detail",
            punch_list_id=punch_list.id,
        )

    uploaded_file = request.FILES.get("signed_file")

    if not uploaded_file:
        messages.error(
            request,
            "Please select the signed punch-list document to upload."
        )
        return redirect(
            "punch_list_detail",
            punch_list_id=punch_list.id,
        )

    replacement_reason = request.POST.get(
        "replacement_reason", ""
    ).strip()

    if is_replacement and not replacement_reason:
        messages.error(
            request,
            "Please provide a reason for replacing the signed document."
        )
        return redirect(
            "punch_list_detail",
            punch_list_id=punch_list.id,
        )

    allowed_extensions = {".pdf", ".jpg", ".jpeg", ".png"}
    file_extension = os.path.splitext(uploaded_file.name)[1].lower()

    if file_extension not in allowed_extensions:
        messages.error(
            request,
            "Invalid file format. Upload a PDF, JPG, JPEG, or PNG file."
        )
        return redirect(
            "punch_list_detail",
            punch_list_id=punch_list.id,
        )

    max_file_size = 10 * 1024 * 1024  # 10 MB

    if uploaded_file.size > max_file_size:
        messages.error(
            request,
            "The file exceeds the maximum allowed size of 10 MB."
        )
        return redirect(
            "punch_list_detail",
            punch_list_id=punch_list.id,
        )

    with transaction.atomic():
        new_document = Document.objects.create(
            rfi=punch_list.rfi,
            punch_list=punch_list,
            file=uploaded_file,
            document_type=Document.DocumentType.SIGNED_PUNCH_LIST,
            uploaded_by=request.user,
            description=(
                f"Client-signed punch list "
                f"{punch_list.punch_list_number}"
            ),
        )

        if is_replacement:
            # Preserve the previous document and link it to the new version.
            current_document.superseded_by = new_document
            current_document.replacement_reason = replacement_reason
            current_document.save(
                update_fields=[
                    "superseded_by",
                    "replacement_reason",
                ]
            )

            RFIHistory.objects.create(
                rfi=punch_list.rfi,
                user=request.user,
                action="SIGNED_PUNCH_LIST_REPLACED",
                description=(
                    f"Signed punch-list document for "
                    f"{punch_list.punch_list_number} was replaced. "
                    f"Reason: {replacement_reason}"
                ),
            )

        else:
            # Preserve the original initial-upload behaviour.
            punch_list.status = PunchList.Status.SIGNED
            punch_list.signed_at = timezone.now()
            punch_list.save(
                update_fields=["status", "signed_at"]
            )

            RFIHistory.objects.create(
                rfi=punch_list.rfi,
                user=request.user,
                action="SIGNED_PUNCH_LIST_UPLOADED",
                description=(
                    f"Client-signed document uploaded for punch list "
                    f"{punch_list.punch_list_number}."
                ),
            )

    if is_replacement:
        messages.success(
            request,
            "The signed punch-list document was replaced successfully."
        )
    else:
        messages.success(
            request,
            "The signed punch-list document was uploaded successfully."
        )

    return redirect(
        "punch_list_detail",
        punch_list_id=punch_list.id,
    )



@login_required
def punch_item_create_view(request, punch_list_id):
    profile = getattr(request.user, "profile", None)

    if profile is None:
        messages.error(
            request,
            "Your account does not have a QC profile."
        )
        return redirect("login")

    punch_list = get_object_or_404(
        PunchList.objects.select_related(
            "rfi",
            "inspection",
        ),
        pk=punch_list_id,
    )

    if profile.role not in [
        UserProfile.Role.OWNER,
        UserProfile.Role.ADMIN,
        UserProfile.Role.SUPERVISOR,
        UserProfile.Role.INSPECTOR,
    ]:
        messages.error(
            request,
            "You do not have permission to add punch items."
        )
        return redirect("dashboard")

    if profile.role == UserProfile.Role.INSPECTOR:
        if (
            punch_list.inspection.inspector_id != request.user.id
            or not inspector_can_access_rfi(punch_list.rfi, request.user)
        ):
            messages.error(
                request,
                "You are not authorized to access this punch list."
            )
            return redirect("inspector_rfi_list")

    if punch_list.status != PunchList.Status.DRAFT:
        messages.error(
            request,
            "Punch items can only be added while the punch list is in Draft status."
        )
        return redirect(
            "punch_list_detail",
            punch_list_id=punch_list.id,
        )

    if request.method == "POST":
        form = PunchItemCreateForm(request.POST)

        if form.is_valid():
            item = form.save(commit=False)
            item.punch_list = punch_list
            item.status = PunchItem.Status.OPEN

            try:
                with transaction.atomic():
                    item.save()
            except IntegrityError:
                form.add_error(
                    "item_number",
                    "This item number already exists on this punch list."
                )
            else:
                messages.success(
                    request,
                    f"Punch Item {item.item_number} added successfully."
                )
                return redirect(
                    "punch_list_detail",
                    punch_list_id=punch_list.id,
                )

    else:
        next_item_number = (
            punch_list.items.aggregate(
                maximum=Max("item_number")
            )["maximum"] or 0
        ) + 1

        form = PunchItemCreateForm(
            initial={"item_number": next_item_number}
        )

    return render(
        request,
        "rfi_management/punch_item_form.html",
        {
            "form": form,
            "punch_list": punch_list,
        },
    )


@login_required
def punch_item_edit_view(request, item_id):
    item = get_object_or_404(
        PunchItem.objects.select_related(
            "punch_list__rfi",
            "punch_list__inspection",
        ),
        id=item_id,
    )

    punch_list = item.punch_list
    profile = getattr(request.user, "profile", None)

    if profile is None:
        messages.error(
            request,
            "Your account does not have a QC profile."
        )
        return redirect("login")

    if profile.role not in [
        UserProfile.Role.OWNER,
        UserProfile.Role.ADMIN,
        UserProfile.Role.SUPERVISOR,
        UserProfile.Role.INSPECTOR,
    ]:
        messages.error(
            request,
            "You do not have permission to edit punch items."
        )
        return redirect("dashboard")

    if profile.role == UserProfile.Role.INSPECTOR:
        is_authorized_inspector = (
            punch_list.inspection.inspector_id == request.user.id
            and Assignment.objects.filter(
                rfi=punch_list.rfi,
                inspector=request.user,
                unassigned_at__isnull=True,
            ).exists()
        )

        if not is_authorized_inspector:
            messages.error(
                request,
                "You are not authorized to modify this punch list."
            )
            return redirect("inspector_rfi_list")

    if punch_list.status != PunchList.Status.DRAFT:
        messages.error(
            request,
            "Punch items can only be edited while the punch list is in Draft status."
        )
        return redirect(
            "punch_list_detail",
            punch_list_id=punch_list.id,
        )

    if request.method == "POST":
        form = PunchItemCreateForm(
            request.POST,
            instance=item,
        )

        if form.is_valid():
            try:
                with transaction.atomic():
                    form.save()
            except IntegrityError:
                form.add_error(
                    "item_number",
                    "This item number already exists on this punch list."
                )
            else:
                messages.success(
                    request,
                    f"Punch Item {item.item_number} updated successfully."
                )
                return redirect(
                    "punch_list_detail",
                    punch_list_id=punch_list.id,
                )

    else:
        form = PunchItemCreateForm(instance=item)

    return render(
        request,
        "rfi_management/punch_item_form.html",
        {
            "form": form,
            "punch_list": punch_list,
            "is_edit": True,
        },
    )


@login_required
def change_own_password_view(request):
    """
    Allow logged-in Inspectors, Admin, Owner and Clients to change their own passwords.
    """

    profile = getattr(request.user, "profile", None)

    if profile is None:
        messages.error(
            request,
            "Your account does not have a QC profile.",
        )
        return redirect("login")

    if profile.role not in [
        UserProfile.Role.OWNER,
        UserProfile.Role.ADMIN,
        UserProfile.Role.SUPERVISOR,
        UserProfile.Role.INSPECTOR,
        UserProfile.Role.CLIENT,
    ]:

        messages.error(
            request,
            "You do not have permission to use this page.",
        )
        return redirect("dashboard")

    if request.method == "POST":
        form = PasswordChangeForm(
            user=request.user,
            data=request.POST,
        )

        if form.is_valid():
            user = form.save()
            update_session_auth_hash(request, user)

            messages.success(
                request,
                "Your password was changed successfully.",
            )

            return redirect("dashboard")

    else:
        form = PasswordChangeForm(user=request.user)

    return render(
        request,
        "rfi_management/change_own_password.html",
        {
            "form": form,
        },
    )


@login_required
def inspector_rfi_closure_report_view(request):
    """
    Show an Inspector's RFIs completed within a selected
    day, week or month.
    """

    profile = getattr(request.user, "profile", None)

    if profile is None or profile.role != UserProfile.Role.INSPECTOR:
        messages.error(
            request,
            "Only Inspectors can access the RFI Closure Report.",
        )
        return redirect("dashboard")

    period = request.GET.get("period", "day")
    selected_date_value = request.GET.get("date", "")

    try:
        selected_date = (
            date.fromisoformat(selected_date_value)
            if selected_date_value
            else timezone.localdate()
        )
    except ValueError:
        selected_date = timezone.localdate()

    if period not in ["day", "week", "month"]:
        period = "day"

    if period == "week":
        start_date = selected_date - timedelta(
            days=selected_date.weekday()
        )
        end_date = start_date + timedelta(days=6)
        period_label = (
            f"Week: {start_date.strftime('%d %b %Y')} "
            f"to {end_date.strftime('%d %b %Y')}"
        )

    elif period == "month":
        start_date = selected_date.replace(day=1)

        if start_date.month == 12:
            end_date = start_date.replace(
                year=start_date.year + 1,
                month=1,
                day=1,
            ) - timedelta(days=1)
        else:
            end_date = start_date.replace(
                month=start_date.month + 1,
                day=1,
            ) - timedelta(days=1)

        period_label = selected_date.strftime("%B %Y")

    else:
        start_date = selected_date
        end_date = selected_date
        period_label = selected_date.strftime("%d %B %Y")

    qualifying_results = [
        Inspection.ExecutionResult.ACCEPTED,
        Inspection.ExecutionResult.ACCEPTED_WITH_PUNCH_LIST,
        Inspection.ExecutionResult.PARTIALLY_ACCEPTED,
    ]

    inspections = Inspection.objects.filter(
        inspector=request.user,
        overall_result__in=qualifying_results,
    ).select_related("rfi").filter(
        Q(
            completed_at__date__gte=start_date,
            completed_at__date__lte=end_date,
        )
        | Q(
            completed_at__isnull=True,
            inspection_date__gte=start_date,
            inspection_date__lte=end_date,
        )
    )

    # Calculate the effective closure date and sort newest first.
    inspection_records = []

    for inspection in inspections:
        inspection.report_closure_date = (
            inspection.completed_at.date()
            if inspection.completed_at
            else inspection.inspection_date
        )
        inspection_records.append(inspection)

    inspection_records.sort(
        key=lambda item: (
            item.report_closure_date,
            item.id,
        ),
        reverse=True,
    )

    # Count each RFI only once within the selected period.
    unique_rfis = {}
    for inspection in inspection_records:
        if inspection.rfi_id not in unique_rfis:
            unique_rfis[inspection.rfi_id] = inspection

    closed_inspections = list(unique_rfis.values())

    return render(
        request,
        "rfi_management/inspector_rfi_closure_report.html",
        {
            "period": period,
            "selected_date": selected_date,
            "start_date": start_date,
            "end_date": end_date,
            "period_label": period_label,
            "closed_inspections": closed_inspections,
            "total_closed": len(closed_inspections),
        },
    )
