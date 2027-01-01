import collections
import json
from pathlib import Path

import numpy as np
from asgiref.sync import async_to_sync
from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from project.constants.csv_headings import csv_definition_for
from project.npda.general_functions.csv import (
    create_csv_submission,
    csv_parse,
    csv_upload,
)
from project.npda.models import NPDAUser, PaediatricDiabetesUnit, Submission
from project.npda.tasks import upload_csv_task


class Command(BaseCommand):
    help = (
        "Upload a CSV file. Command line equivalent of uploading via the web interface"
    )

    def add_arguments(self, parser):
        parser.add_argument("--file", type=str, required=True, help="File to upload")

        parser.add_argument(
            "--user",
            type=int,
            required=True,
            help="NPDA ID (primary key) of the user uploading the file",
        )

        parser.add_argument(
            "--pz-code",
            type=str,
            help="PZ code of the PDU for the upload",
        )

        parser.add_argument(
            "--audit-year",
            type=str,
            required=True,
            help="Audit year for the upload",
        )

        parser.add_argument(
            "--import-as-questionnaire-entries",
            action="store_true",
            help="""Import data from the file as if it were submitted using the questionnaire.
                    Assign each row to a PDU using the 'PDU Number' column".
                    Will create a questionnaire submission for each PDU in the file.
                    If any submissions already exist no data will be imported.
                    Designed for bulk import patient data from the old platform.""",
        )

        parser.add_argument(
            "--merge-into-existing-questionnaire-submissions",
            action="store_true",
            help="""Requires --import-as-questionnaire-entries.
                    Adds patients to the existing questionnaire submission for each PDU.
                    If the submission does not already exist, one is created.
                    For each row we look up the patient by NHS number (unique reference number in Jersey)
                    and will only add data for patients that do not already exist""",
        )

    def print_errors(self, errors):
        for row, errors_by_field in errors.items():
            # Zero based indexing and +1 for the header
            print(f"\tRow {int(row) + 2}:")
            for field, error in errors_by_field.items():
                print(f"\t\t{field}: {error}")

    def upload_csv_to_single_pdu(
        self, audit_period, pdu_pz_code, user, parsed_csv, csv_file_bytes, csv_file_name
    ):
        pdu = PaediatricDiabetesUnit.objects.get(pz_code=pdu_pz_code)
        if (
            not user.has_perm("npda.can_submit_csv")
            or not audit_period.is_allowed_to_edit(user)
            or not (
                user.has_perm("npda.can_access_all_pdus")
                or user.organisation_employers.filter(pk=pdu.pk).exists()
            )
        ):
            raise CommandError("The user cannot upload to this unit and audit period.")

        previous = Submission.objects.get_submission_for_request(pdu, audit_period)
        if previous and not previous.csv_file_name:
            raise CommandError(
                "The audit team must switch this questionnaire to CSV before upload."
            )
        if parsed_csv.missing_columns or parsed_csv.additional_columns:
            raise CommandError("The file must use the audit period's CSV template.")
        if (parsed_csv.identifier_column == "Unique Reference Number") != (
            pdu_pz_code == "PZ248"
        ):
            raise CommandError("The patient identifier must match the selected unit.")
        if set(parsed_csv.df["PDU Number"].dropna()) != {pdu_pz_code}:
            raise CommandError("The file must match the selected unit.")
        submission = create_csv_submission(
            pdu=pdu,
            audit_period=audit_period,
            csv_file_bytes=csv_file_bytes,
            csv_file_name=Path(csv_file_name).name,
            user=user,
            new_dataframe=parsed_csv.df,
            patient_only_rows=parsed_csv.patient_only_rows,
        )
        upload_csv_task.run(submission.pk, previous.pk if previous else None)
        submission.refresh_from_db()
        if not submission.submission_active:
            raise CommandError(
                "CSV replacement failed. Check the file and the current submission."
            )
        if submission.errors:
            print("Errors during upload:")
            self.print_errors(json.loads(submission.errors))

    def upload_as_questionnaire_entries(
        self,
        audit_year,
        pdu_pz_code,
        user,
        parsed_csv,
        csv_file_name,
        merge_into_existing_questionnaire_submissions=False,
    ):
        df = parsed_csv.df

        if parsed_csv.errors_to_return:
            print("Errors during parsing:")
            self.print_errors(parsed_csv.errors_to_return)

        # Remember the row from the original CSV file, even though we are about to slice it by PDU
        df = df.assign(row_index=np.arange(df.shape[0]))

        pz_codes_that_need_submissions = set()
        pz_codes_that_already_have_submissions = set()

        submissions_by_pz_code = {}

        audit_period = (
            apps.get_model("npda", "AuditPeriod")
            .objects.filter(start_date__year=audit_year)
            .first()
        )

        for pz_code in df["PDU Number"].unique():
            try:
                pdu = PaediatricDiabetesUnit.objects.get(pz_code=pz_code)
            except PaediatricDiabetesUnit.DoesNotExist as e:
                raise ValueError(f"Invalid PDU Number: {pz_code}") from e

            try:
                submission = Submission.objects.get(
                    paediatric_diabetes_unit=pdu,
                    audit_period=audit_period,
                    submission_active=True,
                )
            except Submission.DoesNotExist:
                submission = None

            if submission:
                if merge_into_existing_questionnaire_submissions:
                    submissions_by_pz_code[pz_code] = submission
                else:
                    pz_codes_that_already_have_submissions.add(pz_code)
            else:
                pz_codes_that_need_submissions.add(pz_code)

        if (
            not merge_into_existing_questionnaire_submissions
            and len(pz_codes_that_already_have_submissions) > 0
        ):
            raise ValueError(
                f"Submissions already exist for the following PDUs: {pz_codes_that_already_have_submissions}"
            )

        for pz_code in pz_codes_that_need_submissions:
            pdu = PaediatricDiabetesUnit.objects.get(pz_code=pz_code)
            audit_period = (
                apps.get_model("npda", "AuditPeriod")
                .objects.filter(start_date__year=audit_year)
                .first()
            )
            submission = Submission.objects.create(
                audit_period=audit_period,
                paediatric_diabetes_unit=pdu,
                submission_active=True,
                submission_by=user,
                submission_date=timezone.now(),
            )

            submissions_by_pz_code[pz_code] = submission

        for pz_code, submission in submissions_by_pz_code.items():
            pdu_df = df[df["PDU Number"] == pz_code]

            identifier_field = (
                "unique_reference_number" if pz_code == "PZ248" else "nhs_number"
            )
            identifier_column = csv_definition_for(identifier_field)["heading"]

            existing_patient_identifiers = submission.patients.values_list(
                identifier_field, flat=True
            )

            if existing_patient_identifiers:
                print(
                    "Skipping the following patients as they are already in the submission:"
                )
                for identifier in existing_patient_identifiers:
                    print(f"\t{identifier}")
                    pdu_df = pdu_df[pdu_df[identifier_column] != identifier]

            # HACK: eagerly load paediatric_diabetes_unit to avoid crash doing it later from the async context in csv_upload
            submission.paediatric_diabetes_unit  # noqa: B018

            errors = async_to_sync(csv_upload)(
                dataframe=pdu_df,
                errors_to_return=collections.defaultdict(
                    lambda: collections.defaultdict(list)
                ),
                csv_file_name=csv_file_name,
                submission=submission,
                allow_empty_visits=True,
                save_errors_on_submission=False,
            )

            if errors:
                print(f"Errors found during import for {pz_code}:")
                self.print_errors(errors)

    def handle(self, *args, **options):
        user_pk = options["user"]
        user = NPDAUser.objects.get(pk=user_pk)

        audit_year = int(options["audit_year"])

        if options["import_as_questionnaire_entries"] and options["pz_code"]:
            raise ValueError(
                "Cannot specify both --pz-code and --use-pz-codes-from-file"
            )

        if not options["import_as_questionnaire_entries"] and not options["pz_code"]:
            raise ValueError(
                "Must specify either --pz-code or --use-pz-codes-from-file"
            )

        if options["import_as_questionnaire_entries"]:
            pdu_pz_code = None
        else:
            pdu_pz_code = options["pz_code"]

        with open(options["file"], "rb") as f:
            csv_file_name = f.name
            csv_file_bytes = f.read()

        period = apps.get_model("npda", "AuditPeriod").objects.get(
            start_date__year=audit_year
        )
        parsed_csv = csv_parse(options["file"], dataset_year=period.get_dataset_year())

        if pdu_pz_code:
            self.upload_csv_to_single_pdu(
                period, pdu_pz_code, user, parsed_csv, csv_file_bytes, csv_file_name
            )
        else:
            self.upload_as_questionnaire_entries(
                audit_year,
                pdu_pz_code,
                user,
                parsed_csv,
                csv_file_name,
                options["merge_into_existing_questionnaire_submissions"],
            )
