import os

SECRET_KEY = os.environ["DJANGO_SECRET_KEY"]
DEBUG = os.environ.get("DJANGO_DEBUG") == "1"
DEMO = os.environ.get("DEMO") == "1"  # Adds the demo page.
ALLOWED_HOSTS = os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")

INSTALLED_APPS = ["rfq"]
MIDDLEWARE = ["django.middleware.security.SecurityMiddleware", "django.middleware.common.CommonMiddleware"]
ROOT_URLCONF = "config.urls"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
USE_TZ = True

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": os.environ.get("DB_HOST", "db"),
        "NAME": os.environ.get("DB_NAME", "rfq"),
        "USER": os.environ.get("DB_USER", "rfq"),
        "PASSWORD": os.environ["DB_PASSWORD"],
    }
}

EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
EMAIL_HOST = os.environ.get("EMAIL_HOST", "mail")
EMAIL_PORT = int(os.environ.get("EMAIL_PORT", 1025))
EMAIL_TIMEOUT = 10
DEFAULT_FROM_EMAIL = "buyer@example.com"

# The local mail server answers instantly. This stands in for a real, slower provider.
SIMULATED_EMAIL_DELAY = float(os.environ.get("SIMULATED_EMAIL_DELAY", 0))

# An email that is still being sent after this many seconds lost its worker halfway.
# Keep it above CELERY_TASK_TIME_LIMIT. The demo uses a short time so that you do not have to wait.
UNCONFIRMED_AFTER_SECONDS = int(os.environ.get("UNCONFIRMED_AFTER_SECONDS", 300))

CELERY_BROKER_URL = os.environ["CELERY_BROKER_URL"]
CELERY_TASK_IGNORE_RESULT = True  # Progress is kept in PostgreSQL, so no result backend is needed.
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True

# A message is removed from RabbitMQ only after its task has finished. If a worker dies,
# another worker gets the same message again, so every task must be safe to start twice.
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_REJECT_ON_WORKER_LOST = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1  # A busy worker does not hold messages others could take.
CELERY_TASK_SOFT_TIME_LIMIT = 60
CELERY_TASK_TIME_LIMIT = 90

# If RabbitMQ is down, give up quickly instead of hanging the web request.
CELERY_TASK_PUBLISH_RETRY_POLICY = {"max_retries": 1, "interval_start": 0, "interval_step": 0.2}
CELERY_BROKER_TRANSPORT_OPTIONS = {"confirm_publish": True}

CELERY_TASK_DEFAULT_QUEUE = "default"
CELERY_TASK_ROUTES = {"rfq.tasks.send_invitation": {"queue": "email"}, "rfq.demo.send_and_crash": {"queue": "email"}}

CELERY_BEAT_SCHEDULE = {
    "close-overdue-rfqs": {"task": "rfq.tasks.close_overdue_rfqs", "schedule": 60},
    "resend-missed-invitations": {"task": "rfq.tasks.resend_missed_invitations", "schedule": 60},
    "report-unconfirmed-invitations": {"task": "rfq.tasks.report_unconfirmed_invitations", "schedule": 600},
}
