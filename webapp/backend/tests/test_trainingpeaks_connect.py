"""Behavioural test for TrainingPeaks cookie sanitization, token exchange, and 409 conflict guard."""

from __future__ import annotations

import asyncio
import json

from fastapi.testclient import TestClient
import httpx
import pytest

from app.trainingpeaks import (
    ConnectConflictError,
    TrainingPeaksValidationError,
    clean_tp_cookie_input,
    resolve_connect_account,
    validate_tp_cookie,
)
from conftest import EMAIL, build_test_app
from running_coach.shared.runner_identity import new_runner_id


def test_trainingpeaks_cookie_cleaning_token_exchange_and_409_conflict():
    # Cookie cleaning & validation
    assert clean_tp_cookie_input("  abc123token ") == "abc123token"
    assert clean_tp_cookie_input("foo=1; Production_tpAuth=xyz_987; Path=/") == "xyz_987"
    with pytest.raises(TrainingPeaksValidationError):
        clean_tp_cookie_input("bad value with spaces")

    # Token exchange + runner_id derivation
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/users/v3/token":
            assert request.headers.get("Cookie") == "Production_tpAuth=validcookie"
            return httpx.Response(200, content=json.dumps({"success": True, "token": {"access_token": "tok-1"}}))
        if request.url.path == "/users/v3/user":
            assert request.headers.get("Authorization") == "Bearer tok-1"
            return httpx.Response(
                200,
                content=json.dumps(
                    {"user": {"firstName": "Alex", "lastName": "Runner", "userId": 101, "personId": 202}}
                ),
            )
        return httpx.Response(404)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await validate_tp_cookie("validcookie", http_client=client)

    acc = asyncio.run(run())
    assert acc.runner_id == new_runner_id(202) and acc.legacy_runner_id == "alex_runner"
    assert acc.tp_name == "Alex Runner"
    assert acc.tp_athlete_id == 202

    # 409 conflict when this athlete's profile belongs to another account
    app, store, _ = build_test_app()
    store.users[new_runner_id(2)] = {"firstname": "Alex", "lastname": "Runner", "email": "other@example.com"}
    headers = {"X-Goog-IAP-JWT-Assertion": "valid-jwt"}
    with TestClient(app) as client:
        resp = client.post("/api/trainingpeaks/connect", json={"cookie": "validcookie123"}, headers=headers)
        assert resp.status_code == 409


def test_new_runner_gets_opaque_id_and_same_name_runners_do_not_conflict():
    app, store, _ = build_test_app()
    store.users["alex_runner"] = {"firstname": "Alex", "lastname": "Runner", "email": "first.alex@example.com"}
    headers = {"X-Goog-IAP-JWT-Assertion": "valid-jwt"}
    with TestClient(app) as client:
        resp = client.post("/api/trainingpeaks/connect", json={"cookie": "validcookie123"}, headers=headers)
    assert resp.status_code == 200 and resp.json()["runner_id"] == new_runner_id(2)
    assert store.users[new_runner_id(2)]["runner_id"] == new_runner_id(2)
    assert store.users["alex_runner"]["email"] == "first.alex@example.com"  # untouched


def _account(**kw):
    from app.trainingpeaks import ValidatedTpAccount

    base = dict(cookie="c", firstname="Alex", lastname="Runner", runner_id=new_runner_id(2), tp_name="Alex Runner",
                tp_user_id=1, tp_athlete_id=2, legacy_runner_id="alex_runner")
    return ValidatedTpAccount(**{**base, **kw})


def test_resolve_connect_account_keeps_legacy_and_opaque_ids_and_rejects_other_athletes():
    acc = _account()
    assert resolve_connect_account(acc, None).runner_id == new_runner_id(2)  # brand new runner
    legacy = ("alex_runner", {"firstname": "Alex", "lastname": "Runner", "email": EMAIL})
    assert resolve_connect_account(acc, legacy).runner_id == "alex_runner"  # existing runner: no migration
    opaque = (new_runner_id(2), {"firstname": "Alex", "lastname": "Runner", "runner_id": new_runner_id(2)})
    assert resolve_connect_account(acc, opaque).runner_id == new_runner_id(2)
    with pytest.raises(ConnectConflictError):
        resolve_connect_account(acc, (new_runner_id(3), {"firstname": "Alex", "lastname": "Runner",
                                                         "runner_id": new_runner_id(3)}))
    with pytest.raises(ConnectConflictError):
        resolve_connect_account(acc, ("sam_other", {"firstname": "Sam", "lastname": "Other"}))
