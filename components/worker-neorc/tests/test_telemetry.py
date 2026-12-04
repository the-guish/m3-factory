"""The code worker's tasks reach a collector over OTLP, as traces and metrics.

``neorc run`` runs the flow ``m3_code_task`` in a process of its own, as the worker does, with
``OTEL_EXPORTER_OTLP_ENDPOINT`` set. A stand-in collector, a plain HTTP server, takes what the
process exports and decodes it.
"""

from __future__ import annotations

import gzip
import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsServiceRequest,
)
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import KeyValue

COMPONENT = Path(__file__).parents[1]
NEORC = Path(sys.executable).parent / "neorc"

INPUTS = {
    "repository": "acme/web",
    "base_branch": "main",
    "branch": "m3/healthz",
    "prompt": "Add a health endpoint at /healthz.",
    "harness": "nvidia.fabric.claude",
    "reasoning_effort": "",
    "model_provider": "anthropic",
    "model": "claude-opus-5-5",
    "deadline": {"$datetime": "2100-01-01T00:00:00+00:00"},
}

# A runner of the image's own, which answers with the agent's usage, as fabric-openshell does.
ANSWERING = """
from m3_core import Outcome

class Answering:
    async def run(self, task, deadline):
        usage = {"input_tokens": 900, "cached_input_tokens": 600, "output_tokens": 40}
        return Outcome(result={"response": {"summary": "done"}, "usage": usage})

    async def close(self):
        pass
"""


class Collector:
    """What the stand-in collector took: each request's path and body."""

    def __init__(self) -> None:
        self.received: list[tuple[str, bytes]] = []
        self.address = ""

    def spans(self) -> list[dict[str, Any]]:
        found = []
        for path, body in self.received:
            if path == "/v1/traces":
                request = ExportTraceServiceRequest.FromString(body)
                for resource in request.resource_spans:
                    service = _values(resource.resource.attributes)["service.name"]
                    for scope in resource.scope_spans:
                        for span in scope.spans:
                            found.append(
                                {
                                    "name": span.name,
                                    "service": service,
                                    "error": span.status.code == 2,
                                    "message": span.status.message,
                                    **_values(span.attributes),
                                }
                            )
        return found

    def points(self, metric: str) -> list[dict[str, Any]]:
        """Each data point of the metric, its attributes with its value."""
        found = []
        for path, body in self.received:
            if path != "/v1/metrics":
                continue
            request = ExportMetricsServiceRequest.FromString(body)
            for resource in request.resource_metrics:
                for scope in resource.scope_metrics:
                    for each in scope.metrics:
                        if each.name != metric:
                            continue
                        kind = each.WhichOneof("data")
                        for point in getattr(each, kind).data_points:
                            value = point.count if kind == "histogram" else point.as_int
                            found.append({**_values(point.attributes), "value": value})
        return found


def _values(attributes: Any) -> dict[str, Any]:
    pairs: list[KeyValue] = list(attributes)
    return {pair.key: getattr(pair.value, pair.value.WhichOneof("value") or "") for pair in pairs}


@pytest.fixture
def collector() -> Iterator[Collector]:
    taken = Collector()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            if self.headers.get("Content-Encoding") == "gzip":
                body = gzip.decompress(body)
            taken.received.append((self.path, body))
            self.send_response(200)
            self.send_header("Content-Type", "application/x-protobuf")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    taken.address = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield taken
    server.shutdown()


def run_flow(collector: Collector, runners: Path, runner: str) -> None:
    environment = {
        **os.environ,
        "M3_RUNNER": "receipt",
        "M3_RUNNERS": "answering=answering:Answering",
        "PYTHONPATH": str(runners),
        "OTEL_EXPORTER_OTLP_ENDPOINT": collector.address,
        "OTEL_SERVICE_NAME": "m3-code-worker",
        "OTEL_RESOURCE_ATTRIBUTES": "deployment.environment=test",
    }
    subprocess.run(
        [
            str(NEORC),
            "run",
            str(COMPONENT / "neorc-code"),
            "--flows-dir",
            str(COMPONENT / "flows"),
            "--flow",
            "m3_code_task",
            "--inputs",
            json.dumps({**INPUTS, "runner": runner}),
        ],
        env=environment,
        capture_output=True,
        timeout=60,
    )


def test_each_task_is_a_trace_with_its_metrics(collector: Collector, tmp_path: Path) -> None:
    (tmp_path / "answering.py").write_text(ANSWERING)

    run_flow(collector, tmp_path, "answering")
    run_flow(collector, tmp_path, "no-such-runner")

    tasks = [span for span in collector.spans() if span["name"] == "m3.task"]
    shared = {
        "service": "m3-code-worker",
        "m3.task.kind": "code",
        "m3.harness": "nvidia.fabric.claude",
        "m3.model.provider": "anthropic",
        "m3.model": "claude-opus-5-5",
        "m3.repositories": "acme/web",
        "m3.branch": "m3/healthz",
    }
    [answered, refused] = tasks
    assert answered == answered | shared | {
        "m3.runner": "answering",
        "m3.outcome": "succeeded",
        "m3.tokens.input": 900,
        "m3.tokens.cached_input": 600,
        "m3.tokens.output": 40,
        "error": False,
    }
    assert refused == refused | shared | {
        "m3.runner": "no-such-runner",
        "m3.outcome": "failed",
        "error": True,
    }
    assert "this worker offers no such runner" in refused["message"]
    # The prompt stays with the task.
    assert not any("health endpoint" in str(value) for value in answered.values())

    ended = {(p["m3.runner"], p["m3.outcome"]): p["value"] for p in collector.points("m3.tasks")}
    assert ended == {("answering", "succeeded"): 1, ("no-such-runner", "failed"): 1}
    assert len(collector.points("m3.task.duration")) == 2
    assert {p["m3.runner"]: p["value"] for p in collector.points("m3.tasks.running")} == {
        "answering": 0,
        "no-such-runner": 0,
    }
    tokens = {p["m3.token.type"]: p["value"] for p in collector.points("m3.agent.tokens")}
    assert tokens == {"input": 900, "cached_input": 600, "output": 40}
