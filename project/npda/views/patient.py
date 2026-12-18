# python imports
import json
import logging

# Third party imports
import nhs_number

# Django imports
from django.apps import apps
from django.contrib import messages
from django.contrib.auth.mixins import PermissionRequiredMixin
from django.contrib.gis.db.models.functions import Distance
from django.contrib.messages.views import SuccessMessageMixin
from django.core.exceptions import ValidationError
from django.db.models import (
    BooleanField,
    Case,
    Count,
    Exists,
    F,
    FloatField,
    Max,
    OuterRef,
    Q,
    Value,
    When,
)
from django.forms import BaseForm
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse_lazy
from django.utils import timezone
from django.views.generic import CreateView, DeleteView, ListView, UpdateView

# Third party imports
# Project imports
from project.npda.general_functions import (
    data_breadcrumbs,
    patient_breadcrumbs,
    retrieve_quarter_for_date,
    visit_falls_within_audit_period_Q_object,
)
from project.npda.models import NPDAUser, Patient, Submission
from project.npda.models.patientsubmission import PatientSubmission
from project.npda.models.transfer import Transfer

# RCPCH imports
from ..forms.patient_form import PatientForm
from .mixins import (
    CheckCanCompleteQuestionnaireMixin,
    CheckCurrentAuditYearMixin,
    LoginAndOTPRequiredMixin,
    PDUPermissionMixin,
    QuestionnaireContextMixin,
)

logger = logging.getLogger(__name__)


