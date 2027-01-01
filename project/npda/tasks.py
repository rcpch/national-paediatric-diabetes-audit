import io
import logging

from asgiref.sync import async_to_sync
from celery import shared_task

from project.npda.general_functions.csv import csv_parse, csv_upload
from project.npda.general_functions.csv.csv_replacement import (
    activate_csv_submission,
    reject_upload,
)
from project.npda.models.paediatric_diabetes_unit import PaediatricDiabetesUnit
from project.npda.models.submission import Submission

logger = logging.getLogger(__name__)


@shared_task
def test_task():
    logger.info("Hello from the Celery test task!")
    logger.info("These are the PDUs registered in the database:")

    for pdu in PaediatricDiabetesUnit.objects.all():
        logger.info(f"\t{pdu.lead_organisation_name} [{pdu.pz_code}]")


# An old worker must never run its unconditional delete on a staged upload.
@shared_task(name="project.npda.tasks.upload_staged_csv")
def upload_csv_task(submission_id, previous_submission_id):
    # Claim a queued file once, even if the broker redelivers the task.
    claimed = Submission.objects.filter(
        pk=submission_id,
        submission_active=False,
        csv_status=Submission.CSVStatus.PENDING,
    ).update(csv_status=Submission.CSVStatus.PROCESSING)
    if not claimed:
        return

    submission = Submission.objects.select_related(
        "paediatric_diabetes_unit", "audit_period"
    ).get(pk=submission_id)
    try:
        parsed_csv = csv_parse(
            io.BytesIO(submission.csv_file),
            dataset_year=submission.audit_period.get_dataset_year(),
        )
        async_to_sync(csv_upload)(
            dataframe=parsed_csv.df,
            errors_to_return=parsed_csv.errors_to_return,
            csv_file_name=submission.csv_file_name,
            submission=submission,
            patient_only_rows=parsed_csv.patient_only_rows,
        )
        activate_csv_submission(submission, previous_submission_id)
    except Exception:
        reject_upload(submission)
        raise
