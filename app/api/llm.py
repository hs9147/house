"""LLM 프로바이더 · 읽기 전용 코드 열람 · 코드 리뷰.

플랫폼 안에서 diff를 만들어 승인·커밋하던 '에이전트 빌더'는 제거됐다 — 구현은 외부
개발도구가 맡고(에이전트 기획 → 작업 지시 → MCP), 플랫폼은 제약·검증·모니터링만 한다.
"""
import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import audit
from ..config import get_settings
from ..db import get_db
from ..models import (
    ApiKey,
    LlmProvider,
    LlmProviderKind,
    Organization,
    Project,
    UserAccount,
)
from ..schemas import (
    LlmProviderCreate,
    LlmProviderOut,
    LlmProviderUpdate,
    ReviewRequest,
)
from ..security import encrypt_value, require_admin, require_agent_key, require_api_key, viewer_org_ids
from ..services import codemap as codemap_service
from ..services import bedrock
from ..services import llm as llm_service
from ..services import workspace
from ..services.build import BuildError, checkout

router = APIRouter(tags=["llm"])


def _provider_out(p: LlmProvider) -> LlmProviderOut:
    kind_val = p.kind.value if hasattr(p.kind, 'value') else str(p.kind)
    if kind_val == "external":
        kind_val = "openai"
    return LlmProviderOut(
        id=p.id, name=p.name, kind=kind_val, base_url=p.base_url,
        model=p.model, has_api_key=bool(p.api_key_encrypted),
        aws_profile=p.aws_profile,
        organization_id=p.organization_id,
        org_name=p.organization.name if p.organization_id and p.organization else None,
        is_default=bool(p.is_default),
    )


def provider_error(db: Session, actor: str, e: Exception, message: str = "") -> HTTPException:
    """LLM 호출 실패를 502로 올린다. **SSO 만료면 그 자리에서 서버 로그인을 시작한다.**

    만료는 사람이 브라우저에서 '허용'을 눌러야만 풀린다(start_sso_login). 그 앞 단계 —
    관리자 화면으로 가서 프로필을 고르고 로그인 버튼을 누르는 일 — 은 사람이 할 필요가
    없다: 실패한 요청을 낸 사람의 화면에 승인 주소를 바로 띄우고(콘솔 SsoLoginNotice),
    승인이 끝났는지도 그 브라우저가 확인한다(/llm/aws/login/status).
    승인한 사람의 SSO 계정으로 서버 토큰이 발급된다 — 그 프로필의 역할이 없는 사람은
    승인해도 토큰을 받지 못한다(AWS가 거른다).
    """
    message = message or str(e)
    if not isinstance(e, bedrock.SsoExpired):
        return HTTPException(status_code=502, detail=message)
    bedrock.expired_handled()   # 이 응답이 승인 주소를 싣는다 — 미들웨어가 머리글로 또 알리지 않게
    try:
        login = bedrock.start_sso_login(e.profile, get_settings().resolved_repo_root / "logs")
    except bedrock.BedrockError as failed:
        return HTTPException(status_code=502, detail=f"{message} (자동 로그인 시작 실패: {failed})")
    audit.record(db, actor, "aws.sso.login.auto", e.profile,
                 {"url_found": bool(login["verification_url"])})
    if not login["verification_url"]:
        return HTTPException(status_code=502, detail=f"{message} (자동 로그인 주소를 읽지 못했습니다)")
    return HTTPException(status_code=502, detail={
        "message": message,
        "sso_login": {k: login[k] for k in ("profile", "verification_url", "code_autofilled", "user_code")},
    })


SSO_LOGIN_HEADER = "x-paas-sso-login"
SSO_RETRY_AFTER_SECONDS = 60


