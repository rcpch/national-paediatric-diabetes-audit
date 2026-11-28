"""
Management command to fill in (or, with ``--rebuild``, recalculate) the fields
on Patients and Visits in one audit period that are calculated from external
APIs when a patient or visit is saved:

Patient (``validate_patient_async``):
- ``location_bng`` and ``location_wgs84``, from postcodes.io
- ``index_of_multiple_deprivation_quintile``, from the RCPCH Census Platform,
  using the audit period's England IMD year
- ``gp_practice_ods_code`` / ``gp_practice_postcode``, from the NHS ODS API
  (whichever of the two is missing is looked up from the other)

Visit (``validate_visit_async``):
- ``height_centile`` / ``height_sds``, ``weight_centile`` / ``weight_sds`` and
  ``bmi_centile`` / ``bmi_sds``, from the RCPCH Digital Growth Charts API
- ``bmi``, calculated locally from height and weight

By default only missing values are filled in, for example where an API was
unavailable when the patient or visit was saved, so the command can be rerun
until nothing is left. ``--rebuild`` recalculates every field for every patient
and visit in scope. A failed lookup never clears an existing value.

Usage:
    # Fill in missing values for an audit period:
    python manage.py recalculate_external_fields --audit-period 2026-2027

    # Recalculate everything for an audit period:
    python manage.py recalculate_external_fields --audit-period 2026-2027 --rebuild

    # Restrict to one PDU:
    python manage.py recalculate_external_fields --audit-period 2026-2027 --pz-code PZ130

    # Show how many lookups would be made, without calling any APIs:
    python manage.py recalculate_external_fields --audit-period 2026-2027 --dry-run

Superusers can also run it from the Django admin, under "Administrative tools".
"""

import asyncio
import logging
from dataclasses import dataclass, field

from asgiref.sync import async_to_sync
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q
from httpx import AsyncClient

from project.constants.postcodes import (
    is_isle_of_man_postcode,
    is_jersey_postcode,
    skip_api_validation_for_postcode,
)
from project.npda.forms.external_patient_validators import validate_patient_async
from project.npda.forms.external_visit_validators import (
    CentileAndSDS,
    validate_visit_async,
)
from project.npda.models import AuditPeriod, Patient, Visit

logger = logging.getLogger(__name__)

# Matches the CSV upload, which found 5 the fastest (see csv_upload.py)
MAX_CONCURRENT_LOOKUPS = 5

PATIENT_FIELD_GROUPS = ("location", "imd", "gp_practice")
VISIT_FIELD_GROUPS = ("height", "weight", "bmi")

FIELD_GROUP_LABELS = {
    "location": "location",
    "imd": "IMD quintile",
    "gp_practice": "GP practice",
    "height": "height centile",
    "weight": "weight centile",
    "bmi": "BMI",
}


def _blank(field_name):
    return Q(**{f"{field_name}__isnull": True}) | Q(**{field_name: ""})


# Database pre-filters for missing values. Whether a lookup is possible is
# checked in Python by the *_lookups_needed functions below.
PATIENT_MISSING = (
    Q(location_bng__isnull=True)
    | Q(location_wgs84__isnull=True)
    | Q(index_of_multiple_deprivation_quintile__isnull=True)
    | _blank("gp_practice_ods_code")
    | _blank("gp_practice_postcode")
)

VISIT_MISSING = (
    (Q(height__gt=0) & (Q(height_centile__isnull=True) | Q(height_sds__isnull=True)))
    | (Q(weight__gt=0) & (Q(weight_centile__isnull=True) | Q(weight_sds__isnull=True)))
    | (
        Q(height__gt=0, weight__gt=0)
        & (Q(bmi__isnull=True) | Q(bmi_centile__isnull=True) | Q(bmi_sds__isnull=True))
    )
)


