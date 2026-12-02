"""Django settings for the warehouse project.

Every secret and every per-server value comes from ``warehouse/.env`` (python-decouple).
``ENV`` selects the profile:

* ``PROD``  - servers (main and test). ``SECRET_KEY`` is required.
* ``Local`` - developer machine with PostgreSQL.
* anything else (``CI``) - SQLite, used by the test suite.
"""

import os

from decouple import config
from kombu import Queue

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

env = config("ENV", default="Local")
IS_PROD = env == "PROD"


def _host_list(value):
    """Accept ``a,b`` as well as the ``["a", "b"]`` form used in the server .env files.

    Origin: Ashu
    """
    return [item.strip().strip("'\"") for item in value.strip("[] ").split(",") if item.strip()]


# --- Security -----------------------------------------------------------------

if IS_PROD:
    SECRET_KEY = config("SECRET_KEY")
else:
    SECRET_KEY = config("SECRET_KEY", default="django-insecure-local-development-only")

DEBUG = config("DEBUG", default=not IS_PROD, cast=bool)
ALLOWED_HOSTS = config("ALLOWED_HOSTS", default="*", cast=_host_list)
CORS_ORIGIN_ALLOW_ALL = config("CORS_ORIGIN_ALLOW_ALL", default=True, cast=bool)

# The servers are reached over plain HTTP (gunicorn :8000 / nginx), so these
# stay off unless the server's .env turns them on.
SECURE_SSL_REDIRECT = config("SECURE_SSL_REDIRECT", default=False, cast=bool)
SESSION_COOKIE_SECURE = config("SESSION_COOKIE_SECURE", default=False, cast=bool)
CSRF_COOKIE_SECURE = config("CSRF_COOKIE_SECURE", default=False, cast=bool)
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"

# --- Application ----------------------------------------------------------------

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "wareApp",
    "rest_framework",
    "rest_framework.authtoken",
    "corsheaders",
    "django_extensions",
]

MIDDLEWARE = [
    "corsheaders.middleware.CorsMiddleware",  # CORS middleware early
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "warehouse.urls"
WSGI_APPLICATION = "warehouse.wsgi.application"
SETTINGS_PATH = os.path.normpath(os.path.dirname(__file__))

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [os.path.join(BASE_DIR, "templates")],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.TokenAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "anon": "5/minute",
        "user": "1000/minute",
        # forgot/ and reset/ together, per client IP.
        "password_reset": config("PASSWORD_RESET_RATE", default="10/hour"),
        # Gateway overheat alerts: the gateway script posts every ~3 s.
        "gateway_overheat": "60/minute",
    },
}

# Password reset (wareApp/views/auth.py): OTP lifetime, and whether forgot/
# also returns the OTP in its response (old clients; off = only by e-mail).
PASSWORD_RESET_OTP_MINUTES = config("PASSWORD_RESET_OTP_MINUTES", default=10, cast=int)
PASSWORD_RESET_RETURN_OTP = config("PASSWORD_RESET_RETURN_OTP", default=False, cast=bool)

# --- Database -------------------------------------------------------------------

USE_SECONDARY_DATABASE = config("USE_SECONDARY_DATABASE", default=False, cast=bool)
DATABASE_ROUTERS = (
    ["wareApp.routers.SecondaryDBRouter"] if USE_SECONDARY_DATABASE else []
)

