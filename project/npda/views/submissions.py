# Python imports
import io
import itertools
import json
import logging
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

# Third party imports
import pandas as pd
import plotly.graph_objects as go

# Django imports
from django.apps import apps
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.mixins import PermissionRequiredMixin
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import (
    Case,
    Count,
    Exists,
    IntegerField,
    OuterRef,
    Q,
    Subquery,
    Value,
    When,
)
from django.db.models.functions import Concat, ExtractMonth, ExtractYear
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.generic import ListView

# RCPCH imports
from project.constants.colors import RCPCH_LIGHT_BLUE
from project.npda.views.decorators import check_data_permissions, login_and_otp_required

from ..general_functions.breadcrumbs import data_breadcrumbs
from ..general_functions.csv import (
    create_csv_submission,
    csv_parse,
    download_csv_file,
    download_xlsx,
    export_as_csv,
    save_questionnaire_export,
)
from ..general_functions.patient_report.queries import (
    all_pdus_age_map_data,
    all_pdus_care_processes_map_data,
    all_pdus_diabetes_type_map_data,
    all_pdus_t1dm_bubble_map_data,
)
from ..general_functions.session import save_csv_uploading_user_to_visitactivity
from ..models import (
    PaediatricDiabetesUnit,
    Patient,
    PatientSubmission,
    Submission,
    Transfer,
)
from ..signals import get_client_ip
from ..tasks import upload_csv_task
from .mixins import LoginAndOTPRequiredMixin, PDUPermissionMixin

logger = logging.getLogger(__name__)


