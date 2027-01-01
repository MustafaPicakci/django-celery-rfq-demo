# Background jobs with Django, Celery and RabbitMQ

English | [Türkçe](README.tr.md)

A small demo of moving slow work out of web requests. A buyer creates a request for quotation (RFQ), every supplier gets an email, and the quotes are combined into one summary.

```text
Create RFQ  →  send emails  →  collect quotes  →  combine quotes
web request    workers         web request        worker
```

## Result

Measured on a laptop with 20 suppliers, three workers and a simulated delay of 0.3 seconds per email:

| | The user waits |
|---|---|
| Emails sent inside the web request | 6.36 s |
| Emails sent through RabbitMQ | 0.09 s |

All 20 emails were sent in the background within 0.81 seconds.

## Run it

You need Docker.

```bash
cp .env.example .env
docker compose up -d --build --scale worker=3
docker compose exec web python manage.py demo
```

No real email is sent. Open http://localhost:8025 to see the messages.

To remove everything, run `docker compose down`.

## What happens when something fails

| Problem | Result |
|---|---|
| A worker dies before sending an email | RabbitMQ gives the task to another worker |
| A worker dies while sending an email | The email is not sent again. It is listed for a person to check |
| The same task runs twice | The second run sees the mark of the first one and stops |
| The email server is down | The task is tried again, with a longer wait each time |
| RabbitMQ is down | The RFQ is still saved, and its emails are sent later |
| The database goes down right after an email was sent | The worker waits and saves the result |
| Some suppliers never answer | The RFQ is closed at its deadline with the quotes it has |

I killed the workers, RabbitMQ and PostgreSQL while 120 emails were being sent, several times each. The system never sent an email twice by itself. When all three workers were killed at once, 2 to 12 emails were listed for checking.

### Why some emails need a person

Sending an email and saving that it was sent are two separate steps. If a worker dies between them, nobody can tell from our side whether the email left. So each email is marked as "sending" first, and an unfinished one is never sent again automatically.

`GET /rfqs/<id>` lists these suppliers under `unconfirmed`. Look up the email at your mail provider by its `Message-ID`, then send again only to the suppliers who did not get it:

```bash
curl -X POST http://localhost:8000/rfqs/1/resend -d '{"suppliers": ["supplier1@example.com"]}'
```

If a supplier sends a quote, their email has clearly arrived and it leaves the list.

## How it is built

- **More workers, no code changes.** Workers share the same queues. `--scale worker=3` starts three of them.
- **Separate queues.** Emails have their own queue, so a large mailing can be given its own workers.
- **Scheduled jobs.** Celery Beat closes overdue RFQs and looks for unsent emails every minute.
- **The workflow is kept in PostgreSQL.** Suppliers may take days to answer, so no task waits for them. The last quote, or the deadline, starts the final step.

| File | Contents |
|---|---|
| `rfq/services.py` | Business rules, without any Celery code |
| `rfq/tasks.py` | Celery tasks, retries and scheduled jobs |
| `rfq/views.py` | The HTTP endpoints |
| `config/settings.py` | Celery and RabbitMQ settings |

## Tests

```bash
docker compose exec web python manage.py test
```

The tests use a real PostgreSQL database. Some of them run several database connections at the same time.

This is a demo: the API has no login, and the passwords in `.env.example` are for local use only.
