"""The tasks' traces and metrics, over OTLP, to a collector such as the Datadog Agent.

Telemetry is on when ``OTEL_EXPORTER_OTLP_ENDPOINT`` names the collector, such as
``http://datadog-agent:4318``. Without it, every span and metric here does nothing. OpenTelemetry's
own variables set the rest:

- ``OTEL_SERVICE_NAME``: the service, ``m3-worker`` by default.
- ``OTEL_RESOURCE_ATTRIBUTES``: more of the service's attributes, such as
  ``deployment.environment=staging``.
- ``OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE``: ``delta`` for Datadog.
- ``OTEL_METRIC_EXPORT_INTERVAL``: the milliseconds between two exports of the metrics, 60000 by
  default.
- ``OTEL_SDK_DISABLED``: ``true`` turns telemetry off.

Each task is one trace. Its root span, ``m3.task``, names the task's kind, its runner, its harness
and its model, and its child spans name the runner's steps. The prompt stays out of it.

The metrics, by kind, runner, harness and model:

- ``m3.tasks``: the tasks that ended, by ``m3.outcome``, ``succeeded`` or ``failed``.
- ``m3.task.duration``: the seconds of each task, by ``m3.outcome``.
- ``m3.tasks.running``: the tasks that run now.
- ``m3.agent.tokens``: the agent's tokens, by ``m3.token.type``: ``input``, ``cached_input`` and
  ``output``.

Claude Code and Codex in the sandbox send their own traces and metrics when
``M3_AGENT_OTLP_ENDPOINT`` names a collector, as the sandbox reaches it, such as
``http://host.openshell.internal:4318``. The sandbox's policy must let them reach it. Each run of
either harness then gets its telemetry's settings (``agent_telemetry``). Its spans join the task's
trace, under ``m3.agent.run``. Neither sends its logs, and its prompts, answers and tool details
stay out. Codex on a provider of its own, such as OpenRouter, gets a new home at each run from
Fabric's adapter, which this config file does not reach: it sends nothing.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from opentelemetry import metrics, propagate, trace
from opentelemetry.trace import SpanKind, Status, StatusCode

from m3_core import Outcome, Task

__all__ = [
    "AGENT_ENDPOINT_VARIABLE",
    "ENDPOINT_VARIABLE",
    "SCOPE",
    "AgentTelemetry",
    "agent_telemetry",
    "observe_task",
    "span",
    "start",
    "task_attributes",
]

ENDPOINT_VARIABLE = "OTEL_EXPORTER_OTLP_ENDPOINT"
"""The collector's address. Telemetry is on when it is set."""

AGENT_ENDPOINT_VARIABLE = "M3_AGENT_OTLP_ENDPOINT"
"""The collector's address as the sandbox reaches it. The telemetry of Claude Code and Codex is on
when it is set."""

CLAUDE_CODE = "nvidia.fabric.claude"
CODEX = "nvidia.fabric.codex"

AGENT_METRIC_INTERVAL_MS = "5000"
"""The interval between two exports of the harness's metrics: a run may end before the default,
60 seconds."""

SCOPE = "m3_worker"
"""The instrumentation scope of every span and metric of the worker."""

DEFAULT_SERVICE = "m3-worker"

TOKEN_TYPES = ("input", "cached_input", "output")
"""The kinds of tokens of a result's ``usage``, each as ``<type>_tokens``."""

_log = logging.getLogger(__name__)
_starting = threading.Lock()
_started = False

# The API's meter stands in until ``start`` sets the provider, then hands each value on to it.
_meter = metrics.get_meter(SCOPE)
_tasks = _meter.create_counter("m3.tasks", unit="{task}", description="The tasks that ended")
_duration = _meter.create_histogram("m3.task.duration", unit="s", description="Task duration")
_running = _meter.create_up_down_counter(
    "m3.tasks.running", unit="{task}", description="The tasks that run now"
)
_tokens_used = _meter.create_counter(
    "m3.agent.tokens", unit="{token}", description="The agent's tokens"
)


