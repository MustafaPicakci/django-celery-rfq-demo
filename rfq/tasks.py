"""Thin Celery wrappers around the services. Only ids travel through RabbitMQ, never whole objects."""

import logging
from datetime import timedelta

from celery import shared_task
from django.utils import timezone
from kombu.exceptions import OperationalError as BrokerUnavailable

from . import services
from .models import Invitation, Rfq

log = logging.getLogger(__name__)

RESEND_AFTER = timedelta(minutes=15)  # Longer than all the retries of one task take together.

retry_on_outage = {
    "autoretry_for": (OSError, *services.DATABASE_ERRORS),  # smtplib's errors are OSErrors too
    "retry_backoff": 2,
    "retry_backoff_max": 300,
    "retry_jitter": True,
    "max_retries": 8,
}


@shared_task(**retry_on_outage)
def send_invitation(invitation_id: int) -> None:
    if not services.send_invitation(invitation_id):
        log.info("Nothing to send for invitation %s", invitation_id)


@shared_task(**retry_on_outage)
def consolidate(rfq_id: int) -> None:
    if not services.consolidate(rfq_id):
        log.info("RFQ %s was already closed", rfq_id)


@shared_task
def close_overdue_rfqs() -> None:
    """Runs every minute. Also closes RFQs whose last quote arrived while RabbitMQ was down."""
    for rfq_id in Rfq.objects.filter(closed_at=None, deadline__lte=timezone.now()).values_list("id", flat=True):
        consolidate.delay(rfq_id)


@shared_task
def resend_missed_invitations() -> None:
    """Runs every minute. Picks up invitations that were saved but never reached the queue."""
    missed = Invitation.objects.filter(
        sending_at=None, sent_at=None, rfq__in=Rfq.objects.filter(closed_at=None), queued_at__lte=timezone.now() - RESEND_AFTER
    )
    for invitation_id in missed.values_list("id", flat=True):
        # Only the run that changes the time queues the email, so the queue cannot fill up with copies.
        if missed.filter(pk=invitation_id).update(queued_at=timezone.now()):
            send_invitation.delay(invitation_id)


@shared_task
def report_unconfirmed_invitations() -> None:
    """Runs every 10 minutes. In a real system this would alert someone."""
    if count := Invitation.objects.unconfirmed().count():
        log.error("%s invitations may not have been sent. Check them, then use /rfqs/<id>/resend", count)


def queue_invitations(rfq_id: int, invitation_ids) -> bool:
    """Returns False if RabbitMQ is down. The data is safe, and `resend_missed_invitations` sends it later."""
    try:
        for invitation_id in invitation_ids:
            send_invitation.delay(invitation_id)
    except BrokerUnavailable:
        log.exception("RabbitMQ is unavailable. RFQ %s will be sent later", rfq_id)
        return False
    return True
