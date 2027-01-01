import csv
import json
from datetime import date
from io import StringIO

from django.apps import apps
from django.core.exceptions import PermissionDenied
from django.db.models import Value
from django.http import HttpResponse
from django.shortcuts import get_object_or_404

from ....constants.csv_headings import (
    get_csv_heading_objects_for_year_and_unique_identifier,
)
from ..write_errors_to_xlsx import write_errors_to_xlsx


def download_csv_file(request, submission_id):
    """
    Download a CSV file.
    """
    Submission = apps.get_model(app_label="npda", model_name="Submission")
    submission = get_object_or_404(Submission, id=submission_id)

    response = HttpResponse(submission.csv_file, content_type="text/csv")
    response["Content-Disposition"] = (
        f'attachment; filename="{submission.csv_file_name}"'
    )
    return response


def download_xlsx(request, submission_id):
    """
    Download a XLSX file.
    NB: This repurposes download_csv with a simple file rename.
    """
    Submission = apps.get_model(app_label="npda", model_name="Submission")
    submission = get_object_or_404(Submission, id=submission_id)

    filename_without_extension = ".".join(submission.csv_file_name.split(".")[:-1])
    xlsx_file_name = f"{filename_without_extension}_data_quality_report.xlsx"

    errors = {}
    if submission.errors:
        errors = json.loads(submission.errors)

    dataset_year = (
        submission.audit_period.get_dataset_year() if submission.audit_period else 2021
    )
    xlsx_file = write_errors_to_xlsx(
        errors or {}, submission.csv_file, dataset_year=dataset_year
    )

    response = HttpResponse(
        xlsx_file,
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{xlsx_file_name}"'
    return response


def questionnaire_csv(submission):
    """Export every patient, including a single patient-only row if there are no visits."""
    out = StringIO()
    writer = csv.writer(out)
    pz_code = submission.paediatric_diabetes_unit.pz_code
    headings = get_csv_heading_objects_for_year_and_unique_identifier(
        dataset_year=submission.audit_period.get_dataset_year(),
        unique_identifier="jersey" if pz_code == "PZ248" else "england",
    )
    writer.writerow(column["heading"] for column in headings)

    # Both reverse relations are left joins. Each patient has at most one transfer.
    prefixes = {
        "Patient": "",
        "Visit": "visit__",
        "Transfer": "paediatric_diabetes_units__",
    }
    fields = [
        Value(pz_code)
        if column["heading"] == "PDU Number"
        else prefixes[column["model"]] + column["model_field"]
        for column in headings
    ]
    rows = submission.patients.order_by("pk", "visit__pk").values_list(
        "paediatric_diabetes_units__paediatric_diabetes_unit_id", *fields
    )
    for unit_id, *row in rows.iterator():
        # Filtering out an inconsistent transfer would silently omit the patient.
        if unit_id != submission.paediatric_diabetes_unit_id:
            raise PermissionDenied(
                "Cannot verify the unit for every questionnaire patient."
            )
        # Match the day-first format used by CSV import, including ambiguous dates.
        writer.writerow(
            value.strftime("%d/%m/%Y") if isinstance(value, date) else value
            for value in row
        )
    return out.getvalue().encode("utf-8")


def save_questionnaire_export(submission):
    """Keep the questionnaire in the same protected field as uploaded CSV files."""
    submission.csv_file = questionnaire_csv(submission)
    submission.csv_file_name = f"questionnaire-{submission.paediatric_diabetes_unit.pz_code}-{submission.audit_period.slug}.csv"
    submission.csv_status = submission.CSVStatus.QUESTIONNAIRE
    counts = submission.patient_and_visit_counts()
    submission.total_unique_patients = counts["patients"]
    submission.total_unique_visits = counts["visits"]
    submission.save(
        update_fields=[
            "csv_file",
            "csv_file_name",
            "csv_status",
            "total_unique_patients",
            "total_unique_visits",
        ]
    )


def export_as_csv(request, submission):
    filename = f"{submission.paediatric_diabetes_unit.pz_code}-{submission.audit_period.display_name()}.csv"
    response = HttpResponse(questionnaire_csv(submission), content_type="text/csv")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'

    return response