def patient_lookups_needed(patient: Patient, rebuild: bool) -> set[str]:
    """
    The patient field groups that need (and can have) an API lookup.
    Mirrors the checks in validate_patient_async, without calling any API.
    """
    postcode = patient.postcode
    location_possible = not skip_api_validation_for_postcode(postcode)
    imd_possible = (
        location_possible
        and not is_jersey_postcode(postcode)
        and not is_isle_of_man_postcode(postcode)
    )
    gp_possible = bool(patient.gp_practice_ods_code or patient.gp_practice_postcode)

    missing_location = patient.location_bng is None or patient.location_wgs84 is None
    missing_imd = patient.index_of_multiple_deprivation_quintile is None
    missing_gp = not patient.gp_practice_ods_code or not patient.gp_practice_postcode

    needed = set()
    if location_possible and (rebuild or missing_location):
        needed.add("location")
    if imd_possible and (rebuild or missing_imd):
        needed.add("imd")
    if gp_possible and (rebuild or missing_gp):
        needed.add("gp_practice")
    return needed


def _positive(value) -> bool:
    return value is not None and value > 0


def visit_lookups_needed(visit: Visit, rebuild: bool) -> set[str]:
    """
    The visit field groups that need (and can have) a calculation.
    Mirrors the checks in validate_visit_async, without calling any API.
    """
    patient = visit.patient
    if not patient.date_of_birth or not visit.height_weight_observation_date:
        return set()

    sex_known = patient.sex in (1, 2)
    has_height = _positive(visit.height)
    has_weight = _positive(visit.weight)

    needed = set()
    if (
        sex_known
        and has_height
        and (rebuild or visit.height_centile is None or visit.height_sds is None)
    ):
        needed.add("height")
    if (
        sex_known
        and has_weight
        and (rebuild or visit.weight_centile is None or visit.weight_sds is None)
    ):
        needed.add("weight")
    # BMI itself is calculated locally so can be filled in without a known sex,
    # but its centile cannot.
    if (
        has_height
        and has_weight
        and (
            rebuild
            or visit.bmi is None
            or (sex_known and (visit.bmi_centile is None or visit.bmi_sds is None))
        )
    ):
        needed.add("bmi")
    return needed


def _is_value(value) -> bool:
    return value is not None and not isinstance(value, ValidationError)


@dataclass
class Counts:
    """updated / unchanged / failed counts per field group."""

    groups: tuple[str, ...]
    by_group: dict = field(init=False)
    errors: int = 0

    def __post_init__(self):
        self.by_group = {
            group: {"updated": 0, "unchanged": 0, "failed": 0} for group in self.groups
        }

    def add(self, group, status):
        self.by_group[group][status] += 1

    def summary(self):
        return ", ".join(
            f"{FIELD_GROUP_LABELS[group]} {c['updated']} updated"
            + (f"/{c['unchanged']} unchanged" if c["unchanged"] else "")
            + f"/{c['failed']} failed"
            for group, c in self.by_group.items()
        )


def _record_change(changes, counts, group, old_values: dict, new_values: dict):
    """Adds new_values to changes, counting the group as updated or unchanged."""
    if all(old_values[key] == value for key, value in new_values.items()):
        counts.add(group, "unchanged")
    else:
        counts.add(group, "updated")
        changes.update(new_values)


def _patient_identifier(patient):
    return patient.nhs_number or patient.unique_reference_number or patient.pk


