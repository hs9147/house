import os
import secrets
from pathlib import Path

import traceback

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.staticfiles import StaticFiles

from .api import (
    a2a_gateway, aws_entitlement, llm, mcp_oauth, mcp_servers,
    mcp_tokens, modules, oidc_provider, orgs, planning, previews, projects,
    ontology, proxy_gateway, server, shared_db, smartwork, sources, storage, system,
    telemetry, webhooks, workflows,
)
from .config import get_settings
from .db import Base, engine
from .features import enabled_features

# 모든 엔드포인트(health/status 포함)를 이 서비스 이름 아래 묶는 공통 prefix —
# 여러 내부 서비스가 같은 게이트웨이/도메인을 공유할 때 경로로 구분하기 위함.
PAAS_PREFIX = "/paas"
# 버전 prefix. health/status는 PAAS_PREFIX만 받고 버전은 안 받는다(로드밸런서/k8s probe·
# 콘솔 로그인 프로브가 버전과 무관하게 고정 경로를 기대함) — system.health_router 참고.
# webhooks도 버전을 안 받는다: 외부(Gitea/GitHub)가 한 번 등록해두는 콜백 URL이라
# API 버전이 올라가도 안 깨지는 게 안전 — services/gitea.py의 ensure_webhook과 맞출 것.
API_PREFIX = f"{PAAS_PREFIX}/api/v1"


def _make_console_output_safe() -> None:
    """기동 로그·트레이스백이 콘솔 인코딩 때문에 죽지 않게 한다.

    Windows의 기본 출력 인코딩(한국어판은 cp949, nssm이 로그로 리다이렉트하면 cp1252나
    ascii가 되기도 한다)에서는 한글은 물론 em dash("—") 하나도 UnicodeEncodeError를
    낸다. 그게 기동 경로에서 터지면 create_app이 예외로 끝나 **플랫폼 전체가 안 뜨고**,
    리버스프록시 쪽에서는 전 경로 502로만 보인다 — 로그 한 줄 때문에 서비스가 죽는
    셈이다. 게다가 설정 오류 메시지(config.SettingsError)도 한글이라, 진짜 원인이
    트레이스백 출력 도중 또 다른 인코딩 오류에 가려진다.

    errors="replace"가 핵심이다(인코딩을 못 하면 죽는 대신 대체 문자로 흘린다).
    utf-8로 맞추는 것은 nssm 로그 파일을 나중에 열었을 때 한글이 그대로 읽히게 하기
    위함이다. 캡처된 스트림(pytest 등) 등 reconfigure를 지원하지 않으면 그냥 넘어간다.
    """
    import sys  # noqa: PLC0415

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001 — 출력 보호가 기동을 막으면 본말전도다
            pass


def _ensure_shared_db_module() -> None:
    """공용 DB가 설정돼 있으면 「공용 DB」 모듈을 둔다 — 기획 에이전트의 가용 자원에 보이게.

    DB 서버에 붙지는 않는다(모듈 행만 만든다) — 서버가 내려가 있어도 플랫폼은 뜬다. 실제 DB는
    그 모듈을 바인딩한 프로젝트를 배포할 때 만든다(services/shareddb.provision).
    """
    from .db import SessionLocal  # noqa: PLC0415
    from .services import shareddb  # noqa: PLC0415

    try:
        with SessionLocal() as db:
            shareddb.ensure_module(db)
    except Exception as e:  # noqa: BLE001
        print(f"[paas] 공용 DB 도구를 만들지 못했습니다(무시): {e}")