class SubmissionsListView(
    LoginAndOTPRequiredMixin, PDUPermissionMixin, PermissionRequiredMixin, ListView
):
    """
    The SubmissionsListView class.

    This class is used to display a list of submissions.

    Users with permisson should be able to view all submissions for the PDU & ODS code in the session for all audit years/quarters.
    Only one submission per audit year/quarter should be active.
    It is only possible to create/update/delete a submission for the current audit year/quarter.
    """

    model = apps.get_model(app_label="npda", model_name="Submission")
    template_name = "submissions_list.html"
    context_object_name = "submissions"
    permission_required = "npda.view_submission"
    permission_denied_message = "You do not have permission to view submissions."

    def get_queryset(self, *, include_questionnaires=False) -> Iterable[Any]:
        base_args = {
            "audit_period": self.audit_period,
            "paediatric_diabetes_unit": self.pdu,
        }

        national = self.request.user.has_perm("npda.can_access_all_pdus")
        if national:
            del base_args["paediatric_diabetes_unit"]

        base_queryset = self.model.objects.filter(**base_args).defer("csv_file")
        if national:
            # Keep the national view bounded even when recovering a questionnaire.
            visible = Q(submission_active=True)
            if include_questionnaires:
                visible |= Q(csv_status=Submission.CSVStatus.QUESTIONNAIRE)
            base_queryset = base_queryset.filter(visible)

        # Avoid N+1 query problem, especially painful on national view
        final = base_queryset.select_related(
            "paediatric_diabetes_unit",
            "submission_by",
        )

        final = final.annotate(
            patient_count=Count("patients"),
            full_name_submission_by=Concat(
                "submission_by__first_name", Value(" "), "submission_by__surname"
            ),
            latest_patient_visit_date=Subquery(
                Patient.objects.filter(
                    submissions=OuterRef("pk"), visit__visit_date__isnull=False
                )
                .order_by("-visit__visit_date")
                .values("visit__visit_date")[:1]
            ),
        ).order_by(
            "audit_year",
            "-submission_active",
            "-submission_date",
            "-latest_patient_visit_date",
        )

        return final

    def get_context_data(self, **kwargs: Any) -> dict:
        """
        Add data to the context.
        Includes the patient data for the active submission and the csv summary data.
        """
        context = super().get_context_data(**kwargs)
        Patient = apps.get_model("npda", "Patient")
        context["data"] = None  # data stores csv summary data if a submission exists
        context["column_chart"] = None
        context["submission_statistics"] = None
        requested_active_submission = self.object_list.filter(
            submission_active=True,
            audit_period=self.audit_period,
            paediatric_diabetes_unit=self.pdu,
        ).first()  # there can be only one of these
        if requested_active_submission:
            if requested_active_submission.errors:
                deserialized_errors = json.loads(requested_active_submission.errors)
                context["submission_errors"] = deserialized_errors
            else:
                context["submission_errors"] = None
            # Get some summary data about the patients in the submission...
            context["patients"] = Patient.objects.filter(
                submissions=requested_active_submission
            ).annotate(
                visit_error_count=Count(Case(When(visit__is_valid=False, then=1))),
                visit_count=Count("visit"),
            )

        if self.request.user.has_perm("npda.can_access_all_pdus"):
            selected_audit_period = self.audit_period
            # Start with ALL active PDUs, not just those with submissions
            chart_data = (
                PaediatricDiabetesUnit.objects.filter(active=True)
                .annotate(
                    # Get the latest visit date from active submissions (if any)
                    latest_patient_visit_date=Subquery(
                        self.get_queryset()
                        .filter(
                            paediatric_diabetes_unit=OuterRef("pk"),
                            submission_active=True,
                            latest_patient_visit_date__isnull=False,
                        )
                        .values("latest_patient_visit_date")[:1]
                    ),
                    # Extract month and year from the latest visit date
                    visit_month=ExtractMonth("latest_patient_visit_date"),
                    visit_year_raw=ExtractYear("latest_patient_visit_date"),
                    # Calculate quarter based on visit date (None for PDUs with no submissions)
                    latest_visit_quarter=Case(
                        When(visit_month__in=[4, 5, 6], then=Value(1)),
                        When(visit_month__in=[7, 8, 9], then=Value(2)),
                        When(visit_month__in=[10, 11, 12], then=Value(3)),
                        When(visit_month__in=[1, 2, 3], then=Value(4)),
                        default=Value(0),  # 0 for PDUs with no submissions
                        output_field=IntegerField(),
                    ),
                )
                .values("pz_code", "lead_organisation_name", "latest_visit_quarter")
            )

            context["pdu_submission_data"] = list(
                chart_data.order_by("latest_visit_quarter", "pz_code").values(
                    "pz_code", "lead_organisation_name", "latest_visit_quarter"
                )
            )
            context["non_submission_pdus"] = chart_data.filter(
                latest_visit_quarter=0
            ).values_list("pz_code", "lead_organisation_name")
            context["audit_period"] = selected_audit_period
            context["submission_statistics"] = submission_stats(selected_audit_period)
            context["bubble_map_centres"] = all_pdus_t1dm_bubble_map_data(
                selected_audit_period
            )
            context["bubble_map_care_processes"] = all_pdus_care_processes_map_data(
                selected_audit_period
            )
            context["bubble_map_diabetes_type"] = all_pdus_diabetes_type_map_data(
                selected_audit_period
            )
            context["bubble_map_age"] = all_pdus_age_map_data(selected_audit_period)

        context["breadcrumbs"] = data_breadcrumbs(
            self.pdu,
            self.audit_period,
            [
                ("Patient Data", "pdu-patients"),
                ("Submissions", "pdu-submissions"),
            ],
        )

        return context

    def get_submission_checking_permission(self, user, submission_id):
        submission = Submission.objects.get(pk=submission_id)

        if submission.audit_period_id is None:
            # Legacy submissions only recorded the start year. Use the selected
            # period for this request without changing the stored submission.
            if submission.audit_year == self.audit_period.start_date.year:
                submission.audit_period = self.audit_period
        if submission.audit_period_id != self.audit_period.pk:
            raise PermissionDenied("Select the submission's audit period first.")
        if (
            user.has_perm("npda.can_access_all_pdus")
            or submission.paediatric_diabetes_unit_id == self.pdu.pk
        ):
            return submission

        raise PermissionDenied(
            f"User {user.email} does not have permission to access submission {submission_id} under PDU {submission.paediatric_diabetes_unit.pz_code}.",
        )

    def get(self, request, *args, **kwargs):
        """
        Handle the HTMX GET request to filter submissions based on the 'done' parameter.
        """
        queryset = self.get_queryset().order_by("-submission_date")
        self.object_list = queryset
        context = self.get_context_data(object_list=self.object_list)

        template = self.template_name

        if request.htmx:
            template = "partials/submission_history.html"

        return render(request=request, template_name=template, context=context)

    def post(self, request, *args, **kwargs):
        """
        Handle the HTMX POST request.
        The button name "submit-data" is used to determine the action to be taken.
        If the value of "submit-data" is "delete-data", the submission is deleted.
        If the value of "submit-data" is "switch-to-questionnaire", the submission is switched to a questionnaire submission.
        If the value of "submit-data" is "download-report", the commented xlsx (with validation remarks) is downloaded.
        """
        if request.htmx:
            # HTMX request
            template = "partials/submission_history.html"
            show_exports = request.POST.get("toggle_inactive_submissions") == "on"
            queryset = self.get_queryset(include_questionnaires=show_exports).order_by(
                "-submission_date"
            )
            self.object_list = queryset
            context = self.get_context_data(object_list=self.object_list)
            context["toggle_inactive_submissions"] = request.POST.get(
                "toggle_inactive_submissions", "off"
            )
            return render(request=request, template_name=template, context=context)

        button_name = request.POST.get("submit-data")
        submission_id = request.POST.get("audit_id")

        if button_name == "delete-data":
            # check if the user has permission to delete submissions
            if not request.user.has_perm("npda.delete_submission"):
                raise PermissionDenied(
                    "You do not have permission to delete submissions.",
                )

            submission = self.get_submission_checking_permission(
                request.user, submission_id
            )

            if submission.upload_in_progress or submission.questionnaire_export:
                raise PermissionDenied(
                    "Cannot delete a pending upload or questionnaire export."
                )
            if submission.submission_active:
                self.object_list = self.get_queryset()
                context = self.get_context_data(object_list=self.object_list)
                messages.error(
                    request,
                    "Cannot delete an active submission. Please make another submission active before deleting this one",
                )
                return render(request, self.template_name, context=context)

            # delete the patients associated with the submission
            submission.patients.all().delete()
            # then delete the submission itself
            submission.delete()

            # Deleting history must never activate a failed or unfinished upload.
            messages.success(request, "Cohort submission deleted successfully")

        if button_name == "download-data":
            # check if the user has permission to download submissions
            if not request.user.has_perm("npda.can_download_csv"):
                raise PermissionDenied(
                    "You do not have permission to download CSVs.",
                )
            submission = self.get_submission_checking_permission(
                request.user, submission_id
            )
            if not submission.csv_file_name or (
                submission.questionnaire_export and submission.submission_active
            ):
                return export_as_csv(request, submission)
            return download_csv_file(request, submission.id)

        if button_name == "download-report":
            # check if the user has permission to download submissions
            if not request.user.has_perm("npda.can_download_csv"):
                raise PermissionDenied(
                    "You do not have permission to download submissions.",
                )
            submission = self.get_submission_checking_permission(
                request.user, submission_id
            )
            if submission.questionnaire_export or not submission.csv_file_name:
                raise PermissionDenied("A quality report requires an uploaded CSV.")
            return download_xlsx(request, submission.id)

        if button_name == "start-questionnaire-submission":
            if not self.audit_period.can_start_questionnaire(request.user):
                raise PermissionDenied(
                    "You cannot start a questionnaire for this audit period."
                )

            previous_audit_period = self.audit_period.previous_audit_period()

            next_submission = Submission.objects.get_submission_for_request(
                self.pdu, self.audit_period
            )
            last_submission = Submission.objects.get_submission_for_request(
                self.pdu, previous_audit_period
            )

            if next_submission:
                raise RuntimeError(
                    f"Cannot start questionnaire submission. Active submission already exists for this audit period. audit_period={self.audit_period}, previous_audit_period={previous_audit_period}, pdu={self.pdu.pz_code}"
                )

            last_patients = (
                last_submission.patients.all()
                if last_submission
                else Patient.objects.none()
            )

            last_patients = last_patients.exclude(death_date__isnull=False).exclude(
                Exists(
                    Transfer.objects.filter(
                        Q(patient=OuterRef("pk"))
                        & Q(reason_leaving_service__isnull=False)
                    )
                )
            )

            # Clone
            for patient in last_patients:
                patient.pk = None

            with transaction.atomic():
                PaediatricDiabetesUnit.objects.select_for_update().get(pk=self.pdu.pk)
                if Submission.objects.get_submission_for_request(
                    self.pdu, self.audit_period
                ):
                    raise PermissionDenied(
                        "This audit period already has an active submission."
                    )
                next_submission = Submission.objects.create(
                    paediatric_diabetes_unit=self.pdu,
                    audit_period=self.audit_period,
                    audit_year=self.audit_period.audit_year(),
                    submission_active=True,
                    submission_by=request.user,
                    submission_date=datetime.now(UTC),
                )

                next_patients = Patient.objects.bulk_create(last_patients)

                next_patient_transfers = [
                    Transfer(patient=patient, paediatric_diabetes_unit=self.pdu)
                    for patient in next_patients
                ]
                Transfer.objects.bulk_create(next_patient_transfers)

                next_patient_subs = [
                    PatientSubmission(patient=patient, submission=next_submission)
                    for patient in next_patients
                ]
                PatientSubmission.objects.bulk_create(next_patient_subs)

            return redirect(
                "pdu-patients",
                pz_code=self.pdu.pz_code,
                audit_period=self.audit_period.slug,
            )

        if button_name in ("switch-to-questionnaire", "switch-to-csv"):
            if not request.user.has_perm("npda.can_override_data_upload_rules"):
                raise PermissionDenied(
                    "You do not have permission to switch submission type.",
                )

            if not self.audit_period.is_allowed_to_edit(request.user):
                raise PermissionDenied("This audit period is closed.")
            to_csv = button_name == "switch-to-csv"
            target = "CSV" if to_csv else "questionnaire"
            with transaction.atomic():
                submission = (
                    Submission.objects.select_for_update()
                    .filter(
                        pk=submission_id,
                        submission_active=True,
                        paediatric_diabetes_unit=self.pdu,
                        audit_period=self.audit_period,
                    )
                    .first()
                )
                if not submission:
                    raise PermissionDenied(
                        "Only the current submission can be switched."
                    )
                if bool(submission.csv_file_name) == to_csv:
                    messages.error(
                        request, f"This submission is already a {target} submission."
                    )
                    return redirect(
                        "pdu-submissions",
                        pz_code=self.pdu.pz_code,
                        audit_period=self.audit_period.slug,
                    )
                if to_csv:
                    save_questionnaire_export(submission)
                else:
                    submission.csv_file_name = None
                    submission.csv_file = None
                    submission.csv_status = None
                    submission.save(
                        update_fields=["csv_file", "csv_file_name", "csv_status"]
                    )
            messages.success(request, f"Submission switched to {target} successfully.")
            return redirect(
                "pdu-patients",
                pz_code=self.pdu.pz_code,
                audit_period=self.audit_period.slug,
            )

        # POST is not supported for this view
        # Must therefore return the queryset as an obect_list and context
        self.object_list = self.get_queryset()
        context = self.get_context_data(object_list=self.object_list)
        return render(request, self.template_name, context=context)

    def render_to_response(self, context: dict) -> HttpResponse:
        """
        Render the response.

        :param context: The context
        :return: The response
        """
        return super().render_to_response(context)


