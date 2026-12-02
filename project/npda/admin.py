from io import StringIO

from django import forms
from django.conf import settings
from django.contrib import admin, messages
from django.contrib.sessions.models import Session
from django.core.exceptions import PermissionDenied
from django.core.management import CommandError, call_command
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.urls import path
from two_factor.admin import AdminSiteOTPRequiredMixin

from .general_functions.group_for_group import group_for_role
from .models import (
    AuditPeriod,
    Banner,
    EntraIDDevice,
    NPDAUser,
    OrganisationEmployer,
    PaediatricDiabetesUnit,
    Patient,
    Submission,
    Transfer,
    Visit,
    VisitActivity,
)


class AuditPeriodChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return obj.display_name()


class RecalculateExternalFieldsForm(forms.Form):
    MISSING_ONLY = "missing"
    REBUILD = "rebuild"

    audit_period = AuditPeriodChoiceField(
        label="Audit period",
        queryset=AuditPeriod.objects.order_by("-start_date"),
        to_field_name="slug",
        empty_label="Select an audit period",
    )
    mode = forms.ChoiceField(
        label="What to recalculate",
        choices=[
            (MISSING_ONLY, "Only fill in missing values"),
            (REBUILD, "Full rebuild: recalculate every patient and visit"),
        ],
        initial=MISSING_ONLY,
        widget=forms.RadioSelect,
        help_text="If a run times out, rerun with 'Only fill in missing values' until nothing is left.",
    )

    def command_options(self):
        return {
            "audit_period": self.cleaned_data["audit_period"].slug,
            "rebuild": self.cleaned_data["mode"] == self.REBUILD,
        }


class NPDAAdminSite(AdminSiteOTPRequiredMixin, admin.AdminSite):
    index_template = "admin/npda/index.html"

    def has_permission(self, request):
        if settings.LOCAL_DEV_BYPASS_2FA_AND_CAPTCHA and request.user.is_superuser:
            return True

        return super().has_permission(request)

    def get_urls(self):
        custom_urls = [
            path(
                "recalculate-external-fields/",
                self.admin_view(self.recalculate_external_fields_view),
                name="recalculate_external_fields",
            ),
        ]
        return custom_urls + super().get_urls()

    def recalculate_external_fields_view(self, request):
        if not request.user.is_superuser:
            raise PermissionDenied

        form = RecalculateExternalFieldsForm(request.POST or None)
        output = None
        confirm = False

        if request.method == "POST" and form.is_valid():
            action = request.POST.get("action")
            stdout = StringIO()

            try:
                if action == "preview":
                    call_command(
                        "recalculate_external_fields",
                        dry_run=True,
                        stdout=stdout,
                        **form.command_options(),
                    )
                    output = stdout.getvalue()
                    confirm = True
                elif action == "run":
                    call_command(
                        "recalculate_external_fields",
                        stdout=stdout,
                        stderr=stdout,
                        **form.command_options(),
                    )
                    output_lines = stdout.getvalue().strip().splitlines()
                    completion_message = (
                        output_lines[-1] if output_lines else "Command completed."
                    )
                    messages.success(request, completion_message)
                    return redirect("admin:index")
            except CommandError as error:
                messages.error(request, str(error))

        context = self.each_context(request)
        context.update(
            {
                "title": "Recalculate external fields",
                "form": form,
                "output": output,
                "confirm": confirm,
            }
        )
        return TemplateResponse(
            request,
            "admin/npda/recalculate_external_fields.html",
            context,
        )


admin.site.__class__ = NPDAAdminSite


@admin.register(OrganisationEmployer)
class OrganisationEmployerAdmin(admin.ModelAdmin):
    search_fields = (
        "pk",
        "paediatric_diabetes_unit__pz_code",
        "paediatric_diabetes_unit__parent_ods_code",
        "paediatric_diabetes_unit__parent_name",
        "npda_user__email",
        "npda_user__first_name",
        "npda_user__surname",
    )
    list_display = (
        "pk",
        "paediatric_diabetes_unit__pz_code",
        "paediatric_diabetes_unit__parent_name",
        "npda_user__email",
        "npda_user__first_name",
        "npda_user__surname",
    )


@admin.register(NPDAUser)
class NPDAUserAdmin(admin.ModelAdmin):
    search_fields = (
        "pk",
        "email__icontains",
        "first_name__icontains",
        "surname__icontains",
    )
    list_display = ("email", "first_name", "surname", "role")
    # Groups follow role (see save_model). Leaving them editable here would let
    # the admin's m2m save, which runs after save_model, undo the sync.
    exclude = ("groups",)

    def save_model(self, request, obj, form, change):
        """
        Keep the user's group in step with a role set or changed in the admin:
        role is the source of truth for national access.
        """
        sync_from_role = obj.role is not None and (
            not change or "role" in form.changed_data
        )
        super().save_model(request, obj, form, change)
        if sync_from_role:
            obj.groups.set([group_for_role(obj.role)])


@admin.register(Patient)
class PatientAdmin(admin.ModelAdmin):
    search_fields = (
        "nhs_number__icontains",
        "pk",
        "unique_reference_number__icontains",
    )


@admin.register(PaediatricDiabetesUnit)
class PaediatricDiabetesUnitAdmin(admin.ModelAdmin):
    search_fields = (
        "pk",
        "pz_code",
        "parent_ods_code",
        "parent_name",
    )
    list_display = (
        "pz_code",
        "parent_ods_code",
        "parent_name",
        "active",
    )
    ordering = ("parent_name",)


@admin.register(Transfer)
class TransferAdmin(admin.ModelAdmin):
    search_fields = ("paediatric_diabetes_unit", "patient", "pk")


@admin.register(Visit)
class VisitAdmin(admin.ModelAdmin):
    search_fields = ("visit_date", "pk")


@admin.register(VisitActivity)
class VisitActivityAdmin(admin.ModelAdmin):
    search_fields = ("activity_datetime", "pk", "ip_address")
    ordering = ("-activity_datetime",)


@admin.register(EntraIDDevice)
class EntraIDDeviceAdmin(admin.ModelAdmin):
    # Deleting a row unbinds the Microsoft account from the user, so their next
    # Entra ID sign in binds afresh
    list_display = ("user", "entra_object_id", "confirmed", "last_used_at")
    search_fields = ("user__email", "entra_object_id")
    readonly_fields = ("entra_object_id", "created_at", "last_used_at")


@admin.register(Submission)
class SubmissionAdmin(admin.ModelAdmin):
    search_fields = ["pk"]


@admin.register(AuditPeriod)
class AuditPeriodAdmin(admin.ModelAdmin):
    pass


@admin.register(Banner)
class BannerAdmin(admin.ModelAdmin):
    search_fields = ["pk"]


@admin.register(Session)
class SessionAdmin(admin.ModelAdmin):
    list_display = [
        "session_key",
        "user_id",
        "pz_code",
        "expire_date",
    ]

    def session_data(self, obj):
        return obj.get_decoded()

    session_data.short_description = "Session Data"

    # Define the fields to be displayed in the admin panel
    def user_id(self, obj):
        return self.session_data(obj).get("_auth_user_id", "N/A")

    def pz_code(self, obj):
        return self.session_data(obj).get("pz_code", "N/A")

    user_id.short_description = "User ID"
    pz_code.short_description = "PZ Code"


admin.site.site_header = "RCPCH National Paediatric Diabetes Audit Admin"
admin.site.site_title = "RCPCH National Paediatric Diabetes Audit Admin"
admin.site.index_title = "RCPCH National Paediatric Diabetes Audit"
admin.site.site_url = "/"
