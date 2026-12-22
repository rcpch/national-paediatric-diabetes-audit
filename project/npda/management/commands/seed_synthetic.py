"""Create synthetic dashboard and map data in the local Compose database."""

import os
import random

import nhs_number
from django.conf import settings
from django.contrib.gis.geos import Point
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils import timezone

from project.npda.general_functions.data_generator_extended import (
    AgeRange,
    FakePatientCreator,
    HbA1cTargetRange,
    VisitType,
)
from project.npda.models import (
    AuditPeriod,
    NPDAUser,
    PaediatricDiabetesUnit,
    Submission,
    Transfer,
    Visit,
)

UNIT_SIZES = {"PZ999": 56, "PZ251": 28, "PZ252": 16}
AGES = (AgeRange.AGE_5_10, AgeRange.AGE_11_15, AgeRange.AGE_16_19)
TARGETS = tuple(HbA1cTargetRange)
VISITS = [
    VisitType.CLINIC,
    VisitType.DIETICIAN,
    VisitType.CLINIC,
    VisitType.ANNUAL_REVIEW,
    VisitType.CLINIC,
]


def seed_patients(submission, count):
    pdu = submission.paediatric_diabetes_unit
    centre = pdu.lead_organisation_geocoordinates
    period = submission.audit_period
    generator = FakePatientCreator(period.start_date, period.end_date)
    identifiers = set()
    visits = []
    for i in range(count):
        age = AGES[i % len(AGES)]
        control = TARGETS[(i // len(AGES)) % len(TARGETS)]
        number = nhs_number.generate(for_region=nhs_number.REGION_SYNTHETIC)[0]
        while number in identifiers:
            number = nhs_number.generate(for_region=nhs_number.REGION_SYNTHETIC)[0]
        identifiers.add(number)
        point = Point(
            random.gauss(centre.x, 0.075), random.gauss(centre.y, 0.042), srid=4326
        )
        (patient,) = generator.build_fake_patients(
            1,
            age,
            nhs_number=number,
            unique_reference_number=None,
            is_valid=True,
            transfer=None,
            visit=None,
            location_wgs84=point,
            location_bng=point.transform(27700, clone=True),
            index_of_multiple_deprivation_quintile=i % 5 + 1,
        )
        patient.save()
        Transfer.objects.create(patient=patient, paediatric_diabetes_unit=pdu)
        submission.add_patient(patient)
        patient_visits = generator.build_fake_visits(
            [patient], age, control, VISITS, is_valid=True
        )
        # The shared generator supplies the original combined treatment fields.
        if period.get_dataset_year() == 2026:
            for visit in patient_visits:
                if visit.hba1c_date:
                    # Injections, standalone pumps and hybrid closed loops.
                    visit.insulin_regimen = (3, 3, 4, 5)[i % 4]
                    visit.cgm_use = 2 if i % 4 == 0 else 1
                visit.treatment = None
                visit.closed_loop_system = None
                visit.glucose_monitoring = None
                visit.hba1c_format = None
                visit.smoking_status = None
        visits.extend(patient_visits)
    Visit.objects.bulk_create(visits)


class Command(BaseCommand):
    help = "Seed local dashboard maps for the two most recent visible audit periods."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run", action="store_true", help="Preview without writing data."
        )

    def handle(self, *args, **options):
        if (
            not settings.DEBUG
            or "CONTAINER_APP_NAME" in os.environ
            or connection.settings_dict["HOST"] != "postgis"
        ):
            raise CommandError(
                "Only run seed_synthetic in the local debug Compose stack."
            )
        admin = NPDAUser.objects.filter(
            email=settings.LOCAL_DEV_ADMIN_EMAIL, is_superuser=True
        ).first()
        periods = list(
            AuditPeriod.objects.filter(
                is_visible=True, start_date__lte=timezone.localdate()
            ).order_by("-start_date")[:2]
        )
        if not admin or not periods:
            raise CommandError(
                "Wait for s/up to create the local admin and audit periods."
            )
        with transaction.atomic():
            for code, count in UNIT_SIZES.items():
                pdu = (
                    PaediatricDiabetesUnit.objects.select_for_update()
                    .filter(pz_code=code)
                    .first()
                )
                if not pdu or not pdu.lead_organisation_geocoordinates:
                    self.stdout.write(f"Skip {code}: missing unit or coordinates.")
                    continue
                for period in periods:
                    label = f"{code} {period.slug}"
                    if Submission.objects.filter(
                        paediatric_diabetes_unit=pdu, audit_period=period
                    ).exists():
                        self.stdout.write(f"Skip {label}: submission already exists.")
                        continue
                    if options["dry_run"]:
                        self.stdout.write(f"Would create {label}: {count} patients.")
                        continue
                    submission = Submission.objects.create(
                        paediatric_diabetes_unit=pdu,
                        audit_period=period,
                        audit_year=period.start_date.year,
                        submission_date=timezone.now(),
                        submission_by=admin,
                        submission_active=True,
                    )
                    seed_patients(submission, count)
                    self.stdout.write(
                        f"Created {label}: {count} patients, {count * len(VISITS)} visits."
                    )