@login_and_otp_required()
@check_data_permissions()
def upload_csv(request, audit_period, pdu):
    def upload_error(message):
        messages.error(
            request=request,
            message=message,
        )
        return redirect(
            "pdu-upload-csv", pz_code=pdu.pz_code, audit_period=audit_period.slug
        )

    previous_submission = Submission.objects.get_submission_for_request(
        pdu, audit_period
    )

    if previous_submission and not previous_submission.csv_file_name:
        # PDU is submitting via questionnaire
        return redirect(
            reverse(
                "pdu-dashboard",
                kwargs={
                    "audit_period": audit_period.slug,
                    "pz_code": pdu.pz_code,
                },
            )
        )

    can_submit = request.user.has_perm("npda.can_submit_csv")
    period_editable = audit_period.is_allowed_to_edit(request.user)
    upload_context = {
        "pdu": pdu,
        "audit_period": audit_period,
        "can_upload": can_submit and period_editable,
        "replacing_questionnaire": previous_submission
        and previous_submission.questionnaire_export,
    }
    if request.method == "POST":
        if not can_submit:
            raise PermissionDenied("You do not have permission to upload CSV files.")
        if not period_editable:
            raise PermissionDenied(f"Upload is closed for {audit_period}.")

        user_csv = request.FILES.get("csv_upload")
        if user_csv is None:
            return upload_error("Choose a CSV file to upload.")
        if not user_csv.size:
            return upload_error("The CSV file is empty. Choose a file containing data.")
        if user_csv.size > settings.MAX_CSV_UPLOAD_SIZE:
            return upload_error(
                f"The CSV file is too large. The maximum size is {settings.MAX_CSV_UPLOAD_SIZE:,} bytes."
            )
        user_csv_filename = user_csv.name
        # We are eventually storing the CSV file as a BinaryField so have to hold it in memory
        user_csv_bytes = user_csv.read()

        pz_code = pdu.pz_code
        is_jersey = pz_code == "PZ248"
        dataset_year = audit_period.get_dataset_year()

        # check to see if the CSV is valid - cannot accept CSVs with no header. All other header errors are non-lethal but are reported back to the user
        try:
            parsed_csv = csv_parse(
                io.BytesIO(user_csv_bytes), dataset_year=dataset_year
            )
        except ValueError as e:
            # Deliberately log at error to trigger an admin email so we can keep an eye on issues
            logger.error(
                "CSV upload failed due to invalid CSV format. pz_code=%s error=%s",
                pz_code,
                str(e),
            )

            return upload_error(f"Invalid CSV format: {e}")

        missing_columns = parsed_csv.missing_columns
        if not parsed_csv.identifier_column:
            missing_columns.append(
                "Unique Reference Number" if is_jersey else "NHS Number"
            )

        if missing_columns or parsed_csv.additional_columns:
            logger.error(
                "CSV upload failed due to column issues. pz_code=%s missing_columns=%s additional_columns=%s",
                pz_code,
                missing_columns,
                parsed_csv.additional_columns,
            )

            return render(
                request,
                "upload_csv/file_upload.html",
                context={
                    **upload_context,
                    "csv_and_template_columns": list(
                        itertools.zip_longest(
                            parsed_csv.template_columns, parsed_csv.df.columns
                        )
                    ),
                    "missing_columns": parsed_csv.missing_columns,
                    "additional_columns": parsed_csv.additional_columns,
                },
            )

        if parsed_csv.identifier_column == "Unique Reference Number" and not is_jersey:
            return upload_error(
                "CSV file must use NHS number as the identifier column unless uploading for Jersey"
            )

        #  the same must be true for the Jersey upload
        if parsed_csv.identifier_column == "NHS Number" and is_jersey:
            return upload_error(
                "CSV file must use Unique Reference Number as the identifier column unless uploading for Jersey"
            )

        # https://github.com/rcpch/national-paediatric-diabetes-audit/issues/1344
        # Gracefully handle missing values in the "PDU Number" column
        unique_pdu_numbers = parsed_csv.df["PDU Number"].dropna().unique()

        if len(unique_pdu_numbers) == 0:
            return upload_error("Enter the PDU Number in the CSV file and try again.")
        if len(unique_pdu_numbers) > 1:
            message = f"CSV file contains multiple PDU Numbers: {', '.join(unique_pdu_numbers)}. Please upload a file containing data for a single PDU only."
            return upload_error(message)

        # 1316 - Twinkle/Diamond outputs PDU number without leading PZ and zeros
        expected_pdu_number = pdu.pz_code[2:].lstrip("0")

        # 1464 - Twinkle outputs PDU number as a decimal (e.g. "180.0")
        pdu_number_in_csv = (
            unique_pdu_numbers[0].removeprefix("PZ").removesuffix(".0").lstrip("0")
        )

        if pdu_number_in_csv != expected_pdu_number:
            message = f"PDU Number in CSV file ({unique_pdu_numbers[0]}) does not match the PDU you are looking at ({pdu.pz_code}). Please upload a file with the correct PDU Number."
            return upload_error(message)

        new_submission = create_csv_submission(
            pdu=pdu,
            audit_period=audit_period,
            csv_file_bytes=user_csv_bytes,
            csv_file_name=user_csv_filename,
            user=request.user,
            ip_address=get_client_ip(request),
            new_dataframe=parsed_csv.df,
            patient_only_rows=parsed_csv.patient_only_rows,
        )

        try:
            upload_csv_task.delay(
                new_submission.pk,
                previous_submission.pk if previous_submission else None,
            )
        except Exception:
            logger.exception("Could not queue CSV submission %s", new_submission.pk)
            if Submission.objects.filter(
                pk=new_submission.pk, csv_status=Submission.CSVStatus.PENDING
            ).update(csv_status=Submission.CSVStatus.FAILED):
                return upload_error("The upload could not start. Please try again.")

        save_csv_uploading_user_to_visitactivity(request=request)

        progress_url = reverse(
            "pdu-upload-csv-in-progress",
            kwargs={"pz_code": pdu.pz_code, "audit_period": audit_period.slug},
            query={"submission": new_submission.pk},
        )
        return redirect(progress_url)

    return render(
        request,
        "upload_csv/file_upload.html",
        context={
            **upload_context,
            "breadcrumbs": data_breadcrumbs(
                pdu,
                audit_period,
                [
                    ("Patient Data", "pdu-patients"),
                    ("Upload CSV", "pdu-upload-csv"),
                ],
            ),
        },
    )


