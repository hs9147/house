import hmac
from datetime import timedelta
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request, Response, WebSocket
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import audit
from ..config import get_settings
from ..db import get_db
from ..models import ApiKey, AuditEvent, EnvVar, LlmProvider, Module, Organization, ScheduledJob, UserAccount, UserOrganization, UserSession, utcnow
from ..schemas import (
    ApiKeyCreate,
    ApiKeyIssued,
    UserAccountOut,
    UserAccountOrganizationUpdate,
    UserAccountOrgModifyRequest,
    UserLoginOut,
    UserLoginRequest,
    UserOrgOut,
    UserRegisterOut,
    UserRegisterRequest,
)
from ..security import (
    hash_key,
    hash_password,
    issue_key,
    issue_session_token,
    require_admin,
    require_api_key,
    require_profile_key,
    resolve_token,
    rotate_token,
    validate_email_domain,
    verify_password,
)
from ..services import gitea, monitor, scheduler, tempjobs

# 헬스체크·상태 프로브는 버전 prefix 밖에 둔다(로드밸런서/k8s liveness probe, 콘솔 로그인
# 프로브가 API 버전과 무관하게 고정된 경로를 기대함) — router.py 참고.
health_router = APIRouter(tags=["system"])
router = APIRouter(tags=["system"])

# 로그인 세션 수명. 짧게 두고 재로그인시키는 편이, 새어 나간 토큰이 오래 사는 것보다 낫다.
SESSION_TTL = timedelta(hours=12)


def _start_session(db: Session, email: str, is_admin: bool) -> str:
    """난수 세션 토큰을 발급하고 해시만 저장한다 — 원문은 이 반환값이 유일하다."""
    token = issue_session_token()
    db.add(UserSession(
        token_hash=hash_key(token),
        email=email,
        is_admin=is_admin,
        expires_at=utcnow() + SESSION_TTL,
    ))
    db.commit()
    return token


@health_router.get("/health")
def health():
    from ..features import enabled_features  # noqa: PLC0415
    from ..services import buildinfo  # noqa: PLC0415
    from ..services.host import get_host_caps  # noqa: PLC0415

    from ..db import Base, engine  # noqa: PLC0415
    from ..services.schemacheck import RECOVERY, missing_columns, revision_state  # noqa: PLC0415
    from .. import models  # noqa: F401, PLC0415 — 모델을 메타데이터에 등록해 둔다

    settings = get_settings()
    # 이 프로세스가 적재한 커밋. 기동할 때 한 번 읽어 둔 값이라(services/buildinfo.py),
    # pull만 하고 재시작하지 않았으면 디스크가 아니라 **돌고 있는 쪽**을 답한다 —
    # "SW 업데이트가 먹었나"는 그것이 알고 싶은 것이다.
    revision, branch = buildinfo.head(settings.resolved_repo_root)
    return {
        "ok": True,
        # 빠진 컬럼이 있으면 그 테이블을 읽는 화면이 전부 500이 된다. 기동 로그에만 적었더니
        # 로그를 보지 않는 사람은 "Internal Server Error"만 봤다 — 콘솔이 배너로 띄우게 싣는다.
        "schema_missing": missing_columns(engine, Base.metadata),
        # DB 리비전 ≠ 코드 리비전 — 마이그레이션이 덜 돌았다(빠진 열이 없어도 자료 옮기기가 건너뛰어졌을 수 있다)
        "schema_revision": revision_state(engine),
        "schema_recovery": RECOVERY,
        "revision": revision,
        "branch": branch,
        "platform_name": settings.platform_name,
        "allowed_email_domain": settings.allowed_email_domain,
        "tier": settings.tier,
        "host_os": get_host_caps().os,
        "features": sorted(enabled_features()),
        "gitea_url": settings.gitea_url or None,
        "base_domain": settings.base_domain,
        # 배포된 앱의 공개 경로 접두사(프로필마다) — 콘솔이 앱 주소를 만들 때 쓴다(services/proxy.path_prefix_for).
        # dev_suffix는 두 접두사가 같을 때만 붙는 형제 이름(~dev)이다.
        "app_paths": _app_paths(),
        # 배포된 앱 주소를 만들 때 쓸 스킴. base_domain은 호스트만이라 스킴 정보가 없어
        # 콘솔이 https로 박아 두고 있었다 — 80포트만 여는 구성에서는 죽은 링크가 된다.
        # 공개 주소가 설정돼 있으면 그 스킴이 정답이고, 없으면 None(콘솔이 자기 자신이
        # 열린 스킴을 쓴다 — 같은 프록시 뒤에 있으므로 그게 맞다).
        "public_scheme": urlsplit(settings.platform_public_url).scheme or None,
    }


@health_router.get("/status")
async def system_status(_: ApiKey = Depends(require_admin)):
    """시스템 상태와 백엔드 인스턴스 상태. 요청 스레드 풀은 이벤트 루프에서만 읽힌다 — 그래서 async로 받고,
    무거운 스냅샷(psutil)은 스레드로 돌린다(읽은 뒤에 — 자기 자신이 쓰는 스레드를 세지 않게)."""
    import anyio.to_thread  # noqa: PLC0415

    limiter = anyio.to_thread.current_default_thread_limiter()
    threads = (int(limiter.borrowed_tokens), int(limiter.total_tokens))
    snap = await anyio.to_thread.run_sync(monitor.snapshot)
    backend = await anyio.to_thread.run_sync(monitor.backend_instance, threads)
    return {**snap, "backend": backend}


@router.get("/scheduler")
def scheduler_snapshot(
    db: Session = Depends(get_db),
    _: ApiKey = Depends(require_api_key),
):
    """주기 갱신 현황 — 대시보드 모니터가 읽는 값.

    작업 목록은 사람이 만들지 않는다(services/scheduler.reconcile) — 저장소·모듈이
    늘고 줄면 따라서 늘고 준다. 그래서 "없는 대상을 가리키는 job"이 남지 않는다.
    """
    scheduler.reconcile(db)
    return scheduler.snapshot(db)


@router.get("/system/internal-storage")
def internal_storage(db: Session = Depends(get_db), _: ApiKey = Depends(require_admin)):
    """내부 저장소(PAAS_STORAGE_ROOT)를 플랫폼이 실제로 무엇에 쓰나 — 대시보드 「내부 저장소」(관리자)."""
    from ..services import storage as storage_service  # noqa: PLC0415

    return storage_service.internal_usage(db)


@router.get("/system/admin-info")
def admin_info(db: Session = Depends(get_db), _: ApiKey = Depends(require_admin)):
    """관리자 정보 — 관리자 계정·관리자 API 키(이름만)와 메일 발송 설정. 대시보드 「관리자 정보」(관리자)."""
    from ..services import mailer  # noqa: PLC0415

    settings = get_settings()
    users = db.execute(select(UserAccount).where(UserAccount.is_admin.is_(True))
                       .order_by(UserAccount.email)).scalars()
    keys = db.execute(select(ApiKey).where(ApiKey.is_admin.is_(True)).order_by(ApiKey.name)).scalars()
    pending = db.query(UserAccount).filter(UserAccount.is_approved.is_(False)).count()
    return {
        "admins": [{"email": u.email, "name": u.name, "approved": u.is_approved,
                    "created_at": u.created_at.isoformat() if u.created_at else None} for u in users],
        "admin_keys": [{"name": k.name, "created_at": k.created_at.isoformat() if k.created_at else None}
                       for k in keys],
        "pending_users": pending,
        "mail": {
            "configured": mailer.configured(),
            "smtp_host": settings.smtp_host, "smtp_port": settings.smtp_port,
            "smtp_starttls": settings.smtp_starttls, "mail_from": settings.mail_from,
            "allowed_domains": mailer.allowed_domains(),
            "max_per_hour": settings.mail_max_per_hour, "max_recipients": settings.mail_max_recipients,
            "max_bytes": settings.mail_max_bytes,
            # 가입 알림을 받는 사람 — 승인된 관리자 계정 + PAAS_REGISTER_NOTIFY_TO
            "register_notify_to": _register_notify_recipients(db),
        },
    }


