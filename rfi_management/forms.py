from django import forms
from django.contrib.auth.forms import AuthenticationForm, SetPasswordForm
from django.contrib.auth.models import User
from django.utils import timezone

from .models import (
    RFI,
    UserProfile,
    Assignment,
    Inspection,
    ItemResult,
    PunchList,
    PunchItem,
    ClientSignedRFI,
)

class LoginForm(AuthenticationForm):
    """
    Login form for the QC RFI Management System.
    """

    username = forms.CharField(
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "Username",
                "autocomplete": "username",
            }
        )
    )

    password = forms.CharField(
        widget=forms.PasswordInput(
            attrs={
                "class": "form-control",
                "placeholder": "Password",
                "autocomplete": "current-password",
            }
        )
    )


class QCUserCreationForm(forms.Form):
    """
    Create a Django user together with their QC profile.
    """

    first_name = forms.CharField(
        max_length=150,
        required=False,
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "First name",
            }
        ),
    )

    last_name = forms.CharField(
        max_length=150,
        required=False,
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "Last name",
            }
        ),
    )

    username = forms.CharField(
        max_length=150,
        required=True,
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "Username",
                "autocomplete": "off",
            }
        ),
    )

    password = forms.CharField(
        min_length=8,
        required=True,
        widget=forms.PasswordInput(
            attrs={
                "class": "form-control",
                "placeholder": "Password",
                "autocomplete": "new-password",
            }
        ),
    )

    password_confirm = forms.CharField(
        min_length=8,
        required=True,
        widget=forms.PasswordInput(
            attrs={
                "class": "form-control",
                "placeholder": "Confirm password",
                "autocomplete": "new-password",
            }
        ),
    )

    role = forms.ChoiceField(
        choices=[],
        widget=forms.Select(
            attrs={
                "class": "form-control",
            }
        ),
    )

    supervisor = forms.ModelChoiceField(
        queryset=UserProfile.objects.none(),
        required=False,
        label="Assign Supervisor",
        empty_label="Select a Supervisor",
        widget=forms.Select(
            attrs={
                "class": "form-control",
            }
        ),
    )

    is_active_qc = forms.BooleanField(
        required=False,
        initial=True,
        label="QC access active",
    )

    def __init__(self, *args, creator_role=None, **kwargs):
        super().__init__(*args, **kwargs)

        self.creator_role = creator_role
        if creator_role in [
            UserProfile.Role.OWNER,
            UserProfile.Role.ADMIN,
        ]:
            self.fields["supervisor"].queryset = (
                UserProfile.objects.filter(
                    role=UserProfile.Role.SUPERVISOR,
                    is_active_qc=True,
                    user__is_active=True,
                )
                .select_related("user")
                .order_by("user__first_name", "user__last_name")
            )

        else:
            self.fields["supervisor"].widget = forms.HiddenInput()

        if creator_role == UserProfile.Role.OWNER:
            allowed_roles = [
                UserProfile.Role.ADMIN,
                UserProfile.Role.SUPERVISOR,
                UserProfile.Role.INSPECTOR,
                UserProfile.Role.CLIENT,
            ]

        elif creator_role == UserProfile.Role.ADMIN:
            allowed_roles = [
                UserProfile.Role.SUPERVISOR,
                UserProfile.Role.INSPECTOR,
            ]

        elif creator_role == UserProfile.Role.SUPERVISOR:
            allowed_roles = [
                UserProfile.Role.INSPECTOR,
            ]

        else:
            allowed_roles = []

        self.fields["role"].choices = [
            (role, UserProfile.Role(role).label)
            for role in allowed_roles
        ]

    def clean_username(self):
        username = self.cleaned_data["username"].strip()

        if User.objects.filter(username__iexact=username).exists():
            raise forms.ValidationError(
                "A user with this username already exists."
            )

        return username

    def clean(self):
        cleaned_data = super().clean()

        password = cleaned_data.get("password")
        password_confirm = cleaned_data.get("password_confirm")
        role = cleaned_data.get("role")
        supervisor = cleaned_data.get("supervisor")

        if password and password_confirm and password != password_confirm:
            self.add_error(
                "password_confirm",
                "The passwords do not match.",
            )

        if (
            role == UserProfile.Role.INSPECTOR
            and self.creator_role in [
                UserProfile.Role.OWNER,
                UserProfile.Role.ADMIN,
            ]
            and not supervisor
        ):
            self.add_error(
                "supervisor",
                "Please assign this Inspector to a Supervisor.",
            )

        if role != UserProfile.Role.INSPECTOR and supervisor:
            self.add_error(
                "supervisor",
                "Only Inspectors can be assigned to a Supervisor.",
            )

        return cleaned_data



