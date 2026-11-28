-- Runs on each request, before cred-authz sees it.

-- The credentials that the agent wrote itself. The agent holds placeholders, and a client such
-- as Claude Code sends one as its API key. An upstream then gets one credential alone: the
-- header that cred-authz returns. The `x-task-token` header stays: cred-authz checks it, and
-- the routes of envoy.yaml remove it.
local scrubbed = { "authorization", "proxy-authorization", "x-api-key", "cookie" }

function envoy_on_request(request_handle)
  local headers = request_handle:headers()

  -- The access log names the path that the agent asked for. A route rewrites `:path` later,
  -- and metadata is out of the agent's reach, unlike a header.
  request_handle:streamInfo():dynamicMetadata():set("m3", "path", headers:get(":path"))

  for _, name in ipairs(scrubbed) do
    headers:remove(name)
  end
end
