"""Exercise #1597 through the same routes and worker used by a unit."""

import csv
import json
from datetime import date
from io import StringIO
from typing import NamedTuple
from unittest.mock import patch

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.urls import reverse

from project.npda.general_functions.csv import csv_parse
from project.npda.models import AuditPeriod, NPDAUser, Submission, Transfer, Visit
from project.npda.tasks import upload_csv_task
from project.npda.tests.constants_for_tests import ALDER_HEY_PZ_CODE
from project.npda.tests.factories.patient_factory import PatientFactory
from project.npda.tests.factories.visit_factory import VisitFactory
from project.npda.tests.model_tests.test_submissions import GOSH_PZ_CODE
from project.npda.tests.UserDataClasses import (
    AUDIT_CENTRE_COORDINATOR,
    AUDIT_CENTRE_READER,
    RCPCH_AUDIT_TEAM,
)
from project.npda.tests.utils import create_submission, login_and_verify_user

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures(
        "seed_groups_fixture",
        "seed_users_fixture",
        "seed_audit_periods_fixture",
        "mock_remote_calls",
    ),
]


def login(client, role):
    user = NPDAUser.objects.filter(
        organisation_employers__pz_code=ALDER_HEY_PZ_CODE, role=role
    ).first()
    login_and_verify_user(client, user)


def url(submission, name="pdu-submissions"):
    return reverse(
        name,
        kwargs={
            "pz_code": submission.paediatric_diabetes_unit.pz_code,
            "audit_period": submission.audit_period.slug,
        },
    )


def action(client, submission, name):
    return client.post(
        url(submission), {"submit-data": name, "audit_id": submission.pk}
    )


class QueuedUpload(NamedTuple):
    pk: int
    previous_id: int | None


def queue(client, submission, content):
    with patch("project.npda.views.submissions.upload_csv_task.delay") as delay:
        response = client.post(
            url(submission, "pdu-upload-csv"),
            {
                "csv_upload": SimpleUploadedFile(
                    "export.csv", content, content_type="text/csv"
                ),
            },
        )
        assert response.status_code == 302
        delay.assert_called_once()
        queued = QueuedUpload(*delay.call_args.args)
        progress_url = url(submission, "pdu-upload-csv-in-progress")
        assert response.url == f"{progress_url}?submission={queued.pk}"
        return queued


def active(submission):
    return Submission.objects.get(
        paediatric_diabetes_unit=submission.paediatric_diabetes_unit,
        audit_period=submission.audit_period,
        submission_active=True,
    )


@pytest.fixture(params=["2025-2026", "2026-2027"])
def questionnaire(client, request):
    period = AuditPeriod.objects.get(slug=request.param)
    previous = create_submission(period.previous_audit_period(), ALDER_HEY_PZ_CODE)
    unit = previous.paediatric_diabetes_unit
    for _ in range(2):
        previous.patients.add(
            PatientFactory(
                transfer__paediatric_diabetes_unit=unit,
                visit__visit_date=previous.audit_period.start_date,
                date_of_birth=date(2014, 4, 1),
                diagnosis_date=date(2020, 4, 1),
                unique_reference_number=None,
                diabetes_type=1,
                sex=1,
                ethnicity="A",
            )
        )
    login(client, AUDIT_CENTRE_COORDINATOR)
    response = client.post(
        reverse(
            "pdu-submissions",
            kwargs={"pz_code": ALDER_HEY_PZ_CODE, "audit_period": period.slug},
        ),
        {"submit-data": "start-questionnaire-submission"},
    )
    assert response.status_code == 302
    old = Submission.objects.get_submission_for_request(unit, period)
    first, second = old.patients.order_by("pk")
    assert not Visit.objects.filter(patient__submissions=old).exists()
    Transfer.objects.filter(patient=second).update(
        date_leaving_service=period.start_date, reason_leaving_service=2
    )
    return previous, old, first, second


def switch(client, submission):
    login(client, RCPCH_AUDIT_TEAM)
    assert action(client, submission, "switch-to-csv").status_code == 302
    login(client, AUDIT_CENTRE_COORDINATOR)