class Command(BaseCommand):
    help = (
        "Fill in missing fields calculated from external APIs (or, with --rebuild, "
        "recalculate them all) for Patients and Visits in an audit period."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--audit-period",
            type=str,
            required=True,
            help="Slug of the audit period to process, e.g. 2026-2027.",
        )
        parser.add_argument(
            "--pz-code",
            type=str,
            help="Only process patients in this PDU's submissions.",
        )
        parser.add_argument(
            "--rebuild",
            action="store_true",
            help=(
                "Recalculate every field for every patient and visit, not just "
                "missing ones. A failed lookup keeps the existing value."
            ),
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report how many lookups would be made without calling any APIs or saving anything.",
        )

    def handle(self, *args, **options):
        slug = options["audit_period"]
        audit_period = AuditPeriod.objects.filter(slug=slug).first()
        if not audit_period:
            raise CommandError(f"Unknown audit period: {slug}")

        self.verbosity = options["verbosity"]
        rebuild = options["rebuild"]
        pz_code = options.get("pz_code")

        patients = Patient.objects.filter(
            submissions__submission_active=True,
            submissions__audit_period=audit_period,
        )
        if pz_code:
            patients = patients.filter(
                submissions__paediatric_diabetes_unit__pz_code=pz_code
            )
        patients = patients.distinct()

        visits = Visit.objects.filter(patient__in=patients).select_related("patient")

        scope = f"audit period {audit_period.slug}" + (
            f", {pz_code}" if pz_code else ""
        )
        mode = "full rebuild" if rebuild else "missing values only"
        total_patients = patients.count()
        total_visits = visits.count()

        if not rebuild:
            patients = patients.filter(PATIENT_MISSING)
            visits = visits.filter(VISIT_MISSING)

        patient_work = [
            (patient, needed)
            for patient in patients.order_by("pk")
            if (needed := patient_lookups_needed(patient, rebuild))
        ]
        visit_work = [
            (visit, needed)
            for visit in visits.order_by("pk")
            if (needed := visit_lookups_needed(visit, rebuild))
        ]

        if options["dry_run"]:
            self._dry_run(
                scope,
                mode,
                total_patients,
                total_visits,
                patient_work,
                visit_work,
            )
            return

        self.stdout.write(
            f"Recalculating external fields for {scope} ({mode}): "
            f"{len(patient_work)} of {total_patients} patient(s) and "
            f"{len(visit_work)} of {total_visits} visit(s) to process…"
        )

        patient_counts, visit_counts = async_to_sync(self._run)(
            patient_work, visit_work, audit_period.get_england_imd_year()
        )

        self.stdout.write(
            self.style.SUCCESS(
                f"Done ({scope}, {mode}). "
                f"Patients ({len(patient_work)} processed): {patient_counts.summary()}, "
                f"{patient_counts.errors} errors. "
                f"Visits ({len(visit_work)} processed): {visit_counts.summary()}, "
                f"{visit_counts.errors} errors."
            )
        )

    def _dry_run(
        self, scope, mode, total_patients, total_visits, patient_work, visit_work
    ):
        def tally(work, groups):
            return ", ".join(
                f"{FIELD_GROUP_LABELS[group]} {sum(group in needed for _, needed in work)}"
                for group in groups
            )

        self.stdout.write(
            f"[DRY RUN] {scope} ({mode}): {total_patients} patient(s) and "
            f"{total_visits} visit(s). "
            f"Would look up {len(patient_work)} patient(s) "
            f"({tally(patient_work, PATIENT_FIELD_GROUPS)}) and "
            f"{len(visit_work)} visit(s) ({tally(visit_work, VISIT_FIELD_GROUPS)}). "
            "Patients and visits without the data needed for a lookup (for example "
            "no postcode, or no date of birth) are not counted."
        )

    async def _run(self, patient_work, visit_work, england_imd_year):
        patient_counts = Counts(PATIENT_FIELD_GROUPS)
        visit_counts = Counts(VISIT_FIELD_GROUPS)
        semaphore = asyncio.Semaphore(MAX_CONCURRENT_LOOKUPS)

        async def run_one(process, obj, needed, counts, label):
            async with semaphore:
                try:
                    await process(obj, needed, counts)
                except Exception as exc:
                    counts.errors += 1
                    self.stderr.write(self.style.ERROR(f"  {label}: ERROR — {exc}"))
                    logger.exception("recalculate_external_fields failed for %s", label)

        async with AsyncClient() as client:

            async def process_patient(patient, needed, counts):
                await self._process_patient(
                    patient, needed, counts, client, england_imd_year
                )

            async def process_visit(visit, needed, counts):
                await self._process_visit(visit, needed, counts, client)

            async with asyncio.TaskGroup() as tg:
                for patient, needed in patient_work:
                    tg.create_task(
                        run_one(
                            process_patient,
                            patient,
                            needed,
                            patient_counts,
                            f"Patient {_patient_identifier(patient)}",
                        )
                    )
                for visit, needed in visit_work:
                    tg.create_task(
                        run_one(
                            process_visit,
                            visit,
                            needed,
                            visit_counts,
                            f"Visit {visit.pk} (patient {_patient_identifier(visit.patient)})",
                        )
                    )

        return patient_counts, visit_counts

    async def _process_patient(self, patient, needed, counts, client, england_imd_year):
        needs_postcode = bool(needed & {"location", "imd"})
        needs_gp = "gp_practice" in needed

        # Only pass the inputs for the lookups we need, so no other API is called
        result = await validate_patient_async(
            postcode=patient.postcode if needs_postcode else None,
            gp_practice_ods_code=patient.gp_practice_ods_code if needs_gp else None,
            gp_practice_postcode=patient.gp_practice_postcode if needs_gp else None,
            async_client=client,
            england_imd_year=england_imd_year,
        )

        old = {
            "location_bng": patient.location_bng,
            "location_wgs84": patient.location_wgs84,
            "index_of_multiple_deprivation_quintile": patient.index_of_multiple_deprivation_quintile,
            "gp_practice_ods_code": patient.gp_practice_ods_code,
            "gp_practice_postcode": patient.gp_practice_postcode,
        }
        changes = {}

        if "location" in needed:
            if _is_value(result.location_bng) and _is_value(result.location_wgs84):
                _record_change(
                    changes,
                    counts,
                    "location",
                    old,
                    {
                        "location_bng": result.location_bng,
                        "location_wgs84": result.location_wgs84,
                    },
                )
            else:
                counts.add("location", "failed")

        if "imd" in needed:
            quintile = result.index_of_multiple_deprivation_quintile
            if _is_value(quintile):
                _record_change(
                    changes,
                    counts,
                    "imd",
                    old,
                    {"index_of_multiple_deprivation_quintile": quintile},
                )
            else:
                counts.add("imd", "failed")

        if needs_gp:
            if _is_value(result.gp_practice_ods_code) and _is_value(
                result.gp_practice_postcode
            ):
                _record_change(
                    changes,
                    counts,
                    "gp_practice",
                    old,
                    {
                        "gp_practice_ods_code": result.gp_practice_ods_code,
                        "gp_practice_postcode": result.gp_practice_postcode,
                    },
                )
            else:
                counts.add("gp_practice", "failed")

        if changes:
            # .update() rather than .save() so nothing else on the record changes
            await Patient.objects.filter(pk=patient.pk).aupdate(**changes)

        if self.verbosity >= 2:
            self.stdout.write(
                f"  Patient {_patient_identifier(patient)}: "
                + (", ".join(sorted(changes)) if changes else "no changes")
            )

    async def _process_visit(self, visit, needed, counts, client):
        patient = visit.patient
        needs_height = bool(needed & {"height", "bmi"})
        needs_weight = bool(needed & {"weight", "bmi"})

        result = await validate_visit_async(
            birth_date=patient.date_of_birth,
            observation_date=visit.height_weight_observation_date,
            sex=patient.sex,
            height=visit.height if needs_height else None,
            weight=visit.weight if needs_weight else None,
            async_client=client,
        )

        old = {
            "height_centile": visit.height_centile,
            "height_sds": visit.height_sds,
            "weight_centile": visit.weight_centile,
            "weight_sds": visit.weight_sds,
            "bmi": visit.bmi,
            "bmi_centile": visit.bmi_centile,
            "bmi_sds": visit.bmi_sds,
        }
        changes = {}

        for group in ("height", "weight"):
            if group not in needed:
                continue
            centile_sds = getattr(result, f"{group}_result")
            if isinstance(centile_sds, CentileAndSDS):
                _record_change(
                    changes,
                    counts,
                    group,
                    old,
                    {
                        f"{group}_centile": centile_sds.centile,
                        f"{group}_sds": centile_sds.sds,
                    },
                )
            else:
                counts.add(group, "failed")

        if "bmi" in needed:
            new_values = {}
            if result.bmi is not None:
                new_values["bmi"] = result.bmi
            if isinstance(result.bmi_result, CentileAndSDS):
                new_values["bmi_centile"] = result.bmi_result.centile
                new_values["bmi_sds"] = result.bmi_result.sds

            # A BMI centile can't be calculated without a known sex, but the
            # BMI itself can
            sex_known = patient.sex in (1, 2)
            complete = "bmi" in new_values and (
                "bmi_centile" in new_values or not sex_known
            )
            if complete:
                _record_change(changes, counts, "bmi", old, new_values)
            else:
                # Keep what we have (e.g. the BMI if its centile lookup failed)
                changes.update(new_values)
                counts.add("bmi", "failed")

        if changes:
            await Visit.objects.filter(pk=visit.pk).aupdate(**changes)

        if self.verbosity >= 2:
            self.stdout.write(
                f"  Visit {visit.pk}: "
                + (", ".join(sorted(changes)) if changes else "no changes")
            )