class PatientListView(
    LoginAndOTPRequiredMixin,
    PDUPermissionMixin,
    PermissionRequiredMixin,
    QuestionnaireContextMixin,
    ListView,
):
    permission_required = "npda.view_patient"
    permission_denied_message = "You do not have the appropriate permissions to access this page/feature. Contact your Coordinator for assistance."
    model = Patient
    template_name = "patients.html"
    paginate_by = 50

    def split_search_string(self, search_string) -> [str]:
        """
        Split string at comma and return as a list
        """
        return [
            nhs_number.standardise_format(term.strip()) or term
            for term in search_string.split(",")
        ]

    def get_sort_by(self):
        sort_by_param = self.request.GET.get("sort_by")
        sort_param = self.request.GET.get("sort")

        sort_by = None

        # Check we are sorting by a fixed set of fields rather than the full Django __ notation
        # Note that sorting by sex or diabetes_type is hard as the key is an integer, not a string
        if sort_by_param in [
            "nhs_number",
            "unique_reference_number",
            "index_of_multiple_deprivation_quintile",
            "distance_from_lead_organisation",
            "date_of_birth",
        ]:
            sort_by = sort_by_param

        sort_by = f"-{sort_by}" if sort_param == "desc" else sort_by

        return sort_by

    def get_queryset(self):
        patient_queryset = super().get_queryset()

        filtered_patients = Q(
            submissions__submission_active=True,
            submissions__audit_period=self.audit_period,
        )

        # filter by contents of the search bar
        search = self.request.GET.get("search-input")
        if search:
            search_terms = self.split_search_string(search)

            combined_q = Q()  # Initialize an empty Q object

            for item in search_terms:
                item_q = (
                    Q(nhs_number__icontains=item)
                    | Q(unique_reference_number__icontains=item)
                    | Q(pk__icontains=item)
                )
                combined_q |= item_q  # Combine with OR

            if combined_q:  # Check if any search terms were provided
                filtered_patients &= combined_q  # Apply the combined OR query

        filtered_patients &= Q(
            submissions__paediatric_diabetes_unit__pz_code=self.pdu.pz_code
        )

        patient_queryset = patient_queryset.filter(filtered_patients)

        this_audit_year_visits = visit_falls_within_audit_period_Q_object(
            audit_start_date=self.audit_period.start_date,
            prepend_query_path="visit",
        )

        audit_range = (self.audit_period.start_date, self.audit_period.end_date)

        patient_queryset = patient_queryset.annotate(
            audit_year=F("submissions__audit_period__start_date__year"),
            visit_error_count=Count(
                Case(When(this_audit_year_visits & Q(visit__is_valid=False), then=1))
            ),
            visits_this_audit_year=Count(this_audit_year_visits),
            incomplete_full_year_of_care=Case(
                # Diagnosed within the audit year
                When(
                    Q(diagnosis_date__range=audit_range),
                    then=True,
                ),
                # Transferred out during the audit year
                When(
                    Exists(
                        Transfer.objects.filter(
                            patient=OuterRef("pk"),
                            date_leaving_service__range=audit_range,
                        )
                    ),
                    then=True,
                ),
                default=False,
                output_field=BooleanField(),
            ),
            last_upload_date=Max("submissions__submission_date"),
            most_recent_visit_date=Max("visit__visit_date"),
            # PDUs created manually (eg in the admin) may have no
            # geocoordinates, which Distance cannot accept - annotate NULL
            # instead so the column can still be sorted on and renders as "-"
            distance_from_lead_organisation=(
                Distance(
                    "location_wgs84",
                    self.pdu.lead_organisation_geocoordinates,
                )
                if self.pdu.lead_organisation_geocoordinates
                else Value(None, output_field=FloatField())
            ),
        )

        sort_by = self.get_sort_by()

        if sort_by:
            patient_queryset = patient_queryset.order_by(sort_by)
        else:
            patient_queryset = patient_queryset.order_by(
                "is_valid",  # Patient model has errors
                "-visit_error_count",  # Any Visits associated to the patient have errors
                "incomplete_full_year_of_care",
            )

        return patient_queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        context["pdu"] = self.pdu

        context["breadcrumbs"] = [
            {"label": "Patient Data", "href": self.data_reverse("pdu-patients")}
        ]

        submission = None
        submission_error_count = 0
        fatal_error_csv_rows = []

        submission = Submission.objects.get_submission_for_request(
            self.pdu, self.audit_period
        )
        last_submission = Submission.objects.get_submission_for_request(
            self.pdu, self.audit_period.previous_audit_period()
        )

        if submission and submission.errors:
            submission_errors = json.loads(submission.errors)

            for errors_for_visit in submission_errors.values():
                for errors_for_field in errors_for_visit.values():
                    submission_error_count += len(errors_for_field)

            # Rows that failed to save at all are recorded under the __fatal__
            # sentinel field (see csv_upload). Convert to the 1-based CSV row
            # numbers used in the data quality report: stored indices are
            # 0-based and row 1 is the header.
            fatal_error_csv_rows = sorted(
                int(row_index) + 2
                for row_index, errors_for_row in submission_errors.items()
                if "__fatal__" in errors_for_row
            )

        context["submission"] = submission
        context["last_submission"] = last_submission
        if not submission:
            user = self.request.user
            editable = self.audit_period.is_allowed_to_edit(user)
            closed = "You cannot enter data because this audit period is closed."
            restricted = "Your role does not allow you to submit data."
            if not editable:
                context["submission_notice"] = closed
            elif not user.has_perm("npda.can_submit_csv") and not user.has_perm(
                "npda.add_patient"
            ):
                context["submission_notice"] = restricted
            context["upload_allowed"] = editable and user.has_perm(
                "npda.can_submit_csv"
            )
            context["start_allowed"] = editable and user.has_perm("npda.add_patient")
            context["copy_allowed"] = self.audit_period.can_start_questionnaire(user)
        context["fatal_error_csv_rows"] = fatal_error_csv_rows
        context["submission_valid_count"] = (
            context["paginator"].count - submission_error_count
        )
        context["submission_error_count"] = submission_error_count

        context["pz_code"] = self.pdu.pz_code
        context["audit_period"] = self.audit_period
        context["current_page"] = self.request.GET.get("page", 1)
        context["sort_by"] = self.get_sort_by()

        seen_first_error = False
        seen_first_valid = False
        seen_first_valid_incomplete_full_year = False

        context["search_input_list"] = self.split_search_string(
            search_string=self.request.GET.get("search-input", "")
        )

        # Add extra fields to the patient that we can't add to the query. This is ok because the queryset will be max the page size.
        for patient in context["page_obj"]:
            # Signpost the latest quarter
            if patient.most_recent_visit_date is not None:
                patient.latest_quarter = retrieve_quarter_for_date(
                    patient.most_recent_visit_date
                )

        self.annotate_page_with_transfers_and_duplicates(context["page_obj"])

        seen_first_error = False
        seen_first_valid = False
        seen_first_valid_incomplete_full_year = False

        # Highlight the separation between categories of patients unless we are sorting by a particular field.
        # Each category could be empty.
        if not context["sort_by"]:
            for patient in context["page_obj"]:
                # Patients with records that need fixing or have visits that need fixing
                # This could include patients with an incomplete year of care
                if not patient.is_valid or patient.visit_error_count > 0:
                    if not seen_first_error:
                        patient.is_first_error = True
                        seen_first_error = True
                else:
                    if (
                        not seen_first_valid_incomplete_full_year
                        and patient.incomplete_full_year_of_care
                    ):
                        patient.is_first_valid_incomplete_full_year = True

                        seen_first_valid_incomplete_full_year = True
                        # Edge case: all the valid patients could have an incomplete year of care
                        seen_first_valid = True
                    elif not seen_first_valid:
                        patient.is_first_valid = True
                        seen_first_valid = True

        return context

    def annotate_page_with_transfers_and_duplicates(self, page_patients):
        """
        Set, for every patient on the page:
          - in_transfer: they left this PDU during the audit period
          - other_active_submission_pdus: other PDUs with an active submission
            for this audit period containing the same NHS number / URN

        Done in two queries for the whole page rather than calling the
        per-instance Patient methods from the template, which ran several
        queries per row.
        """
        patients = list(page_patients)
        if not patients:
            return

        audit_range = (self.audit_period.start_date, self.audit_period.end_date)

        transferring_patient_ids = set(
            Transfer.objects.filter(
                patient__in=patients,
                date_leaving_service__range=audit_range,
            ).values_list("patient_id", flat=True)
        )

        nhs_numbers = {p.nhs_number for p in patients if p.nhs_number}
        urns = {
            p.unique_reference_number for p in patients if p.unique_reference_number
        }

        other_pdus_by_identifier = {}
        matches = (
            ()
            if not (nhs_numbers or urns)
            else (
                PatientSubmission.objects.filter(
                    Q(patient__nhs_number__in=nhs_numbers)
                    | Q(patient__unique_reference_number__in=urns),
                    submission__audit_period=self.audit_period,
                    submission__submission_active=True,
                )
                .exclude(submission__paediatric_diabetes_unit=self.pdu)
                .values_list(
                    "patient__nhs_number",
                    "patient__unique_reference_number",
                    "submission__paediatric_diabetes_unit__pz_code",
                )
                .distinct()
            )
        )
        # Match on the (NHS number, URN) pair, as Patient's own methods do.
        for nhs, urn, pz_code in matches:
            other_pdus_by_identifier.setdefault((nhs, urn), []).append(pz_code)

        for patient in patients:
            patient.in_transfer = patient.pk in transferring_patient_ids
            patient.other_active_submission_pdus = sorted(
                other_pdus_by_identifier.get(
                    (patient.nhs_number, patient.unique_reference_number), []
                )
            )

    def get(self, request, *args: str, **kwargs) -> HttpResponse:
        response = super().get(request, *args, **kwargs)

        if request.htmx:
            # Reuse the context already built by ListView.get rather than
            # building it (and running all its queries) a second time.
            response.template_name = "partials/patient_table.html"

        return response


