"""Defines custom mixins used throughout our Class Based Views"""

import logging

from django.conf import settings
from django.contrib.auth.mixins import AccessMixin
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.urls import reverse

from project.npda.models.audit_period import AuditPeriod
from project.npda.models.paediatric_diabetes_unit import PaediatricDiabetesUnit
from project.npda.models.patient import Patient
from project.npda.models.submission import Submission
from project.npda.models.transfer import Transfer

logger = logging.getLogger(__name__)


class LoginAndOTPRequiredMixin(AccessMixin):
    """
    Mixin that ensures the user is logged in and has verified via OTP.

    Bypassed in local development if settings.LOCAL_DEV_BYPASS_2FA_AND_CAPTCHA==True.
    """

    def dispatch(self, request, *args, **kwargs):

        # Check if the user is authenticated
        if not request.user.is_authenticated:
            return self.handle_no_permission()

        # Bypass 2FA in local development if enabled
        if settings.LOCAL_DEV_BYPASS_2FA_AND_CAPTCHA and request.user.is_authenticated:
            logger.warning(
                "User %s has bypassed 2FA for %s as settings.LOCAL_DEV_BYPASS_2FA_AND_CAPTCHA is %s and user has role %s and is superuser status: %s",
                request.user,
                self.__class__.__name__,
                settings.LOCAL_DEV_BYPASS_2FA_AND_CAPTCHA,
                request.user.get_role_display(),
                request.user.is_superuser,
            )
            return super().dispatch(request, *args, **kwargs)

        # Check if the user is verified
        if not request.user.is_verified():
            logger.info(
                "User %s is unverified. Tried accessing %s",
                request.user,
                self.__class__.__name__,
            )
            raise PermissionDenied()

        return super().dispatch(request, *args, **kwargs)


class PDUPermissionMixin(AccessMixin):
    historical_patient = False

    def data_reverse(self, viewname, kwargs=None):
        if kwargs is None:
            kwargs = {}
        next_kwargs = kwargs | {
            "audit_period": self.audit_period.slug,
            "pz_code": self.pdu.pz_code,
        }

        return reverse(viewname, kwargs=next_kwargs)

    def get_model(self):
        if hasattr(self, "model") and self.model:
            return self.model
        if hasattr(self, "get_queryset"):
            return self.get_queryset().model
        return None

    def check_patient_permissions(self, pdu, audit_period, pk):
        patient = get_object_or_404(Patient, pk=pk)
        try:
            transfer = Transfer.objects.get(patient=patient)
        except (Transfer.DoesNotExist, Transfer.MultipleObjectsReturned) as exc:
            raise Http404 from exc

        if transfer.paediatric_diabetes_unit_id != pdu.pk:
            raise PermissionDenied()

        # Historical submissions remain readable. Writes must use the same
        # active submission as the questionnaire and CSV permission checks.
        active = Submission.objects.get_submission_for_request(pdu, audit_period)
        if active and active.patients.filter(pk=patient.pk).exists():
            return patient
        if (
            self.request.method not in ("GET", "HEAD")
            or not patient.submissions.filter(
                paediatric_diabetes_unit=pdu,
                audit_period=audit_period,
                submission_active=False,
            ).exists()
        ):
            raise PermissionDenied()
        self.historical_patient = True
        return patient

    def dispatch(self, request, *args, **kwargs):
        # Check if the user is authenticated
        if not request.user.is_authenticated:
            return self.handle_no_permission()

        audit_period = AuditPeriod.objects.get_audit_period_for_request(request)
        pdu = PaediatricDiabetesUnit.objects.get_pdu_for_request(request)

        model = self.get_model().__name__

        # Access to all PDUs allows selecting any PDU, but the patient must
        # still belong to the selected PDU and audit period.
        match model:
            case "Patient" if "pk" in self.kwargs:
                self.patient = self.check_patient_permissions(
                    pdu, audit_period, self.kwargs["pk"]
                )
            case "Visit":
                self.patient = self.check_patient_permissions(
                    pdu, audit_period, self.kwargs["patient_id"]
                )

        self.audit_period = audit_period
        self.pdu = pdu

        return super().dispatch(request, *args, **kwargs)


class CheckCurrentAuditYearMixin(AccessMixin):
    """
    A mixin that checks whether the user is trying to update/create or delete data for an open audit year
    If trying to access data for a different audit year, it will log a warning and return a HttpResponseForbidden
    """

    def dispatch(self, request, *args, **kwargs):
        audit_period = AuditPeriod.objects.get_audit_period_for_request(self.request)

        if not audit_period:
            logger.warning(
                f"User {request.user} tried to create/edit or delete data in an unknown audit period."
            )
            raise PermissionDenied()

        if request.method != "GET" and not audit_period.is_open:
            if not request.user.has_perm("npda.can_edit_closed_audit_periods"):
                logger.warning(
                    f"User {request.user} tried to create/edit or delete data in a closed audit year."
                )
                raise PermissionDenied()
        return super().dispatch(request, *args, **kwargs)


class QuestionnaireContextMixin(AccessMixin):
    def get_context_data(self, *args, **kwargs):
        context = super().get_context_data(**kwargs)

        audit_period = AuditPeriod.objects.get_audit_period_for_request(self.request)
        pdu = PaediatricDiabetesUnit.objects.get_pdu_for_request(self.request)

        submission = Submission.objects.get_submission_for_request(pdu, audit_period)

        is_csv_upload = submission and submission.csv_file_name is not None
        is_questionnaire = not is_csv_upload if submission else True

        can_override_data_upload_rules = self.request.user.has_perm(
            "npda.can_override_data_upload_rules"
        )
        data_upload_rules_overridden = (
            can_override_data_upload_rules and self.request.GET.get("unlock", False)
        )

        return context | {
            "is_csv_upload": is_csv_upload,
            "is_questionnaire": is_questionnaire,
            "can_override_data_upload_rules": can_override_data_upload_rules,
            "data_upload_rules_overridden": data_upload_rules_overridden,
            "can_use_questionnaire": not self.historical_patient
            and (
                audit_period.is_open
                or self.request.user.has_perm("npda.can_edit_closed_audit_periods")
            )
            and (data_upload_rules_overridden or (is_questionnaire and pdu.active)),
        }


class CheckCanCompleteQuestionnaireMixin(QuestionnaireContextMixin, AccessMixin):
    def dispatch(self, request, *args, **kwargs):
        # Overriding data upload rules just applies in the UI
        if request.user.has_perm("npda.can_override_data_upload_rules"):
            return super().dispatch(request, *args, **kwargs)

        if request.method != "GET":
            audit_period = AuditPeriod.objects.get_audit_period_for_request(
                self.request
            )
            pdu = PaediatricDiabetesUnit.objects.get_pdu_for_request(self.request)

            submission = Submission.objects.get_submission_for_request(
                pdu, audit_period
            )
            is_questionnaire = not submission.csv_file_name if submission else True

            if not is_questionnaire:
                logger.warning(
                    f"User {request.user} tried to complete the questionnaire for a CSV upload submission."
                )
                raise PermissionDenied()

        return super().dispatch(request, *args, **kwargs)
