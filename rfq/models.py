import secrets
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone


def new_token() -> str:
    return secrets.token_urlsafe(24)


class Rfq(models.Model):
    """A request for quotation that is sent to several suppliers."""

    title = models.CharField(max_length=200)
    created_at = models.DateTimeField(auto_now_add=True)
    deadline = models.DateTimeField()
    closed_at = models.DateTimeField(null=True)
    summary = models.JSONField(null=True)
    request_key = models.CharField(max_length=64, null=True, unique=True)  # The same key never creates a second RFQ.

    class Meta:
        indexes = [
            models.Index(fields=["deadline"], name="open_rfq_deadline", condition=models.Q(closed_at=None)),
        ]


UNCONFIRMED_AFTER = timedelta(seconds=settings.UNCONFIRMED_AFTER_SECONDS)


class InvitationQuerySet(models.QuerySet):
    def unconfirmed(self):
        """Emails that may or may not have gone out. They are never sent again without a person's decision."""
        return self.filter(sent_at=None, rfq__closed_at=None, sending_at__lte=timezone.now() - UNCONFIRMED_AFTER)


class Invitation(models.Model):
    """One supplier's invitation and, later, their quote."""

    rfq = models.ForeignKey(Rfq, on_delete=models.CASCADE, related_name="invitations")
    email = models.EmailField()
    token = models.CharField(max_length=64, unique=True, default=new_token)
    queued_at = models.DateTimeField(default=timezone.now)
    sending_at = models.DateTimeField(null=True)  # Set just before the email goes out.
    sent_at = models.DateTimeField(null=True)
    quoted_at = models.DateTimeField(null=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2, null=True)

    objects = InvitationQuerySet.as_manager()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["rfq", "email"], name="one_invitation_per_supplier")]
        indexes = [
            models.Index(fields=["queued_at"], name="unsent_invitation", condition=models.Q(sent_at=None)),
        ]
