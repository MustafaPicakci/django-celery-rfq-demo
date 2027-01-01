import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from smtplib import SMTPDataError
from unittest.mock import patch

from django.core import mail
from django.db import OperationalError, connection
from django.db.models import QuerySet
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from kombu.exceptions import OperationalError as BrokerUnavailable

from config.celery import app
from rfq import services, tasks
from rfq.models import UNCONFIRMED_AFTER, Invitation, Rfq


class WorkerDied(BaseException):
    pass


def make_rfq(suppliers=2, **delta):
    emails = [f"s{number}@example.com" for number in range(suppliers)]
    return services.create_rfq("Steel pipes", emails, timezone.now() + timedelta(**(delta or {"days": 7})))[0]


class TasksRunImmediately:
    """Runs tasks in the same process, so these tests need no RabbitMQ."""

    def setUp(self):
        app.conf.task_always_eager = True
        self.addCleanup(setattr, app.conf, "task_always_eager", False)

    def post(self, path, **data):
        return self.client.post(path, json.dumps(data), content_type="application/json", headers={"host": "localhost"})


class WorkflowTest(TasksRunImmediately, TestCase):
    def test_from_request_to_combined_quotes(self):
        response = self.post("/rfqs", title="Steel pipes", suppliers=["a@example.com", "B@example.com", "b@example.com"])
        self.assertEqual(response.status_code, 202)
        self.assertEqual(len(mail.outbox), 2)  # The repeated address gets one email.

        rfq = Rfq.objects.get(pk=response.json()["id"])
        first, second = rfq.invitations.order_by("email")
        self.assertEqual(self.post(f"/quotes/{first.token}", amount="120.50").status_code, 200)
        rfq.refresh_from_db()
        self.assertIsNone(rfq.closed_at)

        self.post(f"/quotes/{second.token}", amount="99")
        rfq.refresh_from_db()
        self.assertEqual(rfq.summary["best"], "b@example.com")
        self.assertEqual([quote["amount"] for quote in rfq.summary["quotes"]], ["99.00", "120.50"])
        self.assertEqual(self.post(f"/quotes/{first.token}", amount="1").status_code, 409)

    def test_double_click_sends_one_email(self):
        data = json.dumps({"title": "Steel pipes", "suppliers": ["a@example.com"]})
        headers = {"host": "localhost", "Idempotency-Key": "click-1"}
        answers = [self.client.post("/rfqs", data, content_type="application/json", headers=headers) for _ in range(2)]
        self.assertEqual([answer.status_code for answer in answers], [202, 200])
        self.assertEqual(answers[0].json()["id"], answers[1].json()["id"])
        self.assertEqual(len(mail.outbox), 1)

    def test_bad_input_is_refused(self):
        for data in ({}, {"title": "x", "suppliers": ["not an email"]}, {"title": "x", "suppliers": []}, {"title": 5, "suppliers": ["a@example.com"]}):
            self.assertEqual(self.post("/rfqs", **data).status_code, 400, data)
        token = make_rfq().invitations.first().token
        for amount in ("-1", "abc", "NaN", "Infinity", None):
            self.assertEqual(self.post(f"/quotes/{token}", amount=amount).status_code, 400, amount)

    def test_overdue_rfq_is_closed_with_the_quotes_it_has(self):
        overdue, still_open = make_rfq(hours=-1), make_rfq()
        overdue.invitations.filter(email="s0@example.com").update(amount=10, quoted_at=timezone.now())
        tasks.close_overdue_rfqs()
        overdue.refresh_from_db()
        still_open.refresh_from_db()
        self.assertEqual(overdue.summary["best"], "s0@example.com")
        self.assertEqual((overdue.summary["invited"], len(overdue.summary["quotes"])), (2, 1))
        self.assertIsNone(still_open.closed_at)