@login_and_otp_required()
@check_data_permissions()
def upload_csv_in_progress(request, audit_period, pdu):
    if not request.user.has_perm("npda.can_submit_csv"):
        raise PermissionDenied("You do not have permission to upload CSV files.")
    submissions = Submission.objects.filter(
        paediatric_diabetes_unit=pdu, audit_period=audit_period
    ).defer("csv_file", "errors", "visit_counts_per_patient")
    # Keep each tab on its own upload, even when another editor retries.
    upload_id = request.GET.get("submission")
    if upload_id is not None:
        if not upload_id.isascii() or not upload_id.isdecimal() or len(upload_id) > 18:
            raise PermissionDenied("Invalid submission.")
        last_submission = submissions.filter(pk=upload_id).first()
    else:
        last_submission = submissions.order_by("-pk").first()

    if (
        not last_submission
        or last_submission.total_unique_patients is None
        or not last_submission.csv_file_name
        or last_submission.questionnaire_export
    ):
        return redirect(
            "pdu-patients", pz_code=pdu.pz_code, audit_period=audit_period.slug
        )
    superseded = (
        not last_submission.submission_active
        and submissions.filter(pk__gt=last_submission.pk).exists()
    )
    timeout = (
        last_submission.upload_in_progress
        and (datetime.now(UTC) - last_submission.submission_date).total_seconds() > 120
    )

    total_patients = last_submission.total_unique_patients
    total_rows = last_submission.total_unique_visits
    totals = last_submission.patient_and_visit_counts()
    patients_so_far = totals["patients"]
    visits_so_far = totals["visits"]
    context = {
        "upload_id": last_submission.pk,
        "superseded": superseded,
        "csv_file_name": last_submission.csv_file_name,
        "patients_so_far": patients_so_far,
        "visits_so_far": visits_so_far,
        "total_patients": total_patients,
        "total_rows": total_rows,
        "patient_progress": patients_so_far / total_patients * 100
        if total_patients
        else 0,
        "upload_complete": last_submission.submission_active,
        "upload_failed": not last_submission.submission_active
        and not last_submission.upload_in_progress,
        "missing_questionnaire_data": last_submission.csv_status
        == Submission.CSVStatus.INCOMPLETE,
        "timeout": timeout,
        "unsaved_patients": max(0, total_patients - patients_so_far),
        "unsaved_visits": max(0, total_rows - visits_so_far),
        "breadcrumbs": data_breadcrumbs(
            pdu,
            audit_period,
            [
                ("Patient Data", "pdu-patients"),
                ("Uploading CSV", "pdu-upload-csv-in-progress"),
            ],
        ),
    }

    if request.htmx:
        response = render(
            request, "upload_csv/upload_in_progress_wrapper.html", context=context
        )
        return response

    return render(request, "upload_csv/upload_in_progress.html", context=context)


