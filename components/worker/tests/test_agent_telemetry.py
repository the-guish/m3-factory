"""The telemetry of the sandbox's agent, run by run: Claude Code's variables, Codex's config."""

from __future__ import annotations

import os
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest
from opentelemetry.sdk.trace import TracerProvider

from m3_worker.telemetry import AgentTelemetry, agent_telemetry
from m3_worker.workspaces import CODEX_CONFIG_SCRIPT

ENDPOINT = "http://host.openshell.internal:4318"
ATTRIBUTES = "deployment.environment=staging"
ON = {"M3_AGENT_OTLP_ENDPOINT": ENDPOINT}
CLAUDE_CODE = {
    "CLAUDE_CODE_ENABLE_TELEMETRY": "1",
    "CLAUDE_CODE_ENHANCED_TELEMETRY_BETA": "1",
    "OTEL_METRICS_EXPORTER": "otlp",
    "OTEL_LOGS_EXPORTER": "none",
    "OTEL_TRACES_EXPORTER": "otlp",
    "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
    "OTEL_EXPORTER_OTLP_ENDPOINT": ENDPOINT,
    "OTEL_METRIC_EXPORT_INTERVAL": "5000",
}
CODEX_OTEL: dict[str, Any] = {
    "exporter": "none",
    "log_user_prompt": False,
    "trace_exporter": {"otlp-http": {"endpoint": f"{ENDPOINT}/v1/traces", "protocol": "binary"}},
    "metrics_exporter": {"otlp-http": {"endpoint": f"{ENDPOINT}/v1/metrics", "protocol": "binary"}},
}


@pytest.mark.parametrize(
    ("adapter_id", "environ", "expected"),
    [
        ("nvidia.fabric.claude", {}, AgentTelemetry()),
        ("nvidia.fabric.codex", {"M3_AGENT_OTLP_ENDPOINT": " "}, AgentTelemetry()),
        ("nvidia.fabric.opencode", ON, AgentTelemetry()),
        (
            "nvidia.fabric.claude",
            ON,
            AgentTelemetry(env={**CLAUDE_CODE, "OTEL_RESOURCE_ATTRIBUTES": "m3.task.id=run-7"}),
        ),
        (
            "nvidia.fabric.claude",
            {**ON, "OTEL_RESOURCE_ATTRIBUTES": ATTRIBUTES},
            AgentTelemetry(
                env={**CLAUDE_CODE, "OTEL_RESOURCE_ATTRIBUTES": f"{ATTRIBUTES},m3.task.id=run-7"}
            ),
        ),
    ],
)
def test_the_agents_variables(
    adapter_id: str, environ: dict[str, str], expected: AgentTelemetry
) -> None:
    assert agent_telemetry(adapter_id, "run-7", environ) == expected


@pytest.mark.parametrize(
    ("environ", "expected"),
    [
        ({"M3_AGENT_OTLP_ENDPOINT": f"{ENDPOINT}/"}, CODEX_OTEL),
        (
            {**ON, "OTEL_RESOURCE_ATTRIBUTES": f"service.version=1,{ATTRIBUTES}"},
            {**CODEX_OTEL, "environment": "staging"},
        ),
    ],
)
def test_codexs_otel_table(environ: dict[str, str], expected: dict[str, Any]) -> None:
    found = agent_telemetry("nvidia.fabric.codex", "run-7", environ)
    assert found.env == {"OTEL_METRIC_EXPORT_INTERVAL": "5000"}
    assert tomllib.loads(found.codex_config) == {"analytics": {"enabled": True}, "otel": expected}


@pytest.mark.parametrize("adapter_id", ["nvidia.fabric.claude", "nvidia.fabric.codex"])
def test_the_agents_spans_join_the_current_trace(adapter_id: str) -> None:
    tracer = TracerProvider().get_tracer("test")
    with tracer.start_as_current_span("m3.agent.run") as current:
        found = agent_telemetry(adapter_id, "run-7", ON)
    context = current.get_span_context()
    # Sampled alone: Codex refuses a version 00 with the SDK's random-trace-id flag too.
    assert found.env["TRACEPARENT"] == f"00-{context.trace_id:032x}-{context.span_id:016x}-01"


@pytest.mark.parametrize(
    ("before", "kept"),
    [
        (None, {}),
        ("", {}),
        ('model = "gpt-5"\n', {"model": "gpt-5"}),
        (
            'model = "gpt-5"\n\n[otel]\nenvironment = "dev"\n\n[otel.trace_exporter.otlp-grpc]\n'
            'endpoint = "http://old:4317"\n\n[analytics]\nenabled = false\n\n'
            '[projects."/sandbox"]\ntrust_level = "trusted"\n',
            {"model": "gpt-5", "projects": {"/sandbox": {"trust_level": "trusted"}}},
        ),
    ],
)
def test_codexs_config_file_takes_the_tables(
    tmp_path: Path, before: str | None, kept: dict[str, Any]
) -> None:
    home = tmp_path / "codex"
    if before is not None:
        home.mkdir()
        (home / "config.toml").write_text(before)
    otel = agent_telemetry("nvidia.fabric.codex", "run-7", ON).codex_config
    subprocess.run(
        [sys.executable, "-I", "-c", CODEX_CONFIG_SCRIPT],
        input=otel,
        text=True,
        check=True,
        env={**os.environ, "CODEX_HOME": str(home)},
    )
    written = tomllib.loads((home / "config.toml").read_text())
    assert written == {**kept, "analytics": {"enabled": True}, "otel": CODEX_OTEL}