@router.get("/temp-jobs")
def list_temp_jobs(db: Session = Depends(get_db), _: ApiKey = Depends(require_admin)):
    """임시 작업 — 작업마다 설명·현황·최근 이력(관리자). 스케줄러 job이 아직 없으면 만든다."""
    scheduler.reconcile(db)
    return {"tasks": tempjobs.listing(db)}


@router.post("/temp-jobs/{task_id}/run")
def run_temp_job(task_id: str, db: Session = Depends(get_db), admin: ApiKey = Depends(require_admin)):
    """임시 작업을 지금 돌린다(관리자) — 결과를 스케줄러 job 행에도 남긴다(현황). 실패해도 200, 결과가 답이다."""
    if task_id not in tempjobs.TASKS:
        raise HTTPException(status_code=404, detail="그런 임시 작업이 없습니다")
    scheduler.reconcile(db)
    job = tempjobs.job_of(db, task_id)
    return scheduler.run(db, job)


@router.post("/scheduler/jobs/{job_id}/run")
def run_scheduled_job(
    job_id: int,
    db: Session = Depends(get_db),
    admin: ApiKey = Depends(require_admin),
):
    """주기를 기다리지 않고 지금 돌린다. 실패해도 200이다 — 결과가 곧 답이다."""
    job = db.get(ScheduledJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    result = scheduler.run(db, job)
    audit.record(db, admin.name, "scheduler.run", job.name, result)
    return result


@router.post("/scheduler/jobs/{job_id}/toggle")
def toggle_scheduled_job(
    job_id: int,
    db: Session = Depends(get_db),
    admin: ApiKey = Depends(require_admin),
):
    """job 하나를 켜고 끈다. 끈 job은 재조정에서도 살아남는다(설정은 보존한다)."""
    job = db.get(ScheduledJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    job.enabled = not job.enabled
    db.commit()
    audit.record(db, admin.name, "scheduler.toggle", job.name, {"enabled": job.enabled})
    return {"id": job.id, "name": job.name, "enabled": job.enabled}


@router.get("/auth/me")
def get_current_user_profile(
    db: Session = Depends(get_db),
    key: ApiKey = Depends(require_profile_key),
):
    settings = get_settings()
    user = db.execute(select(UserAccount).where(UserAccount.email == key.name)).scalar_one_or_none()
    org_id = user.organization_id if user else None
    org_name = user.organization.name if (user and user.organization) else None
    org_list: list[dict] = []

    if user:
        try:
            if user.organizations:
                org_list = [{"id": o.id, "name": o.name} for o in user.organizations]
        except Exception:
            pass

        if not org_list and org_id and org_name:
            org_list = [{"id": org_id, "name": org_name}]

    return {
        "name": key.name,
        "is_admin": key.is_admin,
        "allowed_email_domain": settings.allowed_email_domain,
        "organization_id": org_id,
        "organization_name": org_name,
        "organizations": org_list,
    }


@router.post("/auth/register", response_model=UserRegisterOut, status_code=201)
def register_user_account(
    body: UserRegisterRequest,
    background: BackgroundTasks,
    db: Session = Depends(get_db),
):
    settings = get_settings()
    email = body.email.strip()
    
    # 1. 계정 이메일 도메인 검증 (PAAS_ALLOWED_EMAIL_DOMAIN)
    if settings.allowed_email_domain and not validate_email_domain(email):
        allowed = settings.allowed_email_domain.replace("@", "")
        raise HTTPException(
            status_code=403,
            detail=f"@{allowed} 계정 이메일만 가입 가능합니다.",
        )

    # 2. 이미 존재하는 계정인지 중복 확인
    existing = db.execute(select(UserAccount).where(UserAccount.email == email)).scalar_one_or_none()
    if existing:
        raise HTTPException(status_code=400, detail="이미 등록된 계정 이메일입니다.")

    # 3. 비밀번호는 솔트 + scrypt로만 저장한다 — 원문도, 그 sha256도 남기지 않는다.
    password = body.password.strip()
    if not password:
        raise HTTPException(status_code=400, detail="비밀번호를 입력하세요.")
    db.add(UserAccount(
        email=email, name=body.name.strip(), password_hash=hash_password(password),
        is_approved=False, is_admin=False,
    ))
    db.commit()

    audit.record(db, email, "user.register", email, {"name": body.name})
    # 임시 작업(사용자 등록 즉시 승인 등) — 켜져 있으면 바로 돈다(services/tempjobs)
    tempjobs.on_event(db, "user.register")
    user = db.execute(select(UserAccount).where(UserAccount.email == email)).scalar_one()
    # 관리자에게 알린다 — 가입 응답을 늦추지 않게 응답 뒤에(메일 서버가 느려도 가입은 끝난다)
    background.add_task(_notify_registration, email, body.name.strip(), user.is_approved)
    if user.is_approved:
        return UserRegisterOut(name=body.name, email=email, is_approved=True, is_admin=False)

    # 세션을 발급하지 않는다 — 관리자가 승인해야 로그인할 수 있다.
    return UserRegisterOut(name=body.name, email=email, is_approved=False, is_admin=False)


@router.post("/auth/login", response_model=UserLoginOut)
def login_user_account(
    body: UserLoginRequest,
    response: Response,
    db: Session = Depends(get_db),
):
    settings = get_settings()
    email = body.email.strip()
    password = body.password.strip()

    # 1. 관리자 API 키 / 발급된 API 키로 로그인 — 난수 키라 그대로 쓴다(세션 불필요).
    if settings.admin_api_key and hmac.compare_digest(password, settings.admin_api_key):
        return UserLoginOut(name="bootstrap-admin", email=email or "admin@system", key=password, is_admin=True)
    key_row = db.execute(select(ApiKey).where(ApiKey.key_hash == hash_key(password))).scalar_one_or_none()
    if key_row is not None:
        return UserLoginOut(name=key_row.name, email=email or key_row.name, key=password, is_admin=key_row.is_admin)

    # 2. 계정 이메일 도메인 검증
    if settings.allowed_email_domain and email and not validate_email_domain(email):
        allowed = settings.allowed_email_domain.replace("@", "")
        raise HTTPException(status_code=403, detail=f"@{allowed} 계정 이메일만 로그인 가능합니다.")

    # 3. 계정 비밀번호 검증 (IIS 팝업 방지를 위해 400 상태코드 사용).
    #
    # 계정이 없을 때도 같은 400을 돌려준다 — 어떤 이메일이 등록돼 있는지 알려주지 않는다.
    # 반환하는 key는 비밀번호에서 유도되지 않은 난수 세션 토큰이라, 새어도 폐기·만료된다.
    user = db.execute(select(UserAccount).where(UserAccount.email == email)).scalar_one_or_none()
    if user is None or not verify_password(password, user.password_hash):
        raise HTTPException(status_code=400, detail="이메일 또는 비밀번호가 올바르지 않습니다.")
    # 승인 여부는 비밀번호가 맞은 뒤에 본다 — 미승인 안내로 계정 존재를 흘리지 않는다.
    if not user.is_approved:
        raise HTTPException(status_code=403, detail="관리자 승인 대기 중인 계정입니다.")

    token = _start_session(db, user.email, user.is_admin)
    # 콘솔(SPA)은 이 토큰을 응답 본문의 key로 받아 x-api-key 헤더로 계속 쓴다. 쿠키로도
    # 같은 값을 심어 두는 건 OIDC Provider의 authorize 엔드포인트(services/oidc_provider.py)
    # 때문이다 — 그 엔드포인트는 Gitea 같은 외부 서비스의 리다이렉트로 열리는 일반 브라우저
    # 내비게이션이라 fetch 헤더가 아니라 쿠키로만 "이미 로그인돼 있음"을 알 수 있다.
    # samesite=lax여야 한다 — Gitea에서 시작한 SSO는 다른 사이트에서 이 도메인으로 오는
    # 최상위 GET 이동이라 strict면 쿠키가 안 실려 authorize가 매번 미로그인으로 보인다.
    # secure는 이 배포의 공개 주소가 https일 때만 — 로컬 http 개발에서 켜면 쿠키가 아예
    # 저장되지 않는다.
    response.set_cookie(
        "paas_session", token, httponly=True, samesite="lax",
        secure=settings.platform_public_url.startswith("https://"),
        max_age=int(SESSION_TTL.total_seconds()),
    )
    return UserLoginOut(
        name=user.name or user.email,
        email=user.email,
        key=token,
        is_admin=user.is_admin,
        organization_id=user.organization_id,
        organization_name=user.organization.name if user.organization else None,
    )


@router.post("/auth/logout", status_code=204)
def logout_user_session(
    response: Response,
    x_api_key: str = Header(default=""),
    db: Session = Depends(get_db),
):
    """세션 토큰을 서버에서 폐기한다. 브라우저 저장소만 비우면 토큰은 계속 유효하다."""
    if x_api_key:
        session = db.execute(
            select(UserSession).where(UserSession.token_hash == hash_key(x_api_key))
        ).scalar_one_or_none()
        if session is not None:
            db.delete(session)
            db.commit()
    response.delete_cookie("paas_session")
    return None


def _build_user_account_out(db: Session, u: UserAccount) -> UserAccountOut:
    org_out_list: list[UserOrgOut] = []
    try:
        if u.organizations:
            org_out_list = [UserOrgOut(id=o.id, name=o.name) for o in u.organizations]
    except Exception:
        pass

    if not org_out_list and u.organization_id and u.organization:
        org_out_list = [UserOrgOut(id=u.organization.id, name=u.organization.name)]

    primary_org_name = u.organization.name if u.organization else (org_out_list[0].name if org_out_list else None)

    return UserAccountOut(
        id=u.id,
        email=u.email,
        name=u.name,
        is_approved=u.is_approved,
        is_admin=u.is_admin,
        organization_id=u.organization_id or (org_out_list[0].id if org_out_list else None),
        organization_name=primary_org_name,
        organizations=org_out_list,
    )


@router.get("/auth/accounts", response_model=list[UserAccountOut])
def list_user_accounts(
    db: Session = Depends(get_db),
    _: ApiKey = Depends(require_admin),
):
    """계정 목록 — 승인 대기가 먼저 온다."""
    rows = db.execute(
        select(UserAccount).order_by(UserAccount.is_approved, UserAccount.created_at)
    ).scalars()
    return [_build_user_account_out(db, u) for u in rows]


@router.post("/auth/accounts/{account_id}/approve", response_model=UserAccountOut)
def approve_user_account(
    account_id: int,
    db: Session = Depends(get_db),
    admin: ApiKey = Depends(require_admin),
):
    user = db.get(UserAccount, account_id)
    if user is None:
        raise HTTPException(status_code=404, detail="account not found")
    user.is_approved = True
    db.commit()
    audit.record(db, admin.name, "user.approve", user.email, {})
    return _build_user_account_out(db, user)


def _notify_registration(email: str, name: str, approved: bool) -> None:
    """사용자 등록 요청을 관리자에게 메일로 알린다 — 승인된 관리자 계정과 PAAS_REGISTER_NOTIFY_TO. 메일 발송이
    설정되지 않았거나 받을 사람이 없으면 보내지 않는다. 결과(받은 사람 수·실패 사유)는 감사에 남긴다."""
    from datetime import datetime, timedelta, timezone  # noqa: PLC0415

    from ..db import SessionLocal  # noqa: PLC0415
    from ..services import mailer  # noqa: PLC0415

    if not mailer.configured():
        return
    settings = get_settings()
    with SessionLocal() as db:
        to = [a for a in _register_notify_recipients(db) if a != email]
        if not to:
            audit.record(db, "register-notify", "user.register.notify", email,
                         {"sent": False, "reason": "받을 관리자가 없습니다(관리자 계정·PAAS_REGISTER_NOTIFY_TO)"})
            return
        kst = (datetime.now(timezone.utc) + timedelta(hours=9)).strftime("%Y-%m-%d %H:%M KST")
        state = "임시 작업이 자동 승인했습니다" if approved else "승인 대기 중입니다 — 계정 관리에서 승인하세요"
        console = (settings.platform_public_url.rstrip("/") + "/console/#/accounts") \
            if settings.platform_public_url else "콘솔 「계정 관리」"
        body = (f"GPAX에 새 사용자 등록 요청이 들어왔습니다.\n\n"
                f"- 이름: {name or '(없음)'}\n- 이메일: {email}\n- 요청 시각: {kst}\n- 상태: {state}\n\n"
                f"계정 관리: {console}\n")
        try:
            result = mailer.send("GPAX 가입 알림", to, f"[GPAX] 사용자 등록 요청 — {name or email}", body)
            audit.record(db, "register-notify", "user.register.notify", email,
                         {"sent": True, "recipients": result["recipients"], "approved": approved})
        except mailer.MailError as e:
            audit.record(db, "register-notify", "user.register.notify", email, {"sent": False, "error": str(e)[:300]})


def _register_notify_recipients(db: Session) -> list[str]:
    """가입 알림을 받는 사람 — 승인된 관리자 계정과 PAAS_REGISTER_NOTIFY_TO(쉼표·세미콜론), 겹치면 한 번."""
    admins = [u.email for u in db.execute(select(UserAccount).where(
        UserAccount.is_admin.is_(True), UserAccount.is_approved.is_(True))).scalars()]
    extra = [a.strip() for a in get_settings().register_notify_to.replace(";", ",").split(",") if a.strip()]
    return list(dict.fromkeys([*admins, *extra]))


def _app_paths() -> dict:
    from ..services import proxy  # noqa: PLC0415

    release, dev = proxy.path_bases()
    return {"release": release, "development": dev, "dev_suffix": proxy.DEV_SUFFIX if release == dev else ""}


def _sync_gitea_membership(db: Session, actor: str, user: UserAccount, org: Organization, member: bool) -> None:
    """플랫폼 조직 소속을 Gitea 팀 소속으로 반영한다 — 개발자가 push하려면 필요하다.

    조직 소속만 바꾸고 Gitea를 그대로 두면 리포는 clone되는데 push만 403이 나서,
    증상만 봐서는 원인을 찾기 어렵다. 반대로 Gitea 반영이 실패했다고 플랫폼 쪽 소속
    변경까지 되돌리지는 않는다 — 소속 자체는 이미 커밋됐고, 실패는 감사 로그에 남겨
    관리자가 다시 시도할 수 있게 한다(사용자가 아직 Gitea에 로그인한 적이 없으면
    계정이 없어 반영할 대상 자체가 없다).
    """
    try:
        applied = gitea.set_org_membership(org.name, user.email, member, full_name=user.name or "")
    except (gitea.GiteaError, httpx.HTTPError) as e:
        # httpx도 함께 잡는다 — Gitea가 꺼져 있거나 주소가 틀리면 GiteaError가 아니라
        # ConnectError가 난다. 그걸 흘려보내면 이미 커밋된 배지 변경 뒤에 500이 나가서,
        # 관리자에게는 조작이 실패한 것처럼 보인다.
        audit.record(db, actor, "user.gitea_sync.failed", user.email,
                     {"organization": org.name, "member": member, "error": str(e)[:300]})
        return
    if not applied:
        # 소속을 뺄 때만 나올 수 있다 — 줄 때는 계정이 없으면 만들어서라도 붙인다.
        audit.record(db, actor, "user.gitea_sync.pending", user.email,
                     {"organization": org.name, "reason": "Gitea 계정 없음"})


@router.post("/auth/accounts/{account_id}/organization", response_model=UserAccountOut)
def update_user_account_organization(
    account_id: int,
    body: UserAccountOrganizationUpdate,
    db: Session = Depends(get_db),
    admin: ApiKey = Depends(require_admin),
):
    user = db.get(UserAccount, account_id)
    if user is None:
        raise HTTPException(status_code=404, detail="account not found")
    
    added: Organization | None = None
    if body.organization_id is not None:
        org = db.get(Organization, body.organization_id)
        if org and org not in user.organizations:
            user.organizations.append(org)
            added = org
    user.organization_id = body.organization_id
    db.commit()
    db.refresh(user)
    audit.record(db, admin.name, "user.set_organization", user.email, {"organization_id": body.organization_id})
    if added is not None:
        _sync_gitea_membership(db, admin.name, user, added, member=True)
    return _build_user_account_out(db, user)


@router.post("/auth/accounts/{account_id}/organizations/modify", response_model=UserAccountOut)
def modify_user_account_organization(
    account_id: int,
    body: UserAccountOrgModifyRequest,
    db: Session = Depends(get_db),
    admin: ApiKey = Depends(require_admin),
):
    """사용자의 소속 조직 뱃지를 추가(add) 또는 삭제(remove)한다."""
    user = db.get(UserAccount, account_id)
    if user is None:
        raise HTTPException(status_code=404, detail="account not found")

    org = db.get(Organization, body.organization_id)
    if org is None:
        raise HTTPException(status_code=404, detail="organization not found")

    if body.action == "add":
        if org not in user.organizations:
            user.organizations.append(org)
        if user.organization_id is None:
            user.organization_id = org.id
    elif body.action == "remove":
        if org in user.organizations:
            user.organizations.remove(org)
        if user.organization_id == org.id:
            user.organization_id = user.organizations[0].id if user.organizations else None

    db.commit()
    db.refresh(user)
    audit.record(db, admin.name, f"user.org.{body.action}", user.email, {"organization_id": body.organization_id})
    _sync_gitea_membership(db, admin.name, user, org, member=body.action == "add")
    return _build_user_account_out(db, user)


@router.delete("/auth/accounts/{account_id}", status_code=204)
def reject_user_account(
    account_id: int,
    db: Session = Depends(get_db),
    admin: ApiKey = Depends(require_admin),
):
    """가입 거절 또는 계정 삭제. 이미 발급된 세션도 함께 폐기한다."""
    user = db.get(UserAccount, account_id)
    if user is None:
        raise HTTPException(status_code=404, detail="account not found")
    email = user.email
    for session in db.execute(select(UserSession).where(UserSession.email == email)).scalars():
        db.delete(session)
    db.delete(user)
    db.commit()
    audit.record(db, admin.name, "user.reject", email, {})
    return None


@router.post("/keys", response_model=ApiKeyIssued, status_code=201)
def create_key(
    body: ApiKeyCreate,
    db: Session = Depends(get_db),
    admin: ApiKey = Depends(require_admin),
):
    raw = issue_key()
    db.add(ApiKey(name=body.name, key_hash=hash_key(raw), is_admin=body.is_admin))
    db.commit()
    audit.record(db, admin.name, "key.issue", body.name, {"is_admin": body.is_admin})
    return ApiKeyIssued(name=body.name, key=raw, is_admin=body.is_admin)


@router.post("/admin/rotate-secrets")
def rotate_secrets(
    db: Session = Depends(get_db),
    admin: ApiKey = Depends(require_admin),
):
    """키 회전(후속2): 저장된 모든 암호문을 현행 Fernet 키로 재암호화.

    절차: 새 키를 PAAS_FERNET_KEY로, 기존 키를 PAAS_FERNET_KEYS_OLD로 옮겨 재기동한 뒤
    이 엔드포인트를 호출하고, 완료 후 구 키를 제거한다.
    """
    rotated = 0
    for row in db.execute(select(EnvVar)).scalars():
        row.value_encrypted = rotate_token(row.value_encrypted)
        rotated += 1
    for provider in db.execute(select(LlmProvider)).scalars():
        if provider.api_key_encrypted:
            provider.api_key_encrypted = rotate_token(provider.api_key_encrypted)
            rotated += 1
    for module in db.execute(select(Module)).scalars():
        config = dict(module.config or {})
        changed = False
        for k, v in config.items():
            if isinstance(v, dict) and "__enc__" in v:
                config[k] = {"__enc__": rotate_token(v["__enc__"])}
                changed = True
                rotated += 1
        if changed:
            module.config = config
    db.commit()
    audit.record(db, admin.name, "secrets.rotate", "all", {"rotated": rotated})
    return {"rotated": rotated}


@router.get("/audit")
def audit_log(
    limit: int = 100,
    db: Session = Depends(get_db),
    _: ApiKey = Depends(require_admin),
):
    rows = db.execute(
        select(AuditEvent).order_by(AuditEvent.id.desc()).limit(min(limit, 500))
    ).scalars()
    return [
        {"actor": r.actor, "action": r.action, "target": r.target,
         "detail": r.detail, "at": r.created_at.isoformat()}
        for r in rows
    ]


@router.post("/system/powershell/exec")
def exec_powershell_cmd(
    body: dict,
    db: Session = Depends(get_db),
    admin: ApiKey = Depends(require_admin),
):
    """admin 전용 PowerShell 명령어 실행 API. 상주 공유 데몬을 사용해 호출 간 세션이 유지된다."""
    import os  # noqa: PLC0415
    from ..services import powershell_daemon  # noqa: PLC0415
    cmd = body.get("command", "").strip()
    if not cmd:
        raise HTTPException(status_code=400, detail="command field is required")

    settings = get_settings()
    cwd_dir = os.path.abspath(settings.powershell_start_dir) if settings.powershell_start_dir else None

    try:
        daemon = powershell_daemon.shared_daemon(cwd=cwd_dir)
        result = daemon.run(cmd, timeout=30.0)
        audit.record(db, admin.name, "powershell.exec", cmd[:100], {"returncode": result.returncode})
        return {
            "command": cmd,
            "returncode": result.returncode,
            "output": result.output or "(no output)",
            "cwd": cwd_dir or os.getcwd(),
        }
    except powershell_daemon.PsBusy as e:
        # 앞 명령(시간 초과로 기다리기를 멈춘 것)이 세션에서 아직 돈다 — 이번 명령은 보내지 않았다
        raise HTTPException(status_code=409, detail=(
            f"앞 명령이 아직 실행 중입니다({e.seconds:.0f}초째): {e.command} — 이번 명령은 보내지 않았습니다. "
            "끝나기를 기다렸다가 다시 보내거나, 멈춘 것이면 「세션 다시 시작」을 누르세요."))
    except TimeoutError:
        audit.record(db, admin.name, "powershell.exec", cmd[:100], {"timeout": True})
        raise HTTPException(status_code=504, detail=(
            "명령이 30초 안에 끝나지 않았습니다 — 기다리기만 멈췄고 명령은 세션에서 계속 돕니다. 다음 명령을 보내면 "
            "끝났을 때 나머지 출력을 함께 보여 주고, 아직 돌면 그렇다고 알립니다. 멈춘 것이면 「세션 다시 시작」."))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"PowerShell execution failed: {e}")


@router.post("/system/powershell/reset")
def reset_powershell_session(db: Session = Depends(get_db), admin: ApiKey = Depends(require_admin)):
    """서버 연결의 PowerShell 세션 다시 시작 — 멈춘 명령째 끝내고, 다음 명령이 새 세션을 띄운다(관리자)."""
    from ..services import powershell_daemon  # noqa: PLC0415

    try:
        result = powershell_daemon.shared_daemon().reset()
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    audit.record(db, admin.name, "powershell.reset", "-", result)
    return result


# 브라우저는 WebSocket 핸드셰이크에 임의 헤더를 붙일 수 없다. 쿼리스트링으로 받으면
# IIS/ARR 접근 로그에 관리자 키가 그대로 남으므로, 표준으로 보낼 수 있는 자리인
# 서브프로토콜로 받는다: new WebSocket(url, ["paas-terminal", "paas-key." + key]).
# 서버는 비밀값이 아닌 "paas-terminal" 쪽을 골라 되돌려 준다.
WS_SUBPROTOCOL = "paas-terminal"
WS_KEY_PREFIX = "paas-key."
# 이보다 빨리 끝난 세션은 사용자가 나간 것이 아니라 셸이 뜨지 못한 것으로 본다.
SHORT_SESSION_SECONDS = 3.0


@router.get("/system/terminal/support")
def terminal_support(_: ApiKey = Depends(require_admin)):
    """터미널 버튼을 보일지 — 셸을 띄워 보지 않고 OS·빌드만 본다(화면을 열 때마다 부른다)."""
    from ..services import pty_terminal  # noqa: PLC0415

    return pty_terminal.support()


@router.get("/system/terminal/preflight")
def terminal_preflight(_: ApiKey = Depends(require_admin)):
    """터미널이 안 열릴 때 원인을 서버 쪽에서 먼저 가른다.

    WebSocket 핸드셰이크가 프록시에 막히면 브라우저는 이유를 알려주지 않는다 — 닫힘
    코드 1006 하나뿐이고, 그건 "서버가 PTY를 못 연다"와 "IIS가 업그레이드를 안 넘긴다"를
    구분하지 못한다. 여기가 ok인데 소켓이 안 열리면 원인은 서버가 아니라 그 사이다
    (IIS의 WebSocket Protocol 기능이 꺼져 있는 경우가 대부분).
    """
    from ..services import pty_terminal  # noqa: PLC0415

    settings = get_settings()
    result = pty_terminal.probe(settings.pty_shell, settings.pty_backend)
    if result["ok"]:
        hint = ("서버는 셸을 열 수 있습니다. 그래도 터미널이 안 열리면 서버에서"
                " infra/terminal-doctor.ps1 -Key <관리자키> -Proxy <브라우저 주소>를"
                " 돌려 보세요 — 백엔드 직접과 앞단 경유를 비교해 어디가 막혔는지"
                " 짚어 줍니다. 참고로 이 점검은 셸을 열었다 닫을 뿐이라, 창 크기 조정"
                " 같은 세션 중 동작까지 보증하지는 않습니다.")
    elif not result["websocket_library"]:
        # 여기가 비면 IIS를 아무리 고쳐도 안 된다 — 소켓이 서버에 닿아도 404가 난다.
        hint = ("IIS보다 여기가 먼저입니다. 이 상태에서는 프록시 설정과 무관하게"
                " 터미널 소켓이 404로 떨어집니다.")
    else:
        hint = ("이 서버에서 셸을 열지 못했습니다. Windows Server 2016은 ConPTY가 없으므로"
                " PAAS_PTY_BACKEND=winpty를 지정해 보세요.")
    result["hint"] = hint
    return result


@router.websocket("/system/powershell/ws")
async def powershell_websocket_terminal(
    websocket: WebSocket,
    db: Session = Depends(get_db),
):
    """admin 전용 실시간 터미널 — 셸을 PTY에 붙여 바이트를 그대로 중계한다.

    예전에는 명령 한 줄을 받아 끝날 때까지 기다렸다가 출력을 통째로 돌려줬다. 그래서
    되묻는 명령(Read-Host, git commit, python REPL)이 멈추고, Ctrl+C가 없고, 30초를 넘는
    작업은 진행 상황을 볼 수 없었다. PTY로 바꾸면 그 셋이 한 번에 풀린다
    (services/pty_terminal.py — Server 2016은 ConPTY가 없어 winpty 백엔드를 쓴다).

    **인증은 accept 전에 끝낸다.** 셸을 열어 두고 나중에 확인하면 이미 늦다 — 이 엔드포인트는
    관리자 셸을 그대로 내주므로 판정은 REST와 같은 경로(security.resolve_token)를 쓴다.

    프로토콜: 클라이언트→서버는 JSON({"type":"input"|"resize"}), 서버→클라이언트는 터미널
    출력 그대로. 입력을 JSON으로 감싸는 이유는 키 입력과 창 크기 변경을 구분해야 하는데,
    키 입력에는 어떤 바이트든 올 수 있어 구분자를 둘 자리가 없기 때문이다.
    """
    import asyncio  # noqa: PLC0415
    import json as _json  # noqa: PLC0415
    import os  # noqa: PLC0415
    import time  # noqa: PLC0415

    from ..services import pty_terminal  # noqa: PLC0415

    offered = [p.strip() for p in
               websocket.headers.get("sec-websocket-protocol", "").split(",") if p.strip()]
    token = next((p[len(WS_KEY_PREFIX):] for p in offered if p.startswith(WS_KEY_PREFIX)), "")
    key = resolve_token(db, token) if token else None
    if key is None or not key.is_admin:
        await websocket.close(code=1008)  # policy violation
        return

    await websocket.accept(subprotocol=WS_SUBPROTOCOL if WS_SUBPROTOCOL in offered else None)
    settings = get_settings()
    cwd_dir = os.path.abspath(settings.powershell_start_dir) if settings.powershell_start_dir else None

    try:
        terminal = await asyncio.to_thread(
            pty_terminal.PtyTerminal,
            [settings.pty_shell],
            cwd=cwd_dir,
            backend=pty_terminal.backend_code(settings.pty_backend),
        )
    except pty_terminal.PtyUnavailable as e:
        # 빈 화면만 남기지 않는다 — 무엇을 하면 되는지 터미널에 그대로 찍어 준다.
        await websocket.send_text(f"\r\n[터미널을 열 수 없습니다] {e}\r\n")
        await websocket.close()
        return

    audit.record(db, key.name, "powershell.ws_open", "terminal",
                 {"shell": settings.pty_shell, "backend": settings.pty_backend or "auto"})

    # 세션이 왜 끝났는지 담아 둔다. 이유 없이 끊기면 서버·프록시·셸 중 어디가 문제인지
    # 밖에서 가릴 방법이 없다 — 화면에는 "열리자마자 끝났습니다"만 남고 preflight는
    # 계속 OK라고 답한다(그 조합으로 한참 헤맸다).
    session_error: dict[str, str] = {}

    async def pump_output() -> None:
        """PTY 읽기는 블로킹이라 스레드에서 돌린다 — 이벤트 루프를 잡으면 입력이 막힌다."""
        while True:
            try:
                chunk = await asyncio.to_thread(terminal.read)
            except Exception as e:  # noqa: BLE001 — 백엔드마다 예외 종류가 제각각이다
                # 여기서 예외가 그냥 올라가면 세션은 끝나는데 이유가 어디에도 안 남는다.
                # pywinpty의 read는 EOFError 말고도 던진다.
                session_error["reason"] = f"셸 출력을 읽지 못했습니다: {type(e).__name__}: {e}"
                return
            if not chunk:
                return
            await websocket.send_text(chunk)

    async def pump_input() -> None:
        while True:
            raw = await websocket.receive_text()
            try:
                message = _json.loads(raw)
            except ValueError:
                continue  # 규약에 없는 프레임은 무시한다(셸에 흘려보내지 않는다)
            kind = message.get("type")
            if kind == "input":
                try:
                    terminal.write(str(message.get("data", "")))
                except Exception as e:  # noqa: BLE001 — 백엔드마다 예외 종류가 다르다
                    # 셸이 이미 사라진 것이다. 세션은 끝나지만 조용히 끝내지는 않는다.
                    session_error["reason"] = f"셸에 입력을 전달하지 못했습니다: {type(e).__name__}: {e}"
                    return
            elif kind == "resize":
                # **창 크기는 부가 기능이다.** 여기서 난 예외가 입력 펌프를 죽이면
                # 브라우저가 열자마자 보내는 resize 때문에 **접속 즉시 끊긴다** — 그런데
                # 셸은 멀쩡하므로 종료코드도 없고, 화면에는 이유 없이 "열리자마자
                # 끝났습니다"만 남는다. 진단은 통과하는데 브라우저만 죽는, 가장 찾기
                # 어려운 모양이 된다(실제로 그렇게 겪었다). 실패해 봐야 줄바꿈이
                # 어긋날 뿐이므로 삼킨다.
                try:
                    terminal.resize(int(message["cols"]), int(message["rows"]))
                except Exception:  # noqa: BLE001 — pywinpty는 ValueError를 던지지 않는다
                    pass

    output_task = asyncio.create_task(pump_output())
    input_task = asyncio.create_task(pump_input())
    opened_at = time.monotonic()
    try:
        # 둘 중 하나라도 끝나면 세션이 끝난 것이다(셸 종료 또는 연결 끊김).
        done, _ = await asyncio.wait({output_task, input_task},
                                     return_when=asyncio.FIRST_COMPLETED)
        # 열자마자 끝났으면 사용자가 나간 것이 아니라 **셸이 뜨지 못한 것**이다. 둘을
        # 구분하지 않으면 화면에는 "세션이 끝났습니다"만 남아서, 서버는 이유(종료코드)를
        # 알면서도 말해 주지 않는 꼴이 된다 — Server 2016에서 ConPTY가 자동 선택돼 셸이
        # 즉시 죽는 것이 이 기능의 주된 실패 모양이라 그대로 두면 원인을 찾을 수 없다.
        # 출력 펌프가 먼저 끝났다 = 셸이 죽었다. 입력 펌프가 먼저면 브라우저가 나간
        # 것이라 보낼 곳이 이미 없다.
        alive_seconds = time.monotonic() - opened_at
        status = terminal.exit_status()
        reason = session_error.get("reason", "")
        if reason:
            await websocket.send_text(f"\r\n[{reason}]\r\n")
        elif output_task in done and status is not None and alive_seconds < SHORT_SESSION_SECONDS:
            reason = f"셸이 바로 종료했습니다(종료코드 {status})"
            await websocket.send_text(
                f"\r\n[{reason}] '{settings.pty_shell}'을(를) 실행할 수 없습니다."
                " Windows Server 2016은 ConPTY가 없으므로 PAAS_PTY_BACKEND=winpty를"
                " 지정해 보세요(현재 백엔드: "
                f"{settings.pty_backend or 'auto'}).\r\n"
            )
        elif output_task in done:
            reason = f"셸이 종료했습니다(종료코드 {status})"
        else:
            reason = "브라우저가 연결을 끊었습니다"
        # **서버에도 남긴다.** 지금까지는 세션이 죽어도 서버 쪽에 아무 흔적이 없어서,
        # "화면에는 이렇게 나온다"는 전언만으로 원인을 좁혀야 했다. 한 줄이면 다음부터는
        # 서버 로그에서 바로 읽힌다(nssm이 서비스 stdout을 로그 파일로 받는다).
        print(f"[paas] terminal session ended after {alive_seconds:.1f}s "
              f"— {reason} (shell={settings.pty_shell}, "
              f"backend={settings.pty_backend or 'auto'}, user={key.name})")
    finally:
        # **셸을 먼저 끝낸다.** 출력 펌프는 블로킹 읽기 안에 있어서 cancel로는 깨울 수
        # 없고, 셸이 죽어야 그 읽기가 돌아온다 — 순서를 뒤집으면 출력이 없는 채로
        # 끊긴 세션에서 스레드가 그대로 묶인다. close는 kill·waitpid뿐이라 짧다.
        terminal.close()
        for task in (output_task, input_task):
            task.cancel()
        # 연결이 끊기면 셸도 끝낸다 — 남겨 두면 셸 프로세스가 계속 쌓인다.


def _server_log_dir():
    """서버 로그 폴더 — 플랫폼 실행 경로 하위의 logs/.

    배포 빌드 로그(PAAS_BUILD_LOG_DIR)와는 다른 것이다. 그쪽은 배포 레코드마다
    자기 로그를 따로 보여준다(api/projects.py의 deployment_build_log).
    """
    from pathlib import Path  # noqa: PLC0415

    return (get_settings().resolved_repo_root / "logs").resolve()


# 서버 로그로 인정하는 확장자. **.log을 포함한다** — SW 업데이트가 남기는 sw-update.log가
# 그 확장자이고, 그 로그는 "업데이트가 왜 적용되지 않았나"를 아는 유일한 창구다. 예전에는
# .txt만 허용해서, sw_update의 설명("콘솔 서버 로그 탭에서 읽는다")과 실제가 어긋났다 —
# pip 설치가 조용히 실패해도(실측: pypdf가 설치되지 않음) 확인할 방법이 없었다.
SERVER_LOG_SUFFIXES = (".txt", ".log")


@router.get("/system/server-logs")
def list_server_log_files(
    _: ApiKey = Depends(require_admin),
):
    """실행 경로 하위 logs/의 서버 로그 파일 목록을 최신순으로 반환한다(.txt·.log)."""
    try:
        log_dir = _server_log_dir()
        if not log_dir.exists():
            log_dir.mkdir(parents=True, exist_ok=True)
            return {"files": [], "log_dir": str(log_dir)}

        txt_files = []
        for entry in log_dir.rglob("*"):
            if entry.suffix.lower() not in SERVER_LOG_SUFFIXES:
                continue
            try:
                if entry.is_file():
                    stat = entry.stat()
                    rel_path = entry.relative_to(log_dir).as_posix()
                    txt_files.append({
                        "filename": entry.name,
                        "relative_path": rel_path,
                        "size_bytes": stat.st_size,
                        "mtime": stat.st_mtime,
                    })
            except Exception:
                continue

        txt_files.sort(key=lambda x: x["mtime"], reverse=True)
        return {"files": txt_files, "log_dir": str(log_dir)}
    except Exception as e:
        return {"files": [], "log_dir": "", "error": str(e)}


@router.post("/system/restart")
def restart_backend_service(
    request: Request,
    db: Session = Depends(get_db),
    admin: ApiKey = Depends(require_admin),
):
    """백엔드 자기 재시작 — 서비스로 등록돼 있으면 서비스 재시작, 아니면 uvicorn 재기동.

    **포트를 추측하지 않는다.** 이 요청을 받은 소켓의 실제 바인딩 포트를 읽어 그대로
    다시 띄운다(services/selfrestart.bound_port). 예전에는 8000으로 하드코딩돼 있어,
    이 버튼을 누르면 7000에서 돌던 백엔드가 죽고 새 프로세스가 8000에 떠서 콘솔·IIS가
    보는 자리에서 백엔드가 사라졌다. 덤으로 8000을 쓰던 무관한 프로세스까지 죽였다.
    유닉스 소켓(--uds)으로 떠 있으면 포트가 없으므로 서비스 재시작만 가능하다.

    self-kill 방지: 재시작 작업은 paas와 분리된 독립 프로세스로 넘긴다
    (services/selfrestart.launch) — paas가 내려가도 끝까지 진행된다.
    """
    import os  # noqa: PLC0415
    import sys  # noqa: PLC0415
    import threading  # noqa: PLC0415

    from ..services import selfrestart  # noqa: PLC0415

    settings = get_settings()
    repo_dir = str(settings.resolved_repo_root)
    services = [s.strip() for s in settings.sw_update_services.split(",") if s.strip()]
    port = selfrestart.bound_port(request.scope)
    if port is None and not services:
        raise HTTPException(
            status_code=409,
            detail=("바인딩된 TCP 포트를 알 수 없고(유닉스 소켓 기동) 재시작할 서비스도 "
                    "지정되지 않았습니다 — PAAS_SW_UPDATE_SERVICES를 설정하세요."),
        )

    script = selfrestart.restart_script(
        services=services, host=settings.bind_host, port=port or 0, repo_root=repo_dir,
    )
    try:
        selfrestart.launch(script, cwd=repo_dir)
        audit.record(db, getattr(admin, "name", "admin"), "system.restart", "backend_service",
                     {"py_exe": sys.executable, "port": port, "host": settings.bind_host,
                      "services": services})

        # 옛 프로세스가 포트를 놓아 줘야 새 프로세스가 잡을 수 있다. 응답을 먼저 보내고
        # 빠진다 — selfrestart.SETTLE_SECONDS가 이보다 길게 잡혀 있다.
        threading.Timer(2.5, lambda: os._exit(0)).start()

        return {
            "status": "restarting",
            "message": (f"백엔드를 재시작합니다 — 서비스({', '.join(services) or '없음'})가 "
                        f"등록돼 있으면 서비스 재시작, 없으면 {settings.bind_host}:{port}로 "
                        "uvicorn 재기동합니다."),
            "error": None,
            "executable": sys.executable,
            "port": port,
            "services": services,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to schedule service restart: {e}")


@router.post("/system/sw-update")
def sw_update(
    db: Session = Depends(get_db),
    admin: ApiKey = Depends(require_admin),
):
    """SW 업데이트: git pull → 콘솔 재빌드 → paas·console Windows 서비스 재시작.

    **콘솔은 여기서 빌드한다.** 배포되는 *프로젝트*의 환경설정은 배포 파이프라인의
    책임이지만(windows_service 런타임의 start.cmd, Docker 런타임의 이미지 빌드),
    콘솔은 플랫폼 자신이라 그런 파이프라인이 없다 — `npm run build` 산출물을 백엔드가
    /console에 정적 서빙할 뿐이다. 그래서 git pull만 하면 콘솔 의존성이 늘었을 때
    아무도 설치하지 않고, 빌드가 실패해도 **예전 dist가 그대로 서빙돼** 업데이트가 안
    된 것이 드러나지 않는다(실제로 겪었다 — xterm 의존성 추가 후 "failed to resolve
    import"). npm이 없거나 콘솔 소스가 없는 설치본에서는 건너뛴다.

    **파이썬 의존성도 여기서 설치한다.** 예전에는 "가상환경 위치가 설치본마다 달라
    잘못된 인터프리터에 설치하면 조용히 어긋난다"는 이유로 하지 않았는데, 그 위험은
    sys.executable을 쓰면 사라진다 — 지금 도는 프로세스 자신의 인터프리터가 정답이고
    그건 이 프로세스만 확실히 안다. 실제로 uvicorn[standard]가 빠진 채로 돌아 콘솔
    터미널이 조용히 죽는 일을 겪었고, 그때 "어느 파이썬에 설치해야 하나"가 문제였다.

    윈도우에서는 이미 적재된 확장 모듈(.pyd)을 덮어쓰려 하면 실패할 수 있다 — 새 패키지
    설치는 문제없고, 실패해도 로그에 남기고 재시작까지는 진행한다.

    출력은 logs/sw-update.log에 남긴다. 이 스크립트는 분리된 프로세스라 stdout이 어디에도
    닿지 않는데, 그러면 실패했는지조차 알 수 없다 — 콘솔 "서버 로그" 탭에서 읽는다.

    Restart-Service가 paas 서비스(현재 프로세스)를 stop→start 하므로, paas의 Job에서 분리된
    독립 PowerShell 프로세스(run_detached_script)로 띄워 백엔드가 내려가도 업데이트가 끝까지
    진행되게 한다(self-kill 방지).
    """
    import sys  # noqa: PLC0415
    from pathlib import Path  # noqa: PLC0415

    from ..services import powershell_daemon  # noqa: PLC0415

    settings = get_settings()
    repo_dir = str(settings.resolved_repo_root)
    services = [s.strip() for s in settings.sw_update_services.split(",") if s.strip()]
    if not services:
        raise HTTPException(status_code=400, detail="PAAS_SW_UPDATE_SERVICES가 비어 있습니다.")

    escaped_repo = repo_dir.replace("'", "''")
    restart_lines = "".join(
        f"Restart-Service -Name '{s.replace(chr(39), chr(39) * 2)}' -Force -ErrorAction SilentlyContinue; "
        for s in services
    )
    log_dir = _server_log_dir()
    escaped_log_dir = str(log_dir).replace("'", "''")
    escaped_log = str(log_dir / "sw-update.log").replace("'", "''")
    escaped_console = str(Path(repo_dir) / "console").replace("'", "''")
    escaped_requirements = str(Path(repo_dir) / "requirements.txt").replace("'", "''")
    # 지금 이 프로세스를 돌리는 인터프리터 — "어느 venv인가"를 물어볼 필요가 없는
    # 유일한 답이다(서비스가 uvicorn.exe로 떠 있어도 그 venv의 python.exe가 나온다).
    escaped_python = sys.executable.replace("'", "''")

    update_script = (
        "$ErrorActionPreference = 'Continue'; "
        f"New-Item -ItemType Directory -Force -Path '{escaped_log_dir}' | Out-Null; "
        f"Start-Transcript -Path '{escaped_log}' -Force | Out-Null; "
        f"Set-Location '{escaped_repo}'; "
        # **git pull을 그냥 부르지 않는다.** 설치본의 체크아웃 브랜치에 upstream이 없으면
        # (실측: 서버는 master인데 원격 브랜치는 main이다) pull은 fetch만 하고
        # "There is no tracking information for the current branch"로 끝난다 — 그런데
        # 스크립트는 그대로 진행해 **갱신 전 파일로** pip·npm을 돌리고 서비스를 재시작한다.
        # 업데이트한 줄 알았는데 아무것도 바뀌지 않는 상태가 그렇게 만들어졌다.
        # fetch 후 upstream(없으면 origin/main)으로 fast-forward만 한다 — 로컬 커밋을
        # 만들거나 강제로 덮어쓰지 않는다(그건 사람이 판단할 일이다).
        "Write-Host '[SW Update] git fetch...'; "
        "git fetch origin; "
        # **콘솔 lockfile만은 되돌린다.** 서버에서 바뀌는 길은 이 스크립트의 npm install뿐인데,
        # 그 변경이 남아 있으면 아래 fast-forward가 "로컬 변경이 덮어써진다"로 실패하고 업데이트가
        # 거기서 멈춘다 — 실측으로 50a73d2에서 다섯 커밋이 그렇게 쌓였다. 설치 뒤에도 되돌리지만
        # (아래), 그 전에 남은 것이 있을 수 있다. 사람이 고친 파일이 아니니 판단할 것이 없다.
        "if (git status --porcelain -- console/package-lock.json) { "
        "  Write-Host '[SW Update] 지난 npm이 바꾼 console/package-lock.json을 되돌립니다'; "
        "  git checkout -- console/package-lock.json; } "
        "$ref = (git rev-parse --abbrev-ref --symbolic-full-name '@{u}' 2>$null); "
        "if (-not $ref) { $ref = 'origin/main'; "
        "  Write-Host '[SW Update] 현재 브랜치에 upstream이 없어 origin/main으로 맞춥니다'; } "
        "Write-Host \"[SW Update] merge --ff-only $ref\"; "
        "git merge --ff-only $ref; "
        "if ($LASTEXITCODE -ne 0) { "
        "  Write-Host '[SW Update] !! 코드를 갱신하지 못했습니다(fast-forward 불가) — "
        "로컬 변경이나 브랜치 분기를 확인하세요. 재시작하지 않고 멈춥니다.'; "
        "  Stop-Transcript | Out-Null; exit 1; } "
        "Start-Sleep -Seconds 1; "
        # 파이썬 의존성 — 지금 도는 프로세스의 인터프리터로 설치한다(어느 venv인지
        # 물어볼 필요가 없다). 재시작 전에 해야 새 의존성이 다음 기동에 반영된다.
        f"if (Test-Path '{escaped_requirements}') {{ "
        "  Write-Host '[SW Update] pip install...'; "
        f"  & '{escaped_python}' -m pip install -r '{escaped_requirements}'; "
        "  if ($LASTEXITCODE -ne 0) { "
        "    Write-Host '[SW Update] !! pip install 실패 — 적재 중인 모듈은 덮어쓰지 못할 수 있습니다'; } "
        "} "
        # 서버 스캔의 브라우저(Playwright 내장 Chromium) — 이미 있으면 건너뛴다. 못 받아도(사내망) 멈추지 않는다:
        # 스캔은 서버에 설치된 Edge·Chrome으로 띄운다(infosource._launch).
        "Write-Host '[SW Update] playwright install --only-shell chromium...'; "
        f"& '{escaped_python}' -m playwright install --only-shell chromium; "
        "if ($LASTEXITCODE -ne 0) { "
        "  Write-Host '[SW Update] 내장 브라우저를 받지 못했습니다 — 서버 스캔은 설치된 Edge·Chrome으로 돕니다'; } "
        # **스키마도 올린다.** 코드만 당기면 컬럼이 늘어난 화면이 500으로 죽는다 — 플랫폼은
        # 기동 시 그 사실을 경고로 말하지만(main.py의 schema_missing), 경고를 읽고 alembic을
        # 손으로 돌리는 일은 잊힌다. 실측으로 세 컬럼이 그렇게 빠져 있었다
        # (llm_providers.aws_profile · projects.start_scripts · build_tasks.number).
        # 마이그레이션은 앞으로만 간다(추가 위주) — 실패하면 크게 남기고 재시작은 진행한다:
        # 서비스를 내려 둔 채 사람을 기다리는 것이 더 나쁘다.
        "Write-Host '[SW Update] alembic upgrade head...'; "
        f"& '{escaped_python}' -m alembic upgrade head; "
        "if ($LASTEXITCODE -ne 0) { "
        "  Write-Host ''; "
        "  Write-Host '[SW Update] !!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!'; "
        "  Write-Host '[SW Update] !! alembic 실패 — DB 스키마가 코드보다 뒤처집니다. 위 오류를 보세요.'; "
        "  Write-Host '[SW Update] !! 재시작 뒤 콘솔 맨 위에 경고가 뜹니다(/paas/health의 schema_revision).'; "
        "  Write-Host '[SW Update] !!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!'; "
        "  Write-Host ''; } "
        f"& '{escaped_python}' -m alembic current; "
        # 콘솔은 플랫폼 자신이라 배포 파이프라인이 없다 — 여기서 빌드하지 않으면
        # 의존성이 늘었을 때 예전 dist가 조용히 계속 서빙된다.
        f"if (Test-Path '{escaped_console}\package.json') {{ "
        "  if (Get-Command npm -ErrorAction SilentlyContinue) { "
        f"    Push-Location '{escaped_console}'; "
        # npm install — **npm ci를 쓰지 않는다.** ci는 node_modules를 통째로 지우는데, 콘솔 서비스
        # (vite 개발 서버)가 떠 있으면 윈도우가 esbuild.exe를 잠가 지우지 못하고(EPERM)
        # node_modules가 반쯤 지워진 채 남는다. install은 바뀐 것만 더한다. 대신 lockfile을
        # 서버의 npm 판에 맞춰 다시 쓰므로, 설치 직후 커밋된 것으로 되돌려 git을 깨끗이 둔다.
        "    Write-Host '[SW Update] console: npm install...'; "
        "    npm install; "
        "    if ($LASTEXITCODE -ne 0) { "
        "      Write-Host '[SW Update] !! npm install 실패 — 새 패키지가 없으면 콘솔이 그 화면에서 깨집니다'; } "
        "    git checkout -- package-lock.json; "
        # **dist에 바로 빌드하지 않는다.** vite는 빌드를 시작하면서 dist를 비운다 — 그동안(설치·빌드 내내)
        # /console/에 index.html이 없어 404가 나고(실측: GPAX 북마크가 연 창이 「페이지를 찾을 수 없음」),
        # 빌드가 중간에 실패하면 dist가 빈 채로 남아 콘솔이 내려간다. 옆 폴더에 빌드하고, index.html이
        # 생겼을 때만 바꿔 끼운다(이름 바꾸기 두 번 — 틈이 없다시피 하다). 실패하면 예전 dist가 그대로 남는다.
        "    Write-Host '[SW Update] console: npm run build (dist.next에 빌드한 뒤 바꿔 끼웁니다)...'; "
        "    if (Test-Path 'dist.next') { Remove-Item 'dist.next' -Recurse -Force -ErrorAction SilentlyContinue }; "
        "    npm run build -- --outDir dist.next --emptyOutDir; "
        "    if ($LASTEXITCODE -eq 0 -and (Test-Path 'dist.next/index.html')) { "
        "      if (Test-Path 'dist.old') { Remove-Item 'dist.old' -Recurse -Force -ErrorAction SilentlyContinue }; "
        "      if (Test-Path 'dist') { Rename-Item 'dist' 'dist.old' -ErrorAction SilentlyContinue }; "
        "      Rename-Item 'dist.next' 'dist' -ErrorAction SilentlyContinue; "
        # 바꿔 끼우기가 막혔으면(파일이 잠겨 이름을 못 바꿨으면) 예전 것을 되돌려 놓는다 — 콘솔이 비지 않게.
        "      if (-not (Test-Path 'dist/index.html') -and (Test-Path 'dist.old/index.html')) { "
        "        Write-Host '[SW Update] !! 새 dist로 바꾸지 못해 예전 dist를 되돌렸습니다'; "
        "        if (Test-Path 'dist') { Remove-Item 'dist' -Recurse -Force -ErrorAction SilentlyContinue }; "
        "        Rename-Item 'dist.old' 'dist'; } "
        "      else { Write-Host '[SW Update] console: 새 dist로 바꿨습니다'; "
        "        Remove-Item 'dist.old' -Recurse -Force -ErrorAction SilentlyContinue; } "
        "    } else { "
        "      Write-Host '[SW Update] !! 콘솔 빌드 실패 — 이전 dist가 그대로 서빙됩니다'; "
        "      Remove-Item 'dist.next' -Recurse -Force -ErrorAction SilentlyContinue; } "
        "    Pop-Location; "
        "  } else { Write-Host '[SW Update] npm이 없어 콘솔 빌드를 건너뜁니다'; } "
        "} else { Write-Host '[SW Update] 콘솔 소스가 없어 빌드를 건너뜁니다'; } "
        "Write-Host '[SW Update] Restarting services...'; "
        + restart_lines
        + "Stop-Transcript | Out-Null; "
    )

    try:
        powershell_daemon.run_detached_script(update_script, cwd=repo_dir)
        audit.record(db, getattr(admin, "name", "admin"), "system.sw_update", "backend_service",
                     {"repo_dir": repo_dir, "services": services})
        return {
            "status": "updating",
            "message": (f"git pull → 의존성 설치 → 콘솔 재빌드 →"
                        f" 서비스 {', '.join(services)} 재시작을 시작했습니다."
                        " 진행 상황은 서버 로그의 sw-update.log에서 볼 수 있습니다."),
            "error": None,
            "services": services,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to schedule SW update: {e}")


@router.get("/system/server-logs/content")
def get_server_log_content(
    filename: str,
    tail_lines: int = 1000,
    _: ApiKey = Depends(require_admin),
):
    """실행 경로 하위 logs/의 .txt 로그 파일 내용을 파일 끝(Tail)을 기본으로 반환한다."""
    log_dir = _server_log_dir()
    target_path = (log_dir / filename).resolve()

    # 문자열 startswith로 비교하면 형제 디렉터리(logs-old 등)가 통과한다 — 경로 단위로 본다.
    if not target_path.is_relative_to(log_dir):
        raise HTTPException(status_code=403, detail="Access denied: outside log directory")
    # 목록과 같은 범위로 맞춘다 — 목록에 보이는데 열리지 않으면 고장으로 보인다.
    if target_path.suffix.lower() not in SERVER_LOG_SUFFIXES:
        raise HTTPException(
            status_code=403,
            detail=f"Access denied: {' · '.join(SERVER_LOG_SUFFIXES)} only")

    if not target_path.is_file():
        raise HTTPException(status_code=404, detail=f"Log file '{filename}' not found")

    try:
        content_full = target_path.read_text(encoding="utf-8", errors="replace")
        lines = content_full.splitlines()
        tail_content = "\n".join(lines[-tail_lines:]) if len(lines) > tail_lines else content_full
        return {
            "filename": filename,
            "total_lines": len(lines),
            "tail_lines": tail_lines,
            "content": tail_content,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to read log file: {e}")