def create_column_chart(pdus_by_latest_submission, selected_audit_period):
    """
    Create a bar chart based on the latest submission data.
    """
    # Create a Pandas DataFrame
    df = pd.DataFrame(pdus_by_latest_submission)

    # Create horizontal bar chart (quarters on x-axis, PDUs on y-axis)
    fig = go.Figure(
        data=[
            go.Bar(
                x=df["latest_visit_quarter"],  # Quarter values on x-axis
                y=df["pz_code"],  # PZ codes on y-axis (creates horizontal bars)
                customdata=df[
                    "lead_organisation_name"
                ],  # Use lead_organisation_name for hover text
                orientation="h",  # Horizontal orientation
                marker_color=RCPCH_LIGHT_BLUE,
                text=[
                    f"Q{q}" if q > 0 else "No Data" for q in df["latest_visit_quarter"]
                ],
                textposition="inside",  # Text inside bars for horizontal layout
                hovertemplate="<b>%{y} (%{customdata})</b><br>Quarter: %{text}<extra></extra>",
                textfont={
                    "color": "white",
                    "size": 12,
                    "family": "Montserrat",  # Change font family
                },
                hoverlabel={
                    "bgcolor": RCPCH_LIGHT_BLUE,
                    "bordercolor": RCPCH_LIGHT_BLUE,
                    "font": {"color": "white", "size": 14, "family": "Montserrat"},
                },
            )
        ]
    )

    # Update layout for horizontal bars
    fig.update_layout(
        title={
            "text": f"Latest Submission Data by Quarter (using latest visit date) against PZ Code (Audit Period: {selected_audit_period.slug})",
            "font": {"family": "Montserrat", "size": 16, "color": "black"},
            "x": 0.5,  # Center the title horizontally
            "xanchor": "center",  # Anchor the title at its center
        },
        xaxis_title="Latest Quarter (by Latest Visit Date)",
        yaxis_title="PZ Code",
        xaxis={
            "tickvals": [0, 1, 2, 3, 4],
            "ticktext": ["No Data", "Q1", "Q2", "Q3", "Q4"],
            "range": [0, 4.5],  # Ensure all values are visible
        },
        yaxis={
            "tickfont": {"color": "black", "size": 10},  # Smaller font for many PDUs
            "automargin": True,  # Auto-adjust margins for long PDU names
        },
        paper_bgcolor="white",
        height=max(400, len(df) * 25),  # Dynamic height based on number of PDUs
        margin={"l": 100, "r": 50, "t": 80, "b": 50},  # Adjust margins for PDU labels
        showlegend=False,
    )

    return fig