if env in {"Local", "PROD"}:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": config("DB_HOSTNAME"),
            "USER": config("DB_USERNAME"),
            "PASSWORD": config("DB_PASSWORD"),
            "HOST": config("DB_HOST"),
            "PORT": config("DB_PORT"),
            "CONN_MAX_AGE": 60,
            "CONN_HEALTH_CHECKS": True,
        },
    }
    # Set only in the MQTT processing units (deploy/systemd/), not in .env:
    # DB_SYNCHRONOUS_COMMIT=off lets their commits return before the WAL is
    # flushed to disk. A PostgreSQL crash can lose the last fraction of a
    # second of commits (no corruption); missed hours are re-requested by the
    # recovery mechanism. The web app keeps the default (on).
    DB_SYNCHRONOUS_COMMIT = config("DB_SYNCHRONOUS_COMMIT", default="")
    # Set only for gunicorn (deploy/systemd/dropins/20-db-statement-timeout.conf), not in .env
    # (2026-11-27): a web request's query is stopped after this time (e.g. 55s, just under
    # gunicorn's 60 s worker timeout) instead of running on after the request was given up.
    # Celery tasks, management commands and migrations have no limit.
    DB_STATEMENT_TIMEOUT = config("DB_STATEMENT_TIMEOUT", default="")
    _pg_options = []
    if DB_SYNCHRONOUS_COMMIT:
        _pg_options.append(f"-c synchronous_commit={DB_SYNCHRONOUS_COMMIT}")
    if DB_STATEMENT_TIMEOUT:
        _pg_options.append(f"-c statement_timeout={DB_STATEMENT_TIMEOUT}")
    if _pg_options:
        DATABASES["default"]["OPTIONS"] = {"options": " ".join(_pg_options)}
    # Main-server database, read by scripts/dg_fuel/roadcast_monthly_refuel_report.py on the
    # test server. Only configured when its password is in the environment.
    MAIN_DB_PASSWORD = config("MAIN_DB_PASSWORD", default="")
    if MAIN_DB_PASSWORD:
        DATABASES["main"] = {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": config("MAIN_DB_NAME", default="warehouse"),
            "USER": config("MAIN_DB_USER", default="aviconn"),
            "PASSWORD": MAIN_DB_PASSWORD,
            "HOST": config("MAIN_DB_HOST", default="172.31.9.28"),
            "PORT": config("MAIN_DB_PORT", default="5432"),
        }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": os.path.join(BASE_DIR, "db.sqlite3"),
        }
    }

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
AUTH_USER_MODEL = "wareApp.User"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# --- Internationalization and static files -----------------------------------

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Asia/Kolkata"
USE_I18N = True
USE_TZ = False

STATIC_URL = "/static/"
STATIC_ROOT = os.path.join(BASE_DIR, "static/")

# --- Email ----------------------------------------------------------------------

