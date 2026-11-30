# tracklink

One async interface over three issue trackers: Jira (Cloud, REST API v3), Shortcut (REST API v3)
and Linear (GraphQL). tracklink is a library alone: it serves no API and no MCP server. Those come
later, as components of their own that take tracklink.

tracklink depends on [httpx2](https://github.com/pydantic/httpx2) alone, and runs on Python 3.12.

## Delivery

m3-factory publishes no package. tracklink is laid out as a PyPI package (`pyproject.toml`,
`src/` layout, `py.typed`), but nothing here builds a wheel to keep or uploads one, and its
classifier `Private :: Do Not Upload` makes PyPI refuse an upload by mistake.

tracklink reaches a component by being copied into that component's Docker image, from the
repository's root, as the images of m3-factory are built:

- **A component of the uv workspace** names `tracklink` among its `dependencies`. Its Dockerfile
  already copies `components/` and runs `uv sync --locked --no-dev --no-editable --package <it>`,
  which installs tracklink into the image's virtual environment from `components/tracklink/`.
- **Another image** copies the folder, and installs it from there:

      COPY components/tracklink /opt/tracklink
      RUN pip install --no-cache-dir /opt/tracklink

The image carries no credentials. Whatever runs tracklink reads its tokens from its own settings.

## Use

    from tracklink import IssueCreate, IssueQuery, LinearTracker, StateCategory

    async with LinearTracker(api_key=key) as tracker:
        [team, *_] = await tracker.list_projects()
        issue = await tracker.create_issue(IssueCreate(project_id=team.id, title="Flaky test"))
        page = await tracker.search_issues(
            IssueQuery(project_id=team.id, state_category=StateCategory.IN_PROGRESS)
        )

| tracker | class | credentials |
|---|---|---|
| Jira Cloud | `JiraTracker(base_url=..., email=..., api_token=...)` | an Atlassian account's email and API token (basic auth) |
| Shortcut | `ShortcutTracker(api_token=...)` | an API token, in the header `Shortcut-Token` |
| Linear | `LinearTracker(api_key=...)` | a personal API key, or `access_token=` for OAuth |

Each class also takes `client=`, an `httpx2.AsyncClient` with its base URL and credentials already
set. A tracker closes the client it made, and leaves a given one to its caller.

## The interface

`tracklink.IssueTracker` is the abstract class. Every tracker implements its methods, takes and
returns the models of `tracklink.models`, and raises the errors of `tracklink.errors` alone.

| method | returns |
|---|---|
| `get_current_user()` | `User` |
| `list_projects()` | `Project`s: Jira's projects, Shortcut's teams, Linear's teams |
| `list_states(project_id)` | `IssueState`s, each with its `StateCategory` |
| `get_issue(id_or_key)` | `Issue` |
| `search_issues(query, cursor=None)` | `Page[Issue]`, with the cursor of the next page |
| `create_issue(IssueCreate)` | `Issue` |
| `update_issue(id_or_key, IssueUpdate)` | `Issue` |
| `transition_issue(id_or_key, state_id)` | `Issue` |
| `list_comments(id_or_key)` | `Comment`s, the oldest first |
| `add_comment(id_or_key, body)` | `Comment` |

| error | when |
|---|---|
| `AuthenticationError` | `401`, `403` |
| `NotFoundError` | `404`, or nothing of that id |
| `InvalidRequestError` | `400`, `409`, `422`, a GraphQL error, or a move the workflow refuses |
| `RateLimitError` | `429`, with `retry_after` when the tracker says |
| `TrackerUnavailableError` | a transport error, or a `5xx` |

All of them derive from `TrackerError`.

## What differs between the trackers

- **Descriptions.** Jira keeps the Atlassian Document Format: tracklink writes plain text as
  paragraphs and reads the document back as plain text. Shortcut and Linear keep Markdown as is.
- **States.** A Jira state is a status, reached through a transition of the workflow.
  `transition_issue` raises `InvalidRequestError` when no transition leads there. Jira and
  Shortcut have no `cancelled` category: a search for it returns an empty page without a call.
- **New issues.** `JiraTracker(issue_type="Task")` names the type of the issues it creates.
  Shortcut gives a new story its team's default workflow state when `state_id` is `None`.
- **Labels.** Linear's labels have ids: tracklink finds them by name, the team's before the
  workspace's, and raises `InvalidRequestError` for a name it does not find.
- **Search.**
  - Shortcut's search has no sort parameter, so its results come in Shortcut's own order.
  - On Shortcut, `todo` searches `is:unstarted`, which leaves out states of the type `backlog`.
  - Jira's `/search/jql` may refuse a query with no filter at all, as unbounded.

## Tests

The tests run with the workspace's, from the repository's root, against `httpx2.MockTransport`
alone: they reach no tracker.

    uv run pytest components/tracklink
