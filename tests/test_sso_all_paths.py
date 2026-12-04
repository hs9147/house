"""SSO(Bedrock) 만료를 콘솔 밖의 모든 호출 경로에서도 — 앱 게이트웨이(/proxy/llm·/a2a)·MCP 도구·대기 중 승인 목록.

배포 앱(negowith 등)은 게이트웨이에서 502 「LLM proxy call failed」만 받아, 사용자는 기다리는 것 말고 할 일이 없었다.
이제 503 + 승인 정보(문장에도 주소)를 돌려주고, MCP 도구는 500 대신 승인 주소를 결과로, 콘솔은 어디서 시작됐든 대기 중인
승인을 띄운다."""
import json

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.services import bedrock, mcp_server

ADMIN = {"x-api-key": "test-admin-key"}
API = "/paas/api/v1"
URL = "https://d-1.awsapps.com/start/#/device?user_code=AAAA-BBBB"


@pytest.fixture
def started(monkeypatch):
    calls: list[str] = []

    def start(profile, log_dir):
        calls.append(profile)
        return {"profile": profile, "code_autofilled": True, "user_code": "AAAA-BBBB",
                "verification_url": URL, "log_path": "C:/srv/logs/x.log", "log_tail": "server log"}

    monkeypatch.setattr(bedrock, "start_sso_login", start)
    return calls


def _expire(*_args, **_kwargs):
    raise bedrock.SsoExpired("bedrock-dev")


def _provider_id() -> int:
    from app.db import SessionLocal
    from app.models import LlmProvider, LlmProviderKind

    with SessionLocal() as db:
        row = LlmProvider(name="bedrock-x", kind=LlmProviderKind.aws, base_url="https://bedrock-runtime.us-east-1.amazonaws.com",
                          model="m", aws_profile="bedrock-dev")
        db.add(row)
        db.commit()
        return row.id


def test_gateway_llm_returns_503_with_the_approval(monkeypatch, started):
    from app.api import proxy_gateway

    monkeypatch.setattr(proxy_gateway.llm_service, "chat_completion", _expire)
    c = TestClient(create_app())
    r = c.post(f"{API}/proxy/llm", params={"provider_id": _provider_id()}, headers=ADMIN,
               json={"messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 503
    body = r.json()
    assert body["error"] == "sso_expired"
    assert body["sso_login"]["verification_url"] == URL
    assert set(body["sso_login"]) == set(bedrock.LOGIN_FIELDS)    # 서버 로그 경로·꼬리는 밖으로 안 나간다
    assert URL in body["detail"]                                   # 앱이 문구만 보여 줘도 주소가 보인다
    assert r.headers["retry-after"] == "60"
    assert json.loads(r.headers["x-paas-sso-login"])["verification_url"] == URL
    assert started  # 로그인을 시작했다(같은 요청 안에서는 진행 중인 것을 다시 쓴다)


def test_a2a_task_returns_503_with_the_approval(monkeypatch, started):
    from app.api import a2a_gateway
    from app.db import SessionLocal
    from app.models import Module, ModuleType

    with SessionLocal() as db:
        db.add(Module(name="agent-x", type=ModuleType.external_api, config={"url": "https://agent.example"}))
        db.commit()
    monkeypatch.setattr(a2a_gateway.a2a_service, "execute_task", _expire)
    r = TestClient(create_app()).post(f"{API}/a2a/agents/agent-x/task", headers=ADMIN, json={"input": {}})
    assert r.status_code == 503
    assert r.json()["error"] == "sso_expired" and URL in r.json()["detail"]


def test_mcp_tool_gives_the_approval_instead_of_500(started):
    out = mcp_server.dispatch({"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                               "params": {"name": "t", "arguments": {}}},
                              server_name="x", tools=[{"name": "t"}], call=_expire)
    result = out["result"]
    assert result["isError"] is True
    assert URL in result["content"][0]["text"] and "bedrock-dev" in result["content"][0]["text"]


def test_text_without_a_login_points_at_the_admin():
    text = bedrock.expired_text("bedrock-dev", None)
    assert "aws sso login --profile bedrock-dev" in text


class _Proc:
    def __init__(self, alive: bool):
        self.alive = alive

    def poll(self):
        return None if self.alive else 0


def test_pending_lists_only_running_logins(monkeypatch):
    import time

    result = {"profile": "bedrock-dev", "verification_url": URL, "code_autofilled": True, "user_code": "AAAA-BBBB",
              "log_path": "C:/srv/logs/x.log", "log_tail": "secret-ish"}
    monkeypatch.setattr(bedrock, "_logins", {
        "a": (_Proc(True), time.monotonic(), result),
        "b": (_Proc(False), time.monotonic(), {**result, "verification_url": "https://done"}),      # 승인 끝남
        "c": (_Proc(True), time.monotonic() - 10_000, {**result, "verification_url": "https://old"}),  # 주소 만료
    })
    r = TestClient(create_app()).get(f"{API}/llm/aws/login/pending", headers=ADMIN)
    assert r.status_code == 200
    assert r.json()["pending"] == [{k: result[k] for k in bedrock.LOGIN_FIELDS}]