class PatientCreateView(
    LoginAndOTPRequiredMixin,
    PermissionRequiredMixin,
    SuccessMessageMixin,
    PDUPermissionMixin,
    CheckCurrentAuditYearMixin,
    CheckCanCompleteQuestionnaireMixin,
    CreateView,
):
    """
    Handle creation of new patient in audit - should link the patient to the current audit year and the logged in user's PDU
    Note that patients can only be created in the current audit year
    """

    permission_required = "npda.add_patient"
    permission_denied_message = "You do not have the appropriate permissions to access this page/feature. Contact your Coordinator for assistance."
    model = Patient
    form_class = PatientForm
    success_message = "New child record created successfully"

    def get_success_url(self):
        return self.data_reverse("pdu-patients")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["paediatric_diabetes_unit"] = self.pdu
        kwargs["audit_period"] = self.audit_period
        # Get override_postcode from POST data if available
        if self.request.method in ("POST", "PUT"):
            kwargs["override_postcode"] = (
                self.request.POST.get("override_postcode", "false") == "true"
            )
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        title = (
            f"Add New Child to {self.pdu.lead_organisation_name}  ({self.pdu.pz_code})"
        )
        context["pdu"] = self.pdu
        context["title"] = title
        context["button_title"] = "Create New Child Patient Record"
        context["form_method"] = "create"
        context["override_postcode"] = False
        context["breadcrumbs"] = data_breadcrumbs(
            self.pdu,
            self.audit_period,
            [
                ("Patient Data", "pdu-patients"),
                ("Add patient", "pdu-patient-add"),
            ],
        )
        return context

    def form_invalid(self, form):
        context = self.get_context_data()
        if "postcode" in form.errors:
            # if the postcode is invalid, we want to allow the user to save the record anyway
            if form.override_postcode:
                form.cleaned_data["override_postcode"] = True
                messages.warning(
                    self.request,
                    "The postcode you have entered is invalid. The record will be saved but please check the postcode and update it if necessary.",
                )
                form.postcode = form.cleaned_data["postcode"]
            else:
                context["button_title"] = "Save Changes with Invalid Postcode Anyway"
                context["override_postcode"] = True
                messages.error(
                    self.request,
                    "The postcode you have entered is invalid. Please check the postcode and try again.",
                )
                form.override_postcode = True
            return self.render_to_response(context)
        return super().form_invalid(form)

    def form_valid(self, form: BaseForm) -> HttpResponse:
        # the Patient record is therefore valid
        patient = form.save(commit=False)
        patient.is_valid = True
        patient.errors = None
        patient.save()

        Transfer = apps.get_model("npda", "Transfer")
        if Transfer.objects.filter(patient=patient).exists():
            # the patient is being transferred from another PDU. Update the previous_pz_code field
            transfer = Transfer.objects.get(patient=patient)
            transfer.previous_pz_code = transfer.paediatric_diabetes_unit.pz_code
            transfer.paediatric_diabetes_unit = self.pdu
            transfer.date_leaving_service = (
                form.cleaned_data.get("date_leaving_service"),
            )
            transfer.reason_leaving_service = (
                form.cleaned_data.get("reason_leaving_service"),
            )
            transfer.save()
        else:
            Transfer.objects.create(
                paediatric_diabetes_unit=self.pdu,
                patient=patient,
                date_leaving_service=None,
                reason_leaving_service=None,
            )
        # add patient to the latest audit year and the logged in user's PDU
        # the form is initialised with the current audit year

        Submission = apps.get_model("npda", "Submission")
        audit_period = self.audit_period

        submission, created = Submission.objects.update_or_create(
            audit_year=audit_period.audit_year(),
            paediatric_diabetes_unit=self.pdu,
            submission_active=True,
            defaults={
                "submission_by": NPDAUser.objects.get(pk=self.request.user.pk),
                "submission_date": timezone.now(),
                "audit_period": audit_period,
            },
        )
        try:
            submission.add_patient(patient)
        except ValidationError as exc:
            # This can happen if a duplicate NHS number slips through form
            # validation (e.g. a race condition with a concurrent request).
            # Delete the orphaned patient record we just created and surface
            # a user-friendly error via the form.
            patient.delete()
            form.add_error(
                "nhs_number",
                str(exc.message if hasattr(exc, "message") else exc),
            )
            return self.form_invalid(form)
        submission.save()

        return super().form_valid(form)


