"""PaaS Central Proxy Gateway — 에이전트가 모듈이나 LLM을 직접 호출하지 않고 PaaS를 통하도록 중계한다."""
import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import audit
from ..db import get_db
from ..models import ApiKey, LlmProvider, Module, ModuleBinding
from .llm import gateway_sso_response
from ..security import app_key_project, decrypt_value, require_agent_key, viewer_org_ids
from ..services import bedrock, egress
from ..services import llm as llm_service
from ..services import modules as modules_service

router = APIRouter(tags=["proxy_gateway"])


@router.post("/proxy/llm")
def proxy_llm_call(
    provider_id: int,
    body: dict,
    db: Session = Depends(get_db),
    key: ApiKey = Depends(require_agent_key),
):
    """에이전트가 LLM을 직접 호출하지 않고 PaaS를 거쳐 입출력을 처리하는 게이트웨이 API."""
    provider = db.get(LlmProvider, provider_id)
    if provider is None:
        raise HTTPException(status_code=404, detail="LLM provider not found")
    # 부서 전용 프로바이더(그 부서의 AWS 프로필)는 그 부서 사람의 열쇠로만 — 예전에는 검사가 없어 어느 앱이든 아무
    # 부서의 것을 썼다. 전역 것은 누구나, 관리자 키는 모두. 부서가 없는 서비스 키는 전역 것만.
    if not key.is_admin and provider.organization_id is not None \
            and provider.organization_id not in viewer_org_ids(db, key):
        raise HTTPException(status_code=403,
                            detail=f"'{provider.name}'는 그 부서 전용 LLM이라 이 열쇠로는 쓸 수 없습니다")

    messages = body.get("messages", [])
    if not messages:
        raise HTTPException(status_code=400, detail="messages field is required")

    try:
        reply = llm_service.chat_completion(provider, messages, db=db)
        audit.record(db, key.name, "proxy.llm.call", provider.name, {"model": provider.model})
        return {"reply": reply, "provider": provider.name, "model": provider.model}
    except bedrock.SsoExpired as e:
        # 앱 화면에도 승인 주소가 가게 — 502 「call failed」만 돌려주면 앱 사용자는 기다리는 것 말고 할 일이 없다.
        return gateway_sso_response(db, key.name, e, "/proxy/llm")
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"PaaS LLM proxy call failed: {e}")


_PROXY_METHODS = ["GET", "POST", "PUT", "DELETE", "PATCH"]
# 제공처 응답에서 넘기지 않는 헤더 — 전송 방식은 이 응답에서 새로 정해진다. 그대로 넘기면 본문은 이미 풀어 다 읽었는데
# 「Transfer-Encoding: chunked」·옛 Content-Length·「Content-Encoding: gzip」이 따라가 앞단 프록시가 응답을 깨진 것으로
# 보고 502를 낸다(실측 운영: OpenDART·수출입은행 JSON이 chunked라 502, 브라우저는 Failed to fetch).
_HOP_HEADERS = {"transfer-encoding", "content-length", "content-encoding", "connection", "keep-alive", "te", "trailer",
                "upgrade", "proxy-authenticate", "proxy-authorization"}


def _may_call_module(db: Session, key: ApiKey, module: Module) -> bool:
    """이 키로 이 모듈을 불러도 되나 — 관리자, 전역 모듈, 모듈 조직 사람, 그 모듈이 바인딩된 과제의 앱 키.
    게이트웨이는 모듈 설정의 인증키를 붙여 준다(api_key·key_param) — 아무 플랫폼 키나 부를 수 있으면 남의 과제가
    발급받은 키로 호출하게 된다."""
    if key.is_admin or module.organization_id is None or module.organization_id in viewer_org_ids(db, key):
        return True
    project = app_key_project(db, key)
    return project is not None and db.execute(select(ModuleBinding.id).where(
        ModuleBinding.project_id == project.id, ModuleBinding.module_id == module.id)).first() is not None


