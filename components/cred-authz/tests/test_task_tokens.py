"""The task tokens: minted, checked until their deadline, and revoked."""

from __future__ import annotations

from datetime import timedelta

from authz_testing import Clock

from m3_cred_authz.tokens import TaskTokens


def test_a_minted_token_gives_its_grant_until_the_deadline(authz_clock: Clock) -> None:
    tokens = TaskTokens(authz_clock)
    grant, token = tokens.mint("task-1", "acme/widgets", authz_clock() + timedelta(minutes=10))

    assert tokens.check(token) is grant
    assert (grant.task, grant.repository) == ("task-1", "acme/widgets")

    authz_clock.advance(minutes=10)
    assert tokens.check(token) is None


def test_an_unknown_token_gives_no_grant(authz_clock: Clock) -> None:
    tokens = TaskTokens(authz_clock)
    tokens.mint("task-1", "acme/widgets", authz_clock() + timedelta(minutes=10))
    assert tokens.check("") is None
    assert tokens.check("another") is None


def test_two_tokens_of_one_task_are_revoked_apart(authz_clock: Clock) -> None:
    # A lapsed lease lets a second worker run the task while the first one still does.
    tokens = TaskTokens(authz_clock)
    deadline = authz_clock() + timedelta(minutes=10)
    first, first_token = tokens.mint("task-1", "acme/widgets", deadline)
    second, second_token = tokens.mint("task-1", "acme/widgets", deadline)
    assert first_token != second_token

    assert tokens.revoke(first.id) is first
    assert tokens.check(first_token) is None
    assert tokens.check(second_token) is second
    assert tokens.revoke(first.id) is None


def test_a_mint_drops_the_lapsed_grants(authz_clock: Clock) -> None:
    tokens = TaskTokens(authz_clock)
    tokens.mint("task-1", "acme/widgets", authz_clock() + timedelta(minutes=1))
    authz_clock.advance(minutes=2)
    tokens.mint("task-2", "acme/widgets", authz_clock() + timedelta(minutes=1))

    assert len(tokens) == 1
