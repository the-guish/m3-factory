"""The task tokens: minted, checked until their deadline, moved and revoked."""

from __future__ import annotations

from datetime import timedelta

from authz_testing import Clock

from m3_cred_authz.tokens import TaskTokens


def test_a_minted_token_gives_its_grant_until_the_deadline(authz_clock: Clock) -> None:
    tokens = TaskTokens(authz_clock)
    grant, token = tokens.mint("task-1", ["acme/widgets"], authz_clock() + timedelta(minutes=10))

    assert tokens.check(token) is grant
    assert grant.task == "task-1"
    assert [repository.name for repository in grant.repositories] == ["acme/widgets"]

    authz_clock.advance(minutes=10)
    assert tokens.check(token) is None


def test_an_unknown_token_gives_no_grant(authz_clock: Clock) -> None:
    tokens = TaskTokens(authz_clock)
    tokens.mint("task-1", ["acme/widgets"], authz_clock() + timedelta(minutes=10))
    assert tokens.check("") is None
    assert tokens.check("another") is None


def test_a_grant_finds_each_of_its_repositories_in_any_case(authz_clock: Clock) -> None:
    tokens = TaskTokens(authz_clock)
    grant, _ = tokens.mint(
        "sandbox-1", ["acme/widgets", "Acme/Gadgets"], authz_clock() + timedelta(minutes=10)
    )
    widgets, gadgets = grant.repositories

    assert grant.repository("acme/widgets") is widgets
    assert grant.repository("ACME/Widgets") is widgets
    assert grant.repository("acme/gadgets") is gadgets
    assert grant.repository("acme/other") is None
    assert grant.repository("acme/widgets2") is None
    # A repository keeps the GitHub App token that reaches it, apart from its neighbour's.
    assert widgets.github_token is None and gadgets.github_token is None
    assert widgets.lock is not gadgets.lock


def test_two_tokens_of_one_task_are_revoked_apart(authz_clock: Clock) -> None:
    # A lapsed lease lets a second worker run the task while the first one still does.
    tokens = TaskTokens(authz_clock)
    deadline = authz_clock() + timedelta(minutes=10)
    first, first_token = tokens.mint("task-1", ["acme/widgets"], deadline)
    second, second_token = tokens.mint("task-1", ["acme/widgets"], deadline)
    assert first_token != second_token

    assert tokens.revoke(first.id) is first
    assert tokens.check(first_token) is None
    assert tokens.check(second_token) is second
    assert tokens.revoke(first.id) is None


def test_a_moved_grant_ends_at_its_new_deadline(authz_clock: Clock) -> None:
    tokens = TaskTokens(authz_clock)
    start = authz_clock()
    grant, token = tokens.mint("sandbox-1", ["acme/widgets"], start + timedelta(minutes=10))

    authz_clock.advance(minutes=9)
    assert tokens.move(grant.id, start + timedelta(minutes=30)) is grant
    assert grant.expires == start + timedelta(minutes=30)

    # Past the first deadline, the token still gives its grant.
    authz_clock.advance(minutes=20)
    assert tokens.check(token) is grant
    authz_clock.advance(minutes=1)
    assert tokens.check(token) is None


def test_a_grant_moves_to_a_nearer_deadline_too(authz_clock: Clock) -> None:
    tokens = TaskTokens(authz_clock)
    start = authz_clock()
    grant, token = tokens.mint("sandbox-1", ["acme/widgets"], start + timedelta(minutes=30))

    assert tokens.move(grant.id, start + timedelta(minutes=5)) is grant
    authz_clock.advance(minutes=5)
    assert tokens.check(token) is None


def test_a_grant_that_is_gone_or_has_ended_moves_no_more(authz_clock: Clock) -> None:
    tokens = TaskTokens(authz_clock)
    later = authz_clock() + timedelta(hours=1)
    ended, ended_token = tokens.mint(
        "task-1", ["acme/widgets"], authz_clock() + timedelta(minutes=1)
    )
    revoked, _ = tokens.mint("task-2", ["acme/widgets"], later)
    tokens.revoke(revoked.id)
    authz_clock.advance(minutes=1)

    assert tokens.move("another-id", later) is None
    assert tokens.move(revoked.id, later) is None
    # A token that has ended stays ended: a late worker does not bring it back.
    assert tokens.move(ended.id, later) is None
    assert tokens.check(ended_token) is None


def test_a_mint_drops_the_lapsed_grants(authz_clock: Clock) -> None:
    tokens = TaskTokens(authz_clock)
    tokens.mint("task-1", ["acme/widgets"], authz_clock() + timedelta(minutes=1))
    authz_clock.advance(minutes=2)
    tokens.mint("task-2", ["acme/widgets"], authz_clock() + timedelta(minutes=1))

    assert len(tokens) == 1