# 경로 없는 형태도 **직접** 받는다. `{path:path}` 하나만 두면 `/proxy/modules/{이름}`은
# FastAPI의 redirect_slashes가 307로 돌려보내는데, POST에서 그 리다이렉트를 따라가며 본문을
# 흘리는 클라이언트가 있다(MCP는 전부 POST + JSON-RPC 본문이다). 두 경로가 같은 함수를 쓰므로
# 동작이 갈릴 일은 없다.
@router.api_route("/proxy/modules/{module_name}", methods=_PROXY_METHODS)
@router.api_route("/proxy/modules/{module_name}/{path:path}", methods=_PROXY_METHODS)
async def proxy_module_call(
    module_name: str,
    request: Request,
    path: str = "",
    db: Session = Depends(get_db),
    key: ApiKey = Depends(require_agent_key),
):
    """에이전트가 외부/내부 모듈이나 API를 직접 호출하지 않고 PaaS를 거쳐 입출력을 처리하는 모듈 게이트웨이."""
    row = db.execute(select(Module).where(Module.name == module_name)).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail=f"Module '{module_name}' not found")
    if not _may_call_module(db, key, row):
        raise HTTPException(status_code=403, detail=f"Module '{module_name}' is not available to this key — "
                            "관리자, 모듈 조직 사람, 그 모듈이 바인딩된 과제의 앱 키(app-{과제})만 부릅니다")

    cfg = modules_service.decrypt_config(row.config or {})
    target_url = cfg.get("url") or cfg.get("endpoint")
    if not target_url:
        raise HTTPException(status_code=400, detail=f"Module '{module_name}' does not have a valid target endpoint URL")

    # **경로가 비면 슬래시를 붙이지 않는다.** `{path:path}`는 `/proxy/modules/{이름}`으로
    # 부를 때 빈 문자열이고, 그때 f-문자열로 이어 붙이면 대상 주소가 `…/mcp/docs/`가 된다.
    # 사내 MCP 서버는 그 주소를 다른 자원으로 보고 404·405로 답한다 — 모듈 점검
    # (modules의 mcp-check → mcp_client.check_server)은 모듈 URL을 **그대로** 불러 정상인데
    # 게이트웨이 경유만 깨지던 이유가 이것이다. 경로가 있을 때만 이어 붙인다.
    full_target_url = target_url.rstrip("/") + (f"/{path.lstrip('/')}" if path else "")
    # 들어온 헤더를 통째로 넘기면 **호출자의 자격증명이 대상에게 그대로 나간다** —
    # x-api-key(플랫폼 키·세션 토큰), cookie(로그인 세션), authorization(OIDC 토큰).
    # 대상이 사외 API면 그게 곧 사내 정보 유출이다. 그래서 허용 목록만 넘긴다.
    headers = egress.forward_headers(request.headers)

    api_key = cfg.get("api_key") or cfg.get("secret_key")
    params = dict(request.query_params)
    key_param = str(cfg.get("key_param") or "").strip()
    if api_key and key_param:
        # 쿼리 인자로 키를 받는 API(공공데이터 serviceKey · OpenDART crtfc_key · 수출입은행 authkey) — 게이트웨이가
        # 붙인다. 앱은 키 없이 부르므로 키가 앱 환경·요청 주소에 남지 않는다. 디코딩 키를 넣는다(여기서 한 번 인코딩된다).
        params[key_param] = api_key
    elif api_key:
        headers["authorization"] = f"Bearer {api_key}"
        headers["x-api-key"] = api_key

    body_bytes = await request.body()

    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.request(
                method=request.method,
                url=full_target_url,
                headers=headers,
                params=params,
                content=body_bytes,
            )
        audit.record(db, key.name, "proxy.module.call", module_name, {"status": resp.status_code, "path": path})
        return Response(content=resp.content, status_code=resp.status_code,
                        headers={k: v for k, v in resp.headers.items() if k.lower() not in _HOP_HEADERS})
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"PaaS Module proxy call failed: {e}")