class QCUserEditForm(forms.Form):
    """
    Edit an existing QC user's information according to the
    editor's role and account-management permissions.
    """

    first_name = forms.CharField(
        max_length=150,
        required=True,
        widget=forms.TextInput(attrs={
            "class": "form-control",
            "placeholder": "First name",
        }),
    )

    last_name = forms.CharField(
        max_length=150,
        required=True,
        widget=forms.TextInput(attrs={
            "class": "form-control",
            "placeholder": "Last name",
        }),
    )

    username = forms.CharField(
        max_length=150,
        required=True,
        widget=forms.TextInput(attrs={
            "class": "form-control",
            "placeholder": "Username",
        }),
    )

    role = forms.ChoiceField(
        choices=[],
        widget=forms.Select(attrs={
            "class": "form-control",
        }),
    )

    supervisor = forms.ModelChoiceField(
        queryset=UserProfile.objects.none(),
        required=False,
        label="Assign Supervisor",
        empty_label="Select a Supervisor",
        widget=forms.Select(attrs={
            "class": "form-control",
        }),
    )

    is_active_qc = forms.BooleanField(
        required=False,
        label="QC access active",
    )

    def __init__(
        self,
        *args,
        user_instance=None,
        profile_instance=None,
        editor_role=None,
        **kwargs
    ):
        super().__init__(*args, **kwargs)

        self.user_instance = user_instance
        self.profile_instance = profile_instance
        self.editor_role = editor_role

        target_role = (
            profile_instance.role if profile_instance else None
        )

        if editor_role == UserProfile.Role.OWNER:
            allowed_roles = [
                UserProfile.Role.ADMIN,
                UserProfile.Role.SUPERVISOR,
                UserProfile.Role.INSPECTOR,
                UserProfile.Role.CLIENT,
            ]

        elif editor_role == UserProfile.Role.ADMIN:
            allowed_roles = [
                UserProfile.Role.SUPERVISOR,
                UserProfile.Role.INSPECTOR,
            ]

        elif editor_role == UserProfile.Role.SUPERVISOR:
            allowed_roles = [
                UserProfile.Role.INSPECTOR,
            ]

        else:
            allowed_roles = []

        # An Owner account cannot be demoted through this form.
        if target_role == UserProfile.Role.OWNER:
            self.fields["role"].choices = [
                (UserProfile.Role.OWNER, "Owner")
            ]
            self.fields["role"].initial = UserProfile.Role.OWNER
            self.fields["role"].disabled = True

        else:
            self.fields["role"].choices = [
                (role, UserProfile.Role(role).label)
                for role in allowed_roles
            ]

        if editor_role in [
            UserProfile.Role.OWNER,
            UserProfile.Role.ADMIN,
        ]:
            self.fields["supervisor"].queryset = (
                UserProfile.objects.filter(
                    role=UserProfile.Role.SUPERVISOR
                )
                .select_related("user")
                .order_by("user__first_name", "user__last_name")
            )

        elif editor_role == UserProfile.Role.SUPERVISOR:
            self.fields["supervisor"].queryset = (
                UserProfile.objects.filter(
                    pk=profile_instance.supervisor_id,
                    role=UserProfile.Role.SUPERVISOR,
                )
            )
            self.fields["supervisor"].initial = (
                profile_instance.supervisor
            )
            self.fields["supervisor"].widget = forms.HiddenInput()

        if profile_instance:
            self.fields["supervisor"].initial = (
                profile_instance.supervisor
            )

    def clean_username(self):
        username = self.cleaned_data["username"].strip()

        queryset = User.objects.filter(
            username__iexact=username
        )

        if self.user_instance:
            queryset = queryset.exclude(
                pk=self.user_instance.pk
            )

        if queryset.exists():
            raise forms.ValidationError(
                "A user with this username already exists."
            )

        return username

    def clean(self):
        cleaned_data = super().clean()

        role = cleaned_data.get("role")
        supervisor = cleaned_data.get("supervisor")

        if (
            role == UserProfile.Role.INSPECTOR
            and self.editor_role in [
                UserProfile.Role.OWNER,
                UserProfile.Role.ADMIN,
            ]
            and not supervisor
        ):
            self.add_error(
                "supervisor",
                "Please assign this Inspector to a Supervisor.",
            )

        if (
            self.editor_role == UserProfile.Role.SUPERVISOR
            and role == UserProfile.Role.INSPECTOR
            and supervisor != self.profile_instance
        ):
            self.add_error(
                "supervisor",
                "You can only manage Inspectors under your supervision.",
            )

        if role != UserProfile.Role.INSPECTOR and supervisor:
            self.add_error(
                "supervisor",
                "Only Inspectors can be assigned to a Supervisor.",
            )

        return cleaned_data


