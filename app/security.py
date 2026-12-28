import hashlib
import hmac
import secrets
from datetime import timedelta, timezone

from cryptography.fernet import Fernet, MultiFernet
from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_db
from .models import ApiKey, McpToken, Project, UserAccount, UserSession, utcnow

_fernet: Fernet | None = None


def _load_key_from_openbao() -> str:
    """OpenBao KV v2에서 Fernet 키 로드 (갭5). 실패는 명확한 에러 — 임시 키 침묵 생성 금지."""
    import httpx  # noqa: PLC0415

    settings = get_settings()
    url = f"{settings.openbao_url.rstrip('/')}/v1/{settings.openbao_key_path.strip('/')}"
    try:
        res = httpx.get(url, headers={"X-Vault-Token": settings.openbao_token}, timeout=10)
    except Exception as e:
        raise RuntimeError(f"OpenBao 연결 실패: {e}") from e
    if res.status_code != 200:
        raise RuntimeError(f"OpenBao 키 조회 실패 (HTTP {res.status_code}): {settings.openbao_key_path}")
    key = res.json().get("data", {}).get("data", {}).get("key", "")
    if not key:
        raise RuntimeError(f"OpenBao 응답에 data.data.key 없음: {settings.openbao_key_path}")
    return key


def get_fernet() -> MultiFernet:
    """암호화는 첫 키(현행), 복호화는 구 키까지 시도 — 키 회전(후속2) 지원."""
    global _fernet
    if _fernet is None:
        settings = get_settings()
        if settings.openbao_url:
            key = _load_key_from_openbao()
        else:
            key = settings.fernet_key
            if not key:
                # 운영에서는 PAAS_FERNET_KEY 고정 또는 OpenBao 사용 — 미설정 시 재기동마다 복호화 불가
                key = Fernet.generate_key().decode()
        keys = [Fernet(key.encode())]
        for old in settings.fernet_keys_old.split(","):
            old = old.strip()
            if old:
                keys.append(Fernet(old.encode()))
        _fernet = MultiFernet(keys)
    return _fernet


def rotate_token(token: str) -> str:
    """구 키로 암호화된 토큰을 현행 키로 재암호화."""
    return get_fernet().rotate(token.encode()).decode()


def encrypt_value(plain: str) -> str:
    return get_fernet().encrypt(plain.encode()).decode()


def decrypt_value(token: str) -> str:
    return get_fernet().decrypt(token.encode()).decode()


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def issue_key() -> str:
    return "paas_" + secrets.token_urlsafe(32)


# --- 비밀번호 (사람이 정한 값) ---
#
# API 키는 256비트 난수라 sha256으로 충분하지만, 비밀번호는 추측 가능한 공간에 있어서
# 빠른 해시로는 못 지킨다. 솔트 + 메모리 하드 KDF가 필요하다. scrypt는 표준 라이브러리에
# 있어 폐쇄망 설치에 의존성을 늘리지 않는다(argon2를 쓰려면 argon2-cffi 추가 필요).
_SCRYPT_N = 2 ** 14  # 약 16MiB, 한 번 검증에 수십 ms
_SCRYPT_R = 8
_SCRYPT_P = 1


def hash_password(plain: str) -> str:
    """scrypt$n$r$p$salt$hash — 파라미터를 함께 저장해 나중에 세기를 올릴 수 있다."""
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(plain.encode(), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=32)
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${dk.hex()}"


