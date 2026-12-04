"""AWS(Bedrock) 자격 확인 — services/awsentitle.py의 HTTP 껍데기(docs/llm-per-user-sso.md P0).

사람만 쓴다(그 사람의 SSO로 확인한다) — 앱 키·서비스 키로는 확인할 사람이 없다. 현황은 관리자만."""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import ApiKey, UserAccount
from ..security import require_admin, require_api_key
from ..services import awsentitle

router = APIRouter(tags=["llm"])


def _person(db: Session, key: ApiKey) -> str:
    """요청 주체가 사람 계정인가 — 아니면 확인할 SSO가 없다."""
    found = db.execute(select(UserAccount.id).where(UserAccount.email == key.name)).first()
    if found is None:
        raise HTTPException(status_code=403, detail="사람 계정으로 로그인해야 확인할 수 있습니다(앱 키·서비스 키는 안 됨).")
    return key.name


@router.get("/llm/aws/entitlement")
def my_entitlement(db: Session = Depends(get_db), key: ApiKey = Depends(require_api_key)):
    """내 확인 결과·확인할 프로필·진행 중인 승인."""
    return awsentitle.mine(db, _person(db, key))


@router.post("/llm/aws/entitlement/start")
def start_entitlement(db: Session = Depends(get_db), key: ApiKey = Depends(require_api_key)):
    """내 SSO로 확인을 시작한다 — 승인 주소를 돌려준다(이 브라우저에서 연다). 토큰은 서버에 남지 않는다."""
    email = _person(db, key)
    try:
        return awsentitle.start(db, email)
    except awsentitle.EntitlementError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e


@router.post("/llm/aws/entitlement/poll")
def poll_entitlement(db: Session = Depends(get_db), key: ApiKey = Depends(require_api_key)):
    """승인이 끝났는지 — 끝났으면 확인 결과(state=done, results)."""
    return awsentitle.poll(db, _person(db, key))


@router.get("/llm/aws/entitlements")
def entitlement_overview(db: Session = Depends(get_db), _: ApiKey = Depends(require_admin)):
    """사람·부서·프로필별 자격 현황 — 확인하지 않은 사람은 미확인으로."""
    return awsentitle.overview(db)
