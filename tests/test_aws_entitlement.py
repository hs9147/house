"""사람별 AWS(Bedrock) 자격 확인(services/awsentitle.py, docs/llm-per-user-sso.md P0) — AWS API는 대역으로 바꿔 끼운다.

지키는 것: 서명은 그대로(이 흐름은 판정만), 토큰은 남기지 않고 폐기, 장치 코드는 밖으로 안 나감, 사람 계정만."""
import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.db import SessionLocal
from app.main import create_app
from app.models import AwsEntitlement, LlmProvider, LlmProviderKind, UserAccount
from app.security import hash_password
from app.services import awsentitle, bedrock

ADMIN = {"x-api-key": "test-admin-key"}
API = "/paas/api/v1"

CONFIG = """[profile bedrock-dev]
sso_session = lge
sso_account_id = 111122223333
sso_role_name = BedrockUser
region = us-east-1

[profile bedrock-ops]
sso_session = lge
sso_account_id = 444455556666
sso_role_name = OpsRole
region = us-east-1

[profile static]
region = us-east-1

[sso-session lge]
sso_start_url = https://d-1.awsapps.com/start
sso_region = ap-northeast-2
"""


class AwsErr(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class FakeAws:
    """SSO OIDC·SSO·STS 대역 — 무엇이 불렸는지 기록한다."""

    def __init__(self):
        self.token_answers: list = [AwsErr("AuthorizationPendingException"), {"accessToken": "at-secret"}]
        self.roles = {"111122223333": ["BedrockUser", "ReadOnly"], "444455556666": ["ReadOnly"]}
        self.forbidden: set[str] = set()
        self.caller = "arn:aws:sts::111122223333:assumed-role/AWSReservedSSO_BedrockUser_x/alice@cho-fam.com"
        self.logouts: list[str] = []
        self.started = 0

    # sso-oidc
    def register_client(self, **kw):
        return {"clientId": "cid", "clientSecret": "csecret", "clientSecretExpiresAt": 9_999_999_999}

    def start_device_authorization(self, **kw):
        self.started += 1
        assert kw["startUrl"] == "https://d-1.awsapps.com/start"
        return {"deviceCode": "device-secret", "userCode": "ABCD-EFGH", "verificationUri": "https://d-1/device",
                "verificationUriComplete": "https://d-1/device?user_code=ABCD-EFGH", "expiresIn": 600, "interval": 5}

    def create_token(self, **kw):
        assert kw["deviceCode"] == "device-secret"
        answer = self.token_answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    # sso
    def get_paginator(self, name):
        fake = self

        class _P:
            def paginate(self, accessToken, accountId):
                if accountId in fake.forbidden:
                    raise AwsErr("ForbiddenException")
                yield {"roleList": [{"roleName": r} for r in fake.roles.get(accountId, [])]}

        return _P()

    def get_role_credentials(self, **kw):
        return {"roleCredentials": {"accessKeyId": "a", "secretAccessKey": "b", "sessionToken": "c"}}

    def logout(self, accessToken):
        self.logouts.append(accessToken)

    # sts
    def get_caller_identity(self):
        return {"Arn": self.caller}


@pytest.fixture
def aws(monkeypatch, fresh_settings, tmp_path):
    cfg = tmp_path / "config"
    cfg.write_text(CONFIG, encoding="utf-8")
    monkeypatch.setenv("AWS_CONFIG_FILE", str(cfg))
    get_settings.cache_clear()
    fake = FakeAws()
    monkeypatch.setattr(awsentitle, "_oidc", lambda region: fake)
    monkeypatch.setattr(awsentitle, "_sso", lambda region: fake)
    monkeypatch.setattr(awsentitle, "_sts", lambda region, creds: fake)
    monkeypatch.setattr(bedrock, "botocore_available", lambda: True)
    awsentitle._pending.clear()
    awsentitle._clients.clear()
    return fake


def _setup(with_provider=True) -> tuple[TestClient, dict]:
    c = TestClient(create_app())
    with SessionLocal() as db:
        if with_provider:
            for name, profile in (("bedrock-a", "bedrock-dev"), ("bedrock-b", "bedrock-ops"), ("bedrock-c", "bedrock-dev")):
                db.add(LlmProvider(name=name, kind=LlmProviderKind.aws, base_url="https://bedrock-runtime.us-east-1"
                                   ".amazonaws.com", model="m", aws_profile=profile))
        for email in ("alice@cho-fam.com", "bob@cho-fam.com"):
            db.add(UserAccount(email=email, name=email[:3], password_hash=hash_password("pw-12345"), is_approved=True))
        db.commit()
    r = c.post(f"{API}/auth/login", json={"email": "alice@cho-fam.com", "password": "pw-12345"})
    assert r.status_code == 200, r.text
    return c, {"x-api-key": r.json()["key"]}


def test_check_records_entitlement_per_profile_and_discards_the_token(aws):
    c, me = _setup()
    started = c.post(f"{API}/llm/aws/entitlement/start", headers=me).json()
    assert started["verification_url"].endswith("user_code=ABCD-EFGH")
    assert started["profiles"] == ["bedrock-dev", "bedrock-ops"]          # 같은 프로필은 한 번, SSO 아닌 것은 빠짐
    assert "device-secret" not in str(started)                              # 장치 코드는 밖으로 안 나간다
    # 진행 중이면 같은 것을 돌려준다(새로 시작하지 않는다)
    assert c.post(f"{API}/llm/aws/entitlement/start", headers=me).json() == started and aws.started == 1

    assert c.post(f"{API}/llm/aws/entitlement/poll", headers=me).json() == {"state": "pending"}
    done = c.post(f"{API}/llm/aws/entitlement/poll", headers=me).json()
    assert done["state"] == "done"
    got = {r["profile"]: r for r in done["results"]}
    assert got["bedrock-dev"]["status"] == "entitled" and got["bedrock-dev"]["aws_user"] == "alice@cho-fam.com"
    assert got["bedrock-ops"]["status"] == "not_entitled" and "ReadOnly" in got["bedrock-ops"]["detail"]
    assert aws.logouts == ["at-secret"]                                    # 토큰은 바로 폐기

    with SessionLocal() as db:
        rows = db.query(AwsEntitlement).all()
    assert {(r.email, r.profile, r.status) for r in rows} == {
        ("alice@cho-fam.com", "bedrock-dev", "entitled"), ("alice@cho-fam.com", "bedrock-ops", "not_entitled")}
    assert "at-secret" not in str([vars(r) for r in rows])                 # 결과만 — 토큰은 남지 않는다

    mine = c.get(f"{API}/llm/aws/entitlement", headers=me).json()
    assert mine["pending"] is None and len(mine["results"]) == 2

    overview = c.get(f"{API}/llm/aws/entitlements", headers=ADMIN).json()
    assert overview["counts"]["bedrock-dev"] == {"entitled": 1, "not_entitled": 0, "error": 0, "unchecked": 1}
    bob = next(u for u in overview["users"] if u["email"] == "bob@cho-fam.com")
    assert bob["status"]["bedrock-dev"] is None                            # 미확인
    assert c.get(f"{API}/llm/aws/entitlements", headers=me).status_code == 403   # 현황은 관리자만


def test_checking_with_someone_elses_aws_is_flagged(aws):
    aws.caller = "arn:aws:sts::111122223333:assumed-role/AWSReservedSSO_BedrockUser_x/carol"
    aws.token_answers = [{"accessToken": "at"}]
    c, me = _setup()
    c.post(f"{API}/llm/aws/entitlement/start", headers=me)
    c.post(f"{API}/llm/aws/entitlement/poll", headers=me)
    alice = next(u for u in c.get(f"{API}/llm/aws/entitlements", headers=ADMIN).json()["users"]
                 if u["email"] == "alice@cho-fam.com")
    assert alice["mismatch"] is True


@pytest.mark.parametrize("code,state", [("AccessDeniedException", "denied"), ("ExpiredTokenException", "expired")])
def test_denied_or_expired_ends_without_a_result(aws, code, state):
    aws.token_answers = [AwsErr(code)]
    c, me = _setup()
    c.post(f"{API}/llm/aws/entitlement/start", headers=me)
    assert c.post(f"{API}/llm/aws/entitlement/poll", headers=me).json()["state"] == state
    assert c.post(f"{API}/llm/aws/entitlement/poll", headers=me).json() == {"state": "none"}
    with SessionLocal() as db:
        assert db.query(AwsEntitlement).count() == 0


def test_no_access_to_the_account_counts_as_not_entitled(aws):
    aws.forbidden = {"111122223333"}
    aws.token_answers = [{"accessToken": "at"}]
    c, me = _setup()
    c.post(f"{API}/llm/aws/entitlement/start", headers=me)
    got = {r["profile"]: r for r in c.post(f"{API}/llm/aws/entitlement/poll", headers=me).json()["results"]}
    assert got["bedrock-dev"]["status"] == "not_entitled" and "접근할 수 없습니다" in got["bedrock-dev"]["detail"]


def test_nothing_to_check_without_an_sso_bedrock_provider(aws):
    c, me = _setup(with_provider=False)
    r = c.post(f"{API}/llm/aws/entitlement/start", headers=me)
    assert r.status_code == 409 and "프로필이 없습니다" in r.json()["detail"]


def test_app_keys_cannot_check(aws):
    c, _ = _setup()
    key = c.post(f"{API}/keys", json={"name": "app-demo"}, headers=ADMIN).json()["key"]
    assert c.post(f"{API}/llm/aws/entitlement/start", headers={"x-api-key": key}).status_code == 403