def verify_password(plain: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt_hex, hash_hex = stored.split("$")
        if scheme != "scrypt":
            return False
        dk = hashlib.scrypt(
            plain.encode(), salt=bytes.fromhex(salt_hex),
            n=int(n), r=int(r), p=int(p), dklen=len(hash_hex) // 2,
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(dk.hex(), hash_hex)


def issue_session_token() -> str:
    """로그인 세션 토큰 — 비밀번호에서 유도되지 않는 난수라 폐기·만료할 수 있다."""
    return "paass_" + secrets.token_urlsafe(32)


def verify_webhook_signature(secret: str, body: bytes, signature: str) -> bool:
    """GitHub(X-Hub-Signature-256: 'sha256=<hex>') / Gitea(X-Gitea-Signature: '<hex>') 공용."""
    if not secret or not signature:
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    received = signature.removeprefix("sha256=")
    return hmac.compare_digest(expected, received)


# --- OIDC (Keycloak 호환) — Bearer JWT 검증. API 키 체계와 병행 ---

_jwk_client = None  # PyJWKClient — JWKS 캐시 내장


def _get_jwk_client():
    global _jwk_client
    if _jwk_client is None:
        import jwt  # noqa: PLC0415

        settings = get_settings()
        jwks_url = settings.oidc_jwks_url or (
            settings.oidc_issuer.rstrip("/") + "/protocol/openid-connect/certs"
        )
        _jwk_client = jwt.PyJWKClient(jwks_url)
    return _jwk_client


def _issued_by_our_own_provider(token: str) -> bool:
    """이 토큰이 내장 OIDC Provider가 서명한 것인지 — 토큰 헤더의 kid로 판별한다.

    주소(issuer 설정값)로 비교하지 않는다. oidc_issuer는 "우리가 신뢰하는 발급자"고
    내장 Provider의 주소와는 별개라, 외부 Keycloak을 쓰면서 Provider도 켜 둔 구성에서
    둘을 같다고 보면 Keycloak 토큰을 우리 키로 검증하려 들어 전부 실패한다.

    헤더는 서명 검증 전 값이라 위조할 수 있지만, 여기서는 **어느 키로 검증할지 고르는
    데만** 쓴다 — kid를 우리 것으로 위조해도 이어지는 서명 검증에서 떨어진다(실패 방향).
    """
    settings = get_settings()
    if not settings.oidc_provider_enabled:
        return False
    import jwt  # noqa: PLC0415

    from .services import oidc_provider  # noqa: PLC0415 — 순환 import 회피

    try:
        kid = jwt.get_unverified_header(token).get("kid")
    except jwt.PyJWTError:
        return False
    return bool(kid) and kid == oidc_provider.key_id()


def _verification_key_and_issuer(token: str) -> tuple[object, str]:
    """이 토큰을 검증할 (키, 기대 발급자).

    우리가 서명한 토큰이면 개인키가 이미 디스크에 있으므로 그 공개키를 바로 쓴다 —
    JWKS를 HTTP로 가져오지 않는다. 자기 자신을 공개 주소로 다시 호출하면:
      - 그 주소의 서버 인증서가 안 맞으면(사설 CA·자체 서명·내부 DNS로 다른 호스트에
        연결) TLS 검증에서 실패한다 — "인증서가 일치하지 않는다"는 그 오류다.
      - 기본 JWKS 경로가 Keycloak 규약(/protocol/openid-connect/certs)이라 우리
        엔드포인트(/oauth2/jwks)와 달라 404가 난다.
      - 워커가 자기 요청을 처리하는 도중 자기에게 동기 HTTP 호출을 건다.

    기대 발급자도 함께 정한다. 우리 토큰은 **우리가 발급에 쓴 값**(oidc_provider.issuer())
    으로 검증해야 한다 — oidc_issuer로 검증하면, 백채널 분리처럼 발급 주소가 따로 정해지는
    구성에서 발급값과 검증값이 조용히 어긋나 우리 토큰이 전부 401이 된다.
    외부 발급자(Keycloak 등)일 때만 JWKS를 조회하고 oidc_issuer로 검증한다.
    """
    from .services import oidc_provider  # noqa: PLC0415

    if _issued_by_our_own_provider(token):
        return oidc_provider.public_key_pem(), oidc_provider.issuer()

    settings = get_settings()
    if not settings.oidc_issuer:
        raise HTTPException(status_code=401, detail="OIDC not configured")
    return _get_jwk_client().get_signing_key_from_jwt(token).key, settings.oidc_issuer


def validate_email_domain(email: str) -> bool:
    """PAAS_ALLOWED_EMAIL_DOMAIN 환경변수(기본값: cho-fam.com) 기준 이메일 도메인 검증."""
    allowed = get_settings().allowed_email_domain.strip().lower().lstrip("@")
    if not allowed:
        return True
    if "@" not in email:
        return False
    domain = email.strip().lower().split("@")[-1]
    return domain == allowed or domain.endswith("." + allowed)


def authenticate_bearer(token: str) -> ApiKey:
    """OIDC Access Token 검증 → ApiKey 형태로 매핑 (name=preferred_username, admin=롤 매핑)."""
    import jwt  # noqa: PLC0415

    settings = get_settings()
    # 내장 Provider가 켜져 있으면 우리 토큰은 oidc_issuer 설정 없이도 받는다 —
    # 발급·검증 모두 oidc_provider.issuer()라는 한 값으로 닫힌다.
    from .services import mcp_oauth  # noqa: PLC0415

    if mcp_oauth.is_access_token(token):
        # MCP 액세스 토큰은 MCP 밖(콘솔·배포 API)에서 받지 않는다 — 개인 MCP 토큰과 같은 울타리.
        raise HTTPException(status_code=401, detail="MCP 전용 토큰입니다 — MCP 주소에서만 쓸 수 있습니다.")
    try:
        # 키를 고르다가도 토큰을 읽는다(JWKS의 kid) — 깨진 값이면 여기서 나므로 401로 돌린다.
        key, expected_issuer = _verification_key_and_issuer(token)
    except jwt.PyJWTError as e:
        raise HTTPException(status_code=401, detail=f"invalid bearer token: {e}")
    try:
        options = {"verify_aud": bool(settings.oidc_audience)}
        payload = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            issuer=expected_issuer,
            audience=settings.oidc_audience or None,
            options=options,
        )
    except jwt.PyJWTError as e:
        raise HTTPException(status_code=401, detail=f"invalid bearer token: {e}")

    email = payload.get("email", "")
    if settings.allowed_email_domain and email and not validate_email_domain(email):
        raise HTTPException(
            status_code=403,
            detail=f"only @{settings.allowed_email_domain} email domain accounts are allowed",
        )

    roles = set(payload.get("realm_access", {}).get("roles", []))
    name = payload.get("preferred_username") or payload.get("sub", "oidc-user")
    return ApiKey(name=name, key_hash="", is_admin=settings.oidc_admin_role in roles)


def require_api_key(
    x_api_key: str = Header(default=""),
    authorization: str = Header(default=""),
    db: Session = Depends(get_db),
) -> ApiKey:
    settings = get_settings()
    if not x_api_key and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
        # JWT(헤더.페이로드.서명)면 OIDC 액세스 토큰이다. 그 모양이 아니면 발급 키·세션
        # 토큰을 Bearer로 실어 보낸 것으로 본다 — MCP 규약이 자격증명을
        # `Authorization: Bearer`로 싣기 때문이다(services/mcp_client.py). 사내 MCP
        # 서버(api/mcp_servers.py)는 그 요청을 받는 쪽이라, 여기서 갈라 두지 않으면
        # 플랫폼의 MCP 클라이언트가 플랫폼의 MCP 서버에 401로 막힌다(실측 확인).
        # (플랫폼이 만드는 키에는 점이 없다 — secrets.token_urlsafe.)
        if token.count(".") == 2:
            return _noted(authenticate_bearer(token))
        x_api_key = token
    if not x_api_key:
        raise HTTPException(status_code=401, detail="x-api-key header required")
    key = resolve_token(db, x_api_key)
    if key is None:
        raise HTTPException(status_code=401, detail="invalid api key")
    return _noted(key)


def _noted(key: ApiKey) -> ApiKey:
    """인증된 주체를 이 요청의 관측 그릇에 적는다 — 그 안의 LLM 호출이 llm_calls.actor로 남는다."""
    from .services import telemetry  # noqa: PLC0415 — 순환 import 회피

    telemetry.note_actor(key.name or "")
    return key


def resolve_token(db: Session, token: str) -> ApiKey | None:
    """토큰 하나를 주체로 해석한다. 통하지 않으면 None.

    require_api_key와 WebSocket 인증(api/system.py의 PowerShell 터미널)이 **같은** 판정을
    쓰기 위해 따로 뺐다 — 인증 경로가 둘로 갈리면 한쪽만 고쳐 놓고 뚫린 채로 남는다.
    """
    settings = get_settings()
    # 1. 관리자 API 키 일치 여부 검증
    if settings.admin_api_key and hmac.compare_digest(token, settings.admin_api_key):
        return ApiKey(name="bootstrap-admin", key_hash="", is_admin=True)

    # 2. DB hash_key 일치 검증
    row = db.execute(select(ApiKey).where(ApiKey.key_hash == hash_key(token))).scalar_one_or_none()
    if row is not None:
        return row

    # 3. 로그인 세션 토큰 (사람 계정) — 만료된 토큰은 통과시키지 않는다.
    session = db.execute(
        select(UserSession).where(UserSession.token_hash == hash_key(token))
    ).scalar_one_or_none()
    if session is not None:
        expires = session.expires_at
        if expires.tzinfo is None:  # SQLite는 tz를 보존하지 않음 (services/preview.py와 동일)
            expires = expires.replace(tzinfo=timezone.utc)
        if expires <= utcnow():
            db.delete(session)
            db.commit()
            return None
        return ApiKey(name=session.email, key_hash="", is_admin=session.is_admin)

    # 계정명·길이 기반 인정은 두지 않는다 — 계정명은 감사 로그와 콘솔에 그대로 노출되는
    # 공개 식별자라 비밀값이 아니다. 인증은 관리자 키(1), 발급된 키의 해시(2),
    # 로그인 세션 토큰(3)으로만 성립한다.
    return None


MCP_TOKEN_TTL = timedelta(days=90)


def issue_mcp_token(db: Session, email: str, label: str, is_admin: bool) -> str:
    """개인 MCP 토큰을 발급하고 **원문을 한 번만** 돌려준다(해시만 저장한다)."""
    token = secrets.token_urlsafe(32)
    db.add(McpToken(
        token_hash=hash_key(token), email=email, label=label[:128], is_admin=is_admin,
        expires_at=utcnow() + MCP_TOKEN_TTL,
    ))
    db.commit()
    return token


def resolve_mcp_token(db: Session, token: str) -> ApiKey | None:
    """개인 MCP 토큰 → 주체. 만료된 토큰은 통과시키지 않지만 **행은 남긴다** — 화면이
    "만료됨"으로 보여 줘야 사람이 다시 발급할 줄 안다(지워 버리면 사라진 이유가 없다)."""
    row = db.execute(
        select(McpToken).where(McpToken.token_hash == hash_key(token))
    ).scalar_one_or_none()
    if row is None:
        return None
    expires = row.expires_at
    if expires.tzinfo is None:  # SQLite는 tz를 보존하지 않음
        expires = expires.replace(tzinfo=timezone.utc)
    if expires <= utcnow():
        return None
    row.last_used_at = utcnow()  # 안 쓰는 토큰을 지울 근거
    db.commit()
    return ApiKey(name=row.email, key_hash="", is_admin=row.is_admin)


def require_agent_key(
    request: Request,
    x_api_key: str = Header(default=""),
    authorization: str = Header(default=""),
    db: Session = Depends(get_db),
) -> ApiKey:
    """외주 개발 에이전트가 쓰는 인증 — 개인 토큰을 **여기서만** 받는다.

    쓰이는 곳은 두 종류다: MCP 서버(작업 지시·산출물·코드)와 **게이트웨이**(/proxy/llm,
    /proxy/modules, /a2a). 에이전트는 이 둘을 다 써야 한다 — 전자로 무엇을 만들지 읽고,
    후자로 자원에 닿는 규약을 확인하고 실제로 호출한다. MCP만 열어 두면 게이트웨이 연동을
    검증할 방법이 없어서 "직접 인증 불가"로 막힌다(실제 보고).

    **그 밖으로는 나가지 않는다.** require_api_key는 이 토큰을 받지 않는다 — 개발자 기계의
    설정 파일에 놓이는 값이라, 새어도 배포·터미널·계정 관리는 못 한다. 만료(90일)되고
    폐기할 수 있으며, 감사 기록에 발급자 이메일로 남는다.
    """
    token = x_api_key
    if not token and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    try:
        return _agent_subject(request, token, x_api_key, authorization, db)
    except HTTPException as e:
        if e.status_code != 401:
            raise
        raise _with_oauth_challenge(e, request.url.path, presented=bool(token)) from None


def require_profile_key(
    request: Request,
    x_api_key: str = Header(default=""),
    authorization: str = Header(default=""),
    db: Session = Depends(get_db),
) -> ApiKey:
    """/auth/me 전용 — 콘솔 인증에 더해 GPAX 로그인 MCP 액세스 토큰도 받는다(누구인지 묻는 것뿐).

    MCP 서버(work-square 등)가 받은 그 토큰으로 사용자를 확인한다. 대상(aud) 검사는 그대로라 허브용
    토큰은 여기서도 막히고, API 전체(/paas/api/v1)로 승인한 토큰만 통한다. 개인 MCP 토큰은 받지 않는다.
    """
    from .services import mcp_oauth  # noqa: PLC0415 — 순환 import 회피

    token = x_api_key or (authorization[7:].strip() if authorization.lower().startswith("bearer ") else "")
    if token and mcp_oauth.is_access_token(token):
        try:
            email, is_admin = mcp_oauth.verify(db, token, request.url.path)
        except mcp_oauth.OAuthError as e:
            raise HTTPException(status_code=401, detail=e.description) from e
        return _noted(ApiKey(name=email, key_hash="", is_admin=is_admin))
    return require_api_key(x_api_key=x_api_key, authorization=authorization, db=db)


def _agent_subject(request: Request, token: str, x_api_key: str, authorization: str,
                   db: Session) -> ApiKey:
    from .services import mcp_oauth  # noqa: PLC0415 — 순환 import 회피

    if token and mcp_oauth.is_access_token(token):
        # GPAX 로그인으로 받은 MCP 액세스 토큰(services/mcp_oauth.py) — 승인한 MCP 주소에서만.
        try:
            email, is_admin = mcp_oauth.verify(db, token, request.url.path)
        except mcp_oauth.OAuthError as e:
            raise HTTPException(status_code=401, detail=e.description) from e
        return _noted(ApiKey(name=email, key_hash="", is_admin=is_admin))
    if token and token.count(".") != 2:
        # JWT가 아니면 개인 MCP 토큰일 수 있다 — 아니면 아래 공통 판정으로 떨어진다.
        subject = resolve_mcp_token(db, token)
        if subject is not None:
            return _noted(subject)
    return require_api_key(x_api_key=x_api_key, authorization=authorization, db=db)


def _with_oauth_challenge(e: HTTPException, path: str, presented: bool) -> HTTPException:
    """MCP 401에 「어디서 로그인하는지」를 싣는다(RFC 9728 §5.1) — MCP 클라이언트는 이 헤더를
    보고 GPAX 로그인 창을 연다. 없으면 사람이 토큰을 찾아 붙여 넣는 길밖에 없다."""
    from .services import mcp_oauth  # noqa: PLC0415

    if not mcp_oauth.enabled():
        return e
    challenge = (f'Bearer resource_metadata="{mcp_oauth.resource_metadata_url(path)}", '
                 f'scope="{mcp_oauth.SCOPE}"')
    if presented:
        challenge += ', error="invalid_token"'
    headers = dict(e.headers or {})
    headers["WWW-Authenticate"] = challenge
    return HTTPException(status_code=401, detail=e.detail, headers=headers)


def require_project_mcp_access(db: Session, key: ApiKey, project: Project) -> None:
    """이 주체가 이 프로젝트의 MCP를 쓸 수 있는가.

    예전에는 **검사가 없었다** — 유효한 키·토큰이면 어느 프로젝트의 작업 지시도 읽혔다.
    규칙은 git_url 노출(can_view_git_url)·모듈 범위와 같은 원칙을 쓴다: 관리자,
    전역 프로젝트(조직 미지정), 또는 그 프로젝트 조직 소속 사용자만.

    여기에 하나를 더 얹는다: **사내 Gitea에 등록된 프로젝트만** MCP를 연다. 판정은 PR·머지와
    같은 함수를 쓴다(services/gitea.repo_slug).

    단, 그 조건은 **PAAS_GIT_INTERNAL_ONLY가 켜져 있을 때만** 본다. 그 설정이 바로 "모든
    프로젝트는 사내 리포여야 한다"는 정책이고, 등록 시점에 이미 강제된다(git_policy.py) —
    켜져 있으면 여기서 다시 볼 것이 없고, 운영자가 꺼 두었다면 외부 리포 프로젝트를 일부러
    허용한 것이다. 정책을 두 곳에서 따로 정하면 한쪽만 바꿔 놓고 이유를 알 수 없게 된다.
    """
    from .services.gitea import repo_slug  # noqa: PLC0415 — 순환 import 회피

    settings = get_settings()
    if settings.git_internal_only and settings.gitea_url and repo_slug(project.git_url) is None:
        raise HTTPException(status_code=403, detail=(
            f"'{project.name}'은 사내 Gitea에 등록된 프로젝트가 아니어서 MCP를 열지 않습니다."
        ))
    if key.is_admin or project.organization_id is None:
        return
    if project.organization_id in viewer_org_ids(db, key):
        return
    raise HTTPException(status_code=403, detail=(
        f"'{project.name}'은 다른 조직의 프로젝트입니다 — 소속 조직의 프로젝트만 MCP로 "
        "접근할 수 있습니다."
    ))


def require_admin(key: ApiKey = Depends(require_api_key)) -> ApiKey:
    if not key.is_admin:
        raise HTTPException(status_code=403, detail="admin key required")
    return key


def viewer_org_ids(db: Session, key: ApiKey) -> set[int]:
    """git_url 등 리포 위치 정보의 노출 범위를 정하기 위한 사용자 소속 조직 id 집합.

    UserAccount 기반 로그인(계정)에만 의미가 있다 — 순수 발급 API 키(name이 계정
    이메일과 무관한 서비스 키)는 조직 개념이 없어 빈 집합(= 전역 프로젝트만 조회
    가능)으로 떨어진다.
    """
    user = db.execute(select(UserAccount).where(UserAccount.email == key.name)).scalar_one_or_none()
    return {o.id for o in user.organizations} if user else set()


APP_KEY_PREFIX = "app-"


def app_key_project(db: Session, key: ApiKey) -> Project | None:
    """앱 서비스 키(이름 `app-{과제}`, 비관리자)가 묶인 과제. 배포된 앱이 정기 실행처럼 사람 세션 없이 게이트웨이를
    부를 때 쓴다 — 관리자가 키 목록에서 이 이름으로 발급한다(사내 MCP 모듈 키 `mcp-{모듈}`과 같은 이름 규약)."""
    if key.is_admin or not key.name.startswith(APP_KEY_PREFIX):
        return None
    return db.execute(select(Project).where(Project.name == key.name[len(APP_KEY_PREFIX):])).scalar_one_or_none()


def _module_store(db: Session, key: ApiKey) -> str | None:
    """사내 저장소 서버(/mcp/storage/{저장소})를 모듈로 등록할 때 발급한 전용 키라면 그 저장소 이름.

    그 키는 비관리자·무소속이라(api/modules._issue_module_key — 바인딩된 앱의 환경변수로 들어가므로
    관리자 키를 줄 수 없다) 부서 판정으로는 어떤 저장소도 열지 못했다. 그래서 등록하자마자 연결 확인이
    404였다. **그 모듈 주소의 저장소 하나만** 연다. 이름만 같은 다른 키가 통하지 않게, 모듈 설정에 든
    키와 대조해 그 모듈의 키인지 확인한다.
    """
    if key.is_admin or not key.name.startswith("mcp-"):
        return None
    import re  # noqa: PLC0415
    from urllib.parse import unquote  # noqa: PLC0415

    from .models import Module, ModuleType  # noqa: PLC0415
    from .services import mcp_search  # noqa: PLC0415
    from .services import modules as modules_service  # noqa: PLC0415

    for module in db.execute(select(Module).where(Module.type == ModuleType.mcp)).scalars():
        if f"mcp-{module.name}"[:64] != key.name:
            continue
        config = modules_service.decrypt_config(module.config or {})
        raw, url = config.get("api_key") or "", config.get("url") or ""
        if not raw or not hmac.compare_digest(hash_key(raw), key.key_hash):
            return None
        found = re.search(r"/api/v1/mcp/storage/([^/?#]+)$", url)
        return unquote(found.group(1)) if found and mcp_search.is_internal_server_url(url) else None
    return None


def accessible_document_stores(db: Session, key: ApiKey, *, include_internal: bool = False):
    """명시적으로 소속된 부서의 저장소만. 관리자는 전부(미배정·내부 포함)이고, 저장소 서버 모듈의
    전용 키는 그 저장소 하나다(_module_store)."""
    from .services import storage  # noqa: PLC0415

    org_ids = viewer_org_ids(db, key) if not key.is_admin else set()
    granted = _module_store(db, key)
    return [s for s in storage.stores(db)
            if (not s.hidden or include_internal)
            and (key.is_admin or s.name == granted
                 or (s.organization_id is not None and s.organization_id in org_ids))]


def require_document_store(db: Session, key: ApiKey, name: str):
    """존재와 권한을 같은 404로 처리하여 다른 부서의 저장소 이름을 숨긴다."""
    found = next((s for s in accessible_document_stores(db, key, include_internal=True)
                  if s.name == name), None)
    if found is None:
        raise HTTPException(status_code=404, detail=f"storage '{name}' not found")
    return found


def can_view_git_url(project: Project, key: ApiKey, org_ids: set[int]) -> bool:
    """git_url(리포 위치)을 볼 수 있는지 — 관리자, 전역 프로젝트(조직 미지정),
    또는 그 프로젝트 조직 소속 사용자만. 나머지에는 마스킹한다."""
    return key.is_admin or project.organization_id is None or project.organization_id in org_ids