EMAIL_BACKEND = config(
    "EMAIL_BACKEND", default="django.core.mail.backends.smtp.EmailBackend"
)
EMAIL_HOST = config("EMAIL_HOST", default="")
EMAIL_PORT = config("EMAIL_PORT", default=25, cast=int)
EMAIL_USE_TLS = config("EMAIL_USE_TLS", default=False, cast=bool)
EMAIL_HOST_USER = config("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = config("EMAIL_HOST_PASSWORD", default="")
DEFAULT_FROM_EMAIL = config("DEFAULT_FROM_EMAIL", default="")
# Never let a slow SMTP server block an MQTT processing worker indefinitely.
EMAIL_TIMEOUT = config("EMAIL_TIMEOUT", default=10, cast=int)
# Alarm emails (wareApp/sendmail.py). OVERRIDE_TO (comma list) replaces the
# recipients of every alarm email. While the alarm emails are being tested it
# defaults to the tester's office address on every server; set
# ALARM_EMAIL_OVERRIDE_TO= (empty) in .env to send to the real recipients.
# DEFAULT_TO receives the alarm types that have no recipient of their own
# (consumption, meter, PF, DG) once the override is off.
ALARM_EMAIL_OVERRIDE_TO = config(
    "ALARM_EMAIL_OVERRIDE_TO", default="ashutosh.dubey@aviconncorp.com", cast=_host_list
)
ALARM_EMAIL_DEFAULT_TO = config("ALARM_EMAIL_DEFAULT_TO", default="", cast=_host_list)
# Gateway overheat alerts (wareApp/gateway_overheat.py): store at most one
# update per gateway per STORE window, e-mail at most once per EMAIL window.
GATEWAY_OVERHEAT_STORE_SECONDS = config("GATEWAY_OVERHEAT_STORE_SECONDS", default=60, cast=int)
GATEWAY_OVERHEAT_EMAIL_SECONDS = config("GATEWAY_OVERHEAT_EMAIL_SECONDS", default=3600, cast=int)
# Key the provisioning script sends in its Authorization header (wareApp/api_access.py,
# 2026-12-03). Empty: provisioning APIs need a Super Admin token.
PROVISIONING_API_KEY = config("PROVISIONING_API_KEY", default="")
# Alarm lists (wareApp/alarm_feed.py): only issues seen within this many days
# are shown; 0 shows every active issue.
ALARM_FEED_MAX_AGE_DAYS = config("ALARM_FEED_MAX_AGE_DAYS", default=30, cast=int)
# Consumption alarms (wareApp/mqtt/services/consumption_alarms.py).
ALARM_HIGH_CONSUMPTION_DEFAULT_PERCENT = config(
    "ALARM_HIGH_CONSUMPTION_DEFAULT_PERCENT", default=75, cast=float
)
# Bypassed alarm without a site value: consumption >= this % of the aisle's
# own daily baseline (100 = the system saved nothing that day).
ALARM_BYPASS_DEFAULT_PERCENT = config("ALARM_BYPASS_DEFAULT_PERCENT", default=100, cast=float)
ALARM_ACTIVITY_THRESHOLD_KWH = config("ALARM_ACTIVITY_THRESHOLD_KWH", default=0.01, cast=float)
# After recovery, re-evaluate alarms only for days within this many days.
ALARM_REEVALUATE_DAYS = config("ALARM_REEVALUATE_DAYS", default=7, cast=int)
# Alarm settings per site and type live in the AlarmSetting table, recipients
# in wareApp/mqtt/services/alarm_recipients.py (rules: alarm_policy.py). A repeat is e-mailed again only
# when its value is this much worse than the last e-mail; an alarm not seen for
# ALARM_REPEAT_CLEAR_HOURS has cleared and is e-mailed again when it returns.
ALARM_REPEAT_TOLERANCE_PERCENT = config("ALARM_REPEAT_TOLERANCE_PERCENT", default=5, cast=float)
ALARM_REPEAT_CLEAR_HOURS = config("ALARM_REPEAT_CLEAR_HOURS", default=24, cast=int)
# Auto-mode thresholds (AlarmSetting mode Auto): 230 V +/- 10 %, PF 0.9, and
# Low Consumption below baseline less this percent.
ALARM_VOLTAGE_AUTO_HIGH = config("ALARM_VOLTAGE_AUTO_HIGH", default=253, cast=float)
ALARM_VOLTAGE_AUTO_LOW = config("ALARM_VOLTAGE_AUTO_LOW", default=207, cast=float)
ALARM_PF_AUTO_THRESHOLD = config("ALARM_PF_AUTO_THRESHOLD", default=0.9, cast=float)
ALARM_LOW_CONSUMPTION_DEFAULT_PERCENT = config(
    "ALARM_LOW_CONSUMPTION_DEFAULT_PERCENT", default=90, cast=float
)

# --- DG fuel providers -----------------------------------------------------------

# Roadcast API (wareApp/fuel_providers.py): pull API and the Basic-auth report
# API use the same account; the Roadcast pull is skipped when unset.
ROADCAST_PULL_USERNAME = config("ROADCAST_PULL_USERNAME", default="")
ROADCAST_PULL_PASSWORD = config("ROADCAST_PULL_PASSWORD", default="")
# Loconav fuel API token; the Loconav pull is skipped when unset.
LOCONAV_API_TOKEN = config("LOCONAV_API_TOKEN", default="")

# --- Cache ----------------------------------------------------------------------

REDIS_URL = config("REDIS_URL", default="")
if REDIS_URL:
    CACHES = {
        "default": {
            "BACKEND": "django_redis.cache.RedisCache",
            "LOCATION": REDIS_URL,
            "OPTIONS": {"CLIENT_CLASS": "django_redis.client.DefaultClient"},
            "KEY_PREFIX": "avc",
        }
    }
else:
    # Per-process cache. Cooldowns and config caching still work with the
    # site-partitioned workers (a site always lands on the same worker), but a
    # shared Redis cache is recommended on servers. The default limit of 300
    # keys is far too small: one duplicate-check key per consumption packet and
    # one cooldown key per gap made it evict live cooldowns (repeated recovery
    # requests on the test server).
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "OPTIONS": {
                "MAX_ENTRIES": config("LOCMEM_CACHE_MAX_ENTRIES", default=200_000, cast=int)
            },
        }
    }

