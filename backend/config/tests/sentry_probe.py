"""Child process of `test_error_reports.py`: the real `sentry_sdk.init` of
`settings/base.py` with every auto-enabled integration, an in-memory transport
and one planted marker per way content could reach a report. Prints
`{case: {"events": n, "leaks": bool}}`. `control` relaxes the options."""

import io
import json
import logging
import subprocess
import sys
from datetime import date

import django

MARKER = "CANARY-9F3"
sys.argv.append(f"--note={MARKER}")
django.setup()

import httpx  # noqa: E402
import sentry_sdk  # noqa: E402
from celery import Celery  # noqa: E402
from django.core.wsgi import get_wsgi_application  # noqa: E402
from django.db import DataError, IntegrityError  # noqa: E402
from django.db.models import UUIDField  # noqa: E402
from django.urls import path  # noqa: E402
from rest_framework.response import Response  # noqa: E402
from rest_framework.views import APIView  # noqa: E402
from sentry_sdk.transport import Transport  # noqa: E402

CONTROL = {
    "include_local_variables": True,
    "max_request_body_size": "medium",
    "before_send": None,
    "before_send_transaction": None,
    "before_breadcrumb": None,
}


class Memory(Transport):
    sent = []

    def capture_envelope(self, envelope):
        Memory.sent.append(envelope.serialize().decode("utf-8", "replace"))


class Boom(APIView):
    authentication_classes = permission_classes = throttle_classes = ()

    def post(self, request):
        if request.data["message"]:
            raise RuntimeError("planted")


class Fine(Boom):
    def post(self, request):
        with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200))) as client:
            client.get(f"https://mail.invalid/bot{MARKER}/send?q={MARKER}")
        subprocess.run([sys.executable, "-c", f"'{MARKER}'"], check=True)
        with sentry_sdk.start_span(op="cache.get", name=f"key-{MARKER}") as span:
            span.set_data("cache.key", [MARKER])
        return Response({})


urlpatterns = [path("boom", Boom.as_view()), path("fine", Fine.as_view())]


def post(target, body=b'{"message": "x"}', query="", **headers):
    environ = {
        "REQUEST_METHOD": "POST",
        "PATH_INFO": target,
        "QUERY_STRING": query,
        "CONTENT_TYPE": "application/json",
        "CONTENT_LENGTH": str(len(body)),
        "SERVER_NAME": "localhost",
        "SERVER_PORT": "80",
        "SERVER_PROTOCOL": "HTTP/1.1",
        "wsgi.url_scheme": "http",
        "wsgi.input": io.BytesIO(body),
        "wsgi.errors": sys.stderr,
        **headers,
    }
    list(wsgi(environ, lambda *_: None))


def capture(call):
    with sentry_sdk.isolation_scope():
        try:
            call()
        except Exception as exc:
            sentry_sdk.capture_exception(exc)


def http_breadcrumb():
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200))) as client:
        client.get(f"https://mail.invalid/bot{MARKER}/send?q={MARKER}")
    raise RuntimeError("planted")


def process_breadcrumb():
    subprocess.run([sys.executable, "-c", f"'{MARKER}'"], check=True)
    raise RuntimeError("planted")


def fail(call):
    """One case: what `call` raises is reported."""
    return lambda: capture(call)


def raising(error):
    def call():
        raise error

    return fail(call)


def redis_span():
    """An error inside a span: the event's `trace` context describes it."""
    with (
        sentry_sdk.start_transaction(name="probe"),
        sentry_sdk.start_span(op="db.redis", name=f"GET '{MARKER}'") as span,
    ):
        span.set_tag("redis.key", MARKER)
        logging.getLogger("probe").error("failed")


def redis_breadcrumb():
    with sentry_sdk.start_span(op="db.redis", name=f"GET '{MARKER}'") as span:
        span.set_tag("redis.key", MARKER)
    raise RuntimeError("planted")