class QCSetPasswordForm(SetPasswordForm):
    """
    Administrator form for changing another user's password.
    """

    new_password1 = forms.CharField(
        label="New password",
        min_length=8,
        widget=forms.PasswordInput(
            attrs={
                "class": "form-control",
                "placeholder": "New password",
                "autocomplete": "new-password",
            }
        ),
    )

    new_password2 = forms.CharField(
        label="Confirm new password",
        min_length=8,
        widget=forms.PasswordInput(
            attrs={
                "class": "form-control",
                "placeholder": "Confirm new password",
                "autocomplete": "new-password",
            }
        ),
    )



class RFIRegistrationForm(forms.ModelForm):
    """
    Simplified form used by QC supervisors to register a newly
    received RFI.
    """

    class Meta:
        model = RFI

        fields = [
            "rfi_number",
            "inspection_activity",
            "itp_document",
            "form_code",
            "number_of_inspection_items",
            "date_received",
            "original_planned_start",
            "original_planned_end",
        ]

        widgets = {
            "rfi_number": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "Enter RFI number",
                }
            ),

            "inspection_activity": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "placeholder": "Describe the inspection activity",
                    "rows": 3,
                }
            ),

            "itp_document": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "Enter document code (optional)",
                }
            ),

            "form_code": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "Enter form code (optional)",
                }
            ),

            "number_of_inspection_items": forms.NumberInput(
                attrs={
                    "class": "form-control",
                    "min": 1,
                    "step": 1,
                    "placeholder": "Enter number of inspection items",
                }
            ),

            "date_received": forms.DateInput(
                attrs={
                    "class": "form-control",
                    "type": "date",
                }
            ),

            "original_planned_start": forms.DateInput(
                attrs={
                    "class": "form-control",
                    "type": "date",
                }
            ),

            "original_planned_end": forms.DateInput(
                attrs={
                    "class": "form-control",
                    "type": "date",
                }
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        for field_name in self.fields:
            self.fields[field_name].required = True

        self.fields["itp_document"].required = False
        self.fields["form_code"].required = False
        self.fields["number_of_inspection_items"].required = False

    def clean(self):
        cleaned_data = super().clean()

        planned_start = cleaned_data.get("original_planned_start")
        planned_end = cleaned_data.get("original_planned_end")

        if planned_start and planned_end:
            if planned_end < planned_start:
                self.add_error(
                    "original_planned_end",
                    "The planned end date cannot be before the planned start date."
                )

        return cleaned_data

    def clean_rfi_number(self):
        rfi_number = self.cleaned_data.get("rfi_number", "").strip()

        if RFI.objects.filter(
            rfi_number__iexact=rfi_number
        ).exists():
            raise forms.ValidationError(
                "An RFI with this number has already been registered."
            )

        return rfi_number


class RFIAssignmentForm(forms.ModelForm):

    class Meta:
        model = Assignment
        fields = ["inspector", "reason"]

        widgets = {
            "inspector": forms.Select(
                attrs={"class": "form-control"}
            ),
            "reason": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "rows": 3,
                    "placeholder": "Optional assignment note or reason",
                }
            ),
        }

    def __init__(self, *args, **kwargs):
        assigner_profile = kwargs.pop("assigner_profile", None)

        super().__init__(*args, **kwargs)

        inspectors = UserProfile.objects.filter(
            role=UserProfile.Role.INSPECTOR,
            is_active_qc=True,
            user__is_active=True,
        )

        # OWNER and ADMIN can assign to any active Inspector.
        if assigner_profile and assigner_profile.role in [
            UserProfile.Role.OWNER,
            UserProfile.Role.ADMIN,
        ]:
            pass

        # SUPERVISOR can assign only to their own Inspectors.
        elif (
            assigner_profile
            and assigner_profile.role == UserProfile.Role.SUPERVISOR
        ):
            inspectors = inspectors.filter(
                supervisor=assigner_profile
            )

        # All other roles receive no eligible Inspectors.
        else:
            inspectors = inspectors.none()

        inspectors = inspectors.select_related(
            "user"
        ).order_by(
            "user__first_name",
            "user__last_name",
            "user__username",
        )

        # Restrict the actual ModelChoiceField queryset.
        self.fields["inspector"].queryset = User.objects.filter(
            profile__in=inspectors
        )

        self.fields["inspector"].label = "QC Inspector"


