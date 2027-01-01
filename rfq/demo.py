"""Everything behind the demo page. It is only active when DEMO=1, and the rest of the code does not use it."""

import os
import random
import signal
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from celery import shared_task
from django.conf import settings
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import path
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from . import models, services, tasks
from .models import Invitation, Rfq

PAGE = Path(__file__).with_name("demo.html")
SUPPLIERS = [f"supplier{number:02}@example.com" for number in range(1, 21)]
CRASH_BEFORE_EMAIL, CRASH_AFTER_EMAIL = SUPPLIERS[6], SUPPLIERS[13]


@shared_task
def send_and_crash(invitation_id: int, email_leaves: bool) -> None:
    """Kills its own worker process at the worst moment: just before or just after the email leaves."""
    if email_leaves:
        with patch.object(services, "record_sent", crash):
            services.send_invitation(invitation_id)
    elif services.start_sending(invitation_id):
        crash()


def crash(*_):
    os.kill(os.getpid(), signal.SIGKILL)


@require_GET
def page(request: HttpRequest) -> HttpResponse:
    return HttpResponse(PAGE.read_text().replace("__DELAY__", str(settings.SIMULATED_EMAIL_DELAY)))


@require_POST
def create(request: HttpRequest) -> JsonResponse:
    rfq, _ = services.create_rfq("Steel pipes", SUPPLIERS, timezone.now() + timedelta(days=7))
    Rfq.objects.filter(pk=rfq.pk).update(title=f"Steel pipes RFQ{rfq.pk}")  # To tell the emails of each run apart.
    return JsonResponse({"id": rfq.pk})


@require_POST
def send(request: HttpRequest, rfq_id: int, mode: str) -> JsonResponse:
    invitations = dict(get_object_or_404(Rfq, pk=rfq_id).invitations.order_by("email").values_list("email", "id"))
    if mode == "inside":
        for invitation_id in invitations.values():
            services.send_invitation(invitation_id)
        return JsonResponse({})
    if mode == "crash":
        send_and_crash.delay(invitations.pop(CRASH_BEFORE_EMAIL), email_leaves=False)
        send_and_crash.delay(invitations.pop(CRASH_AFTER_EMAIL), email_leaves=True)
    return JsonResponse({"queued": tasks.queue_invitations(rfq_id, invitations.values())}, status=202)


@require_POST
def reply(request: HttpRequest, rfq_id: int, count: int) -> JsonResponse:
    """Plays the suppliers. A real supplier would use the address in their email."""
    everyone_answered = False
    for token in Invitation.objects.filter(rfq=rfq_id).order_by("email").values_list("token", flat=True)[:count]:
        _, everyone_answered = services.save_quote(token, random.randint(9_000, 15_000))
    if everyone_answered:
        tasks.consolidate.delay(rfq_id)
    return JsonResponse({})


@require_POST
def reach_deadline(request: HttpRequest, rfq_id: int) -> JsonResponse:
    """Moves the deadline to now and runs the scheduled job at once instead of within a minute."""
    Rfq.objects.filter(pk=rfq_id).update(deadline=timezone.now())
    tasks.close_overdue_rfqs.delay()
    return JsonResponse({})


@require_GET
def state(request: HttpRequest, rfq_id: int) -> JsonResponse:
    rfq = get_object_or_404(Rfq, pk=rfq_id)
    return JsonResponse(
        {
            "suppliers": [
                {"email": invitation.email, "state": state_of(invitation), "amount": invitation.amount}
                for invitation in rfq.invitations.order_by("email")
            ],
            "summary": rfq.summary,
        }
    )


def state_of(invitation: Invitation) -> str:
    if invitation.quoted_at:
        return "quoted"
    if invitation.sent_at:
        return "sent"
    if not invitation.sending_at:
        return "waiting"
    return "check" if invitation.sending_at <= timezone.now() - models.UNCONFIRMED_AFTER else "sending"


urlpatterns = [
    path("", page),
    path("demo/rfqs", create),
    path("demo/rfqs/<int:rfq_id>", state),
    path("demo/rfqs/<int:rfq_id>/send/<str:mode>", send),
    path("demo/rfqs/<int:rfq_id>/reply/<int:count>", reply),
    path("demo/rfqs/<int:rfq_id>/deadline", reach_deadline),
]