class FailureTest(TasksRunImmediately, TestCase):
    def test_running_a_task_twice_sends_one_email(self):
        invitation = make_rfq(1).invitations.get()
        tasks.send_invitation(invitation.pk)
        tasks.send_invitation(invitation.pk)
        self.assertEqual(len(mail.outbox), 1)

    def test_email_is_retried_after_an_outage(self):
        invitation = make_rfq(1).invitations.get()
        with patch(
            "django.core.mail.backends.locmem.EmailBackend.open", side_effect=[ConnectionRefusedError, None]
        ) as connect, patch("rfq.services.EmailMessage.send") as send:
            tasks.send_invitation.delay(invitation.pk)
        self.assertEqual((connect.call_count, send.call_count), (2, 1))
        invitation.refresh_from_db()
        self.assertIsNotNone(invitation.sent_at)

    def test_refused_email_is_tried_again(self):
        invitation = make_rfq(1).invitations.get()
        with patch("rfq.services.EmailMessage.send", side_effect=[SMTPDataError(451, b"try later"), 1]) as send:
            tasks.send_invitation.delay(invitation.pk)
        self.assertEqual(send.call_count, 2)

    def test_email_is_held_for_a_person_when_its_worker_dies(self):
        rfq = make_rfq(2)
        lost, answered = rfq.invitations.order_by("email")
        with patch("rfq.services.EmailMessage.send", side_effect=WorkerDied):
            for invitation in (lost, answered):
                with self.assertRaises(WorkerDied):
                    services.send_invitation(invitation.pk)

        # RabbitMQ gives the task to another worker, and the scheduled job runs. Neither sends it again.
        Invitation.objects.update(sending_at=timezone.now() - UNCONFIRMED_AFTER, queued_at=timezone.now() - tasks.RESEND_AFTER)
        tasks.send_invitation(lost.pk)
        tasks.resend_missed_invitations()
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(self.client.get(f"/rfqs/{rfq.pk}", headers={"host": "localhost"}).json()["unconfirmed"], [lost.email, answered.email])

        # A quote proves that the email did arrive, so only the other one is sent again.
        self.post(f"/quotes/{answered.token}", amount=5)
        self.assertEqual(self.post(f"/rfqs/{rfq.pk}/resend").status_code, 400)
        self.assertEqual(self.post(f"/rfqs/{rfq.pk}/resend", suppliers=[lost.email, answered.email]).json()["resending"], 1)
        self.assertEqual([message.to for message in mail.outbox], [[lost.email]])

    def test_nothing_is_lost_while_rabbitmq_is_down(self):
        with patch("rfq.tasks.send_invitation.delay", side_effect=BrokerUnavailable), self.assertLogs("rfq.tasks", "ERROR"):
            response = self.post("/rfqs", title="Steel pipes", suppliers=["a@example.com"])
        self.assertEqual((response.status_code, response.json()["queued"]), (202, False))

        tasks.resend_missed_invitations()
        self.assertEqual(len(mail.outbox), 0)  # Too recent: it could still be waiting in the queue.
        Invitation.objects.update(queued_at=timezone.now() - tasks.RESEND_AFTER)
        tasks.resend_missed_invitations()
        self.assertEqual(len(mail.outbox), 1)

    def test_a_long_email_outage_does_not_fill_the_queue(self):
        make_rfq(3)
        Invitation.objects.update(queued_at=timezone.now() - tasks.RESEND_AFTER)
        with patch("rfq.tasks.send_invitation.delay") as delay:
            for _ in range(10):
                tasks.resend_missed_invitations()
        self.assertEqual(delay.call_count, 3)

    def test_no_email_is_sent_for_a_closed_or_overdue_rfq(self):
        closed, overdue = make_rfq(1), make_rfq(1, hours=-1)
        services.consolidate(closed.pk)
        for rfq in (closed, overdue):
            tasks.send_invitation(rfq.invitations.get().pk)
        self.assertEqual(len(mail.outbox), 0)


class ConcurrencyTest(TransactionTestCase):
    """Uses real, simultaneous database connections, as several workers would."""

    def in_parallel(self, function, arguments):
        def run(argument):
            try:
                return function(argument)
            finally:
                connection.close()

        with ThreadPoolExecutor(len(arguments)) as pool:
            return list(pool.map(run, arguments))

    def test_workers_with_the_same_message_send_one_email(self):
        for invitation in make_rfq(25).invitations.all():  # Repeated, because a race does not show up every time.
            mail.outbox.clear()
            sent = self.in_parallel(services.send_invitation, [invitation.pk] * 8)
            self.assertEqual((sent.count(True), len(mail.outbox)), (1, 1))

    def test_email_is_not_repeated_when_the_database_fails_after_sending(self):
        invitation = make_rfq(1).invitations.get()
        real_update, calls = QuerySet.update, []

        def fail_while_saving(queryset, **values):
            calls.append(values)
            if "sent_at" in values and len(calls) <= 3:
                raise OperationalError("the connection is closed")
            return real_update(queryset, **values)

        with patch.object(QuerySet, "update", fail_while_saving), patch("rfq.services.SAVE_RETRY_WAITS", (0, 0, 0)):
            self.assertTrue(services.send_invitation(invitation.pk))
        self.assertFalse(services.send_invitation(invitation.pk))
        invitation.refresh_from_db()
        self.assertIsNotNone(invitation.sent_at)
        self.assertEqual(len(mail.outbox), 1)

    def test_exactly_one_of_the_simultaneous_quotes_is_the_last(self):
        for _ in range(10):
            tokens = list(make_rfq(8).invitations.values_list("token", flat=True))
            results = self.in_parallel(lambda token: services.save_quote(token, 10), tokens)
            self.assertEqual([everyone_answered for _, everyone_answered in results].count(True), 1)

    def test_simultaneous_requests_with_one_key_create_one_rfq(self):
        for number in range(10):
            deadline = timezone.now() + timedelta(days=7)
            results = self.in_parallel(lambda _: services.create_rfq("x", ["a@example.com"], deadline, f"key-{number}"), range(8))
            self.assertEqual([is_new for _, is_new in results].count(True), 1)
            self.assertEqual(len({rfq.pk for rfq, _ in results}), 1)

    def test_rfq_is_closed_once(self):
        for _ in range(10):
            closed = self.in_parallel(services.consolidate, [make_rfq(1).pk] * 8)
            self.assertEqual(closed.count(True), 1)

    def test_two_people_cannot_resend_the_same_email(self):
        for _ in range(10):
            rfq = make_rfq(1)
            rfq.invitations.update(sending_at=timezone.now() - UNCONFIRMED_AFTER)
            released = self.in_parallel(lambda _: services.release_unconfirmed(rfq.pk, ["s0@example.com"]), range(8))
            self.assertEqual(sum(map(len, released)), 1)

    def test_simultaneous_schedulers_queue_a_missed_email_once(self):
        for _ in range(10):
            make_rfq(1).invitations.update(queued_at=timezone.now() - tasks.RESEND_AFTER)
            with patch("rfq.tasks.send_invitation.delay") as delay:
                self.in_parallel(lambda _: tasks.resend_missed_invitations(), range(8))
            self.assertEqual(delay.call_count, 1)