def _warn_if_schema_is_behind() -> None:
    """빠진 컬럼을 기동할 때 이름으로 말해 준다(판정은 services/schemacheck).

    기동을 막지는 않는다 — 대부분의 화면은 여전히 동작하고, 여기서 죽이면 복구 작업조차
    콘솔로 할 수 없다(터미널·SW 업데이트가 이 프로세스 안에 있다). 같은 목록이 /health에도
    실려서 콘솔이 배너로 띄운다 — 로그만 보고는 원인이 스키마라는 것을 알 수 없었다.
    """
    from .services.schemacheck import RECOVERY, missing_columns  # noqa: PLC0415

    from .services.schemacheck import revision_state  # noqa: PLC0415

    state = revision_state(engine)
    if state["behind"]:
        print(f"[paas] !! DB 리비전({', '.join(state['db']) or '없음'})이 코드({', '.join(state['code'])})와 다릅니다 — "
              f"마이그레이션이 덜 돌았습니다. 복구: {RECOVERY}")
    missing = missing_columns(engine, Base.metadata)
    if missing:
        print("[paas] !! DB 스키마가 코드보다 뒤처졌습니다 — 아래 컬럼이 없어 해당 화면이 "
              "500으로 실패합니다:")
        for name in missing:
            print(f"[paas]    - {name}")
        print(f"[paas]    복구: {RECOVERY}")