def gateway_sso_response(db: Session, actor: str, e: "bedrock.SsoExpired", route: str) -> JSONResponse:
    """앱·에이전트가 부르는 게이트웨이(/proxy/llm·/a2a)에서 SSO가 만료됐을 때의 응답 — **503 + 승인 정보**.

    콘솔의 provider_error와 같은 로그인을 시작하되, 응답 모양은 앱이 읽기 쉽게 정한다:
      - detail: 승인 주소가 든 문장 — 앱이 오류 문구만 그대로 보여 줘도 사람이 무엇을 할지 안다
      - error: "sso_expired", sso_login: {profile, verification_url, user_code, code_autofilled} — 앱이 자기 화면에 띄울 때
      - Retry-After — 승인하면 다시 된다(앱의 재시도가 승인 뒤에 성공하게). 503이라 일시 오류로 재시도하는 앱도 있다
    머리글(x-paas-sso-login)은 미들웨어가 싣는다. 승인한 사람의 AWS 계정으로 서버 토큰이 발급된다."""
    login = bedrock.login_for_expired(e.profile)
    audit.record(db, actor, "aws.sso.login.auto", e.profile, {"url_found": bool(login), "route": route})
    return JSONResponse(status_code=503, headers={"Retry-After": str(SSO_RETRY_AFTER_SECONDS)}, content={
        "detail": bedrock.expired_text(e.profile, login),
        "error": "sso_expired",
        "sso_login": login,
        "retry_after": SSO_RETRY_AFTER_SECONDS,
    })