# --- Celery ---------------------------------------------------------------------

CELERY_BROKER_URL = config("CELERY_BROKER_URL", default="amqp://guest@localhost//")
CELERY_RESULT_BACKEND = config("CELERY_RESULT_BACKEND", default="rpc://")
CELERY_TIMEZONE = TIME_ZONE
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
# The MQTT pipeline is fire-and-forget: nothing reads task results, so do not
# publish a result message for every processed packet.
CELERY_TASK_IGNORE_RESULT = True
# apply_async returns only after RabbitMQ has confirmed the message.
CELERY_BROKER_TRANSPORT_OPTIONS = {"confirm_publish": True}

# --- MQTT pipeline --------------------------------------------------------------

# MQTT_SITE_PARTITIONS = 0 keeps the single serial ``queue1_processing`` queue.
# MQTT_SITE_PARTITIONS = N routes queue-1 messages to ``mqtt.site.0`` ..
# ``mqtt.site.N-1`` by ``site_id % N``; run one worker (concurrency 1) per
# partition so every site stays strictly ordered while sites run in parallel.
MQTT_SITE_PARTITIONS = config("MQTT_SITE_PARTITIONS", default=0, cast=int)
MQTT_BROKER_HOST = config("MQTT_BROKER_HOST", default="127.0.0.1")
MQTT_BROKER_PORT = config("MQTT_BROKER_PORT", default=1883, cast=int)
# Stable, unique client IDs: the persistent broker session is keyed on them.
MQTT_QUEUE1_CLIENT_ID = config("MQTT_QUEUE1_CLIENT_ID", default="server_paho_client_1")
MQTT_QUEUE2_CLIENT_ID = config("MQTT_QUEUE2_CLIENT_ID", default="server_paho_client_2")
# Logs gateway topics no listener handles (wareApp/mqtt/new_topics.py); False turns it off.
MQTT_NEW_TOPIC_WATCHER = config("MQTT_NEW_TOPIC_WATCHER", default=True, cast=bool)
MQTT_NEW_TOPIC_CLIENT_ID = config("MQTT_NEW_TOPIC_CLIENT_ID", default="server_paho_new_topics")
# Consumption packets already processed are skipped for this long (0 = off).
# Packet tasks (process_mqtt_message, LoadData, per-type tasks) are acknowledged after processing
# (acks_late). A database error that survives the in-place retries retries the task this many
# times, this many seconds apart, then keeps the packet as a dead letter (idea from Daksh's code).
MQTT_TASK_RETRY_MAX = config("MQTT_TASK_RETRY_MAX", default=3, cast=int)
MQTT_TASK_RETRY_DELAY_SECONDS = config("MQTT_TASK_RETRY_DELAY_SECONDS", default=10, cast=int)

