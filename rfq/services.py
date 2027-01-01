"""The business rules. They know nothing about Celery, so they can be tested and called directly."""

import logging
import time
from datetime import datetime
from decimal import Decimal
from smtplib import SMTPRecipientsRefused, SMTPResponseException

from django.conf import settings
from django.core.mail import EmailMessage, get_connection
from django.db import IntegrityError, InterfaceError, OperationalError, connection, transaction
from django.db.models.functions import Coalesce
from django.utils import timezone

from .models import Invitation, Rfq

log = logging.getLogger(__name__)

REFUSED = (SMTPResponseException, SMTPRecipientsRefused)
DATABASE_ERRORS = (OperationalError, InterfaceError)
SAVE_RETRY_WAITS = (1, 2, 4, 8, 16)  # Seconds. Together they stay below the task time limit.


class RfqClosed(Exception):
    pass


def create_rfq(title: str, emails: list[str], deadline: datetime, request_key: str | None = None) -> tuple[Rfq, bool]:
    """Returns the RFQ and whether it is new. A double click or a repeated request with the same key gets the first one."""
    try:
        with transaction.atomic():
            rfq = Rfq.objects.create(title=title, deadline=deadline, request_key=request_key)
            Invitation.objects.bulk_create(Invitation(rfq=rfq, email=email) for email in emails)
        return rfq, True
    except IntegrityError:
        if request_key is None:
            raise
        return Rfq.objects.get(request_key=request_key), False


def send_invitation(invitation_id: int) -> bool:
    """Sends one email, at most once. Returns False if there is nothing to send.

    The invitation is marked as "sending" before the email goes out. Only one worker can set that mark.
    If the worker then dies, nobody knows whether the email left, so the mark stays and the email is
    not sent again. It shows up as unconfirmed, and a person decides.
    """
    with get_connection() as mail_server:  # If the server is unreachable, this fails before anything is marked.
        if not start_sending(invitation_id):
            return False
        invitation = Invitation.objects.select_related("rfq").get(pk=invitation_id)
        time.sleep(settings.SIMULATED_EMAIL_DELAY)
        try:
            EmailMessage(
                subject=f"Request for quotation: {invitation.rfq.title}",
                body=f"Please send your quote to /quotes/{invitation.token} before {invitation.rfq.deadline:%Y-%m-%d %H:%M} UTC.",
                to=[invitation.email],
                headers={"Message-ID": f"<invitation-{invitation.pk}@rfq.example.com>"},  # To find it at the mail provider.
                connection=mail_server,
            ).send()
        except REFUSED:
            # The server answered "no", so the email certainly did not go out and can be tried again.
            Invitation.objects.filter(pk=invitation_id).update(sending_at=None)
            raise
        except OSError:
            log.exception("The connection broke while sending invitation %s. It is not sent again", invitation_id)
            return False
        record_sent(invitation_id, timezone.now())
    return True


def start_sending(invitation_id: int) -> bool:
    """One UPDATE, so of several workers with the same invitation exactly one gets True.

    `sending_at` must be checked by the UPDATE itself. A filter such as `rfq__closed_at` would make Django
    move all the conditions into a subquery, which PostgreSQL does not check again after waiting for another worker.
    """
    now = timezone.now()
    open_rfqs = Rfq.objects.filter(closed_at=None, deadline__gt=now)
    return bool(
        Invitation.objects.filter(pk=invitation_id, sending_at=None, sent_at=None, rfq__in=open_rfqs).update(sending_at=now)
    )


def record_sent(invitation_id: int, sent_at: datetime) -> None:
    """The email is out. If the database is away, wait for it instead of leaving the email unconfirmed."""
    for wait in (*SAVE_RETRY_WAITS, None):
        try:
            Invitation.objects.filter(pk=invitation_id, sent_at=None).update(sent_at=sent_at)
            return
        except DATABASE_ERRORS:
            if wait is None:
                log.exception("Invitation %s was sent, but this could not be saved", invitation_id)
                return
            time.sleep(wait)
            connection.close()


def release_unconfirmed(rfq_id: int, emails: list[str]) -> list[int]:
    """A person has checked that these suppliers did not get the email. Makes it ready to be sent again."""
    with transaction.atomic():
        unconfirmed = Invitation.objects.unconfirmed().filter(rfq=rfq_id, email__in=emails)
        ids = list(unconfirmed.select_for_update(of=["self"]).values_list("id", flat=True))
        Invitation.objects.filter(pk__in=ids).update(sending_at=None, queued_at=timezone.now())
    return ids


def save_quote(token: str, amount: Decimal) -> tuple[int, bool]:
    """Stores a supplier's quote. Returns the RFQ id and whether every supplier has answered."""
    with transaction.atomic():
        rfq_id = Invitation.objects.values_list("rfq_id", flat=True).get(token=token)
        # Locking the RFQ puts simultaneous quotes in order, so the last one always sees all the others.
        rfq = Rfq.objects.select_for_update().get(pk=rfq_id)
        if rfq.closed_at or rfq.deadline <= timezone.now():
            raise RfqClosed
        now = timezone.now()
        # A quote also proves that an unconfirmed email arrived.
        Invitation.objects.filter(token=token).update(amount=amount, quoted_at=now, sent_at=Coalesce("sent_at", now))
        everyone_answered = not rfq.invitations.filter(quoted_at=None).exists()
    return rfq_id, everyone_answered


def consolidate(rfq_id: int) -> bool:
    """Closes the RFQ and stores a summary of its quotes. Returns False if it was already closed."""
    with transaction.atomic():
        rfq = Rfq.objects.select_for_update().get(pk=rfq_id)
        if rfq.closed_at:
            return False
        quotes = list(rfq.invitations.exclude(quoted_at=None).order_by("amount", "quoted_at"))
        rfq.summary = {
            "invited": rfq.invitations.count(),
            "quotes": [{"email": quote.email, "amount": str(quote.amount)} for quote in quotes],
            "best": quotes[0].email if quotes else None,
        }
        rfq.closed_at = timezone.now()
        rfq.save(update_fields=["summary", "closed_at"])
    return True