def start(environ: Mapping[str, str] = os.environ) -> bool:
    """Export the traces and metrics to the collector that ``OTEL_EXPORTER_OTLP_ENDPOINT``
    names, once per process. Returns whether telemetry is on."""
    global _started
    with _starting:
        if _started:
            return True
        if not environ.get(ENDPOINT_VARIABLE) or (
            environ.get("OTEL_SDK_DISABLED", "").strip().lower() == "true"
        ):
            return False
        # The SDK loads only where telemetry is on.
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
        from opentelemetry.sdk.resources import SERVICE_NAME, Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        # The exporters read the address, the headers and the temporality from the environment.
        named = {} if environ.get("OTEL_SERVICE_NAME") else {SERVICE_NAME: DEFAULT_SERVICE}
        resource = Resource.create(named)
        tracing = TracerProvider(resource=resource)
        tracing.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
        trace.set_tracer_provider(tracing)
        reader = PeriodicExportingMetricReader(OTLPMetricExporter())
        metrics.set_meter_provider(MeterProvider(resource=resource, metric_readers=[reader]))
        _started = True
        _log.info("telemetry goes to %s", environ[ENDPOINT_VARIABLE])
        return True


@contextmanager
def span(name: str, **attributes: str | int | float | bool) -> Iterator[None]:
    """A child span of the task's, around one step of its runner. An error that goes through
    it marks the span as failed."""
    with trace.get_tracer(SCOPE).start_as_current_span(name, attributes=attributes):
        yield


@dataclass(frozen=True)
class AgentTelemetry:
    """What turns a harness's telemetry on for one run: variables of its run, and for Codex, the
    tables of its config file, as TOML."""

    env: dict[str, str] = field(default_factory=dict)
    codex_config: str = ""


def agent_telemetry(
    adapter_id: str, task_id: str, environ: Mapping[str, str] = os.environ
) -> AgentTelemetry:
    """The telemetry of a run of the harness ``adapter_id``: its traces and metrics, and no logs.

    Empty unless ``M3_AGENT_OTLP_ENDPOINT`` names a collector and the harness is Claude Code or
    Codex. ``TRACEPARENT`` names the current span, when there is one: the harness's spans join
    its trace. The environment comes from the worker's ``OTEL_RESOURCE_ATTRIBUTES``.

    Codex makes its exporters once, as its process starts, from its config file alone. So its
    telemetry is the ``[otel]`` and ``[analytics]`` tables of that file, which the runner writes
    before the run. Codex sends its metrics only with ``analytics.enabled``, which also sends its
    usage analytics to OpenAI.
    """
    endpoint = environ.get(AGENT_ENDPOINT_VARIABLE, "").strip().rstrip("/")
    if not endpoint or adapter_id not in (CLAUDE_CODE, CODEX):
        return AgentTelemetry()
    env = _trace_context()
    attributes = environ.get("OTEL_RESOURCE_ATTRIBUTES", "").strip()
    if adapter_id == CODEX:
        environment = _attribute(attributes, "deployment.environment")
        # Codex's metrics reader takes its interval from the environment.
        env["OTEL_METRIC_EXPORT_INTERVAL"] = AGENT_METRIC_INTERVAL_MS
        return AgentTelemetry(env=env, codex_config=_codex_config(endpoint, environment))
    resource = [attributes, f"m3.task.id={task_id}"]
    env.update(
        {
            "CLAUDE_CODE_ENABLE_TELEMETRY": "1",
            "CLAUDE_CODE_ENHANCED_TELEMETRY_BETA": "1",
            "OTEL_METRICS_EXPORTER": "otlp",
            "OTEL_LOGS_EXPORTER": "none",
            "OTEL_TRACES_EXPORTER": "otlp",
            "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
            "OTEL_EXPORTER_OTLP_ENDPOINT": endpoint,
            "OTEL_METRIC_EXPORT_INTERVAL": AGENT_METRIC_INTERVAL_MS,
            "OTEL_RESOURCE_ATTRIBUTES": ",".join(a for a in resource if a),
        }
    )
    return AgentTelemetry(env=env)


def _codex_config(endpoint: str, environment: str) -> str:
    """Codex's ``[otel]`` table: traces and metrics over OTLP/HTTP, each to its full URL; no
    logs, and no prompt. And its ``[analytics]`` table, which turns its metrics on."""
    lines = ["[analytics]", "enabled = true", "", "[otel]"]
    if environment:
        lines.append(f"environment = {json.dumps(environment)}")
    lines += ['exporter = "none"', "log_user_prompt = false", ""]
    for exporter, signal in (("trace_exporter", "traces"), ("metrics_exporter", "metrics")):
        lines += [
            f"[otel.{exporter}.otlp-http]",
            f"endpoint = {json.dumps(f'{endpoint}/v1/{signal}')}",
            'protocol = "binary"',
            "",
        ]
    return "\n".join(lines)


