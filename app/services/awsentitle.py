"""AWS(Bedrock) 자격 확인 — 사람마다 그 사람의 SSO로 「이 프로필의 권한 세트를 받았는가」를 묻는다(docs/llm-per-user-sso.md P0).

왜: Bedrock은 지금 승인자 한 사람의 SSO 세션으로 모두의 호출을 서명한다. 사용자별 서명(P2)으로 옮기려면 먼저 누가
자격이 있는지 알아야 한다 — 켜는 날 자격 없는 사람의 LLM 기능이 멈추기 때문이다. **서명은 바꾸지 않는다.**

흐름(SSO OIDC 디바이스 인가 — `aws sso login --use-device-code`와 같은 길을 API로 직접):
  1. RegisterClient(공개 클라이언트, 리전마다 하나 — 캐시)
  2. StartDeviceAuthorization(startUrl) → 승인 주소를 **그 사람의 브라우저**에 연다
  3. CreateToken(device_code)를 폴링 → 액세스 토큰
  4. ListAccountRoles(계정) → 프로필의 역할(sso_role_name)이 있는가
  5. 있으면 GetRoleCredentials → STS GetCallerIdentity로 **AWS 쪽 사용자 이름**도 남긴다(플랫폼 계정과 다른 AWS
     계정으로 확인했는지 가리려고)
  6. Logout — 토큰은 **저장하지 않고** 바로 폐기한다(결과만 남긴다)

CLI(`aws sso login`)를 쓰지 않는 까닭: CLI는 실행한 OS 계정의 홈에 토큰 캐시를 쓴다 — 서비스 계정 하나로 도는 서버에서
사람별로 나눌 수 없고, 서버 토큰(승인자 것)을 덮어쓸 수 있다.
"""
from __future__ import annotations

import configparser
import threading
import time
from dataclasses import dataclass
from datetime import timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import AwsEntitlement, LlmProvider, UserAccount, utcnow
from . import bedrock

DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
CLIENT_NAME = "gpaas-entitlement-check"
# 계정에 접근할 수 없을 때 SSO API가 주는 오류 — 「자격 없음」으로 본다(그 밖의 오류는 「확인 실패」).
_NO_ACCESS = {"ForbiddenException", "UnauthorizedException", "ResourceNotFoundException"}


class EntitlementError(RuntimeError):
    """확인을 시작할 수 없다 — 화면에 그대로 보인다."""


@dataclass(frozen=True)
class Target:
    profile: str
    start_url: str
    sso_region: str
    account_id: str
    role_name: str


# --- 무엇을 확인하나 -----------------------------------------------------------------

def _parser() -> configparser.ConfigParser:
    parser = configparser.ConfigParser()
    try:
        parser.read([bedrock.config_path()], encoding="utf-8")
    except (OSError, configparser.Error):
        pass
    return parser


def profile_target(profile: str, parser: configparser.ConfigParser | None = None) -> Target | None:
    """프로필 → 확인 대상. sso_session(신규)이면 그 세션 절에서 시작 주소·리전을 읽는다. SSO 프로필이 아니면 None."""
    parser = parser or _parser()
    section = "default" if profile == "default" else f"profile {profile}"
    if not parser.has_section(section):
        return None
    values = parser[section]
    start_url, region = values.get("sso_start_url", ""), values.get("sso_region", "")
    session = values.get("sso_session", "")
    if session and parser.has_section(f"sso-session {session}"):
        sess = parser[f"sso-session {session}"]
        start_url = sess.get("sso_start_url", start_url)
        region = sess.get("sso_region", region)
    account, role = values.get("sso_account_id", ""), values.get("sso_role_name", "")
    if not (start_url and region and account and role):
        return None
    return Target(profile, start_url, region, account, role)


def targets(db: Session) -> list[Target]:
    """Bedrock 프로바이더가 쓰는 프로필마다 하나 — 같은 프로필을 여러 프로바이더가 써도 한 번."""
    profiles = sorted({p.aws_profile for p in db.execute(select(LlmProvider)).scalars()
                       if p.aws_profile and (getattr(p.kind, "value", p.kind) == "aws")})
    parser = _parser()
    return [t for t in (profile_target(name, parser) for name in profiles) if t is not None]


# --- AWS 클라이언트(시험에서 바꿔 끼운다) ----------------------------------------------------

def _client(service: str, region: str, **creds):
    import botocore.session  # noqa: PLC0415 — 선택 의존성(bedrock.botocore_available)

    return botocore.session.Session().create_client(service, region_name=region, **creds)