class StartInspectionForm(forms.Form):
    inspection_date = forms.DateField(
        widget=forms.DateInput(
            attrs={
                "class": "form-control",
                "type": "date",
            }
        ),
        label="Inspection Date",
    )

    start_time = forms.TimeField(
        widget=forms.TimeInput(
            attrs={
                "class": "form-control",
                "type": "time",
            }
        ),
        label="Start Time",
    )

    def __init__(self, *args, rfi=None, **kwargs):
        super().__init__(*args, **kwargs)

        self.rfi = rfi

    def clean_inspection_date(self):
        inspection_date = self.cleaned_data["inspection_date"]

        if self.rfi is None:
            raise forms.ValidationError(
                "The RFI could not be determined."
            )

        if inspection_date < self.rfi.current_planned_start:
            raise forms.ValidationError(
                (
                    "The inspection date cannot be before the "
                    "current Inspection Planned Period."
                )
            )

        if inspection_date > self.rfi.current_planned_end:
            raise forms.ValidationError(
                (
                    "The inspection date is outside the current "
                    "Inspection Planned Period. The RFI has expired "
                    "for inspection and must be renewed by the supervisor."
                )
            )

        return inspection_date


class RFIRenewalForm(forms.Form):
    new_start = forms.DateField(
        label="New Planned Start Date",
        widget=forms.DateInput(attrs={
            "type": "date",
            "class": "form-control",
        }),
    )

    new_end = forms.DateField(
        label="New Planned End Date",
        widget=forms.DateInput(attrs={
            "type": "date",
            "class": "form-control",
        }),
    )

    reason = forms.CharField(
        label="Reason for Renewal",
        widget=forms.Textarea(attrs={
            "class": "form-control",
            "rows": 4,
            "placeholder": "Explain why the inspection period needs renewal.",
        }),
    )

    def clean(self):
        cleaned_data = super().clean()
        new_start = cleaned_data.get("new_start")
        new_end = cleaned_data.get("new_end")

        if new_start and new_end and new_end < new_start:
            self.add_error(
                "new_end",
                "The planned end date cannot be before the start date."
            )

        return cleaned_data


class ReturnToSupervisorForm(forms.Form):
    reason = forms.CharField(
        label="Reason for Returning to Supervisor",
        widget=forms.Textarea(attrs={
            "class": "form-control",
            "rows": 4,
            "placeholder": "Explain why this RFI is being returned to the supervisor.",
        }),
    )



