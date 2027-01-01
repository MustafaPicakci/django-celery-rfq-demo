import json
import logging
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.http import HttpRequest, JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST
from kombu.exceptions import OperationalError as BrokerUnavailable

from . import services, tasks
from .models import Invitation, Rfq

log = logging.getLogger(__name__)
MAX_SUPPLIERS = 500


@require_POST
def create_rfq(request: HttpRequest) -> JsonResponse:
    try:
        data = json.loads(request.body)
        title = data["title"].strip()
        emails = sorted({email.strip().lower() for email in data["suppliers"]})
        days = int(data.get("days", 7))
        for email in emails:
            validate_email(email)
    except (ValueError, KeyError, TypeError, AttributeError, ValidationError):
        return JsonResponse({"error": "Send a title and a list of supplier email addresses."}, status=400)
    if not 1 <= len(title) <= 200 or not 1 <= len(emails) <= MAX_SUPPLIERS or not 1 <= days <= 90:
        return JsonResponse({"error": f"Use 1-200 characters, 1-{MAX_SUPPLIERS} suppliers and 1-90 days."}, status=400)

    request_key = request.headers.get("Idempotency-Key") or None
    if request_key and len(request_key) > 64:
        return JsonResponse({"error": "The Idempotency-Key can have up to 64 characters."}, status=400)

    rfq, is_new = services.create_rfq(title, emails, timezone.now() + timedelta(days=days), request_key)
    if not is_new:
        return JsonResponse({"id": rfq.pk, "queued": True}, status=200)
    queued = tasks.queue_invitations(rfq.pk, rfq.invitations.values_list("id", flat=True))  # After the commit, so a worker never looks for a row that is not there yet.
    return JsonResponse({"id": rfq.pk, "queued": queued}, status=202)


@require_GET
def show_rfq(request: HttpRequest, rfq_id: int) -> JsonResponse:
    rfq = get_object_or_404(Rfq, pk=rfq_id)
    return JsonResponse(
        {
            "id": rfq.pk,
            "title": rfq.title,
            "invited": rfq.invitations.count(),
            "sent": rfq.invitations.exclude(sent_at=None).count(),
            "unconfirmed": list(rfq.invitations.unconfirmed().order_by("email").values_list("email", flat=True)),
            "quoted": rfq.invitations.exclude(quoted_at=None).count(),
            "closed": rfq.closed_at is not None,
            "summary": rfq.summary,
        }
    )


@require_POST
def resend_unconfirmed(request: HttpRequest, rfq_id: int) -> JsonResponse:
    """Sends again only to the suppliers that a person has checked and listed."""
    try:
        emails = [str(email).strip().lower() for email in json.loads(request.body)["suppliers"]]
    except (ValueError, KeyError, TypeError):
        return JsonResponse({"error": "Send the list of suppliers who did not get the email."}, status=400)
    get_object_or_404(Rfq, pk=rfq_id)
    invitation_ids = services.release_unconfirmed(rfq_id, emails)
    queued = tasks.queue_invitations(rfq_id, invitation_ids)
    return JsonResponse({"resending": len(invitation_ids), "queued": queued}, status=202)


@require_POST
def submit_quote(request: HttpRequest, token: str) -> JsonResponse:
    try:
        amount = Decimal(str(json.loads(request.body)["amount"])).quantize(Decimal("0.01"))
        if not 0 < amount < Decimal("1e10"):
            raise ValueError
    except (ValueError, KeyError, TypeError, InvalidOperation):
        return JsonResponse({"error": "Send a positive amount."}, status=400)

    try:
        rfq_id, everyone_answered = services.save_quote(token, amount)
    except Invitation.DoesNotExist:
        return JsonResponse({"error": "Unknown invitation."}, status=404)
    except services.RfqClosed:
        return JsonResponse({"error": "This request is closed."}, status=409)

    if everyone_answered:
        try:
            tasks.consolidate.delay(rfq_id)
        except BrokerUnavailable:
            log.exception("RabbitMQ is unavailable. RFQ %s will be closed at its deadline", rfq_id)
    return JsonResponse({"saved": True})