def query_breadcrumb():
    sentry_sdk.add_breadcrumb(message="SELECT %s", category="query", data={"db.params": [MARKER]})
    raise RuntimeError("planted")


def database_detail():
    raise IntegrityError(f"null value violates\nDETAIL:  Failing row contains (1, {MARKER}).")


def log_breadcrumb():
    logging.getLogger("probe").info("Bad request", extra={"request": MARKER})
    raise RuntimeError("planted")


celery_app = Celery("probe", set_as_default=False)


@celery_app.task(name="probe.task")
def broken_task(*args, **kwargs):
    raise RuntimeError("planted")


def asyncio_task():
    """An exception nobody awaited: asyncio logs the task's repr."""
    logging.getLogger("asyncio").error(
        "Task exception was never retrieved\nfuture: <Task exception=ValueError('%s')>", MARKER
    )


CASES = {
    "json_body": lambda: post("/boom", json.dumps({"message": MARKER}).encode()),
    "query_string": lambda: post("/boom", query=f"q={MARKER}"),
    "headers": lambda: post("/boom", HTTP_REFERER=f"http://x/?q={MARKER}"),
    "transaction": lambda: post("/fine", query=f"q={MARKER}"),
    "celery_args": lambda: broken_task.apply(args=[MARKER], kwargs={"text": MARKER}),
    "http_call": lambda: capture(http_breadcrumb),
    "subprocess": lambda: capture(process_breadcrumb),
    "database_detail": lambda: capture(database_detail),
    "log_arguments": lambda: logging.getLogger("probe").error("failed %s", 1, extra={"x": MARKER}),
    "log_breadcrumb": lambda: capture(log_breadcrumb),
    "asyncio_task": asyncio_task,
    "redis_span": redis_span,
    "redis_breadcrumb": fail(redis_breadcrumb),
    "query_breadcrumb": fail(query_breadcrumb),
    # The first line of a message that quotes its input.
    "int_literal": fail(lambda: int(MARKER)),
    "key_error": fail(lambda: {}[MARKER]),
    "isoformat": fail(lambda: date.fromisoformat(MARKER)),
    "missing_path": fail(lambda: open(f"/nonexistent/{MARKER}")),
    "permission_path": raising(PermissionError(13, "Permission denied", f"/x/{MARKER}")),
    "bytes_literal": fail(lambda: int(MARKER.encode())),
    "postgres_uuid": raising(
        DataError(f'invalid input syntax for type uuid: "{MARKER}"\nLINE 1: ...')
    ),
    "django_uuid": fail(lambda: UUIDField().to_python(MARKER)),
    "quoted_lines": raising(ValueError(f"bad value 'first {MARKER}\nsecond'")),
    "log_message": lambda: logging.getLogger("probe").error("cannot parse %r", MARKER),
}

from django.conf import settings  # noqa: E402

settings.ROOT_URLCONF = "__main__"
settings.ALLOWED_HOSTS = ["localhost"]
settings.MIDDLEWARE = []
wsgi = get_wsgi_application()
client = sentry_sdk.get_client()
client.transport = Memory()
# Transactions only where a case is about them.
results = {}
if sys.argv[1] == "control":
    client.options.update(CONTROL)
for name, case in CASES.items():
    client.options["traces_sample_rate"] = 1.0 if name == "transaction" else 0.0
    if sys.argv[1] == "control":
        # Gated by the SDK itself, so only this shows that the probe works.
        client.options["send_default_pii"] = name == "celery_args"
    Memory.sent.clear()
    # sys.argv is its own case; keep its marker out of the others' control.
    case()
    sent = [event.replace(f"--note={MARKER}", "") for event in Memory.sent]
    results[name] = {"events": len(sent), "leaks": any(MARKER in event for event in sent)}
    if name == "json_body":
        results["argv"] = {
            "events": len(sent),
            "leaks": any(f"--note={MARKER}" in event for event in Memory.sent),
        }
print(json.dumps(results))
