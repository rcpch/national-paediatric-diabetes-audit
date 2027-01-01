"""Checks at the point where a staged CSV would replace the active submission."""

from collections import Counter

from django.db import transaction

from project.npda.models import (
    PaediatricDiabetesUnit,
    PatientSubmission,
    Submission,
    Visit,
)

from .csv_download import save_questionnaire_export


def covers_questionnaire(previous, replacement):
    """Compare saved records, including repeated visits on the same date."""
    identifier = (
        "unique_reference_number"
        if previous.paediatric_diabetes_unit.pz_code == "PZ248"
        else "nhs_number"
    )

    def transfers(submission):
        return submission.patients.values_list(
            identifier,
            "paediatric_diabetes_units__date_leaving_service",
            "paediatric_diabetes_units__reason_leaving_service",
        )

    def visits(submission):
        return Counter(
            Visit.objects.filter(patient__submissions=submission)
            .order_by()
            .values_list(f"patient__{identifier}", "visit_date")
        )

    saved = {key: (date, reason) for key, date, reason in transfers(replacement)}
    for key, date, reason in transfers(previous):
        # Pop each identifier once so duplicate questionnaire patients cannot
        # silently collapse into one record on import.
        if not key or key not in saved:
            return False
        saved_date, saved_reason = saved.pop(key)
        if date is not None and date != saved_date:
            return False
        if reason is not None and reason != saved_reason:
            return False
    return visits(previous) <= visits(replacement)


@transaction.atomic
def reject_upload(submission, status=Submission.CSVStatus.FAILED):
    # A late or repeated task must never clear an already activated submission.
    rejected = Submission.objects.filter(
        pk=submission.pk,
        submission_active=False,
        csv_status=Submission.CSVStatus.PROCESSING,
    ).update(csv_status=status)
    if rejected:
        submission.patients.all().delete()


@transaction.atomic
def activate_csv_submission(submission, previous_submission_id):
    """Serialise the short handover, keeping external lookups outside the transaction."""
    pdu = PaediatricDiabetesUnit.objects.select_for_update().get(
        pk=submission.paediatric_diabetes_unit_id
    )
    submissions = Submission.objects.filter(
        paediatric_diabetes_unit=pdu,
        audit_period=submission.audit_period,
    )
    if submissions.filter(pk__gt=submission.pk).exists():
        return reject_upload(submission)

    try:
        previous = submissions.select_for_update().get(submission_active=True)
    except Submission.DoesNotExist:
        previous = None

    # A different file may have finished while this request was parsing its
    # CSV, before a new submission ID was allocated. Never replace that file.
    if (previous.pk if previous else None) != previous_submission_id:
        return reject_upload(submission)

    totals = submission.patient_and_visit_counts()
    if (
        totals["patients"] != submission.total_unique_patients
        or totals["visits"] != submission.total_unique_visits
    ):
        return reject_upload(submission)

    if previous:
        # A user may have switched back while the worker was processing the file.
        if not previous.csv_file_name:
            return reject_upload(submission)
        if previous.questionnaire_export:
            if not covers_questionnaire(previous, submission):
                return reject_upload(submission, Submission.CSVStatus.INCOMPLETE)
            # Include any intervening edits and replace a legacy placeholder.
            save_questionnaire_export(previous)

        # Never cascade into a patient shared with a different submission.
        if (
            PatientSubmission.objects.filter(patient__submissions=previous)
            .exclude(submission=previous)
            .exists()
        ):
            return reject_upload(submission)
        previous.submission_active = False
        previous.save(update_fields=["submission_active"])
        previous.patients.all().delete()

    submission.submission_active = True
    submission.csv_status = None
    submission.save(update_fields=["submission_active", "csv_status"])