MQTT_IDEMPOTENCY_TTL_SECONDS = config(
    "MQTT_IDEMPOTENCY_TTL_SECONDS", default=6 * 60 * 60, cast=int
)
# One recovery request per (site, aisle or power source) per cooldown window.
MQTT_RECOVERY_REQUEST_COOLDOWN_SECONDS = config(
    "MQTT_RECOVERY_REQUEST_COOLDOWN_SECONDS", default=600, cast=int
)
# Recovery status (see wareApp/mqtt/services/recovery_status.py).
# A request that gets no complete answer is retried after each cooldown; after
# MQTT_RECOVERY_MAX_ATTEMPTS it is marked failed, and a new gap packet may start
# a fresh request once MQTT_RECOVERY_FAILED_RETRY_SECONDS have passed.
MQTT_RECOVERY_MAX_ATTEMPTS = config("MQTT_RECOVERY_MAX_ATTEMPTS", default=3, cast=int)
MQTT_RECOVERY_FAILED_RETRY_SECONDS = config(
    "MQTT_RECOVERY_FAILED_RETRY_SECONDS", default=6 * 60 * 60, cast=int
)
# An aisle whose newest hourly reading is older than this is inactive for MQTT
# (its daily totals come from the gateway sync): packets are dropped without a
# recovery request, one warning per aisle per day. 0 = always request recovery.
MQTT_RECOVERY_STALE_DAYS = config("MQTT_RECOVERY_STALE_DAYS", default=30, cast=int)
# recovery_status_sweep: aisle with no consumption for this long -> late / missing.
MQTT_SYNC_LATE_SECONDS = config("MQTT_SYNC_LATE_SECONDS", default=70 * 60, cast=int)
MQTT_SYNC_MISSING_SECONDS = config(
    "MQTT_SYNC_MISSING_SECONDS", default=130 * 60, cast=int
)
# Publish MQTT packet tasks as non-persistent RabbitMQ messages (no disk write
# per packet); see wareApp/mqtt/consumers.py. Set False to persist them.
MQTT_TRANSIENT_MESSAGES = config("MQTT_TRANSIENT_MESSAGES", default=True, cast=bool)
# Send alarm emails through the ``notifications`` queue after commit instead
# of inline in the MQTT processing worker.
MQTT_ASYNC_NOTIFICATIONS = config("MQTT_ASYNC_NOTIFICATIONS", default=True, cast=bool)

# Consumption packets are collected and written in bulk every N seconds
# (wareApp/mqtt/consumption_batch.py). 0 = one task per packet as before.
MQTT_CONSUMPTION_BATCH_SECONDS = config(
    "MQTT_CONSUMPTION_BATCH_SECONDS", default=60, cast=int
)

CELERY_BEAT_SCHEDULE = {}
if MQTT_CONSUMPTION_BATCH_SECONDS > 0:
    CELERY_BEAT_SCHEDULE["flush-consumption-batch"] = {
        "task": "wareApp.tasks.flush_consumption_batch",
        "schedule": MQTT_CONSUMPTION_BATCH_SECONDS,
        # Runs in the serial queue-1 worker, so it never overlaps live packets.
        # A flush not started in time is dropped; the next one takes its packets.
        "options": {
            "queue": "queue1_processing",
            "expires": max(MQTT_CONSUMPTION_BATCH_SECONDS - 5, 5),
        },
    }

# LoadData packets are collected and written in bulk every N seconds
# (wareApp/load_data/batch.py, 2026-11-27): one INSERT per batch instead of one Celery task
# and one INSERT per packet. The live load graph lags by up to N seconds. 0 = one task per
# packet as before.
MQTT_LOAD_DATA_BATCH_SECONDS = config("MQTT_LOAD_DATA_BATCH_SECONDS", default=10, cast=int)
if MQTT_LOAD_DATA_BATCH_SECONDS > 0:
    CELERY_BEAT_SCHEDULE["flush-load-data-batch"] = {
        "task": "wareApp.tasks.flush_load_data_batch",
        "schedule": MQTT_LOAD_DATA_BATCH_SECONDS,
        # Serial queue-2 worker: never overlaps another LoadData flush. A flush not started in
        # time is dropped; the next one takes its packets.
        "options": {
            "queue": "queue2_processing",
            "expires": max(MQTT_LOAD_DATA_BATCH_SECONDS - 2, 2),
        },
    }