class SsoWatchMiddleware:
    """요청 중에 SSO 만료가 났으면(호출부가 실패를 삼켰어도) 응답을 보낼 때 서버 로그인을 시작하고 승인 정보를
    머리글(x-paas-sso-login)에 싣는다 — 콘솔은 모든 응답에서 이 머리글을 보고 provider_error와 같은 승인 창을 연다.

    provider_error를 부르는 입구는 7곳뿐이었고, LLM을 부르는 나머지(기동 스크립트 작성·배포 원인 분석·에이전트
    검토·배포 점검 조언·기획 조언·작업 지시 생성·정보 업데이트 분석 …)는 만료를 「LLM 호출 실패」 문구로만
    돌려주거나 삼켜, 로그인이 필요하다는 사실이 묻혔다. 입구마다 고치면 새 입구가 또 빠진다 — 여기서 한 번에 잡는다.

    **모든 경로에서 잡는다** — MCP·앱 게이트웨이(/proxy·/a2a)·웹훅도. 예전에는 「브라우저가 없어 승인할 사람이 없다」며
    건너뛰었는데, 그러면 배포 앱(negowith 등)의 화면에는 502 「LLM proxy call failed」만 남고 아무도 로그인을 시작하지
    않았다. 이제 로그인을 시작해 두고(진행 중이면 그것을 쓴다) 머리글도 싣는다 — 앱은 이 머리글이나 본문의
    sso_login(api/proxy_gateway)을 자기 화면에 띄울 수 있고, 띄우지 않아도 콘솔이 대기 중인 승인으로 보여 준다
    (/llm/aws/login/pending). 순수 ASGI(RouteTagMiddleware와 같다)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = str(scope.get("path") or "")
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        import anyio  # noqa: PLC0415

        seen, token = bedrock.watch_expired()

        async def send_with_login(message):
            if message["type"] == "http.response.start" and seen:
                login = await anyio.to_thread.run_sync(_watch_login, seen[0], path)
                if login:
                    message = {**message, "headers": [
                        *message.get("headers", []),
                        (SSO_LOGIN_HEADER.encode(), json.dumps(login).encode("ascii"))]}
            await send(message)

        try:
            await self.app(scope, receive, send_with_login)
        finally:
            bedrock.unwatch_expired(token)


def _watch_login(profile: str, path: str) -> dict | None:
    """만료를 삼킨 요청 — 로그인을 시작해(대기 중인 것이 있으면 그것을) 승인 정보를 돌려준다. 실패하면 None."""
    from ..db import SessionLocal  # noqa: PLC0415

    try:
        login = bedrock.start_sso_login(profile, get_settings().resolved_repo_root / "logs")
    except bedrock.BedrockError:
        return None
    if not login["verification_url"]:
        return None
    try:
        with SessionLocal() as db:
            audit.record(db, "sso-watch", "aws.sso.login.auto", profile, {"url_found": True, "route": path[:120]})
    except Exception:  # noqa: BLE001 — 기록 실패가 승인 안내를 막지 않는다
        pass
    return {k: login[k] for k in ("profile", "verification_url", "code_autofilled", "user_code")}


@router.post("/llm/providers", response_model=LlmProviderOut, status_code=201)
def create_provider(
    body: LlmProviderCreate,
    db: Session = Depends(get_db),
    admin: ApiKey = Depends(require_admin),
):
    if db.execute(select(LlmProvider).where(LlmProvider.name == body.name)).scalar_one_or_none():
        raise HTTPException(status_code=409, detail="provider name already exists")
    if body.organization_id is not None and db.get(Organization, body.organization_id) is None:
        raise HTTPException(status_code=404, detail="organization not found")
    base_url = body.base_url
    if not base_url and body.aws_profile:
        # 비워 온 것은 "프로필이 정하게 해 달라"는 뜻이다. 호출할 때마다 다시 유추하지 않고
        # 등록 시점에 확정해 기록한다 — 목록에 실제 주소가 보이고, 리전이 어디로 정해졌는지
        # 사람이 확인할 수 있다(호출 때만 정하면 어디로 나가는지 화면에 없다).
        base_url = bedrock.runtime_url(bedrock.region_from_url("", body.aws_profile))
    row = LlmProvider(
        name=body.name,
        kind=LlmProviderKind(body.kind),
        base_url=base_url,
        api_key_encrypted=encrypt_value(body.api_key) if body.api_key else None,
        aws_profile=body.aws_profile or None,
        model=body.model,
        organization_id=body.organization_id,
    )
    db.add(row)
    db.commit()
    audit.record(db, admin.name, "llm.provider.create", body.name, {"kind": body.kind})
    return _provider_out(row)


@router.put("/llm/providers/{provider_id}", response_model=LlmProviderOut)
def update_provider(
    provider_id: int,
    body: LlmProviderUpdate,
    db: Session = Depends(get_db),
    admin: ApiKey = Depends(require_admin),
):
    """프로바이더를 고친다 — 등록과 같은 규칙. 키는 비워 두면 그대로, clear_api_key면 지운다. 기본값 여부는
    그대로다(기본값은 따로 정한다). 감사에는 바뀐 항목의 **이름만** 남긴다(키·주소 값은 남기지 않는다)."""
    row = db.get(LlmProvider, provider_id)
    if row is None:
        raise HTTPException(status_code=404, detail="provider not found")
    if body.name != row.name and db.execute(
            select(LlmProvider).where(LlmProvider.name == body.name)).scalar_one_or_none():
        raise HTTPException(status_code=409, detail="provider name already exists")
    if body.organization_id is not None and db.get(Organization, body.organization_id) is None:
        raise HTTPException(status_code=404, detail="organization not found")
    base_url = body.base_url
    if not base_url and body.aws_profile:
        # 등록과 같다 — 비워 온 것은 프로필의 리전으로 정하라는 뜻이고, 그 주소를 지금 확정해 남긴다.
        base_url = bedrock.runtime_url(bedrock.region_from_url("", body.aws_profile))
    before = {"name": row.name, "kind": row.kind.value if hasattr(row.kind, "value") else str(row.kind),
              "base_url": row.base_url, "model": row.model, "aws_profile": row.aws_profile,
              "organization_id": row.organization_id}
    row.name = body.name
    row.kind = LlmProviderKind(body.kind)
    row.base_url = base_url
    row.model = body.model
    row.aws_profile = body.aws_profile or None
    row.organization_id = body.organization_id
    key_change = ""
    if body.clear_api_key:
        row.api_key_encrypted, key_change = None, "cleared"
    elif body.api_key:
        row.api_key_encrypted, key_change = encrypt_value(body.api_key), "replaced"
    db.commit()
    after = {"name": row.name, "kind": body.kind, "base_url": row.base_url, "model": row.model,
             "aws_profile": row.aws_profile, "organization_id": row.organization_id}
    changed = sorted(k for k in after if after[k] != before[k]) + (["api_key"] if key_change else [])
    audit.record(db, admin.name, "llm.provider.update", row.name, {"provider_id": row.id, "changed": changed})
    db.refresh(row)
    return _provider_out(row)


@router.get("/llm/aws/profiles")
def aws_profiles(db: Session = Depends(get_db), _: ApiKey = Depends(require_admin)):
    """서버 ~/.aws에 있는 자격증명 프로필과 지금 쓸 수 있는지 여부.

    Bedrock은 정적 키가 없어 어떤 프로필을 쓸지 골라야 하고, 사내 SSO 토큰은 보통
    8시간이면 만료된다 — 등록할 때와 실패했을 때 '어느 프로필로 재로그인해야 하는지'를
    화면이 말할 수 있어야 하므로 상태를 같이 싣는다.

    프로필 이름은 비밀이 아니지만 서버의 계정 구성을 드러내므로 admin에게만 준다.
    """
    profiles = bedrock.list_profiles()
    return {
        # config_state가 읽은 경로·파일 존재·**어느 파이썬인지**·botocore 여부를 함께 낸다.
        # 어디를 읽었는지 밝힌다. 서비스로 돌면 홈 디렉터리가 로그인한 사람의 것이 아니라
        # 서비스 계정의 것이다(nssm 기본값은 LocalSystem →
        # C:\Windows\system32\config\systemprofile) — 그러면 `aws sso login`을 해도
        # 목록이 비어 있고, 경로를 보여 주지 않으면 왜 비었는지 알 방법이 없다.
        **bedrock.config_state(),
        "profiles": [{**entry, **bedrock.profile_status(entry["name"]),
                      "refreshable": bool(bedrock.sso_token_state(entry["name"]).get("refreshable"))}
                     for entry in profiles],
    }


@router.post("/llm/aws/login")
def aws_sso_login(
    profile: str,
    db: Session = Depends(get_db),
    admin: ApiKey = Depends(require_admin),
):
    """서버에서 이 프로필의 SSO 로그인을 시작하고 승인용 주소·코드를 돌려준다.

    **완전 무인은 안 된다.** SSO는 사람이 브라우저에서 승인해야 토큰이 나온다. 없애는 것은
    "서버에 원격 접속해 명령을 치는 일"이다 — 플랫폼이 로그인을 시작하고, 사람은 화면에 뜬
    주소를 열어 코드를 승인한다. 토큰은 그 프로세스가 받으므로 **서비스 계정의 홈**에
    떨어진다: "내 계정으로 로그인했는데 서비스는 못 본다"는 문제도 같이 풀린다.

    승인이 끝났는지는 이 응답으로 알 수 없다(프로세스가 기다리는 중이다) — 호출부가
    /llm/aws/profiles를 다시 물어 ok가 되는지로 확인한다.
    """
    try:
        result = bedrock.start_sso_login(
            profile, get_settings().resolved_repo_root / "logs")
    except bedrock.BedrockError as e:
        raise HTTPException(status_code=400, detail=str(e))
    audit.record(db, admin.name, "aws.sso.login", profile,
                 {"url_found": bool(result["verification_url"])})
    return result


@router.get("/llm/aws/login/status")
def aws_sso_login_status(profile: str, _: ApiKey = Depends(require_api_key)):
    """자동 로그인(provider_error)을 승인한 브라우저가 끝났는지 묻는 자리 — 누구나 부른다.

    승인 주소는 실패한 요청을 낸 사람(관리자가 아닐 수 있다)에게 가므로 확인도 그 사람이
    해야 한다. /llm/aws/profiles는 서버 계정 구성을 드러내 admin 전용이라 여기서는 쓸 수
    있는지만 답한다.
    """
    return {"profile": profile, "ok": bool(bedrock.profile_status(profile).get("ok"))}


@router.get("/llm/aws/login/pending")
def aws_sso_login_pending(_: ApiKey = Depends(require_api_key)):
    """승인을 기다리는 서버 로그인 — **어디서 시작됐든**(앱 게이트웨이·MCP·웹훅·작업 큐). 콘솔이 주기적으로 받아 기존 승인
    창(SsoLoginNotice)으로 띄운다. 만료를 만난 곳에 사람이 없어도(웹훅·에이전트) 콘솔에 있는 사람이 승인하게.

    누구나 부른다 — 승인 주소는 이미 실패한 요청을 낸 사람(관리자가 아닐 수 있다)에게도 나가는 값이고, 서버 계정 구성
    (프로필 목록·리전)은 싣지 않는다. 승인한 사람의 AWS 계정으로 서버 토큰이 발급된다(provider_error와 같다)."""
    return {"pending": bedrock.pending_logins()}


@router.get("/llm/aws/models")
def aws_models(profile: str, base_url: str = "", _: ApiKey = Depends(require_admin)):
    """로그인된 자격증명으로 지금 부를 수 있는 모델 목록 — 등록 화면의 모델 선택용.

    모델 ID를 손으로 적게 두면 틀린다. 실측: ap-northeast-2에서 `anthropic.claude-…`를
    그대로 넣으면 "on-demand throughput isn't supported — use an inference profile"로
    거부된다. 실제로 통하는 ID를 계정에서 받아 고르게 한다(컨트롤 플레인 조회라 과금 없음).

    토큰이 만료됐으면 목록을 받을 수 없다 — 그 사유(재로그인 명령 포함)를 그대로 올린다.
    """
    region = bedrock.region_from_url(base_url, profile)
    try:
        models = bedrock.list_models(profile=profile, region=region)
    except bedrock.BedrockError as e:
        raise HTTPException(status_code=502, detail=str(e))
    return {"region": region, "models": models}


@router.get("/llm/providers", response_model=list[LlmProviderOut])
def list_providers(db: Session = Depends(get_db), _: ApiKey = Depends(require_api_key)):
    rows = db.execute(select(LlmProvider).order_by(LlmProvider.id)).scalars()
    return [_provider_out(p) for p in rows]


@router.get("/llm/providers/available")
def list_available_providers(db: Session = Depends(get_db), key: ApiKey = Depends(require_agent_key)):
    """에이전트(GPilot·MCP 서버)가 /proxy/llm에 넘길 provider_id를 고르는 목록 — 개인 MCP 토큰·GPAX 로그인 토큰도 받는다.

    거르는 규칙은 /proxy/llm과 같다(관리자는 전부, 아니면 전역 것과 소속 부서 전용 것). 접속 정보(base_url·AWS 프로필·
    키 유무)는 싣지 않는다. is_default는 그 사람의 기본 LLM — 소속 부서가 정한 것이 먼저, 없으면 전역 기본값이다.
    """
    orgs = viewer_org_ids(db, key)
    user = db.execute(select(UserAccount).where(UserAccount.email == key.name)).scalar_one_or_none()
    default = llm_service.default_provider(db, user.organization_id if user else None)
    rows = db.execute(select(LlmProvider).order_by(LlmProvider.id)).scalars()
    return [{"id": p.id, "name": p.name, "model": p.model, "kind": _provider_out(p).kind,
             "is_default": default is not None and p.id == default.id, "organization_id": p.organization_id}
            for p in rows if key.is_admin or p.organization_id is None or p.organization_id in orgs]


@router.post("/llm/providers/{provider_id}/default", response_model=LlmProviderOut)
def set_default_provider(
    provider_id: int,
    db: Session = Depends(get_db),
    admin: ApiKey = Depends(require_admin),
):
    """이 프로바이더를 **기본값**으로 — 자동으로 도는 판단이 이 모델을 쓴다.

    배포 점검·실패 원인 분석·레포 검토는 사람이 모델을 고를 자리가 없다(버튼 하나로 돈다).
    그래서 기본값을 한 곳에서 정하고, 하나만 참으로 둔다 — 여러 개가 참이면 "어느 것으로
    돌았나"를 화면이 설명할 수 없다.
    """
    row = db.get(LlmProvider, provider_id)
    if row is None:
        raise HTTPException(status_code=404, detail="provider not found")
    llm_service.set_default(db, row)
    audit.record(db, admin.name, "llm.provider.default", row.name, {"provider_id": row.id})
    db.refresh(row)
    return _provider_out(row)


@router.post("/llm/providers/{provider_id}/check")
def check_provider(
    provider_id: int,
    db: Session = Depends(get_db),
    admin: ApiKey = Depends(require_admin),
):
    """이 프로바이더를 **실제로 한 번 불러** 본다 — 설정이 아니라 동작을 본다.

    등록 화면은 주소·키·모델 이름을 받아 적기만 한다. 틀렸는지는 누군가 대화를 돌릴 때야
    드러나고, 그때는 "LLM 프로바이더가 HTTP 400으로 답했습니다"가 업무 화면에 뜬다 —
    관리자가 먼저 눌러 보고 고칠 자리가 필요하다.

    고칠 수 있는 것은 그 자리에서 고친다(자가 치유):
      - SSO 만료 → 서버가 로그인을 시작하고 승인 주소를 이 화면에 띄운다(provider_error).
      - 파라미터 거부(max_tokens·reasoning_effort) → 고쳐 다시 보낸다. 그래도 거부하면
        무엇이 막혔는지 두 답을 함께 올린다(services/llm.py _post_chat).
    """
    row = db.get(LlmProvider, provider_id)
    if row is None:
        raise HTTPException(status_code=404, detail="provider not found")
    try:
        result = llm_service.check(row, db)
    except (bedrock.BedrockError, llm_service.LlmTimeout, llm_service.LlmCallFailed,
            llm_service.LlmTruncated) as e:
        audit.record(db, admin.name, "llm.provider.check", row.name, {"ok": False})
        raise provider_error(db, admin.name, e)
    audit.record(db, admin.name, "llm.provider.check", row.name,
                 {"ok": True, "elapsed_ms": result["elapsed_ms"]})
    return result


@router.delete("/llm/providers/{provider_id}", status_code=204)
def delete_provider(
    provider_id: int,
    db: Session = Depends(get_db),
    admin: ApiKey = Depends(require_admin),
):
    """admin 권한으로 LLM 프로바이더를 삭제한다."""
    row = db.get(LlmProvider, provider_id)
    if row is None:
        raise HTTPException(status_code=404, detail="provider not found")
    provider_name = row.name
    db.delete(row)
    db.commit()
    audit.record(db, admin.name, "llm.provider.delete", provider_name, {"provider_id": provider_id})
    return None


@router.get("/projects/{project_id}/files")
def project_files(
    project_id: int,
    db: Session = Depends(get_db),
    _: ApiKey = Depends(require_api_key),
):
    """읽기 전용 파일 트리 — 코드 확인 화면. 플랫폼에는 수정 경로가 없다(구현은 외부 빌더)."""
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    try:
        workdir, _sha = checkout(project)
    except BuildError as e:
        raise HTTPException(status_code=502, detail=str(e)[:1000])
    return {"files": workspace.file_tree(workdir)}


@router.get("/projects/{project_id}/files/content")
def project_file_content(
    project_id: int,
    path: str,
    db: Session = Depends(get_db),
    _: ApiKey = Depends(require_api_key),
):
    """읽기 전용 단일 파일 내용 — 코드 확인 화면. 저장·수정 엔드포인트는 존재하지 않는다."""
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    try:
        workdir, _sha = checkout(project)
    except BuildError as e:
        raise HTTPException(status_code=502, detail=str(e)[:1000])
    try:
        content = workspace.read_file(workdir, path)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="file not found")
    except ValueError as e:
        raise HTTPException(status_code=413, detail=str(e))
    return {"path": path, "content": content}


@router.get("/projects/{project_id}/codemap")
def project_codemap(
    project_id: int,
    db: Session = Depends(get_db),
    _: ApiKey = Depends(require_api_key),
):
    """코드 구조 트리 — 파일→클래스/함수 계층 + 항목별 요약(정적 파싱). 코드 확인 화면의
    확대/축소 시각화용이며, 같은 개요가 에이전트 기획의 LLM 컨텍스트에도 주입된다."""
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    try:
        workdir, _sha = checkout(project)
    except BuildError as e:
        raise HTTPException(status_code=502, detail=str(e)[:1000])
    return {"files": codemap_service.build_code_map(workdir)}


@router.post("/projects/{project_id}/review")
async def review_project(
    project_id: int,
    body: ReviewRequest,
    db: Session = Depends(get_db),
    key: ApiKey = Depends(require_api_key),
):
    project = db.get(Project, project_id)
    provider = db.get(LlmProvider, body.provider_id)
    if project is None or provider is None:
        raise HTTPException(status_code=404, detail="project or provider not found")
    llm_service.require_provider_access(provider, project, key)

    diff = body.diff
    if diff is None:
        try:
            workdir, _sha = await asyncio.to_thread(checkout, project)
        except Exception:
            workdir = workspace.workdir_for(project)

        if not workdir.exists():
            raise HTTPException(status_code=409, detail="no workspace; pass diff explicitly")
        base = body.base_ref or f"origin/{project.branch}"
        try:
            diff = await asyncio.to_thread(workspace.diff_between, workdir, base)
        except Exception as e:
            # git diff 실패 시 500 대신 422/502 응답
            raise HTTPException(status_code=422, detail=f"git diff failed between '{base}': {e}")

    if not diff or not diff.strip():
        return {"findings": [], "max_severity": "none"}

    try:
        findings = await asyncio.to_thread(llm_service.review_diff, provider, diff, db)
    except Exception as e:
        raise provider_error(db, key.name, e, f"llm review call failed: {e}")

    severity = llm_service.max_severity(findings)
    audit.record(db, key.name, "code.review", project.name,
                 {"findings": len(findings), "max_severity": severity})
    return {"findings": findings, "max_severity": severity}