@pytest.mark.parametrize("visits", [0, 2])
def test_export_switch_replace_and_repeat(client, questionnaire, visits):
    previous, old, first, second = questionnaire
    for _ in range(visits):
        VisitFactory(patient=first, visit_date=old.audit_period.start_date)
    export = action(client, old, "download-data").content
    rows = list(csv.DictReader(StringIO(export.decode())))
    assert len(rows) == max(visits, 1) + 1
    leaving = next(row for row in rows if row["NHS Number"] == second.nhs_number)
    assert leaving["Reason for leaving service"] == "2"
    assert leaving["Date of leaving service"] and not leaving["Visit/Appointment Date"]
    switch(client, old)
    assert action(client, old, "download-data").content == export
    assert action(client, old, "download-report").status_code == 403
    page = client.get(url(old, "pdu-upload-csv"))
    assert b"First upload after switching" in page.content
    template = (
        url(old, "pdu-download-template")
        + f"?dataset_year={old.audit_period.get_dataset_year()}"
    )
    assert template.encode() in page.content
    assert client.get(template).content.splitlines()[0] == export.splitlines()[0]
    for _ in range(2):
        current = active(old)
        queued = queue(client, old, export)
        assert active(old) == current
        assert queued.previous_id == current.pk
        upload_csv_task.run(*queued)
        new = active(old)
        assert new.pk == queued.pk
        assert not current.patients.exists()
        assert new.patients.count() == 2
        assert new.total_unique_visits == visits
        assert json.loads(new.visit_counts_per_patient) == {
            first.nhs_number: visits,
            second.nhs_number: 0,
        }
        assert (
            Visit.objects.filter(
                patient__submissions=new, patient__nhs_number=first.nhs_number
            ).count()
            == visits
        )
        patient = new.patients.get(nhs_number=second.nhs_number)
        assert not patient.visit_set.exists()
        assert "nhs_number" not in (patient.errors or {})
        transfer = Transfer.objects.get(patient=patient)
        assert transfer.reason_leaving_service == 2
        assert transfer.date_leaving_service == old.audit_period.start_date
        progress = client.get(
            url(old, "pdu-upload-csv-in-progress"), HTTP_HX_REQUEST="true"
        )
        assert progress.context["upload_complete"]
        assert not progress.context["unsaved_visits"]
    assert previous.patients.count() == 2
    old.refresh_from_db()
    assert old.total_unique_patients == 2
    assert old.total_unique_visits == visits
    assert not Transfer.objects.filter(
        patient__submissions=previous, reason_leaving_service=2
    ).exists()
    assert b"Download questionnaire CSV" in client.get(url(old)).content
    login(client, AUDIT_CENTRE_READER)
    assert b"Download questionnaire CSV" not in client.get(url(old)).content
    assert action(client, old, "download-data").status_code == 403
    login(client, RCPCH_AUDIT_TEAM)
    history = client.post(
        url(old), {"toggle_inactive_submissions": "on"}, HTTP_HX_REQUEST="true"
    )
    assert b"Download questionnaire CSV" in history.content
    assert action(client, old, "download-data").content == export
    wrong_period = client.post(
        url(previous), {"submit-data": "download-data", "audit_id": old.pk}
    )
    assert wrong_period.status_code == 403
    assert action(client, old, "switch-to-questionnaire").status_code == 403
    assert action(client, old, "delete-data").status_code == 403
    assert action(client, old, "download-data").content == export


def test_upload_controls_and_permissions(client, questionnaire):
    _, old, _, _ = questionnaire
    switch(client, old)
    export = action(client, old, "download-data").content
    upload_url = url(old, "pdu-upload-csv")
    login(client, AUDIT_CENTRE_READER)
    page = client.get(upload_url)
    assert b"do not have permission" in page.content
    assert b'disabled aria-describedby="upload-restriction"' in page.content
    assert client.get(url(old, "pdu-upload-csv-in-progress")).status_code == 403
    assert (
        client.post(
            upload_url, {"csv_upload": SimpleUploadedFile("test.csv", export)}
        ).status_code
        == 403
    )

    old.audit_period.is_open = False
    old.audit_period.is_visible = True
    old.audit_period.save()
    login(client, AUDIT_CENTRE_COORDINATOR)
    page = client.get(upload_url)
    assert b"closed for uploads" in page.content
    assert b'disabled aria-describedby="upload-restriction"' in page.content
    assert (
        client.post(
            upload_url, {"csv_upload": SimpleUploadedFile("test.csv", export)}
        ).status_code
        == 403
    )
    assert active(old) == old
    assert old.patients.count() == 2
    assert not Submission.objects.filter(
        audit_period=old.audit_period, submission_active=False
    ).exists()


