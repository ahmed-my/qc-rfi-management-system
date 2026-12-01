from datetime import date

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from .forms import (
    QCUserCreationForm,
    QCUserEditForm,
    RFIAssignmentForm,
)
from .models import Assignment, RFI, UserProfile


class RoleTestMixin:
    """Shared helpers for role and account-management tests."""

    def create_user(self, username, role, supervisor=None, password="TestPass123!"):
        user = User.objects.create_user(
            username=username,
            password=password,
            first_name=username.title(),
            last_name="Test",
        )
        profile = UserProfile.objects.create(
            user=user,
            role=role,
            supervisor=supervisor,
        )
        return user, profile

    def login_as(self, user):
        self.client.force_login(user)


class UserListPermissionTests(RoleTestMixin, TestCase):
    def setUp(self):
        self.owner, self.owner_profile = self.create_user(
            "owner", UserProfile.Role.OWNER
        )
        self.admin, self.admin_profile = self.create_user(
            "admin", UserProfile.Role.ADMIN
        )
        self.supervisor_a, self.supervisor_a_profile = self.create_user(
            "supervisor_a", UserProfile.Role.SUPERVISOR
        )
        self.supervisor_b, self.supervisor_b_profile = self.create_user(
            "supervisor_b", UserProfile.Role.SUPERVISOR
        )
        self.inspector_a, self.inspector_a_profile = self.create_user(
            "inspector_a",
            UserProfile.Role.INSPECTOR,
            supervisor=self.supervisor_a_profile,
        )
        self.inspector_b, self.inspector_b_profile = self.create_user(
            "inspector_b",
            UserProfile.Role.INSPECTOR,
            supervisor=self.supervisor_b_profile,
        )
        self.client_user, self.client_profile = self.create_user(
            "client", UserProfile.Role.CLIENT
        )

        self.url = reverse("user_list")

    def get_visible_usernames(self, user):
        self.login_as(user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        return set(response.context["users"].values_list("username", flat=True))

    def test_owner_can_see_all_account_types(self):
        usernames = self.get_visible_usernames(self.owner)
        self.assertEqual(
            usernames,
            {
                "owner",
                "admin",
                "supervisor_a",
                "supervisor_b",
                "inspector_a",
                "inspector_b",
                "client",
            },
        )

    def test_admin_sees_only_supervisors_and_inspectors(self):
        usernames = self.get_visible_usernames(self.admin)
        self.assertEqual(
            usernames,
            {
                "supervisor_a",
                "supervisor_b",
                "inspector_a",
                "inspector_b",
            },
        )

    def test_supervisor_sees_only_own_inspectors(self):
        usernames = self.get_visible_usernames(self.supervisor_a)
        self.assertEqual(usernames, {"inspector_a"})

    def test_inspector_cannot_access_user_management(self):
        self.login_as(self.inspector_a)
        response = self.client.get(self.url)
        self.assertRedirects(response, reverse("dashboard"))

    def test_client_cannot_access_user_management(self):
        self.login_as(self.client_user)
        response = self.client.get(self.url)
        self.assertRedirects(response, reverse("dashboard"))


class UserFormRoleTests(RoleTestMixin, TestCase):
    def setUp(self):
        self.owner, self.owner_profile = self.create_user(
            "owner", UserProfile.Role.OWNER
        )
        self.admin, self.admin_profile = self.create_user(
            "admin", UserProfile.Role.ADMIN
        )
        self.supervisor, self.supervisor_profile = self.create_user(
            "supervisor", UserProfile.Role.SUPERVISOR
        )
        self.inspector, self.inspector_profile = self.create_user(
            "inspector",
            UserProfile.Role.INSPECTOR,
            supervisor=self.supervisor_profile,
        )

    def test_owner_creation_form_does_not_offer_owner_role(self):
        form = QCUserCreationForm(creator_role=UserProfile.Role.OWNER)
        offered_roles = {value for value, label in form.fields["role"].choices}
        self.assertEqual(
            offered_roles,
            {
                UserProfile.Role.ADMIN,
                UserProfile.Role.SUPERVISOR,
                UserProfile.Role.INSPECTOR,
                UserProfile.Role.CLIENT,
            },
        )
        self.assertNotIn(UserProfile.Role.OWNER, offered_roles)

    def test_admin_creation_form_offers_only_supervisor_and_inspector(self):
        form = QCUserCreationForm(creator_role=UserProfile.Role.ADMIN)
        offered_roles = {value for value, label in form.fields["role"].choices}
        self.assertEqual(
            offered_roles,
            {UserProfile.Role.SUPERVISOR, UserProfile.Role.INSPECTOR},
        )

    def test_supervisor_creation_form_offers_only_inspector(self):
        form = QCUserCreationForm(creator_role=UserProfile.Role.SUPERVISOR)
        offered_roles = {value for value, label in form.fields["role"].choices}
        self.assertEqual(offered_roles, {UserProfile.Role.INSPECTOR})

    def test_admin_must_assign_supervisor_when_creating_inspector(self):
        form = QCUserCreationForm(
            data={
                "first_name": "New",
                "last_name": "Inspector",
                "username": "new_inspector",
                "password": "TestPass123!",
                "password_confirm": "TestPass123!",
                "role": UserProfile.Role.INSPECTOR,
                "is_active_qc": "on",
            },
            creator_role=UserProfile.Role.ADMIN,
        )
        self.assertFalse(form.is_valid())
        self.assertIn("supervisor", form.errors)

    def test_supervisor_edit_form_locks_inspector_to_own_supervisor(self):
        form = QCUserEditForm(
            user_instance=self.inspector,
            profile_instance=self.inspector_profile,
            editor_role=UserProfile.Role.SUPERVISOR,
        )
        self.assertEqual(
            list(form.fields["supervisor"].queryset),
            [self.supervisor_profile],
        )

    def test_supervisor_creates_inspector_automatically_linked_to_self(self):
        self.login_as(self.supervisor)

        response = self.client.post(
            reverse("user_create"),
            {
                "first_name": "New",
                "last_name": "Inspector",
                "username": "new_inspector",
                "password": "TestPass123!",
                "password_confirm": "TestPass123!",
                "role": UserProfile.Role.INSPECTOR,
                "is_active_qc": "on",
            },
        )

        self.assertRedirects(response, reverse("dashboard"))

        new_inspector = User.objects.get(username="new_inspector")
        new_profile = new_inspector.profile

        self.assertEqual(
            new_profile.role,
            UserProfile.Role.INSPECTOR,
        )

        self.assertEqual(
            new_profile.supervisor,
            self.supervisor_profile,
        )

        self.assertTrue(new_profile.is_active_qc)

    def test_admin_creates_supervisor_successfully(self):
        self.login_as(self.admin)

        response = self.client.post(
            reverse("user_create"),
            {
                "first_name": "New",
                "last_name": "Supervisor",
                "username": "new_supervisor",
                "password": "TestPass123!",
                "password_confirm": "TestPass123!",
                "role": UserProfile.Role.SUPERVISOR,
                "is_active_qc": "on",
            },
        )

        self.assertRedirects(response, reverse("user_list"))

        new_supervisor = User.objects.get(
            username="new_supervisor"
        )

        self.assertEqual(
            new_supervisor.profile.role,
            UserProfile.Role.SUPERVISOR,
        )

        self.assertIsNone(new_supervisor.profile.supervisor)
        self.assertTrue(new_supervisor.profile.is_active_qc)

    def test_admin_creates_inspector_under_selected_supervisor(self):
        self.login_as(self.admin)

        response = self.client.post(
            reverse("user_create"),
            {
                "first_name": "Assigned",
                "last_name": "Inspector",
                "username": "assigned_inspector",
                "password": "TestPass123!",
                "password_confirm": "TestPass123!",
                "role": UserProfile.Role.INSPECTOR,
                "supervisor": self.supervisor_profile.pk,
                "is_active_qc": "on",
            },
        )

        self.assertRedirects(response, reverse("user_list"))

        inspector = User.objects.get(username="assigned_inspector")

        self.assertEqual(
            inspector.profile.role,
            UserProfile.Role.INSPECTOR,
        )
        self.assertEqual(
            inspector.profile.supervisor,
            self.supervisor_profile,
        )

    def test_admin_cannot_create_client_account(self):
        self.login_as(self.admin)

        self.client.post(
            reverse("user_create"),
            {
                "first_name": "Restricted",
                "last_name": "Client",
                "username": "restricted_client",
                "password": "TestPass123!",
                "password_confirm": "TestPass123!",
                "role": UserProfile.Role.CLIENT,
            },
        )

        self.assertFalse(
            User.objects.filter(username="restricted_client").exists()
        )

    def test_supervisor_cannot_create_admin_account(self):
        self.login_as(self.supervisor)

        self.client.post(
            reverse("user_create"),
            {
                "first_name": "Restricted",
                "last_name": "Admin",
                "username": "restricted_admin",
                "password": "TestPass123!",
                "password_confirm": "TestPass123!",
                "role": UserProfile.Role.ADMIN,
            },
        )

        self.assertFalse(
            User.objects.filter(username="restricted_admin").exists()
        )

    def test_supervisor_cannot_create_client_account(self):
        self.login_as(self.supervisor)

        self.client.post(
            reverse("user_create"),
            {
                "first_name": "Restricted",
                "last_name": "Client",
                "username": "supervisor_client",
                "password": "TestPass123!",
                "password_confirm": "TestPass123!",
                "role": UserProfile.Role.CLIENT,
            },
        )

        self.assertFalse(
            User.objects.filter(username="supervisor_client").exists()
        )

    def test_admin_cannot_edit_client_account(self):
        self.login_as(self.admin)

        client_user, client_profile = self.create_user(
            "client_to_edit",
            UserProfile.Role.CLIENT,
        )

        response = self.client.get(
            reverse("user_edit", args=[client_user.id])
        )

        self.assertRedirects(response, reverse("user_list"))

        client_profile.refresh_from_db()

        self.assertEqual(
            client_profile.role,
            UserProfile.Role.CLIENT,
        )

    def test_supervisor_cannot_edit_another_supervisors_inspector(self):
        other_supervisor, other_supervisor_profile = self.create_user(
            "other_supervisor",
            UserProfile.Role.SUPERVISOR,
        )

        other_inspector, other_inspector_profile = self.create_user(
            "other_inspector",
            UserProfile.Role.INSPECTOR,
            supervisor=other_supervisor_profile,
        )

        self.login_as(self.supervisor)

        response = self.client.get(
            reverse("user_edit", args=[other_inspector.id])
        )

        self.assertEqual(response.status_code, 302)
        self.assertRedirects(response, reverse("dashboard"))

        other_inspector_profile.refresh_from_db()

        self.assertEqual(
            other_inspector_profile.supervisor,
            other_supervisor_profile,
        )

    def test_admin_cannot_edit_owner_account(self):
        self.login_as(self.admin)

        response = self.client.get(
            reverse("user_edit", args=[self.owner.id])
        )

        self.assertRedirects(response, reverse("user_list"))

        self.owner.profile.refresh_from_db()

        self.assertEqual(
            self.owner.profile.role,
            UserProfile.Role.OWNER,
        )

    def test_owner_cannot_demote_own_account(self):
        self.login_as(self.owner)

        response = self.client.post(
            reverse("user_edit", args=[self.owner.id]),
            {
                "first_name": self.owner.first_name,
                "last_name": self.owner.last_name,
                "username": self.owner.username,
                "role": UserProfile.Role.ADMIN,
            },
        )

        self.owner.profile.refresh_from_db()

        self.assertEqual(
            self.owner.profile.role,
            UserProfile.Role.OWNER,
        )

class AssignmentPermissionTests(RoleTestMixin, TestCase):
    def setUp(self):
        self.owner, self.owner_profile = self.create_user(
            "owner", UserProfile.Role.OWNER
        )
        self.admin, self.admin_profile = self.create_user(
            "admin", UserProfile.Role.ADMIN
        )
        self.supervisor_a, self.supervisor_a_profile = self.create_user(
            "supervisor_a", UserProfile.Role.SUPERVISOR
        )
        self.supervisor_b, self.supervisor_b_profile = self.create_user(
            "supervisor_b", UserProfile.Role.SUPERVISOR
        )
        self.inspector_a, self.inspector_a_profile = self.create_user(
            "inspector_a",
            UserProfile.Role.INSPECTOR,
            supervisor=self.supervisor_a_profile,
        )
        self.inspector_b, self.inspector_b_profile = self.create_user(
            "inspector_b",
            UserProfile.Role.INSPECTOR,
            supervisor=self.supervisor_b_profile,
        )

        self.rfi = RFI.objects.create(
            rfi_number="TEST-RFI-001",
            date_received=date(2026, 11, 1),
            original_planned_start=date(2026, 11, 8),
            original_planned_end=date(2026, 11, 9),
            current_planned_start=date(2026, 11, 8),
            current_planned_end=date(2026, 11, 9),
            created_by=self.supervisor_a,
        )

    def test_owner_can_select_any_active_inspector(self):
        form = RFIAssignmentForm(assigner_profile=self.owner_profile)
        available_ids = set(
            form.fields["inspector"].queryset.values_list("id", flat=True)
        )
        self.assertEqual(available_ids, {self.inspector_a.id, self.inspector_b.id})

    def test_admin_can_select_any_active_inspector(self):
        form = RFIAssignmentForm(assigner_profile=self.admin_profile)
        available_ids = set(
            form.fields["inspector"].queryset.values_list("id", flat=True)
        )
        self.assertEqual(available_ids, {self.inspector_a.id, self.inspector_b.id})

    def test_supervisor_can_select_only_own_inspectors(self):
        form = RFIAssignmentForm(assigner_profile=self.supervisor_a_profile)
        available_ids = set(
            form.fields["inspector"].queryset.values_list("id", flat=True)
        )
        self.assertEqual(available_ids, {self.inspector_a.id})

    def test_inspector_role_has_no_assignment_options(self):
        form = RFIAssignmentForm(assigner_profile=self.inspector_a_profile)
        self.assertEqual(form.fields["inspector"].queryset.count(), 0)

    def test_supervisor_can_assign_rfi_to_own_inspector(self):
        self.login_as(self.supervisor_a)
        response = self.client.post(
            reverse("rfi_assign", kwargs={"rfi_id": self.rfi.pk}),
            {"inspector": self.inspector_a.pk, "reason": "Test assignment"},
        )
        self.assertRedirects(
            response,
            reverse("rfi_detail", kwargs={"rfi_id": self.rfi.pk}),
        )
        assignment = Assignment.objects.get(rfi=self.rfi)
        self.assertEqual(assignment.inspector, self.inspector_a)
        self.assertEqual(assignment.assigned_by, self.supervisor_a)
        self.rfi.refresh_from_db()
        self.assertEqual(self.rfi.status, RFI.Status.ASSIGNED)

    def test_supervisor_cannot_assign_rfi_to_another_supervisors_inspector(self):
        self.login_as(self.supervisor_a)
        response = self.client.post(
            reverse("rfi_assign", kwargs={"rfi_id": self.rfi.pk}),
            {"inspector": self.inspector_b.pk, "reason": "Invalid assignment"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Assignment.objects.filter(rfi=self.rfi).exists())
        self.rfi.refresh_from_db()
        self.assertEqual(self.rfi.status, RFI.Status.RECEIVED)


class ClientWorkspacePermissionTests(RoleTestMixin, TestCase):
    def setUp(self):
        self.client_user, self.client_profile = self.create_user(
            "client", UserProfile.Role.CLIENT
        )
        self.inspector, self.inspector_profile = self.create_user(
            "inspector", UserProfile.Role.INSPECTOR
        )

    def test_client_can_open_client_signed_rfi_workspace(self):
        self.login_as(self.client_user)
        response = self.client.get(reverse("client_signed_rfi_list"))
        self.assertEqual(response.status_code, 200)

    def test_non_client_cannot_open_client_signed_rfi_workspace(self):
        self.login_as(self.inspector)
        response = self.client.get(reverse("client_signed_rfi_list"))
        self.assertRedirects(response, reverse("dashboard"))