class InspectionForm(forms.ModelForm):

    class Meta:
        model = Inspection

        fields = [
            "inspection_date",
            "start_time",
            "overall_result",
            "return_reason",
            "remarks",
        ]

        widgets = {
            "inspection_date": forms.DateInput(
                attrs={
                    "type": "date",
                    "class": "form-control",
                }
            ),
            "start_time": forms.TimeInput(
                attrs={
                    "type": "time",
                    "class": "form-control",
                }
            ),
            "overall_result": forms.Select(
                attrs={
                    "class": "form-control",
                    "id": "id_overall_result",
                }
            ),
            "return_reason": forms.Select(
                attrs={
                    "class": "form-control",
                    "id": "id_return_reason",
                }
            ),
            "remarks": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "rows": 4,
                    "placeholder": "Enter inspection remarks",
                }
            ),
        }

        labels = {
            "inspection_date": "Inspection Date",
            "start_time": "Start Time",
            "overall_result": "Inspection Result",
            "return_reason": "Reason for Returning to Construction",
            "remarks": "Remarks",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.fields["inspection_date"].required = True
        self.fields["start_time"].required = True
        self.fields["overall_result"].required = False
        self.fields["return_reason"].required = False
        self.fields["return_reason"].empty_label = (
            "Select Reason for Return"
        )
        self.fields["remarks"].required = False

        if self.instance and self.instance.pk:
            self.fields["inspection_date"].disabled = True
            self.fields["start_time"].disabled = True

    def clean(self):
        cleaned_data = super().clean()

        overall_result = cleaned_data.get("overall_result")
        return_reason = cleaned_data.get("return_reason")

        if (
            overall_result == Inspection.ExecutionResult.RETURNED
            and not return_reason
        ):
            self.add_error(
                "return_reason",
                "Please select the reason for returning this RFI to Construction."
            )

        if (
            overall_result != Inspection.ExecutionResult.RETURNED
            and return_reason
        ):
            self.add_error(
                "return_reason",
                "A return reason can only be selected when the inspection result is Returned to Construction."
            )

        return cleaned_data


class ItemResultForm(forms.Form):

    done_code = forms.ChoiceField(
        required=False,
        label="Done (*)",
        choices=[
            ("", "Select Done Code"),
            *ItemResult.DoneCode.choices,
        ],
        widget=forms.Select(
            attrs={"class": "form-control"}
        ),
    )

    failed_code = forms.ChoiceField(
        required=False,
        label="Failed (**)",
        choices=[
            ("", "Select Failed Code"),
            *ItemResult.FailedCode.choices,
        ],
        widget=forms.Select(
            attrs={"class": "form-control"}
        ),
    )

    remarks = forms.CharField(
        required=False,
        label="Remarks",
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "rows": 2,
                "placeholder": "Optional remarks",
            }
        ),
    )

    def clean(self):
        cleaned_data = super().clean()

        done_code = cleaned_data.get("done_code")
        failed_code = cleaned_data.get("failed_code")

        if done_code and failed_code:
            raise forms.ValidationError(
                "Select either a Done code or a Failed code, not both."
            )

        return cleaned_data


class PunchListCreateForm(forms.ModelForm):
    class Meta:
        model = PunchList
        fields = ["punch_list_number", "date_created", "remarks"]
        widgets = {
            "punch_list_number": forms.TextInput(attrs={
                "class": "form-control",
                "placeholder": "Optional — leave blank to generate automatically",
            }),
            "date_created": forms.DateInput(attrs={
                "class": "form-control",
                "type": "date",
            }),
            "remarks": forms.Textarea(attrs={
                "class": "form-control",
                "rows": 3,
                "placeholder": "Enter punch list remarks",
            }),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["punch_list_number"].required = False
        self.fields["date_created"].initial = timezone.localdate()


class PunchItemCreateForm(forms.ModelForm):

    class Meta:
        model = PunchItem
        fields = [
            "item_number",
            "item_tag",
            "description",
            "category",
            "action_code",
            "action",
            "responsible_party",
            "target_date",
        ]

        widgets = {
            "item_number": forms.NumberInput(
                attrs={"class": "form-control", "min": 1}
            ),
            "item_tag": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "Item tag (optional)",
                }
            ),
            "description": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "rows": 3,
                    "placeholder": "Describe the outstanding item",
                }
            ),
            "category": forms.Select(
                attrs={"class": "form-control"}
            ),
            "action_code": forms.Select(
                attrs={"class": "form-control"}
            ),
            "action": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "rows": 3,
                    "placeholder": "Required corrective action",
                }
            ),
            "responsible_party": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "Responsible party",
                }
            ),
            "target_date": forms.DateInput(
                attrs={
                    "class": "form-control",
                    "type": "date",
                }
            ),
        }



class ClientSignedRFIForm(forms.ModelForm):

    rfi_activity = forms.CharField(
        required=True,
        label="RFI Activity",
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "rows": 4,
                "placeholder": "Describe the inspection activity carried out",
            }
        ),
    )

    number_of_items_inspected = forms.IntegerField(
        required=True,
        min_value=1,
        label="Number of Items Inspected",
        widget=forms.NumberInput(
            attrs={
                "class": "form-control",
                "min": 1,
                "step": 1,
                "placeholder": "Enter number of items inspected",
            }
        ),
    )

    class Meta:
        model = ClientSignedRFI
        fields = [
            "rfi_number",
            "rfi_activity",
            "number_of_items_inspected",
            "signed_copy",
        ]

        widgets = {
            "rfi_number": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "Enter the RFI number",
                }
            ),
            "signed_copy": forms.ClearableFileInput(
                attrs={
                    "class": "form-control",
                    "accept": ".pdf,.jpg,.jpeg,.png",
                }
            ),
        }

    def clean_rfi_number(self):
        rfi_number = self.cleaned_data["rfi_number"].strip()

        if not rfi_number:
            raise forms.ValidationError("Please enter an RFI number.")

        return rfi_number