# Data-missing alarms 14 / 15 / 16 (wareApp/mqtt/services/gateway_health.py).
GATEWAY_HEALTH_CHECK_SECONDS = config("GATEWAY_HEALTH_CHECK_SECONDS", default=300, cast=int)
GATEWAY_HEALTH_DOWN_MINUTES = config("GATEWAY_HEALTH_DOWN_MINUTES", default=60, cast=int)
GATEWAY_HEALTH_PING_FRESH_MINUTES = config("GATEWAY_HEALTH_PING_FRESH_MINUTES", default=15, cast=int)
# Site ids whose gateways the gateway check skips (comma list, e.g. "35" on the
# test server: main's bridge does not forward that site's data to test).
GATEWAY_HEALTH_SKIP_SITES = config(
    "GATEWAY_HEALTH_SKIP_SITES", default="", cast=lambda v: [int(x) for x in v.split(",") if x.strip()]
)
# Open outage alarms (14 / 15 / 16) are e-mailed again every this many hours; 0 = never.
# Pings from another server's broker log over SSH (test server: main), see
# wareApp/mqtt/services/gateway_health.py fetch_remote_pings. Empty = off.
GATEWAY_PINGS_SSH = config("GATEWAY_PINGS_SSH", default="")
GATEWAY_PINGS_SSH_KEY = config("GATEWAY_PINGS_SSH_KEY", default="")
GATEWAY_HEALTH_REMINDER_HOURS = config("GATEWAY_HEALTH_REMINDER_HOURS", default=24, cast=int)
# No gateway at all with data for this long: our side is down, skip the check.
GATEWAY_HEALTH_ALL_SILENT_MINUTES = config("GATEWAY_HEALTH_ALL_SILENT_MINUTES", default=15, cast=int)
if GATEWAY_HEALTH_CHECK_SECONDS > 0:
    CELERY_BEAT_SCHEDULE["check-gateway-health"] = {
        "task": "wareApp.tasks.check_gateway_health",
        "schedule": GATEWAY_HEALTH_CHECK_SECONDS,
        "options": {"queue": "queue2_processing", "expires": max(GATEWAY_HEALTH_CHECK_SECONDS - 10, 10)},
    }

# Consumption Spike alarm 17 (wareApp/mqtt/services/spike_alarms.py).
CONSUMPTION_SPIKE_CHECK_SECONDS = config("CONSUMPTION_SPIKE_CHECK_SECONDS", default=300, cast=int)
if CONSUMPTION_SPIKE_CHECK_SECONDS > 0:
    CELERY_BEAT_SCHEDULE["check-consumption-spikes"] = {
        "task": "wareApp.tasks.check_consumption_spikes",
        "schedule": CONSUMPTION_SPIKE_CHECK_SECONDS,
        "options": {"queue": "queue2_processing", "expires": max(CONSUMPTION_SPIKE_CHECK_SECONDS - 10, 10)},
    }

# Consumption alarm limits after going live and the light buffer (wareApp/aisle_limits.py, 2026-12-02):
# idempotent, so a few runs a day are enough; 0 = off.
ALARM_LIMITS_CHECK_SECONDS = config("ALARM_LIMITS_CHECK_SECONDS", default=21600, cast=int)
if ALARM_LIMITS_CHECK_SECONDS > 0:
    CELERY_BEAT_SCHEDULE["store-alarm-limits"] = {
        "task": "wareApp.tasks.store_alarm_limits",
        "schedule": ALARM_LIMITS_CHECK_SECONDS,
        "options": {"queue": "queue2_processing", "expires": max(ALARM_LIMITS_CHECK_SECONDS - 60, 60)},
    }

# Automatic consumption spike spread: removed 2026-11-25 (declined by the team lead); spreading is manual only.

# Closing resolved alarms (wareApp/mqtt/services/alarm_closer.py).
ALARM_CLOSE_CHECK_SECONDS = config("ALARM_CLOSE_CHECK_SECONDS", default=300, cast=int)
ALARM_CLOSE_POWER_MINUTES = config("ALARM_CLOSE_POWER_MINUTES", default=60, cast=int)
ALARM_CLOSE_OVERHEAT_HOURS = config("ALARM_CLOSE_OVERHEAT_HOURS", default=2, cast=int)
ALARM_CLOSE_EVENT_HOURS = config("ALARM_CLOSE_EVENT_HOURS", default=24, cast=int)
# 24 h since 2026-11-06 (intermittent meters reopened within a day; was 60).
ALARM_CLOSE_METER_ISSUE_MINUTES = config("ALARM_CLOSE_METER_ISSUE_MINUTES", default=1440, cast=int)
# Failed alarm e-mails are retried with back-off for this many hours (0 = off),
# checked every NOTIFICATION_RETRY_CHECK_SECONDS (docs/mqtt-flows/EMAIL_RETRIES.md).
NOTIFICATION_RETRY_HOURS = config("NOTIFICATION_RETRY_HOURS", default=24, cast=int)
NOTIFICATION_RETRY_CHECK_SECONDS = config("NOTIFICATION_RETRY_CHECK_SECONDS", default=300, cast=int)
if NOTIFICATION_RETRY_CHECK_SECONDS > 0 and NOTIFICATION_RETRY_HOURS > 0:
    CELERY_BEAT_SCHEDULE["retry-pending-emails"] = {
        "task": "wareApp.tasks.retry_pending_emails",
        "schedule": NOTIFICATION_RETRY_CHECK_SECONDS,
        "options": {"queue": "notifications", "expires": max(NOTIFICATION_RETRY_CHECK_SECONDS - 10, 10)},
    }