def submission_stats(selected_audit_period):
    """
    View to display submission statistics.
    - the paediatric diabetes unit with the most recent submission
    - the paediatric diabetes unit with the least errors
    - the paediatric diabetes unit with the most patients
    - the paediatric diabetes unit with the most visits
    """

    # Retrieve the latest submission data for the selected audit year
    latest_submission_data = Submission.objects.filter(
        audit_period=selected_audit_period,
        paediatric_diabetes_unit__active=True,
        submission_active=True,
    ).order_by("-submission_date")
    if latest_submission_data.exists():
        latest_submission_data = latest_submission_data.first()
    else:
        latest_submission_data = None

    fewest_errors = (
        Submission.objects.filter(
            audit_period=selected_audit_period,
            submission_active=True,
            paediatric_diabetes_unit__active=True,
        )
        .annotate(error_count=Count("errors"))
        .order_by("error_count")
    )
    if fewest_errors.exists():
        fewest_errors = fewest_errors.first()
    else:
        fewest_errors = None

    most_patients = (
        Submission.objects.filter(
            audit_period=selected_audit_period,
            submission_active=True,
            paediatric_diabetes_unit__active=True,
        )
        .annotate(patient_count=Count("patients"))
        .order_by("-patient_count")
    )
    if most_patients.exists():
        most_patients = most_patients.first()
    else:
        most_patients = None

    most_visits = (
        Submission.objects.filter(
            audit_period=selected_audit_period,
            submission_active=True,
            paediatric_diabetes_unit__active=True,
        )
        .annotate(
            visit_count=Count("patients__visit"),
            visits_per_patient=Count("patients") / Count("patients__visit"),
        )
        .order_by("-visits_per_patient")
    )

    latest_submission_paediatric_diabetes_unit, submission_date = (
        getattr(latest_submission_data, "paediatric_diabetes_unit", None),
        getattr(latest_submission_data, "submission_date", None),
    )
    fewest_errors_paediatric_diabetes_unit, error_number = (
        getattr(fewest_errors, "paediatric_diabetes_unit", None),
        getattr(fewest_errors, "error_count", None),
    )
    most_patients_paediatric_diabetes_unit, patient_number = (
        getattr(most_patients, "paediatric_diabetes_unit", None),
        getattr(most_patients, "patient_count", None),
    )
    most_visits_paediatric_diabetes_unit, visit_number = (
        getattr(most_visits, "paediatric_diabetes_unit", None),
        getattr(most_visits, "visits_per_patient", None),
    )

    # Create a dictionary to store the statistics
    submission_statistics = {
        "latest_submission": {
            "pdu": latest_submission_paediatric_diabetes_unit,
            "submission_date": submission_date,
        },
        "fewest_errors": {
            "pdu": fewest_errors_paediatric_diabetes_unit,
            "error_number": error_number,
        },
        "most_patients": {
            "pdu": most_patients_paediatric_diabetes_unit,
            "patient_number": patient_number,
        },
        "most_visits": {
            "pdu": most_visits_paediatric_diabetes_unit,
            "visit_number_per_patient": visit_number,
        },
    }
    return submission_statistics
