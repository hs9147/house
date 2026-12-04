"""LLM 호출별 요청자(llm_calls.actor) — docs/llm-per-user-sso.md P1.

Bedrock은 승인자 한 사람의 자격증명으로 서명해 CloudTrail로는 사람을 나눌 수 없다. 플랫폼이 호출마다 누가 냈는지
(사람 이메일·앱 키·작업을 맡긴 사람)를 남기고, Bedrock에는 requestMetadata로 같은 값을 싣는다."""
import json

import pytest
from fastapi.testclient import TestClient

from app.db import SessionLocal
from app.main import create_app
from app.models import LlmCallDetail, LlmCallLog, LlmProvider, LlmProviderKind
from app.services import bedrock, jobs, telemetry
from app.services import llm as llm_service

ADMIN = {"x-api-key": "test-admin-key"}
API = "/paas/api/v1"


@pytest.fixture
def clean_calls():
    create_app()
    with SessionLocal() as db:
        db.query(LlmCallDetail).delete()
        db.query(LlmCallLog).delete()
        db.commit()
    yield
    with SessionLocal() as db:
        db.query(LlmCallDetail).delete()
        db.query(LlmCallLog).delete()
        db.commit()


@pytest.fixture
def fake_llm(monkeypatch):
    monkeypatch.setattr(llm_service, "_post_chat", lambda url, headers, payload: {
        "choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": 3, "completion_tokens": 2}})


def _rows() -> list[LlmCallLog]:
    with SessionLocal() as db:
        return db.query(LlmCallLog).order_by(LlmCallLog.id).all()


def _provider_id() -> int:
    with SessionLocal() as db:
        row = LlmProvider(name="actor-p", kind=LlmProviderKind.openai, base_url="https://api.example.com", model="m")
        db.add(row)
        db.commit()
        return row.id


def test_gateway_call_is_recorded_with_the_calling_key(clean_calls, fake_llm):
    c = TestClient(create_app())
    key = c.post(f"{API}/keys", json={"name": "app-demo"}, headers=ADMIN).json()["key"]
    r = c.post(f"{API}/proxy/llm", params={"provider_id": _provider_id()}, headers={"x-api-key": key},
               json={"messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200, r.text
    assert _rows()[-1].actor == "app-demo"


def test_outside_a_request_there_is_no_actor(clean_calls):
    with telemetry.llm_call("p", "m", "chat.completions"):
        pass
    assert _rows()[-1].actor == ""


def test_job_keeps_the_person_who_started_it(clean_calls):
    """작업은 요청이 끝난 뒤 다른 스레드에서 돈다 — 맡길 때의 주체를 이어받아야 「누가 시작했는지」가 남는다."""
    def work():
        with telemetry.llm_call("p", "m", "chat.completions"):
            pass

    token = telemetry._actor_box.set({"actor": "alice@cho-fam.com"})   # 요청 안(미들웨어가 연 그릇)
    try:
        jobs.submit(work).result(timeout=30)
    finally:
        telemetry._actor_box.reset(token)
    row = _rows()[-1]
    assert row.actor == "alice@cho-fam.com" and row.feature.endswith("work")


def test_bedrock_body_carries_request_metadata_within_aws_rules():
    token = telemetry._actor_box.set({"actor": "alice@cho-fam.com"})
    try:
        with telemetry.feature("의미분석.run_job"):
            body = json.loads(bedrock._body([{"role": "user", "content": "hi"}], None, False))
    finally:
        telemetry._actor_box.reset(token)
    meta = body["requestMetadata"]
    assert meta["paas_user"] == "alice@cho-fam.com"
    assert meta["paas_feature"] == ".run_job"          # 한글은 AWS 허용 글자가 아니라 지운다
    assert all(len(k) <= 256 and len(v) <= 256 for k, v in meta.items()) and len(meta) <= 16


def test_bedrock_body_has_no_metadata_when_nothing_is_known():
    body = json.loads(bedrock._body([{"role": "user", "content": "hi"}], None, False))
    assert "requestMetadata" not in body


def test_summary_breaks_calls_down_by_actor(clean_calls):
    for who in ("alice@cho-fam.com", "alice@cho-fam.com", "app-negowith", ""):
        token = telemetry._actor_box.set({"actor": who})
        try:
            with telemetry.llm_call("p", "m", "chat.completions"):
                pass
        finally:
            telemetry._actor_box.reset(token)
    summary = TestClient(create_app()).get(f"{API}/telemetry/llm", headers=ADMIN).json()
    by_actor = {b["key"]: b["calls"] for b in summary["by_actor"]}
    assert by_actor["alice@cho-fam.com"] == 2 and by_actor["app-negowith"] == 1
    assert any(k.startswith("(사람 없음") for k in by_actor)