def _trace_context() -> dict[str, str]:
    """``TRACEPARENT`` and ``TRACESTATE`` of the current span, when there is one.

    The flags keep the sampled bit alone. The SDK also sets W3C's "random trace id" bit, and
    Codex's propagator refuses version 00 with any flag above sampled.
    """
    carrier: dict[str, str] = {}
    propagate.inject(carrier)
    found = {}
    if "traceparent" in carrier:
        version, trace_id, span_id, flags = carrier["traceparent"].split("-")
        sampled = int(flags, 16) & 0x01
        found["TRACEPARENT"] = f"{version}-{trace_id}-{span_id}-{sampled:02x}"
        if carrier.get("tracestate"):
            found["TRACESTATE"] = carrier["tracestate"]
    return found


def _attribute(attributes: str, key: str) -> str:
    """The value of ``key`` in ``OTEL_RESOURCE_ATTRIBUTES``, or empty."""
    for item in attributes.split(","):
        name, equals, value = item.partition("=")
        if equals and name.strip() == key:
            return value.strip()
    return ""


def task_attributes(task: Task, runner: str) -> dict[str, str]:
    """The attributes of a task that its metrics share: its kind, its runner, its harness and
    its model. A runner of one's own may leave any of them out of its inputs."""
    inputs = task.inputs
    harness = inputs.get("harness")
    model = inputs.get("model")
    found = {
        "m3.task.kind": inputs.get("kind"),
        "m3.runner": runner,
        "m3.harness": harness.get("adapter_id") if isinstance(harness, dict) else None,
        "m3.model.provider": model.get("provider") if isinstance(model, dict) else None,
        "m3.model": model.get("model") if isinstance(model, dict) else None,
    }
    return {key: value for key, value in found.items() if isinstance(value, str) and value}


def _subjects(task: Task) -> dict[str, str]:
    """What the task works on, for its span alone: too many values for a metric."""
    inputs = task.inputs
    found: dict[str, str] = {}
    if task.id:
        found["m3.task.id"] = task.id
    repositories = inputs.get("repositories")
    if isinstance(repositories, list):
        names = [r["name"] for r in repositories if isinstance(r, dict) and "name" in r]
        found["m3.repositories"] = ",".join(str(name) for name in names)
    for key in ("pull_request", "branch"):
        value = inputs.get(key)
        if isinstance(value, str) and value:
            found[f"m3.{key}"] = value
    return found


def _tokens(outcome: Outcome) -> dict[str, int]:
    """The agent's tokens of each type, from the result's ``usage``, when it has one."""
    result = outcome.result
    usage = result.get("usage") if isinstance(result, dict) else None
    if not isinstance(usage, dict):
        return {}
    found = {kind: usage.get(f"{kind}_tokens") for kind in TOKEN_TYPES}
    return {kind: count for kind, count in found.items() if isinstance(count, int) and count >= 0}


@contextmanager
def observe_task(task: Task, runner: str) -> Iterator[Callable[[Outcome], None]]:
    """The task's span and metrics, around its run. The caller hands the run's outcome to the
    function it yields. An exception that goes through fails the task."""
    shared = task_attributes(task, runner)
    ended: list[Outcome] = []
    began = time.monotonic()
    _running.add(1, shared)
    tracer = trace.get_tracer(SCOPE)
    with tracer.start_as_current_span(
        "m3.task", kind=SpanKind.CONSUMER, attributes={**shared, **_subjects(task)}
    ) as current:
        outcome_name = "failed"
        try:
            yield ended.append
            if ended and ended[-1].error is None:
                outcome_name = "succeeded"
                used = _tokens(ended[-1])
                for kind, count in used.items():
                    current.set_attribute(f"m3.tokens.{kind}", count)
                    _tokens_used.add(count, {**shared, "m3.token.type": kind})
            elif ended:
                error = ended[-1].error or ""
                current.set_status(Status(StatusCode.ERROR, error[:1000]))
        finally:
            current.set_attribute("m3.outcome", outcome_name)
            _running.add(-1, shared)
            labels: dict[str, Any] = {**shared, "m3.outcome": outcome_name}
            _tasks.add(1, labels)
            _duration.record(time.monotonic() - began, labels)
