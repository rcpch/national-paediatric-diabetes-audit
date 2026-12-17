from datetime import date

from django.contrib.gis.db import models
from django.core.exceptions import PermissionDenied, ValidationError

from project.constants import (
    CAN_EDIT_CLOSED_AUDIT_PERIODS,
    CAN_VIEW_HIDDEN_AUDIT_PERIODS,
)


class AuditPeriodManager(models.Manager):
    def get_default_audit_period(self):
        audit_period = self.get_queryset().filter(is_open=True).earliest("start_date")

        if not audit_period:
            audit_period = self.get_queryset().first()

            if not audit_period:
                raise ValidationError(
                    "No audit periods. Restart or run `python manage.py seed --mode=seed_audit_periods` manually"
                )

        return audit_period

    def get_audit_period_for_request(self, request):
        can_view_all_data = request.user.has_perm("npda.can_view_hidden_audit_periods")

        slug = request.resolver_match.kwargs["audit_period"]

        try:
            audit_period = AuditPeriod.objects.get(slug=slug)
        except AuditPeriod.DoesNotExist as e:
            if not can_view_all_data:
                raise PermissionDenied(f"Audit period {slug} does not exist") from e

            raise e

        if (
            not audit_period.is_visible
            and not audit_period.is_open
            and not can_view_all_data
        ):
            raise PermissionDenied(f"Audit period {slug} is not visible")

        return audit_period


class AuditPeriod(models.Model):
    objects = AuditPeriodManager()

    is_open = models.BooleanField()
    is_visible = models.BooleanField()

    start_date = models.DateField()
    end_date = models.DateField()

    slug = models.SlugField(unique=True)

    class Meta:
        permissions = [
            CAN_VIEW_HIDDEN_AUDIT_PERIODS,
            CAN_EDIT_CLOSED_AUDIT_PERIODS,
        ]

    # For compatibility with old code
    def audit_year(self):
        return self.start_date.year

    def get_dataset_year(self):
        """Return the dataset year for this audit period. This is either 2021 or 2026."""
        if self.start_date >= date(2026, 4, 1):
            return 2026
        else:
            return 2021

    def get_england_imd_year(self):
        """
        Return the England IMD publication year to use for postcode lookups in
        this audit period: 2025 for the 2026 dataset, otherwise 2019. Wales,
        Scotland and Northern Ireland have their own datasets and ignore this.
        """
        return 2025 if self.get_dataset_year() >= 2026 else 2019

    def display_name(self):
        return f"{self.start_date.year} - {self.end_date.year}"

    def can_start_questionnaire(self, user):
        return self.is_allowed_to_edit(user) and user.has_perms(
            ("npda.can_submit_csv", "npda.add_patient")
        )

    def is_allowed_to_edit(self, user):
        return (
            user and user.has_perm("npda.can_edit_closed_audit_periods")
        ) or self.is_open

    def kpi_calculation_date(self):
        today = date.today()

        if self.start_date > today:
            # Future audit period - likely no data yet but you can still select it
            return self.start_date
        elif today > self.end_date:
            # Past audit period
            return self.end_date
        else:
            # Current audit period
            return today

    def clean(self):
        if self.end_date <= self.start_date:
            raise ValidationError("Audit start date must be before the audit end date.")

    def previous_audit_period(self):
        return (
            AuditPeriod.objects.filter(end_date__lt=self.start_date)
            .order_by("-end_date")
            .first()
        )

    def __str__(self):
        return f"AuditPeriod {self.start_date} - {self.end_date}"