if ALARM_CLOSE_CHECK_SECONDS > 0:
    CELERY_BEAT_SCHEDULE["close-resolved-alarms"] = {
        "task": "wareApp.tasks.close_resolved_alarms",
        "schedule": ALARM_CLOSE_CHECK_SECONDS,
        "options": {"queue": "queue2_processing", "expires": max(ALARM_CLOSE_CHECK_SECONDS - 10, 10)},
    }

CELERY_TASK_QUEUES = (
    Queue("celery"),
    Queue("queue1"),
    Queue("queue2"),
    Queue("queue1_processing"),
    Queue("queue2_processing"),
    Queue("notifications"),
    *(Queue(f"mqtt.site.{index}") for index in range(MQTT_SITE_PARTITIONS)),
)

# --- Logging --------------------------------------------------------------------

LOG_FILE = f"{BASE_DIR}/logges"
# File handlers fail at start-up when their folder is missing (fresh checkout).
os.makedirs(f"{LOG_FILE}/recovery", exist_ok=True)

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "{asctime}|{levelname}|{module}|{process:d}--{thread:d}|{message}",
            "style": "{",
        },
        "simple": {
            "format": "{levelname} {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "level": "INFO",
            "class": "logging.StreamHandler",
            "formatter": "verbose",
        },
        "file": {
            # Several processes (gunicorn, Celery) write this file, so it is
            # rotated by logrotate (deploy/logrotate/django-debuglog,
            # copytruncate), not by a RotatingFileHandler in each process.
            "level": config("DEBUG_LOG_LEVEL", default="INFO"),
            "class": "logging.FileHandler",
            "filename": f"{LOG_FILE}/debug.log",
            "formatter": "verbose",
        },
        "recovery_file": {
            "level": "INFO",
            "class": "logging.handlers.RotatingFileHandler",
            "filename": f"{LOG_FILE}/recovery/recovery.log",
            "formatter": "verbose",
            "maxBytes": 5 * 1024 * 1024,
            "backupCount": 5,
        },
        "dg_fuel_file": {
            "level": "INFO",
            "class": "logging.handlers.RotatingFileHandler",
            "filename": f"{LOG_FILE}/dg_fuel.log",
            "formatter": "verbose",
            "maxBytes": 5 * 1024 * 1024,
            "backupCount": 10,
        },
    },
    "loggers": {
        "django": {
            "handlers": ["console"],
            "propagate": True,
        },
        "django.request": {
            "handlers": ["file", "console"],
            "level": "DEBUG",
            "propagate": False,
        },
        "wareApp.recovery": {
            "handlers": ["recovery_file", "console"],
            "level": "INFO",
            "propagate": False,
        },
        "wareApp.dg_fuel": {
            "handlers": ["dg_fuel_file", "console"],
            "level": "INFO",
            "propagate": False,
        },
        "wareApp.fuel_providers": {
            "handlers": ["dg_fuel_file", "console"],
            "level": "INFO",
            "propagate": False,
        },
        # wareApp.dg_fuel.* (ingestion, sessions) inherit the logger above.
        "fetch_fuel_data": {
            "handlers": ["dg_fuel_file", "console"],
            "level": "INFO",
            "propagate": False,
        },
    },
}