def _oidc(region: str):
    return _client("sso-oidc", region)


def _sso(region: str):
    return _client("sso", region)


def _sts(region: str, creds: dict):
    return _client("sts", region, aws_access_key_id=creds["accessKeyId"],
                   aws_secret_access_key=creds["secretAccessKey"], aws_session_token=creds["sessionToken"])


def _code(e: Exception) -> str:
    return (getattr(e, "response", None) or {}).get("Error", {}).get("Code", "") or type(e).__name__


# --- 확인 흐름 --------------------------------------------------------------------------

_lock = threading.Lock()
_clients: dict[str, tuple[str, str, float]] = {}   # 리전 → (client id, secret, 만료)
_pending: dict[str, dict] = {}                     # 이메일 → 진행 중인 디바이스 인가(장치 코드는 밖으로 안 나간다)


def _registered(region: str) -> tuple[str, str]:
    cached = _clients.get(region)
    if cached and cached[2] - 3600 > time.time():
        return cached[0], cached[1]
    out = _oidc(region).register_client(clientName=CLIENT_NAME, clientType="public", scopes=["sso:account:access"])
    _clients[region] = (out["clientId"], out["clientSecret"],
                        float(out.get("clientSecretExpiresAt") or time.time() + 86400))
    return out["clientId"], out["clientSecret"]


def start(db: Session, email: str) -> dict:
    """그 사람의 디바이스 인가를 시작한다 — 진행 중이면 그것을 돌려준다. 돌려주는 값에 비밀은 없다(승인 주소·코드)."""
    if not bedrock.botocore_available():
        raise EntitlementError("서버에 botocore가 없어 AWS 자격을 확인할 수 없습니다(pip install botocore).")
    found = targets(db)
    if not found:
        raise EntitlementError("확인할 AWS(Bedrock) 프로필이 없습니다 — LLM 관리에 SSO 프로필을 쓰는 Bedrock 프로바이더가 "
                               "있어야 하고, 그 프로필에 sso_account_id·sso_role_name이 있어야 합니다.")
    first = found[0]
    group = [t for t in found if (t.start_url, t.sso_region) == (first.start_url, first.sso_region)]
    with _lock:
        running = _pending.get(email)
        if running and running["expires"] > time.time() + 30:
            return running["public"]
    client_id, secret = _registered(first.sso_region)
    out = _oidc(first.sso_region).start_device_authorization(
        clientId=client_id, clientSecret=secret, startUrl=first.start_url)
    public = {
        "verification_url": out.get("verificationUriComplete") or out["verificationUri"],
        "user_code": out["userCode"], "expires_in": int(out["expiresIn"]),
        "interval": int(out.get("interval") or 5), "profiles": [t.profile for t in group],
    }
    with _lock:
        _pending[email] = {"device_code": out["deviceCode"], "region": first.sso_region,
                           "client": (client_id, secret), "targets": group,
                           "expires": time.time() + int(out["expiresIn"]), "public": public}
    return public


def poll(db: Session, email: str) -> dict:
    """승인이 끝났는지 — 끝났으면 확인하고 결과를 저장한다. state: none|pending|expired|denied|done."""
    with _lock:
        running = _pending.get(email)
    if running is None:
        return {"state": "none"}
    if running["expires"] < time.time():
        _pending.pop(email, None)
        return {"state": "expired"}
    client_id, secret = running["client"]
    oidc = _oidc(running["region"])
    try:
        token = oidc.create_token(clientId=client_id, clientSecret=secret, grantType=DEVICE_GRANT,
                                  deviceCode=running["device_code"])
    except Exception as e:  # noqa: BLE001 — 아래에서 종류를 가른다
        code = _code(e)
        if code in ("AuthorizationPendingException", "SlowDownException"):
            return {"state": "pending"}
        _pending.pop(email, None)
        if code == "ExpiredTokenException":
            return {"state": "expired"}
        if code == "AccessDeniedException":
            return {"state": "denied"}
        return {"state": "error", "detail": f"{code}: {e}"[:300]}
    _pending.pop(email, None)

    access = token["accessToken"]
    sso = _sso(running["region"])
    try:
        results = [_check(sso, access, t) for t in running["targets"]]
    finally:
        try:
            sso.logout(accessToken=access)   # 결과만 남기고 토큰은 바로 폐기
        except Exception:  # noqa: BLE001
            pass
    _save(db, email, results)
    return {"state": "done", "results": results}


