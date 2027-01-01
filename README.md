# One request, 20 emails, and nobody has to wait

English | [Türkçe](README.tr.md)

A buyer needs steel pipes and asks 20 suppliers for a price. Every supplier gets an email, replies with a price, and the best offer is picked.

That sounds simple, but three things go wrong in such a system. This demo shows each of them and how to solve it with Django, Celery and RabbitMQ.

![The demo page: sending emails without and with a queue, closing at the deadline, and crashing two workers](docs/demo-en.gif)

## The three problems

| Problem | Solution |
|---|---|
| **The buyer has to wait.** The website sends 20 emails one by one, and the page keeps loading until the last one is out. | The website puts 20 small jobs into a queue and answers at once. Background programs, called workers, send the emails. **The wait went from 6.4 seconds to 0.1.** |
| **Some suppliers never reply.** Somebody has to decide when to compare the prices. | The last reply starts the comparison. If some are missing, a job that runs every minute closes the request at its deadline. |
| **A worker crashes while sending.** Nobody knows whether its email left, and sending it again could give the supplier the same email twice. | Each email is marked before it is sent. An unfinished one is never repeated automatically. It is listed, and a person decides. |

The times were measured on a laptop, with an added delay of 0.3 seconds per email to stand in for a real email provider.

## Try it

You need Docker.

```bash
cp .env.example .env
docker compose up -d --build --scale worker=3
```

Open **http://localhost:8000** and press the buttons. The page explains each step while it happens.

No real email is sent. All messages arrive in a test mailbox at **http://localhost:8025**. Open it in a second window next to the demo and watch:

- **Without a queue**, the emails arrive one after another while the buyer waits.
- **With a queue**, all 20 arrive within about a second, and the buyer already has an answer.
- **After the crash**, the demo page links to the two uncertain emails. One is in the mailbox, the other is not, and you decide which to send again.

To remove everything, run `docker compose down`.

## How it works

```mermaid
flowchart LR
    Buyer([Buyer]) -->|"1. asks for prices"| Web[Django website]
    Web -->|"2. answers at once"| Buyer
    Web -->|"3. 20 jobs"| Queue[(RabbitMQ queue)]
    Queue --> W1[Worker 1]
    Queue --> W2[Worker 2]
    Queue --> W3[Worker 3]
    W1 & W2 & W3 -->|"4. emails"| Suppliers([20 suppliers])
    Suppliers -->|"5. prices"| Web
```

When the last price arrives, or the deadline passes, one more job goes into the queue. A worker takes it, compares the prices and stores the best offer.

Every step is saved in PostgreSQL, so nothing depends on a program staying alive for the days that suppliers need to answer.

### What happens to one email

```mermaid
stateDiagram-v2
    state "In the queue" as queue
    state "Sending" as sending
    state "Sent" as sent
    state "Replied" as replied
    state "To check" as check
    [*] --> queue
    queue --> sending: a worker marks it
    sending --> sent: the email is out
    sent --> replied: the supplier sends a price
    sending --> check: the worker died
    check --> queue: a person sends it again
    check --> replied: the supplier sends a price
```

Only one worker can set the "sending" mark. If a job reaches a second worker, that worker sees the mark and stops.

## Tested by breaking it

I killed the workers, RabbitMQ and PostgreSQL several times while 120 emails were being sent.

| What was stopped | Result |
|---|---|
| All three workers at once | No email went out twice by itself. 2 to 12 were listed for checking |
| RabbitMQ | All 120 arrived, each of them once |
| PostgreSQL | No email went out twice by itself. At most one was listed for checking |
| The email server | The emails still in the queue went out after it came back. The 12 being sent at that moment were listed for checking |

If RabbitMQ is down when the buyer sends the request, the request is still saved and the emails go out later.

The tests also let eight workers or people do the same thing at the same moment: take one email, send the last price, close a request, resend an email, or submit a request twice. Each time exactly one of them succeeds. For the last case, send an `Idempotency-Key` header with `POST /rfqs`.

## Where to look in the code

| File | Contents |
|---|---|
| `rfq/services.py` | The rules: sending once, saving prices, picking the best offer |
| `rfq/tasks.py` | The Celery jobs, retries and scheduled jobs |
| `rfq/views.py` | The HTTP endpoints |
| `rfq/demo.py`, `rfq/demo.html` | The demo page. The rest of the code does not use them |
| `config/settings.py` | Celery and RabbitMQ settings |

More workers need no code change: `--scale worker=3` starts three that share the same queues. Emails have their own queue, so a large mailing can be given its own workers and does not hold up other jobs.

Run the tests with:

```bash
docker compose exec web python manage.py test
```

This is a demo: it has no login, and the passwords in `.env.example` are for local use only.
