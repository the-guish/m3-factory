-- Runs on each request, before cred-authz sees it.

-- The client's headers that no route reads. An upstream never gets them.
--
-- The headers that may hold the task token stay for the check: `x-task-token`, `authorization`
-- and `x-api-key`. The agent holds a placeholder of the task token, and a client such as Claude
-- Code sends it as its API key. ext_authz then sets each of the three from the answer of
-- cred-authz, or removes it, so an upstream gets one credential alone: the route's own.
local scrubbed = { "proxy-authorization", "cookie" }

function envoy_on_request(request_handle)
  local headers = request_handle:headers()

  -- The access log names the path that the agent asked for. A route rewrites `:path` later,
  -- and metadata is out of the agent's reach, unlike a header.
  request_handle:streamInfo():dynamicMetadata():set("m3", "path", headers:get(":path"))

  for _, name in ipairs(scrubbed) do
    headers:remove(name)
  end
end