@pytest.mark.parametrize("missing", [False, True])
def test_inconsistent_transfer_blocks_export_and_switch(client, questionnaire, missing):
    _, old, _, second = questionnaire
    transfer = Transfer.objects.filter(patient=second)
    if missing:
        transfer.delete()
    else:
        other = create_submission(old.audit_period, GOSH_PZ_CODE)
        transfer.update(paediatric_diabetes_unit=other.paediatric_diabetes_unit)
    assert action(client, old, "download-data").status_code == 403
    login(client, RCPCH_AUDIT_TEAM)
    assert action(client, old, "switch-to-csv").status_code == 403
    old.refresh_from_db()
    assert old.submission_active and not old.csv_file_name and not old.csv_file
    assert old.patients.count() == 2


def test_legacy_questionnaire_must_match_selected_year(client, questionnaire):
    previous, old, _, _ = questionnaire
    expected = action(client, old, "download-data").content
    Submission.objects.filter(pk=old.pk).update(audit_period=None)
    assert action(client, old, "download-data").content == expected
    assert Submission.objects.get(pk=old.pk).audit_period_id is None
    response = client.post(
        url(previous), {"submit-data": "download-data", "audit_id": old.pk}
    )
    assert response.status_code == 403


@pytest.mark.parametrize("omission", ["patient", "visit", "leaving"])
def test_incomplete_first_replacement_is_refused(client, questionnaire, omission):
    _, old, first, second = questionnaire
    for _ in range(2):
        VisitFactory(patient=first, visit_date=old.audit_period.start_date)
    rows = list(
        csv.DictReader(StringIO(action(client, old, "download-data").content.decode()))
    )
    if omission == "patient":
        rows = [r for r in rows if r["NHS Number"] != second.nhs_number]
    elif omission == "visit":
        rows.remove(next(r for r in rows if r["NHS Number"] == first.nhs_number))
    else:
        for row in rows:
            row["Date of leaving service"] = row["Reason for leaving service"] = ""
    out = StringIO()
    writer = csv.DictWriter(out, rows[0].keys())
    writer.writeheader()
    writer.writerows(rows)
    switch(client, old)
    queued = queue(client, old, out.getvalue().encode())
    upload_csv_task.run(*queued)
    assert active(old) == old
    assert old.patients.count() == 2
    assert first.visit_set.count() == 2
    assert Transfer.objects.get(patient=second).reason_leaving_service == 2
    assert not Submission.objects.get(pk=queued.pk).patients.exists()
    progress = client.get(
        url(old, "pdu-upload-csv-in-progress"), HTTP_HX_REQUEST="true"
    )
    assert (
        b"questionnaire" in progress.content and b"successfully" not in progress.content
    )


def test_worker_error_and_out_of_order_retry(client, questionnaire):
    _, old, first, _ = questionnaire
    VisitFactory(patient=first, visit_date=old.audit_period.start_date)
    export = action(client, old, "download-data").content
    switch(client, old)
    interrupted = queue(client, old, export)
    with patch(
        "project.npda.tasks.csv_upload", side_effect=RuntimeError("interrupted")
    ):
        with pytest.raises(RuntimeError, match="interrupted"):
            upload_csv_task.run(*interrupted)
    assert active(old) == old
    assert old.patients.count() == 2
    progress = client.get(
        url(old, "pdu-upload-csv-in-progress"), HTTP_HX_REQUEST="true"
    )
    assert b"Upload failed" in progress.content
    delayed = queue(client, old, export)
    retry = queue(client, old, export)
    progress_url = url(old, "pdu-upload-csv-in-progress")
    progress = client.get(progress_url, {"submission": retry.pk})
    assert progress.content.count(b'id="upload-container"') == 1
    assert f"?submission={retry.pk}".encode() in progress.content
    upload_csv_task.run(*retry)
    upload_csv_task.run(*delayed)
    upload_csv_task.run(*retry)
    assert active(old).pk == retry.pk
    assert active(old).patients.count() == 2
    assert not Submission.objects.get(pk=delayed.pk).patients.exists()
    progress = client.get(
        progress_url, {"submission": delayed.pk}, HTTP_HX_REQUEST="true"
    )
    assert b"A newer file was submitted" in progress.content
    assert b"Upload complete" not in progress.content