class PatientUpdateView(
    LoginAndOTPRequiredMixin,
    PDUPermissionMixin,
    CheckCurrentAuditYearMixin,
    PermissionRequiredMixin,
    SuccessMessageMixin,
    CheckCanCompleteQuestionnaireMixin,
    UpdateView,
):
    """
    Handle update of patient in audit
    Note patients can only be updated in the current audit year
    """

    permission_required = "npda.change_patient"
    permission_denied_message = "You do not have the appropriate permissions to access this page/feature. Contact your Coordinator for assistance."
    model = Patient
    form_class = PatientForm
    success_message = "New child record updated successfully"
    Submission = apps.get_model("npda", "Submission")
    PatientSubmission = apps.get_model("npda", "PatientSubmission")

    def get_success_url(self):
        return self.data_reverse("pdu-patients")

    def get_context_data(self, **kwargs):
        Transfer = apps.get_model("npda", "Transfer")
        patient = get_object_or_404(Patient, pk=self.kwargs["pk"])
        Transfer.objects.get(patient=patient)
        context = super().get_context_data(**kwargs)
        context["pdu"] = self.pdu
        context["title"] = "Edit Child Details"
        context["button_title"] = "Save Changes"
        context["form_method"] = "update"
        context["patient_id"] = self.kwargs["pk"]
        context["override_postcode"] = False
        context["breadcrumbs"] = patient_breadcrumbs(
            self.pdu, self.audit_period, patient, []
        )
        return context

    def form_valid(self, form: BaseForm) -> HttpResponse:
        if "delete" in self.request.POST:
            return redirect(
                self.data_reverse(
                    "pdu-patient-delete", kwargs={"pk": self.kwargs["pk"]}
                )
            )
        patient = form.save(commit=False)
        patient.is_valid = True
        patient.errors = None
        # TODO MRB: this calls patient.save twice. super.form_valid calls it too (https://github.com/rcpch/national-paediatric-diabetes-audit/issues/335)
        patient.save()
        return super().form_valid(form)

    def form_invalid(self, form):
        if "delete" in self.request.POST:
            return redirect(
                self.data_reverse(
                    "pdu-patient-delete", kwargs={"pk": self.kwargs["pk"]}
                )
            )
        context = self.get_context_data()
        if "postcode" in form.errors:
            # if the postcode is invalid, we want to allow the user to save the record anyway
            if form.override_postcode:
                form.cleaned_data["override_postcode"] = True
                messages.warning(
                    self.request,
                    "The postcode you have entered is invalid. The record will be saved but please check the postcode and update it if necessary.",
                )
                form.postcode = form.cleaned_data["postcode"]
            else:
                context["button_title"] = "Save Changes with Invalid Postcode Anyway"
                context["override_postcode"] = True
                messages.error(
                    self.request,
                    "The postcode you have entered is invalid. Please check the postcode and try again.",
                )
                form.override_postcode = True
            return self.render_to_response(context)
        return super().form_invalid(form)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["paediatric_diabetes_unit"] = self.pdu
        kwargs["audit_period"] = self.audit_period
        # Get override_postcode from POST data if available
        if self.request.method in ("POST", "PUT"):
            kwargs["override_postcode"] = (
                self.request.POST.get("override_postcode", "false") == "true"
            )
        return kwargs


class PatientDeleteView(
    LoginAndOTPRequiredMixin,
    PDUPermissionMixin,
    CheckCurrentAuditYearMixin,
    PermissionRequiredMixin,
    SuccessMessageMixin,
    CheckCanCompleteQuestionnaireMixin,
    DeleteView,
):
    """
    Handle deletion of child from audit
    """

    permission_required = "npda.delete_patient"
    permission_denied_message = "You do not have the appropriate permissions to access this page/feature. Contact your Coordinator for assistance."
    model = Patient
    success_message = "Child removed from database"
    success_url = reverse_lazy("patients")

    def get_context_data(self, *args, **kwargs):
        context = super().get_context_data(*args, **kwargs)
        patient = self.get_object()

        context["breadcrumbs"] = patient_breadcrumbs(
            self.pdu, self.audit_period, patient, []
        )

        return context

    def get_success_url(self):
        return self.data_reverse("pdu-patients")

    def post(self, request, *args, **kwargs):
        if "cancel" in request.POST:
            return redirect(
                self.data_reverse(
                    "pdu-patient-update", kwargs={"pk": self.kwargs["pk"]}
                )
            )
        return super().post(request, *args, **kwargs)
