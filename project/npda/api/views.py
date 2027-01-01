"""Synthetic trials of the patient and visit contract proposed in #1011."""

from functools import cached_property
from uuid import uuid4

from django.core.exceptions import ValidationError as ModelValidationError
from django.db import transaction
from django.forms import model_to_dict
from django.utils import timezone
from oauth2_provider.contrib.rest_framework import OAuth2Authentication
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.parsers import JSONParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.viewsets import ViewSet

from project.constants.csv_headings import (
    get_csv_heading_objects_for_year_and_unique_identifier,
)
from project.npda.forms.patient_form import PatientForm
from project.npda.forms.visit_form import VisitForm
from project.npda.models import AuditPeriod, Patient, Submission, Transfer, Visit

from .models import PDUAccessTokenProfile


class SubmissionViewSet(ViewSet):
    authentication_classes = [OAuth2Authentication]
    permission_classes = [IsAuthenticated]
    parser_classes = [JSONParser]
    http_method_names = ["get", "head", "post", "patch", "put"]

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        read = request.method in ("GET", "HEAD")
        # Writes return the saved record, so they require read access too.
        scopes = ["patient:read"] if read else ["patient:read", "patient:write"]
        profile = (
            PDUAccessTokenProfile.objects.select_related("paediatric_diabetes_unit")
            .filter(
                access_token=request.auth,
                is_active=True,
                revoked_at=None,
                paediatric_diabetes_unit__active=True,
            )
            .first()
        )
        if (
            not profile
            or not request.auth.is_valid(scopes)
            or not request.user.is_active
        ):
            raise PermissionDenied()
        self.pdu = profile.paediatric_diabetes_unit
        if not request.user.organisation_employers.filter(pk=self.pdu.pk).exists():
            raise PermissionDenied()
        if not read and profile.access_level != "readwrite":
            raise PermissionDenied()
        model = self.model._meta.model_name
        permissions = {f"npda.view_{model}", "npda.view_patient"}
        if not read:
            action = "add" if request.method == "POST" else "change"
            permissions.add(f"npda.{action}_{model}")
        if not request.user.has_perms(permissions):
            raise PermissionDenied()
        try:
            self.period = AuditPeriod.objects.get(
                slug=kwargs["period"], is_open=True, is_visible=True
            )
        except AuditPeriod.DoesNotExist as exc:
            raise NotFound() from exc
        identifier = "jersey" if self.pdu.pz_code == "PZ248" else "england"
        headings = get_csv_heading_objects_for_year_and_unique_identifier(
            self.period.get_dataset_year(), identifier
        )
        self.identifier = headings[0]["model_field"]
        self.fields = [
            h["model_field"] for h in headings if h.get("model") == self.model.__name__
        ]

    @cached_property
    def submission(self):
        submissions = Submission.objects.filter(
            audit_period=self.period,
            paediatric_diabetes_unit=self.pdu,
            submission_active=True,
        )
        if self.request.method not in ("GET", "HEAD"):
            submissions = submissions.select_for_update()
        try:
            return submissions.get()
        except (Submission.DoesNotExist, Submission.MultipleObjectsReturned) as exc:
            raise NotFound() from exc

    @cached_property
    def patients(self):
        return self.submission.patients.filter(
            paediatric_diabetes_units__paediatric_diabetes_unit=self.pdu
        )

    @cached_property
    def patient(self):
        try:
            patient = self.patients.get(**{self.identifier: self.kwargs["identifier"]})
        except (Patient.DoesNotExist, Patient.MultipleObjectsReturned) as exc:
            raise NotFound() from exc
        if self.request.method not in ("GET", "HEAD"):
            if patient.paediatric_diabetes_units.filter(
                date_leaving_service__isnull=False
            ).exists():
                raise PermissionDenied()
            if patient.submissions.exclude(pk=self.submission.pk).exists():
                raise PermissionDenied()
        return patient

    def represent(self, obj):
        return model_to_dict(obj, fields=self.fields + self.extra_fields)

    def list(self, request, **kwargs):
        return Response([self.represent(item) for item in self.records()])

    def retrieve(self, request, **kwargs):
        return Response(self.represent(self.record()))

    @transaction.atomic
    def write(self, request, *, create=False, partial=False):
        if self.submission.csv_file_name is not None:
            raise PermissionDenied()
        if not isinstance(request.data, dict):
            raise ValidationError("Expected a JSON object.")
        unknown = request.data.keys() - set(self.fields)
        if unknown:
            raise ValidationError(
                dict.fromkeys(unknown, "Unexpected field for this dataset.")
            )
        instance = None if create else self.record()
        data = model_to_dict(instance, fields=self.fields) if partial else {}
        data.update(request.data)
        if (
            self.model is Patient
            and instance
            and data.get(self.identifier) != self.kwargs["identifier"]
        ):
            raise ValidationError("The patient identifier cannot change.")
        obj = self.save_record(data, instance)
        return Response(self.represent(obj), status=201 if create else 200)

    def create(self, request, **kwargs):
        return self.write(request, create=True)

    def update(self, request, **kwargs):
        return self.write(request)

    def partial_update(self, request, **kwargs):
        return self.write(request, partial=True)

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["X-Request-ID"] = str(uuid4())
        response["X-NPDA-Timestamp"] = timezone.now().isoformat()
        response["X-NPDA-Version"] = "1.0"
        response["Cache-Control"] = "no-store"
        return response


class PatientViewSet(SubmissionViewSet):
    model = Patient
    extra_fields = []

    def records(self):
        return self.patients.order_by("pk")

    def record(self):
        return self.patient

    def save_record(self, data, instance):
        if not data.get(self.identifier):
            raise ValidationError({self.identifier: "Required."})
        form = PatientForm(
            data=data,
            instance=instance,
            audit_period=self.period,
            paediatric_diabetes_unit=self.pdu,
        )
        if not form.is_valid():
            raise ValidationError(form.errors)
        patient = form.save(commit=False)
        patient.is_valid = True
        patient.errors = None
        patient.save()
        if instance is None:
            Transfer.objects.create(patient=patient, paediatric_diabetes_unit=self.pdu)
            try:
                self.submission.add_patient(patient)
            except ModelValidationError as exc:
                raise ValidationError({self.identifier: "Duplicate patient."}) from exc
        return patient


class VisitViewSet(SubmissionViewSet):
    model = Visit
    extra_fields = ["id", "bmi"]

    def records(self):
        return Visit.objects.filter(patient=self.patient).order_by("-visit_date", "-pk")

    def record(self):
        try:
            return self.records().get(pk=self.kwargs["pk"])
        except Visit.DoesNotExist as exc:
            raise NotFound() from exc

    def save_record(self, data, instance):
        form = VisitForm(
            data=data,
            instance=instance,
            initial={"patient": self.patient},
            audit_period=self.period,
        )
        if not form.is_valid():
            raise ValidationError(form.errors)
        visit = form.save(commit=False)
        # VisitForm infers a format even for a missing measurement. Sending
        # that default back on a later PATCH makes a blank legacy pair invalid.
        if visit.hba1c is None:
            visit.hba1c_format = None
        visit.patient = self.patient
        visit.is_valid = True
        visit.errors = None
        visit.save()
        return visit