def _check(sso, access: str, t: Target) -> dict:
    row = {"profile": t.profile, "account_id": t.account_id, "role_name": t.role_name,
           "status": "error", "aws_user": "", "detail": ""}
    try:
        names: set[str] = set()
        for page in sso.get_paginator("list_account_roles").paginate(accessToken=access, accountId=t.account_id):
            names.update(r["roleName"] for r in page.get("roleList", []))
    except Exception as e:  # noqa: BLE001
        code = _code(e)
        row["status"] = "not_entitled" if code in _NO_ACCESS else "error"
        row["detail"] = (f"계정 {t.account_id}에 접근할 수 없습니다" if code in _NO_ACCESS else f"{code}: {e}")[:500]
        return row
    if t.role_name not in names:
        row["status"] = "not_entitled"
        row["detail"] = f"계정 {t.account_id}에서 받은 역할: {', '.join(sorted(names)) or '없음'}"[:500]
        return row
    row["status"] = "entitled"
    try:   # AWS 쪽 사용자 이름 — 플랫폼 계정과 다른 사람의 AWS로 확인했는지 가린다
        creds = sso.get_role_credentials(roleName=t.role_name, accountId=t.account_id,
                                         accessToken=access)["roleCredentials"]
        arn = _sts(t.sso_region, creds).get_caller_identity()["Arn"]
        row["aws_user"] = arn.rsplit("/", 1)[-1][:255]
    except Exception as e:  # noqa: BLE001 — 이름을 못 읽어도 자격 판정은 그대로
        row["detail"] = f"AWS 사용자 이름을 읽지 못했습니다({_code(e)})"
    return row


def _save(db: Session, email: str, results: list[dict]) -> None:
    from .. import audit  # noqa: PLC0415

    for r in results:
        row = db.execute(select(AwsEntitlement).where(
            AwsEntitlement.email == email, AwsEntitlement.profile == r["profile"])).scalar_one_or_none()
        if row is None:
            row = AwsEntitlement(email=email, profile=r["profile"])
            db.add(row)
        row.account_id, row.role_name = r["account_id"], r["role_name"]
        row.status, row.aws_user, row.detail = r["status"], r["aws_user"], r["detail"]
        row.checked_at = utcnow()
    db.commit()
    audit.record(db, email, "aws.entitlement.check", ",".join(r["profile"] for r in results),
                 {r["profile"]: r["status"] for r in results})


# --- 보기 ---------------------------------------------------------------------------------

def _iso(dt) -> str | None:
    if dt is None:
        return None
    return (dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt).isoformat()


def _out(row: AwsEntitlement) -> dict:
    return {"profile": row.profile, "account_id": row.account_id, "role_name": row.role_name, "status": row.status,
            "aws_user": row.aws_user, "detail": row.detail, "checked_at": _iso(row.checked_at)}


def mismatch(email: str, aws_user: str) -> bool:
    """AWS 쪽 이름이 플랫폼 계정과 다른가 — 이메일 전체나 @ 앞부분과 같으면 같은 사람으로 본다."""
    if not aws_user:
        return False
    who = aws_user.lower()
    return who not in (email.lower(), email.split("@")[0].lower())


def mine(db: Session, email: str) -> dict:
    rows = db.execute(select(AwsEntitlement).where(AwsEntitlement.email == email)).scalars()
    with _lock:
        running = _pending.get(email)
    return {"profiles": [t.profile for t in targets(db)], "results": [_out(r) for r in rows],
            "pending": running["public"] if running and running["expires"] > time.time() else None}


def overview(db: Session) -> dict:
    """사람·부서별 현황 — 승인된 계정 전부(확인하지 않은 사람도 「미확인」으로)."""
    profiles = [t.profile for t in targets(db)]
    by_key = {(r.email, r.profile): r for r in db.execute(select(AwsEntitlement)).scalars()}
    users = db.execute(select(UserAccount).where(UserAccount.is_approved.is_(True))
                       .order_by(UserAccount.email)).scalars().all()
    counts = {p: {"entitled": 0, "not_entitled": 0, "error": 0, "unchecked": 0} for p in profiles}
    out_users = []
    for u in users:
        status = {}
        for p in profiles:
            row = by_key.get((u.email, p))
            status[p] = _out(row) if row else None
            counts[p][row.status if row else "unchecked"] += 1
        out_users.append({
            "email": u.email, "name": u.name, "org": u.organization.name if u.organization else "",
            "status": status,
            "mismatch": any(s and mismatch(u.email, s["aws_user"]) for s in status.values()),
        })
    return {"profiles": profiles, "counts": counts, "users": out_users}
