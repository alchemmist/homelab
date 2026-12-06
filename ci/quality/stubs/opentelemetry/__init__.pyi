# Typed stubs of the `opentelemetry` packages for the quality gate.
#
# The otel canaries and probes import the opentelemetry SDK, which the pinned
# runtime images install; the gate's own venv never does, so strict mypy reports
# `import-not-found` and those scripts degrade into an untyped-def cascade.
# These stubs mirror only the surface the repo actually calls, in the same
# reviewed shape as the PIL/boto3/psycopg stubs next door; drifting off that
# surface becomes a type error rather than quietly typing as Any.

from opentelemetry import trace as trace

__all__ = ["trace"]
