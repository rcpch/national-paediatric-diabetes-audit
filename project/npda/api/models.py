from django.db import models
from django.utils import timezone
from oauth2_provider.models import AccessToken


class PDUAccessTokenProfile(models.Model):
    """Restrict an OAuth access token to one paediatric diabetes unit."""

    access_token = models.OneToOneField(
        AccessToken, on_delete=models.CASCADE, related_name="pdu_profile"
    )

    paediatric_diabetes_unit = models.ForeignKey(
        "npda.PaediatricDiabetesUnit",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="pdu_access_token_profiles",
    )

    access_level = models.CharField(max_length=20, default="readonly")
    is_active = models.BooleanField(default=True)
    revoked_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        app_label = "api"
        verbose_name = "PDU Access Token Profile"
        verbose_name_plural = "PDU Access Token Profiles"

    def revoke(self):
        """Retain the revocation date for as long as the token exists."""
        self.is_active = False
        self.revoked_at = timezone.now()
        self.save(update_fields=["is_active", "revoked_at"])