def create_app() -> FastAPI:
    # get_settings()보다 먼저 — 설정 오류 메시지도 한글이라 여기서 보호돼야 한다.
    _make_console_output_safe()
    settings = get_settings()
    Base.metadata.create_all(engine)
    from .services.storage import bootstrap_legacy_stores  # noqa: PLC0415
    bootstrap_legacy_stores()
    _warn_if_schema_is_behind()
    _ensure_shared_db_module()

    if not settings.admin_api_key:
        # 부트스트랩 편의용 — 운영에서는 PAAS_ADMIN_API_KEY를 고정할 것
        settings.admin_api_key = "paas_" + secrets.token_urlsafe(24)
        print(f"[paas] bootstrap admin key (set PAAS_ADMIN_API_KEY to pin): {settings.admin_api_key}")

    # WebSocket 구현이 없으면 콘솔 터미널만 조용히 죽는다 — HTTP는 전부 정상이라
    # 밖에서는 프록시 문제와 구분되지 않고, 서버 로그를 봐야만 알 수 있다. 기동할 때
    # 미리 말해 두면 "왜 터미널이 안 열리지"를 서버 로그에서 바로 찾을 수 있다.
    from .services.pty_terminal import websocket_library  # noqa: PLC0415

    if not websocket_library():
        print("[paas] WARNING: WebSocket 구현이 없습니다(websockets·wsproto 모두 없음) — "
              "콘솔 터미널이 열리지 않습니다(소켓만 404). "
              'pip install "uvicorn[standard]" 후 재시작하세요.')

    # 리비전은 **여기서** 읽어야 한다 — 이 시점이 코드가 적재된 시점이라, 나중에 pull만
    # 하고 재시작하지 않아도 헬스체크는 계속 돌고 있는 커밋을 답한다(services/buildinfo.py).
    # 로그에도 남긴다: 서비스 로그 첫 줄만 봐도 어느 커밋이 떴는지 알 수 있어야 한다.
    from .services import buildinfo  # noqa: PLC0415

    revision, branch = buildinfo.head(settings.resolved_repo_root)
    print(f"[paas] revision {revision or '(알 수 없음 — .git 없음)'}"
          f"{f' ({branch})' if branch else ''}")

    app = FastAPI(
        title="house",
        description=(
            "내부 PaaS 컨트롤 플레인. "
            f"tier={settings.tier} (small=Docker, enterprise=Kubernetes), "
            "빌드 프로필=development|release"
        ),
        version="0.1.0",
    )

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        # 처리하지 못한 예외도 **까닭을 돌려준다** — 본문이 「Internal Server Error」뿐이면 화면에는 「HTTP 500」만 뜨고,
        # 어느 요청이 왜 실패했는지 서버 로그를 열기 전에는 알 수 없다(내용 분석 ②-3 확정 직후 화면에서 겪었다).
        # 예외 종류·메시지와 요청 경로만 싣는다(traceback은 서버 로그에).
        traceback.print_exception(exc)
        return JSONResponse(status_code=500, content={
            "detail": f"서버 오류 — {type(exc).__name__}: {str(exc)[:300]} ({request.method} {request.url.path})"})
    # 요청 경로를 관측 컨텍스트에 넣는다 — LLM 호출 기록에 "어디서 왔는지"가 적힌다
    # (services/telemetry.py). 이 플랫폼의 유일한 미들웨어이므로 순수 ASGI로 두고,
    # 요청마다 DB에 쓰지는 않는다 — 쓰기 증폭이 관측보다 먼저 문제가 된다.
    from .services.telemetry import RouteTagMiddleware, setup_tracing  # noqa: PLC0415

    app.add_middleware(RouteTagMiddleware)
    # SSO 만료를 삼킨 요청도 그 사람의 화면에 승인 창을 띄운다(api/llm.SsoWatchMiddleware)
    from .api.llm import SsoWatchMiddleware  # noqa: PLC0415

    app.add_middleware(SsoWatchMiddleware)
    # 외부 수집기로도 보낼지는 설정이 정한다(PAAS_OTEL_ENDPOINT) — 비어 있으면 아무것도
    # 켜지 않는다. 기록은 그와 무관하게 DB에 남는다.
    setup_tracing()

    features = enabled_features()

    # core — 항상 켜짐 (projects 안의 배포 계열 엔드포인트는 require_feature("deploy")로 게이트)
    app.include_router(system.health_router, prefix=PAAS_PREFIX)  # /paas/health, /paas/status
    app.include_router(system.router, prefix=API_PREFIX)
    # 작업 로그의 숫자 — LLM 호출 기록을 모아 센다(admin 전용, system.audit_log 옆자리).
    app.include_router(telemetry.router, prefix=API_PREFIX)
    app.include_router(shared_db.router, prefix=API_PREFIX)
    # 스마트워크 — 모든 사용자에게 열린 메뉴(대화 + 대시보드·에이전트·보고서, 개인 업무 맥락)
    app.include_router(smartwork.router, prefix=API_PREFIX)
    app.include_router(projects.router, prefix=API_PREFIX)
    app.include_router(orgs.router, prefix=API_PREFIX)
    app.include_router(modules.router, prefix=API_PREFIX)
    app.include_router(proxy_gateway.router, prefix=API_PREFIX)
    app.include_router(a2a_gateway.router, prefix=API_PREFIX)
    app.include_router(storage.router, prefix=API_PREFIX)
    # 정보 업데이트 — 웹사이트·API·MCP를 스캔해 저장소로 옮긴다(파일 관리 다음 자리)
    app.include_router(sources.router, prefix=API_PREFIX)
    # 온톨로지 관리 — 파일 관리 다음 자리(문서 → 그래프 전환 현황)
    app.include_router(ontology.router, prefix=API_PREFIX)
    # 사내 MCP 서버 — 엔드포인트별로 필요한 기능만 게이트한다(ops=deploy, code=workspace).
    app.include_router(mcp_servers.router, prefix=API_PREFIX)
    # 개인 MCP 토큰 발급·폐기 — MCP 서버 자체와 달리 콘솔(로그인 세션)이 쓰는 경로다.
    app.include_router(mcp_tokens.router, prefix=API_PREFIX)
    # GPAX 계정 로그인으로 MCP 연결(OAuth 2.1 + PKCE) — 개인 토큰 대신. 꺼져 있으면 각 경로가
    # 404를 준다(services/mcp_oauth.enabled). 뿌리 경로는 IIS가 넘겨 줄 때만 닿는다.
    # 사람별 AWS(Bedrock) 자격 확인 — 서명은 바꾸지 않는다(docs/llm-per-user-sso.md P0)
    app.include_router(aws_entitlement.router, prefix=API_PREFIX)
    app.include_router(mcp_oauth.router, prefix=PAAS_PREFIX)
    app.include_router(mcp_oauth.root_router)
    app.include_router(mcp_oauth.grants_router, prefix=API_PREFIX)
    if settings.oidc_provider_enabled:  # /paas/.well-known/openid-configuration, /paas/oauth2/*
        app.include_router(oidc_provider.router, prefix=PAAS_PREFIX)
        # 발급자 주소는 클라이언트(Gitea 등)가 조회한 URL과 정확히 같아야 하고, 그
        # 호스트명은 서버 인증서에 들어 있는 이름이어야 한다. 설정이 아예 없으면 첫 SSO
        # 시도까지 기다리지 말고 지금 알린다 — 기동 자체를 막지는 않는다(SSO 설정 하나로
        # 플랫폼 전체를 못 뜨게 할 이유는 없다).
        from .services.oidc_provider import OidcProviderError  # noqa: PLC0415
        from .services.oidc_provider import browser_base as _oidc_browser  # noqa: PLC0415
        from .services.oidc_provider import issuer as _oidc_issuer  # noqa: PLC0415

        try:
            # 브라우저용 주소도 함께 확인한다 — 백채널만 설정하고 공개 주소를 빠뜨리면
            # 로그인 화면 주소가 내부 주소로 나가 사용자가 열 수 없다.
            resolved_issuer = _oidc_issuer()
            print(f"[paas] OIDC Provider 활성화 — issuer={resolved_issuer} "
                  f"authorize={_oidc_browser()}/oauth2/authorize")
            # 백채널이 설정되면 발급자 주소는 그 값이 되고 PAAS_OIDC_ISSUER는 내장
            # Provider에 관여하지 않는다(외부 발급자 신뢰용으로만 남는다). 이걸 모르고
            # 둘을 다르게 두면, 클라이언트에는 PAAS_OIDC_ISSUER 주소로 등록해 놓고 실제
            # 문서에는 백채널 주소가 실려 나가 "issuer did not match"로 거부된다.
            if (settings.oidc_provider_backchannel_url and settings.oidc_issuer
                    and settings.oidc_issuer.rstrip("/") != resolved_issuer):
                print(
                    "[paas] 주의: PAAS_OIDC_ISSUER"
                    f"({settings.oidc_issuer})는 내장 Provider의 발급자 주소로 쓰이지 "
                    "않습니다 — 백채널 주소가 우선합니다. 클라이언트(Gitea 등)에는 위 "
                    "issuer 주소로 등록하세요(다르면 issuer 불일치로 거부됩니다). "
                    "이 값은 외부 발급자를 함께 신뢰할 때만 의미가 있습니다."
                )
        except OidcProviderError as e:
            print(f"[paas] OIDC Provider 설정 오류: {e}")

    # 주기 갱신 스케줄러 — 외부 API 카탈로그 수집·문서 색인·모듈 응답 확인을 한 스레드가
    # 돌리고 결과를 표에 남긴다(services/scheduler.py). 예전에는 카탈로그 수집만 자기
    # 스레드를 갖고 있었고, 무엇이 언제 돌았는지 볼 곳이 없었다.
    from .services import scheduler  # noqa: PLC0415

    scheduler.start()

    # 선택 모듈 (설치 빌드옵션)
    if "deploy" in features:
        app.include_router(webhooks.router, prefix=PAAS_PREFIX)  # /paas/webhooks/git — 버전 없음
        app.include_router(previews.router, prefix=API_PREFIX)
        app.include_router(server.router, prefix=API_PREFIX)
        # 콘솔 자기 배포(옵트인, PAAS_SELF_DEPLOY_CONSOLE) — services/self_deploy.py 참고
        from .services.self_deploy import bootstrap_console_deploy  # noqa: PLC0415

        bootstrap_console_deploy()
    if "workspace" in features:
        app.include_router(llm.router, prefix=API_PREFIX)
        app.include_router(planning.router, prefix=API_PREFIX)
        # 워크플로 관리 — 온톨로지 다음 자리. 구성이 LLM 대화이므로 workspace와 함께 켠다
        # (LLM 프로바이더가 없는 설치에서는 구성 자체를 할 수 없다).
        app.include_router(workflows.router, prefix=API_PREFIX)

    # 콘솔 UI(React 빌드 산출물) — dist가 있을 때만 마운트, 없어도 API는 동일 기동
    console_dist = Path(
        os.environ.get("PAAS_CONSOLE_DIST")
        or Path(__file__).resolve().parents[1] / "console" / "dist"
    )
    if console_dist.is_dir():
        app.mount("/console", StaticFiles(directory=console_dist, html=True), name="console")

    # 이 프로세스의 PowerShell 브로커 연결을 종료 시 닫는다 — 브로커·그 안의 세션
    # 자체는 건드리지 않는다(paas가 죽어도 살아있어야 하므로). services/ps_broker.py 참고.
    import atexit  # noqa: PLC0415

    from .services.powershell_daemon import shutdown_shared  # noqa: PLC0415

    atexit.register(shutdown_shared)

    return app


app = create_app()