def test_legacy_switch_jersey_keeps_leading_zeroes(client):
    period = AuditPeriod.objects.get(slug="2026-2027")
    old = create_submission(
        period,
        "PZ248",
        "dummy_csv_to_switch_from_questionnaire_to_csv_upload.csv",
        b"placeholder",
    )
    old.patients.add(
        PatientFactory(
            transfer__paediatric_diabetes_unit=old.paediatric_diabetes_unit,
            visit=None,
            nhs_number=None,
            unique_reference_number="001234",
            sex=1,
            ethnicity="A",
            date_of_birth=date(2014, 4, 1),
            diagnosis_date=date(2020, 4, 1),
        )
    )
    login(client, RCPCH_AUDIT_TEAM)
    export = action(client, old, "download-data").content
    assert export.startswith(b"Unique Reference Number,")
    queued = queue(
        client,
        old,
        export.replace(b"Unique Reference Number,", b"unique reference number ,"),
    )
    upload_csv_task.run(*queued)
    assert active(old).pk == queued.pk
    patient = active(old).patients.get()
    assert patient.unique_reference_number == "001234"
    assert not patient.visit_set.exists()
    assert action(client, old, "download-data").content == export


def test_failed_handover_rolls_back_deletion(client, questionnaire):
    _, old, first, second = questionnaire
    VisitFactory(patient=first, visit_date=old.audit_period.start_date)
    switch(client, old)
    queued = queue(client, old, action(client, old, "download-data").content)
    save = Submission.save

    def fail_activation(submission, *args, **kwargs):
        if submission.pk == queued.pk and submission.submission_active:
            assert not old.patients.exists()
            raise RuntimeError("activation failed")
        return save(submission, *args, **kwargs)

    with patch.object(Submission, "save", fail_activation):
        with pytest.raises(RuntimeError, match="activation failed"):
            upload_csv_task.run(*queued)
    assert active(old) == old
    assert old.patients.count() == 2
    assert first.visit_set.count() == 1
    assert Transfer.objects.get(patient=second).reason_leaving_service == 2
    assert not Submission.objects.get(pk=queued.pk).patients.exists()


def test_invalid_visit_is_not_a_patient_only_row(client, questionnaire):
    _, old, first, _ = questionnaire
    switch(client, old)
    rows = list(
        csv.DictReader(StringIO(action(client, old, "download-data").content.decode()))
    )
    next(r for r in rows if r["NHS Number"] == first.nhs_number)[
        "Visit/Appointment Date"
    ] = "not a date"
    out = StringIO()
    writer = csv.DictWriter(out, rows[0].keys())
    writer.writeheader()
    writer.writerows(rows)
    queued = queue(client, old, out.getvalue().encode())
    upload_csv_task.run(*queued)
    assert active(old).pk == queued.pk
    visit = Visit.objects.get(patient__submissions=active(old))
    assert "visit_date" in visit.errors
    assert json.loads(active(old).visit_counts_per_patient)[first.nhs_number] == 1


def test_another_upload_finishes_during_parsing(client, questionnaire):
    _, old, _, _ = questionnaire
    switch(client, old)
    export = action(client, old, "download-data").content
    first = queue(client, old, export)

    def parse_while_worker_finishes(*args, **kwargs):
        upload_csv_task.run(*first)
        return csv_parse(*args, **kwargs)

    # Without checking the original submission ID this would be treated
    # as an ordinary second CSV and could skip the questionnaire checks.
    incomplete = b"".join(export.splitlines(keepends=True)[:2])
    with patch(
        "project.npda.views.submissions.csv_parse",
        side_effect=parse_while_worker_finishes,
    ):
        second = queue(client, old, incomplete)
    assert second.previous_id == old.pk
    assert active(old).pk == first.pk
    upload_csv_task.run(*second)
    assert active(old).pk == first.pk
    assert active(old).patients.count() == 2
    assert not Submission.objects.get(pk=second.pk).patients.exists()


