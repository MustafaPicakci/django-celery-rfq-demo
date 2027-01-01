import json
import time
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.test import Client
from django.utils import timezone

from rfq import services
from rfq.models import Invitation, Rfq


class Command(BaseCommand):
    help = "Compares sending emails inside the web request with sending them through RabbitMQ."

    def add_arguments(self, parser):
        parser.add_argument("--suppliers", type=int, default=20)

    def handle(self, *args, suppliers: int, **options):
        client = Client(headers={"host": "localhost"})
        emails = [f"supplier{number}@example.com" for number in range(suppliers)]

        rfq = services.create_rfq("Without a queue", emails, timezone.now() + timedelta(days=7))
        started = time.perf_counter()
        for invitation_id in rfq.invitations.values_list("id", flat=True):
            services.send_invitation(invitation_id)
        self.stdout.write(f"Without a queue, the user waits {time.perf_counter() - started:.2f} s")

        started = time.perf_counter()
        response = client.post(
            "/rfqs", json.dumps({"title": "With a queue", "suppliers": emails}), content_type="application/json"
        )
        self.stdout.write(f"With a queue, the user waits {time.perf_counter() - started:.2f} s")
        rfq = Rfq.objects.get(pk=response.json()["id"])
        self.wait_until(lambda: not rfq.invitations.filter(sent_at=None).exists())
        self.stdout.write(f"All {suppliers} emails were sent in the background after {time.perf_counter() - started:.2f} s")

        for price, token in enumerate(Invitation.objects.filter(rfq=rfq).values_list("token", flat=True), start=100):
            client.post(f"/quotes/{token}", json.dumps({"amount": price}), content_type="application/json")
        self.wait_until(lambda: Rfq.objects.get(pk=rfq.pk).closed_at)
        summary = Rfq.objects.get(pk=rfq.pk).summary
        self.stdout.write(f"{len(summary['quotes'])} quotes were combined, the best is from {summary['best']}")

    @staticmethod
    def wait_until(condition, timeout: float = 120):
        deadline = time.monotonic() + timeout
        while not condition():
            if time.monotonic() > deadline:
                raise SystemExit("Timed out. Is the worker running?")
            time.sleep(0.05)
