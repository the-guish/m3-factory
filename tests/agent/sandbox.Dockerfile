# The sandbox image of the agent's journey: the real image, with a stand-in where the Claude
# Agent SDK keeps its own Claude Code. tests/agent/run.sh builds it, after m3-sandbox.
FROM m3-sandbox
COPY --chmod=0755 claude /opt/fabric/lib/python3.12/site-packages/claude_agent_sdk/_bundled/claude