def test_first_csv_and_ordinary_replacement(client, questionnaire):
    _, old, first, _ = questionnaire
    VisitFactory(patient=first, visit_date=old.audit_period.start_date)
    export = action(client, old, "download-data").content
    old.submission_active = False
    old.save(update_fields=["submission_active"])

    failed = queue(client, old, export)
    assert failed.previous_id is None
    with patch.object(Visit, "save", side_effect=RuntimeError("visit save failed")):
        upload_csv_task.run(*failed)
    assert not Submission.objects.filter(
        audit_period=old.audit_period,
        paediatric_diabetes_unit=old.paediatric_diabetes_unit,
        submission_active=True,
    ).exists()
    assert not Submission.objects.get(pk=failed.pk).patients.exists()
    retry = queue(client, old, export)
    upload_csv_task.run(*retry)
    assert active(old).pk == retry.pk
    assert active(old).patients.count() == 2

    # A subsequent, ordinary CSV can legitimately change the cohort.
    replacement = queue(client, old, b"".join(export.splitlines(keepends=True)[:2]))
    upload_csv_task.run(*replacement)
    assert active(old).pk == replacement.pk
    assert active(old).patients.count() == 1
    assert not Submission.objects.get(pk=retry.pk).patients.exists()
    assert old.patients.count() == 2


def test_worker_cannot_replace_a_reopened_questionnaire(client, questionnaire):
    _, old, _, _ = questionnaire
    switch(client, old)
    queued = queue(client, old, action(client, old, "download-data").content)
    login(client, RCPCH_AUDIT_TEAM)
    assert action(client, old, "switch-to-questionnaire").status_code == 302
    upload_csv_task.run(*queued)
    assert active(old) == old
    assert not active(old).csv_file_name
    assert old.patients.count() == 2


def test_command_cannot_bypass_questionnaire_checks(client, questionnaire, tmp_path):
    _, old, _, _ = questionnaire
    path = tmp_path / "questionnaire.csv"
    rows = action(client, old, "download-data").content.splitlines(keepends=True)
    path.write_bytes(b"".join(rows[:2]))
    args = (
        "upload_csv",
        "--file",
        str(path),
        "--user",
        str(old.submission_by_id),
        "--pz-code",
        ALDER_HEY_PZ_CODE,
        "--audit-year",
        str(old.audit_year),
    )
    with pytest.raises(CommandError, match="switch"):
        call_command(*args)
    switch(client, old)
    with pytest.raises(CommandError, match="replacement failed"):
        call_command(*args)
    assert active(old) == old
    assert old.patients.count() == 2
    path.write_bytes(b"".join(rows))
    call_command(*args)
    assert active(old) != old
    assert active(old).patients.count() == 2


@pytest.mark.parametrize("failure", ["broker", "save_visit"])
def test_partial_replacement_never_becomes_active(client, questionnaire, failure):
    _, old, first, _ = questionnaire
    VisitFactory(patient=first, visit_date=old.audit_period.start_date)
    switch(client, old)
    export = action(client, old, "download-data").content
    if failure == "broker":
        upload_url = url(old, "pdu-upload-csv")
        with patch(
            "project.npda.views.submissions.upload_csv_task.delay",
            side_effect=RuntimeError("broker unavailable"),
        ):
            response = client.post(
                upload_url, {"csv_upload": SimpleUploadedFile("test.csv", export)}
            )
        assert response.url == upload_url
        failed = Submission.objects.latest("pk")
    else:
        queued = queue(client, old, export)
        with patch.object(Visit, "save", side_effect=RuntimeError("visit save failed")):
            upload_csv_task.run(*queued)
        failed = Submission.objects.get(pk=queued.pk)
    assert failed.csv_status == Submission.CSVStatus.FAILED
    assert not failed.patients.exists()
    assert active(old) == old
    assert old.patients.count() == 2
    assert first.visit_set.count() == 1
