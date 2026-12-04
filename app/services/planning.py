"""에이전트 기획(Agent Planning) — 단계 정의·스테이지 프롬프트·가용 모듈 제약 문서.

에이전트 빌더가 곧바로 코드 diff를 만들던 것과 달리, 기획은 코딩 전 5단계를 순차
수행하며 각 단계에서 **문서 산출물**을 만든다. 산출물 본문은 프로젝트 Gitea 리포에
커밋되고(services/workspace.write_and_commit), DB(PlanArtifact)에는 포인터만 남는다.

설계 근거: docs/agent-planning/ (기획서·아키텍처·솔루션 구성·개발원칙·작업 지시).
"""
import json
import re
from typing import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import audit
from ..models import LlmProvider, Module, ModuleBinding, ModuleType, PlanConstraint, PlanStage, Project
from . import a2a as a2a_service
from . import gitea as gitea_service
from . import llm as llm_service
from . import mcp_client, mcp_search
from . import modules as modules_service

# 산출물이 커밋되는 리포 내 표준 경로(개발도구가 clone/open으로 그대로 열람).
ARTIFACT_DIR = "docs/agent-planning"

# 단계 산출물에 함께 싣는 C4 다이어그램 블록의 작성 규약.
# **왜 문서 안인가.** 콘솔의 단계별 시각화는 이 블록을 읽는다(services/c4). 그림을 별도
# 표나 DB에 두면 문서와 갈라지고 콘솔 밖에서는 볼 수 없는데, 문서 안 mermaid 블록은
# Gitea·VSCode 프리뷰에서 그대로 렌더돼 clone만으로도 같은 그림이 보인다.
C4_BLOCK_GUIDE = (
    "문서 끝에 '## C4 다이어그램' 절을 두고 mermaid 블록으로 C4 모델을 함께 실어라 "
    "— 콘솔의 단계별 시각화가 이 블록을 그대로 읽는다.\n"
    "- 블록은 ```mermaid 로 열고 첫 줄에 다이어그램 종류만 쓴다(C4Context·C4Container·C4Component).\n"
    "- 쓸 수 있는 선언: Person·Person_Ext, System·System_Ext·SystemDb, "
    "Container·ContainerDb·ContainerQueue·Container_Ext, Component·ComponentDb·Component_Ext, "
    "Enterprise_Boundary·System_Boundary·Container_Boundary(alias, \"이름\") { ... }, Rel·BiRel.\n"
    "- 인자 순서: Person(alias, \"이름\", \"설명\") · System(alias, \"이름\", \"설명\") · "
    "Container(alias, \"이름\", \"기술\", \"설명\") · Component(alias, \"이름\", \"기술\", \"설명\") · "
    "Rel(출발, 도착, \"관계\", \"기술\").\n"
    "- alias는 영문·숫자·밑줄만 쓰고 문서 안에서 유일해야 한다. 이름·설명은 한국어로 쓴다.\n"
    "- 우리가 만들지 않는 사용자·시스템·솔루션은 반드시 _Ext 선언으로 외부임을 밝힌다.\n"
    "- Component에는 구현될 리포 경로를 $link로 적어라 — 콘솔이 그 경로의 코드 구조를 "
    "code 레벨로 보여준다. 예: Component(planner, \"기획 서비스\", \"Python\", \"단계 진행\", "
    "$link=\"app/services/planning.py\")"
)

# 단계별 메타: 순서·제목·리포 파일명·문서 작성 지시(스테이지 프롬프트)·기본 생성 요청.
# "request"는 콘솔 입력창에 미리 채워지는 기본값 — 사용자가 아무것도 쓰지 않아도
# 바로 '생성 요청'을 누를 수 있어야 한다.
STAGES: dict[PlanStage, dict[str, str]] = {
    PlanStage.spec: {
        "title": "기획서",
        "filename": "01-기획서.md",
        "prompt": (
            "이번 단계는 '기획서 확정'이다. 요구사항·목적·범위·사용자 시나리오·성공 기준을 "
            "구조화해 확정 가능한 기획서 문서를 작성하라.\n\n"
            + C4_BLOCK_GUIDE
            + "\n- 이 단계에서 그릴 것은 C4Context 하나다: 이 시스템(System), 시스템을 쓰는 "
            "사용자(Person·Person_Ext), 맞닿은 외부 환경(System_Ext), 그리고 그 사이의 Rel."
        ),
        "request": (
            "이 프로젝트의 리포 구성과 가용 도구 제약을 참고해 기획서 초안을 작성해줘. "
            "목적·범위·주요 사용자 시나리오·기능 요구사항·비기능 요구사항·성공 기준을 포함해줘."
        ),
    },
    PlanStage.architecture: {
        "title": "아키텍처 설계",
        "filename": "02-아키텍처설계.md",
        "prompt": (
            "이번 단계는 '아키텍처 설계'다. 확정된 기획서를 바탕으로 컴포넌트·데이터 흐름·경계·"
            "비기능 요건을 담은 아키텍처 설계 문서를 작성하라.\n\n"
            + C4_BLOCK_GUIDE
            + "\n- 이 단계에서 그릴 것은 두 개다: 배포·실행 단위를 담은 C4Container와, "
            "각 컨테이너 안의 내부 구조를 담은 C4Component(Container_Boundary로 어느 컨테이너의 "
            "컴포넌트인지 묶어라)."
        ),
        "request": (
            "확정된 기획서를 근거로 아키텍처 설계 초안을 작성해줘. "
            "컴포넌트 구성·데이터 흐름·인터페이스 경계·저장소 설계·비기능 요건을 포함해줘."
        ),
    },
    PlanStage.solution: {
        "title": "솔루션 구성",
        "filename": "03-솔루션구성.md",
        "prompt": (
            "이번 단계는 '솔루션 구성'이다. 아래 '가용 도구 제약'에 명시된 내부 도구/자원만 "
            "사용하고, 외부 직접 호출 대신 중앙 게이트웨이(A2A/프록시) 경유를 전제로 솔루션 구성 "
            "문서를 작성하라. 제약에 없는 자원은 사용하지 말라.\n"
            "- **주소는 전체 URL로 적어라.** MCP 서버·게이트웨이 주소는 '가용 도구 제약'의 "
            "'MCP 접속 주소'와 '규칙'에 있는 값을 **그대로** 옮긴다. 상대 경로(`/paas/...`)로 "
            "적으면 이 문서를 받는 쪽(외주 빌더의 기계)에서 기준 호스트를 알 수 없다. "
            "주소를 추측해 만들지 말고, 제약에 없으면 적지 말라.\n\n"
            + C4_BLOCK_GUIDE
            + "\n- 이 단계에서는 앞 단계의 C4Context·C4Container·C4Component를 이 문서에 다시 "
            "싣되, 쓰기로 결정한 실제 내부 도구·솔루션·기술 이름으로 고쳐 구체화하라 "
            "(내부 솔루션은 System·Container, 게이트웨이 경유로 닿는 외부는 System_Ext). "
            "여기 다시 실은 블록이 그 레벨의 최신 그림이 된다."
        ),
        "request": (
            "확정된 기획서·아키텍처 설계와 가용 도구 제약을 근거로 솔루션 구성 초안을 작성해줘. "
            "사용할 내부 도구와 게이트웨이 경유 방식, 배포 형상, 외부 연동 대체 방안을 포함해줘."
        ),
    },
    PlanStage.principles: {
        "title": "개발원칙",
        "filename": "04-개발원칙.md",
        "prompt": (
            "이번 단계는 '개발원칙'이다. 구현계획 및 현황관리, 스키마 및 의사결정사항, 배포 및 "
            "사용 가이드를 포함한 개발원칙 문서를 작성하라.\n\n"
            "- '구현계획 및 현황관리'에 **커밋 규약**을 반드시 적어라: 커밋 메시지에 "
            "`task #<작업번호>`를 넣는다(예: `feat: 로그인 API 추가 (task #3)`). 플랫폼은 기본 "
            "브랜치 커밋 메시지의 이 참조로 커밋과 작업 지시를 잇고, 그 커밋이 기본 브랜치에 "
            "반영되면 해당 작업을 완료로 바꾼다(app/services/taskmatch.py). 참조가 없으면 어느 "
            "작업의 커밋인지 알 수 없어 진행 현황이 갱신되지 않는다 — 플랫폼은 짐작하지 않는다. "
            "작업 번호는 콘솔의 작업 지시 표와 MCP `list_tasks`의 `number`다(프로젝트별로 1부터 — 전역 `id`가 아니다).\n"
            "- '구현계획 및 현황관리'에 **MCP 접속 주소를 전체 URL로** 남겨라: '가용 도구 제약'의 "
            "'MCP 접속 주소'에 있는 값을 그대로 옮긴다(작업 지시 조회·진행 보고용 주소와 "
            "바인딩된 MCP 서버). 상대 경로로 적으면 이 문서를 읽고 구현하는 사람이 어디로 "
            "붙어야 하는지 알 수 없다. API 키는 적지 말라 — 배포 시 환경변수로 주입된다.\n"
            "- '배포 및 사용 가이드'에 **서브패스 배포 전제**를 적어라. 앱은 `/{조직}/{프로젝트}/` "
            "같은 경로 아래에서 서비스되고 **URL rewrite는 플랫폼(프록시)이 한다** — 앱 코드에서 "
            "접두사를 붙이거나 벗기는 처리를 직접 만들지 말라(release는 프록시가 접두사를 벗겨 "
            "루트로 넘기고, development는 dev 서버가 받도록 그대로 넘긴다). 대신 앱은 자기 공개 "
            "경로(base)를 알아야 한다: 플랫폼이 실행 프로세스에 `PAAS_BASE_PATH`를 주고, Vite "
            "프로젝트면 빌드와 dev 서버에 `--base`를 자동으로 붙인다. 그러니 자원·API 주소를 "
            "절대 경로(`/api/...`)로 박지 말고 상대 경로나 base 기준"
            "(Vite는 `import.meta.env.BASE_URL`)으로 쓰고, 라우터 basename도 그 값에 맞춰라. "
            "Vite가 아닌 빌드 도구(Next·webpack·CRA)는 플랫폼이 base를 넣어 줄 수 없으므로 빌드 "
            "설정에서 `PAAS_BASE_PATH`를 직접 읽어야 한다 — 그 사실을 문서에 남겨라.\n"
            "- 배포 형상이 갈리는 프로젝트라면 '배포 및 사용 가이드'에 **리포 폴더 구조와 "
            "배포 단위**를 명시하라: 어느 폴더가 각각 어떤 타입으로 빌드되는지"
            "(python·react·node·html·streamlit·llm), 그 폴더에 어떤 시그니처 파일이 있어야 "
            "하는지(requirements.txt·pyproject.toml·package.json·index.html), 프로필별로 "
            "어떻게 실행되는지. 플랫폼은 이 폴더 구조를 시그니처 파일로 감지해 배포 단위를 "
            "정한다(app/services/structure.py) — 문서와 리포가 어긋나면 배포가 문서와 다르게 "
            "된다. 컴포넌트가 하나뿐인 단순한 프로젝트라면 이 절은 짧게 한 줄로 족하다."
        ),
        "request": (
            "앞 단계 확정 산출물을 근거로 개발원칙 초안을 작성해줘. "
            "구현계획 및 현황관리, 스키마 및 의사결정사항, 배포 및 사용 가이드를 포함해줘."
        ),
    },
    # 5단계는 문서를 LLM 대화로 쓰지 않는다 — 작업 지시(BuildTask)를 만들고 그것을
    # 렌더한 문서를 확정한다. 표(진행 상태)와 문서(리포 산출물)의 원천이 하나여야
    # 외주 빌더가 MCP로 보는 것과 clone으로 보는 것이 어긋나지 않는다.
    PlanStage.tasks: {
        "title": "작업 지시",
        "filename": "05-작업지시.md",
        "prompt": (
            "이번 단계는 '작업 지시'다. 확정된 앞 단계 산출물을 외주 빌더가 집어갈 작업 "
            "단위로 나눈 목록 문서를 작성하라."
        ),
        "request": (
            "확정 산출물을 근거로 외주 빌드 작업 지시를 만들어줘. "
            "작업별 구현 내용과 완료 판정 기준을 포함해줘."
        ),
    },
}

STAGE_ORDER: list[PlanStage] = list(STAGES.keys())

# 문서 작성 지시의 공통 골격 — 코드 diff가 아니라 마크다운 문서를 만들게 한다.
# 대화창에는 요약만, 산출물 편집기에는 문서 본문만 간다. 모델이 둘을 이 마커로 나눠 준다.
DOCUMENT_MARKER = "---DOCUMENT---"

PLANNING_SYSTEM_PROMPT = (
    "You are an Agent Planning AI for an enterprise PaaS platform.\n"
    "You do NOT write code or unified diffs. You produce a single, review-ready planning "
    "document in Markdown for the current stage only.\n"
    "Rules:\n"
    "1. Output the document body in Korean Markdown. No code diffs, no ``` diff fences.\n"
    "2. Ground every claim in the injected project context (stack, modules, resources).\n"
    "3. Respect the injected '가용 도구 제약' — never propose resources outside it, and always "
    "route resource access through the central PaaS gateway (A2A/proxy), never external direct calls.\n"
    "4. Build on the confirmed artifacts of previous stages when provided; do not contradict them.\n"
    "5. When a '현재 산출물' is given, revise THAT document instead of starting over — keep the "
    "parts that still hold and change only what the request asks for.\n"
    "6. The injected '공통 제약사항' apply to every project and every stage — reflect them in this "
    "stage's document and never propose anything that violates them.\n"
    "OUTPUT FORMAT (exactly):\n"
    "First a short Korean summary (2-4 sentences) of what this document covers and, on a "
    "revision, what you changed and why.\n"
    f"Then a line containing only {DOCUMENT_MARKER}\n"
    "Then the full document body. Do not repeat the summary inside the document."
)


def split_reply(reply: str) -> tuple[str, str]:
    """모델 응답을 (대화용 요약, 산출물 본문)으로 나눈다.

    마커가 없으면 전체를 문서로 보고 제목 줄에서 개요를 만든다 — 형식이 어긋나도
    산출물을 잃지 않는 쪽으로 떨어진다.
    """
    if DOCUMENT_MARKER in reply:
        summary, _, document = reply.partition(DOCUMENT_MARKER)
        summary, document = summary.strip(), document.strip()
        if document:
            return summary or document_outline(document), document
    return document_outline(reply), reply.strip()


def document_outline(document: str, limit: int = 8) -> str:
    """문서의 제목·소제목만 뽑은 개요.

    대화용 대체 요약이자, 컨텍스트 압축 시 본문을 대신해 싣는 축약본이다.
    """
    heads = [line.strip() for line in document.splitlines() if line.strip().startswith("#")]
    if not heads:
        return document.strip()[:300]
    return "\n".join(heads[:limit])


def stage_title(stage: PlanStage) -> str:
    return STAGES[stage]["title"]


def stage_repo_path(stage: PlanStage) -> str:
    return f"{ARTIFACT_DIR}/{STAGES[stage]['filename']}"


# 개발원칙에 붙이는 DB 사용 원칙 — **DB 모듈을 바인딩한 과제에만**(솔루션 구성에서 정해진다).
# 모든 과제에 붙이면 DB를 쓰지 않는 과제의 문서에 쓸모없는 절이 생기고, 모델이 쓰지도 않을 DB를
# 설계하려 든다.
DB_PRINCIPLES_GUIDE = (
    "- 이 프로젝트는 DB를 쓴다. '스키마 및 의사결정사항'에 **DB 사용 원칙** 절을 두고 아래를 이 "
    "프로젝트에 맞게 구체적으로 적어라(어느 마이그레이션 도구, 어느 표):\n"
    "  - 접속 정보는 배포 때 주입되는 환경변수 `{PREFIX}_DSN`에서만 읽는다. 코드·설정 파일·문서에 "
    "접속 정보를 적지 않는다.\n"
    "  - 스키마는 **마이그레이션으로만** 바꾼다(도구를 정해 적는다 — Alembic·Prisma·Flyway 등). 앱이 "
    "기동할 때 적용하고, 되돌리는 방법(downgrade)을 함께 둔다. 손으로 SQL을 실행해 바꾸지 않는다.\n"
    "  - 표 목록을 표로 남긴다: 표·주요 열·무엇을 담나·누가 쓰고 누가 읽나.\n"
    "  - 트랜잭션은 짧게, 질의에는 시간 제한을, 연결 풀은 작게 둔다(여러 앱이 같은 서버를 쓴다).\n"
    "  - 시험 자료는 마이그레이션의 초기 데이터나 스크립트로 만든다 — 운영 자료를 복사해 쓰지 않는다."
)
SHARED_DB_PRINCIPLES_GUIDE = (
    "\n- 이 프로젝트는 **공용 DB**(shared-db)를 쓴다. DB 사용 원칙에 다음도 적어라 — 플랫폼의 "
    "규칙이라 문서와 다르게 구현하면 배포 후 권한 오류로 드러난다:\n"
    "  - 앱은 공용 DB의 **자기 스키마**를 쓴다. 검색 경로가 자기 스키마로 잡혀 있어 표 이름만 쓰면 "
    "거기 만들어진다 — 코드에 스키마 이름을 박지 않는다. 개발 배포는 개발 스키마에 쓰고, 운영 "
    "자료는 읽기만 한다.\n"
    "  - 표마다 `COMMENT ON TABLE`로 무엇을 담는지 적는다. 다른 과제와 기획 에이전트가 그 설명으로 "
    "표를 찾는다.\n"
    "  - **같은 DB를 쓰는 부서의 과제는 이 과제의 운영 표를 기본으로 읽는다.** 개인정보·민감 정보는 따로 "
    "표로 떼어 두고, 어느 표가 그런지 문서에 표시한다.\n"
    "  - 다른 과제의 표는 `스키마.표`로 읽는다(부서가 쓰는 다른 DB의 표는 `{PREFIX}_DSN_{DB}`로 접속해 읽는다). "
    "쓰기는 자기 표와 권한을 받은 표만 할 수 있다. 다른 과제의 표에 써야 하면 표·사유를 문서에 적어 "
    "관리자에게 신청한다(권한은 관리자가 표 단위로 준다).\n"
    "  - 슈퍼유저 작업·확장 설치·다른 스키마의 구조 변경은 할 수 없다. 백업은 플랫폼이 매일 한다 — "
    "앱이 따로 덤프를 만들지 않는다. 대량 삭제·변경은 되돌릴 수 없으니 기능으로 만들 때 확인 절차를 둔다."
)


def stage_prompt(stage: PlanStage, uses_db: bool = False, shared_db: bool = False) -> str:
    """단계 지시. 개발원칙 단계에서 DB를 쓰는 과제면 DB 사용 원칙을 덧붙인다(db_usage)."""
    prompt = STAGES[stage]["prompt"]
    if stage == PlanStage.principles and uses_db:
        prompt += "\n" + DB_PRINCIPLES_GUIDE + (SHARED_DB_PRINCIPLES_GUIDE if shared_db else "")
    return prompt


def db_usage(db: Session, project: Project) -> tuple[bool, bool]:
    """(DB를 쓰나, 공용 DB를 쓰나) — 바인딩된 database 모듈로 판단한다(솔루션 구성에서 정해진다)."""
    from . import shareddb  # noqa: PLC0415 — 순환 import 회피

    modules = db.execute(
        select(Module).join(ModuleBinding, ModuleBinding.module_id == Module.id)
        .where(ModuleBinding.project_id == project.id, Module.type == ModuleType.database)
    ).scalars().all()
    return bool(modules), any(shareddb.is_shared(m) for m in modules)


def stage_request(stage: PlanStage) -> str:
    """콘솔 입력창에 미리 채워지는 기본 생성 요청 프롬프트."""
    return STAGES[stage]["request"]


def prev_stage(stage: PlanStage) -> PlanStage | None:
    idx = STAGE_ORDER.index(stage)
    return STAGE_ORDER[idx - 1] if idx > 0 else None


def prev_stages(stage: PlanStage) -> list[PlanStage]:
    """이 단계 앞의 모든 단계(순서대로) — 각 단계는 앞 단계 문서를 참조해 작성한다."""
    return STAGE_ORDER[: STAGE_ORDER.index(stage)]


# git 파일 목록은 항상 기본 참조하되, 내용까지 넣는 파일은 요청당 이만큼으로 제한한다.
MAX_TREE_FILES = 400
AUTO_CONTEXT_FILES = 6

# 컨텍스트 압축 모드 — 모델이 한도를 넘어 빈 응답을 낸 뒤 재시도할 때 쓴다.
# 앞 단계 문서는 개요만, 파일 목록은 줄이고, 코드 개요·파일 본문은 아예 뺀다.
COMPACT_TREE_FILES = 60
COMPACT_OUTLINE_HEADS = 40
COMPACT_HISTORY_MESSAGES = 4

_FILE_SELECT_PROMPT = (
    "You select which repository files must be read to answer a planning request.\n"
    "You are given the repository file list and the user's request.\n"
    "Reply with ONLY a JSON array of file paths copied verbatim from the list "
    "(at most {limit}). Reply with [] when the file list alone is enough."
)


def select_context_files(
    provider: LlmProvider,
    db: Session,
    tree: list[str],
    request: str,
    limit: int = AUTO_CONTEXT_FILES,
) -> list[str]:
    """이번 요청에서 '내용 확인이 필요한' 리포 파일을 고른다.

    사용자가 경로를 적어 주지 않아도 요청 문장만 보고 모델이 고른다(경로 키워드 매칭이
    아니라 모델 판단이라 한국어 요청에도 동작한다). 선정 실패는 조용히 무시한다 —
    파일 목록(기본 참조)만으로도 대화는 성립한다.
    """
    selected: list[str] = []
    if not tree or not request.strip() or limit <= 0:
        return selected
    messages = [
        {"role": "system", "content": _FILE_SELECT_PROMPT.format(limit=limit)},
        {"role": "user", "content": "\n".join(tree) + f"\n\n=== REQUEST ===\n{request}"},
    ]
    try:
        reply = llm_service.chat_completion(provider, messages, db)
        picked = json.loads(reply[reply.index("["): reply.rindex("]") + 1])
    except Exception:  # noqa: BLE001 — 선정 실패는 대화를 막지 않는다
        return selected
    known = set(tree)
    auto = 0
    for path in picked:
        if isinstance(path, str) and path in known and path not in selected:
            selected.append(path)
            auto += 1
            if auto >= limit:
                break
    return selected


# 작업 지시(work order) 분해 — 확정 산출물을 외주 빌더가 집어갈 단위로 쪼갠다.
MAX_TASKS = 12

_TASK_DECOMPOSE_PROMPT = (
    "You turn confirmed planning documents into a build work order for an EXTERNAL builder "
    "(VSCode/Claude/Antigravity) that will implement the code outside this platform.\n"
    "Reply with ONLY a JSON array of at most {limit} objects:\n"
    '[{{"title": "...", "detail": "...", "verify": "..."}}]\n'
    "- title: 한 줄 작업명\n"
    "- detail: 무엇을 어떻게 구현할지 (근거가 된 산출물 내용에 기반)\n"
    "- verify: 완료 판정 기준 — 실행 가능한 확인 방법(테스트·명령·확인 절차)\n"
    "Write the values in Korean. Ground every task in the given documents. "
    "Never propose resources outside the given constraints, and route all resource access "
    "through the central PaaS gateway."
)


def decompose_tasks(
    provider: LlmProvider,
    db: Session,
    documents: str,
    constraints_doc: str,
    limit: int = MAX_TASKS,
) -> list[dict]:
    """확정 산출물 + 제약에서 작업 지시 목록을 만든다. 형식이 깨지면 빈 목록."""
    messages = [
        {"role": "system", "content": _TASK_DECOMPOSE_PROMPT.format(limit=limit)},
        {"role": "user", "content": f"{documents}\n\n=== 가용 도구 제약 ===\n{constraints_doc}"},
    ]
    try:
        reply = llm_service.chat_completion(provider, messages, db)
        items = json.loads(reply[reply.index("["): reply.rindex("]") + 1])
    except Exception:  # noqa: BLE001
        return []
    tasks: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title", "")).strip()
        if not title:
            continue
        tasks.append({
            "title": title[:255],
            "detail": str(item.get("detail", "")).strip(),
            "verify": str(item.get("verify", "")).strip(),
        })
        if len(tasks) >= limit:
            break
    return tasks


# 솔루션 구성 단계 전용 도구 — 쓰기로 결정한 내부 모듈을 그 자리에서 프로젝트에 바인딩한다.
# 문서로만 "이 모듈을 쓴다"고 적어 두면 배포 시 환경변수가 주입되지 않아 외주 빌더가
# 받을 자원과 문서가 어긋난다. 결정과 바인딩을 같은 단계에서 끝낸다.
BIND_TOOL = "bind_module"


def module_bind_tools(resources: list[dict]) -> list[dict]:
    names = [str(r.get("name", "")) for r in resources if r.get("name")]
    if not names:
        return []
    # 공용 DB는 부서의 DB 중 하나를 고른다 — 고를 것이 있을 때만 인자를 보인다
    databases = [d["name"] for r in resources for d in r.get("databases") or []]
    db_args = {
        "database": {"type": "string", "enum": databases,
                     "description": "공용 DB(shared-db)를 바인딩할 때 이 과제의 스키마를 둘 DB — '가용 자원 목록'의"
                                    " databases의 용도 설명을 보고 고른다(생략하면 부서의 기본)."},
        "database_purpose": {"type": "string",
                             "description": "고른 DB의 용도 설명이 비어 있을 때만 — 이 DB를 무엇에 쓰는지 한 문장"},
    } if databases else {}
    return [{
        "type": "function",
        "function": {
            "name": BIND_TOOL,
            "description": (
                "솔루션에 사용하기로 결정한 내부 도구를 이 프로젝트에 바인딩한다. "
                "바인딩하면 배포 시 규약된 환경변수가 자동 주입된다. "
                "문서에 사용한다고 적은 도구는 반드시 이 기능으로 바인딩하라."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "module_name": {"type": "string", "enum": names},
                    "env_prefix": {
                        "type": "string",
                        "description": "주입 환경변수 접두사(대문자·숫자·밑줄, 예: PAY → PAY_URL)",
                    },
                    **db_args,
                },
                "required": ["module_name", "env_prefix"],
            },
        },
    }]


def solution_tools(db: Session, project: Project, resources: list[dict], actor: str,
                   bound: list[str]) -> tuple[list[dict], Callable[[str, dict], str] | None]:
    """솔루션 구성 단계의 도구 묶음 — 모듈 바인딩 + 바인딩된 MCP 서버가 광고하는 도구.

    MCP 도구는 이번 턴 기준으로 **이미 바인딩된** 서버에서만 모은다. 이번 턴에 새로
    바인딩한 MCP 모듈의 도구는 다음 턴부터 잡힌다 — 도구 목록은 LLM 호출 전에 확정되기
    때문이며, 응답하지 않는 서버는 조용히 빠진다(services/mcp_client).
    """
    tools = module_bind_tools(resources)
    bind_execute = make_bind_executor(db, project, actor, bound) if tools else None

    servers = modules_service.mcp_servers_for_project(db, project)
    mcp_tools, mcp_registry = mcp_client.build_openai_tools(servers) if servers else ([], {})
    tools += mcp_tools
    mcp_execute = mcp_client.make_tool_executor(mcp_registry) if mcp_tools else None

    if not tools:
        return [], None

    def execute(fn_name: str, arguments: dict) -> str:
        if fn_name == BIND_TOOL and bind_execute is not None:
            return bind_execute(fn_name, arguments)
        if mcp_execute is not None:
            return mcp_execute(fn_name, arguments)
        return f"unknown tool: {fn_name}"

    return tools, execute


def make_bind_executor(db: Session, project: Project, actor: str, bound: list[str]):
    """도구 호출을 실제 바인딩으로 처리한다. 성공한 모듈명은 bound에 쌓인다.

    실패는 예외로 올리지 않고 모델이 읽을 문장으로 돌려준다 — 도구 하나가 실패해도
    문서 작성 자체는 이어져야 한다(services/mcp_client와 같은 규약).
    """
    def execute(fn_name: str, arguments: dict) -> str:
        if fn_name != BIND_TOOL:
            return f"unknown tool: {fn_name}"
        name = str(arguments.get("module_name", "")).strip()
        prefix = str(arguments.get("env_prefix", "")).strip().upper()
        if not name or not prefix:
            return "module_name과 env_prefix가 모두 필요합니다."
        module = db.execute(select(Module).where(Module.name == name)).scalar_one_or_none()
        if module is None:
            return f"도구를 찾을 수 없습니다: {name}"
        allowed = {r["name"] for r in modules_service.available_resources(db, project)}
        if name not in allowed:
            return f"이 프로젝트에서 사용할 수 없는 도구입니다: {name}"

        existing = db.execute(
            select(ModuleBinding).where(ModuleBinding.project_id == project.id)
        ).scalars().all()
        for b in existing:
            if b.module_id == module.id:
                return f"이미 바인딩된 도구입니다: {name} (prefix={b.env_prefix})"
            if b.env_prefix == prefix:
                return f"이 프로젝트에서 이미 쓰는 접두사입니다: {prefix}"

        chosen = ""
        from . import shareddb  # noqa: PLC0415 — 순환 import 회피

        if shareddb.is_shared(module) and str(arguments.get("database", "")).strip():
            try:
                chosen = shareddb.choose_db(db, project, str(arguments["database"]),
                                            str(arguments.get("database_purpose", "")))
            except shareddb.SharedDbError as e:
                return f"DB를 고르지 못했습니다: {e}"
        db.add(ModuleBinding(project_id=project.id, module_id=module.id, env_prefix=prefix))
        db.commit()
        audit.record(db, actor, "module.bind", project.name,
                     {"module": name, "prefix": prefix, "via": "plan.solution"})
        bound.append(name)
        keys = sorted(modules_service.binding_env(module, prefix, db=db).keys())
        where = f" — 스키마는 DB {chosen}에 둔다" if chosen else ""
        return f"바인딩 완료: {name} (prefix={prefix}){where} — 주입될 환경변수: {', '.join(keys)}"

    return execute


def render_tasks_doc(tasks: list[dict]) -> str:
    """작업 지시(BuildTask)를 5단계 산출물 문서로 렌더한다.

    표(진행 상태)와 리포 문서의 원천을 하나로 둔다 — 외주 빌더가 MCP로 보는 목록과
    clone해서 보는 문서가 어긋나면 어느 쪽을 믿어야 할지 알 수 없다.
    """
    from . import taskmatch  # noqa: PLC0415 — 커밋 규약 문구를 한 곳에서만 정한다

    lines = ["# 작업 지시 (외주 빌드)", ""]
    if not tasks:
        lines.append("(아직 작업 지시가 없습니다.)")
        return "\n".join(lines) + "\n"
    lines += [
        "확정된 기획 산출물에서 나눈 외주 빌드 단위다. 상태는 플랫폼(MCP `list_tasks`)이",
        "원천이며, 이 문서는 확정 시점의 스냅샷이다.",
        "",
        f"> **커밋 규약** — {taskmatch.CONVENTION_HINT}",
        "> 참조가 없으면 플랫폼이 그 커밋을 어느 작업의 것인지 알 수 없어 진행 현황이",
        "> 갱신되지 않는다(추측하지 않는다). 작업 번호는 MCP `list_tasks`의 `number`다(프로젝트별로 1부터 — 전역 `id`가 아니다).",
        "",
    ]
    for idx, task in enumerate(tasks, start=1):
        # 번호는 문서 안의 순번이 아니라 작업 id다 — 커밋 규약이 가리키는 것과 같아야 한다.
        heading = f"## {idx}. {task['title']}"
        if task.get("id"):
            heading = f"## {idx}. {task['title']} (task #{task['number']})"
        lines.append(heading)
        if task.get("detail"):
            lines += ["", task["detail"]]
        if task.get("verify"):
            lines += ["", f"- **완료 판정**: {task['verify']}"]
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


_TASK_HEADING = re.compile(r"^##\s+\d+\.\s+(?P<title>.+?)\s*\(task\s*#(?P<num>\d+)\)\s*$")
_VERIFY_MARK = re.compile(r"^\s*-\s*\*\*완료 판정\*\*\s*[:：]\s*")


def parse_tasks_doc(text: str) -> list[dict]:
    """render_tasks_doc의 역 — 작업 지시 문서에서 절마다 {number, title, detail, verify}를 읽는다.

    번호는 제목 끝의 `(task #N)`이다(문서 안의 순번이 아니다 — 커밋 규약이 가리키는 번호). 번호가 없는 절은 읽지
    않는다: 어느 작업인지 알 수 없다. 본문은 제목 다음부터 「- **완료 판정**:」 줄 앞까지, 완료 판정은 그 뒤 절
    끝까지(여러 줄이어도). 플랫폼이 렌더한 문서를 다시 읽으면 같은 값이 나온다 — 되먹임으로 바뀌지 않는다.
    """
    sections: list[dict] = []
    current: dict | None = None
    for line in (text or "").replace("\r\n", "\n").split("\n"):
        m = _TASK_HEADING.match(line)
        if m:
            current = {"number": int(m["num"]), "title": m["title"].strip(), "lines": []}
            sections.append(current)
            continue
        if line.startswith(("# ", "## ")):
            current = None   # 작업이 아닌 절
            continue
        if current is not None:
            current["lines"].append(line)
    out = []
    for sec in sections:
        lines = sec.pop("lines")
        at = next((i for i, ln in enumerate(lines) if _VERIFY_MARK.match(ln)), None)
        detail_lines = lines if at is None else lines[:at]
        verify = "" if at is None else "\n".join([_VERIFY_MARK.sub("", lines[at], count=1), *lines[at + 1:]])
        out.append({**sec, "detail": "\n".join(detail_lines).strip(), "verify": verify.strip()})
    return out


def sync_tasks_from_doc(db: Session, project: Project, actor: str) -> dict:
    """기본 브랜치의 작업 지시 문서(05-작업지시.md) → 작업 지시 본문. **문서를 고쳐 main에 반영하면 본문이 따라간다.**

    예전에는 목록 → 문서 한 방향뿐이라, 사람이 문서를 고쳐 push해도 외주 빌더가 MCP list_tasks로 보는 본문은 그대로였다.
    번호(task #N)가 같은 작업의 제목·본문·완료 판정만 고친다 — 상태·메모·커밋은 건드리지 않는다(진행 판정은 커밋이
    한다). 문서에만 있는 번호나 문서에 없는 작업은 만들거나 지우지 않고 알린다(unknown·missing). 리포는 호출측이
    최신화한다(checkout)."""
    from ..models import BuildTask  # noqa: PLC0415
    from . import workspace  # noqa: PLC0415

    workdir = workspace.workdir_for(project)
    ref = workspace.default_branch_ref(workdir, project.branch) if workdir.exists() else None
    text = workspace.read_file_at_ref(workdir, ref, stage_repo_path(PlanStage.tasks)) if ref else None
    if not text:
        return {"read": False, "ref": ref or "", "updated": [], "unknown": [], "missing": []}
    parsed = parse_tasks_doc(text)
    tasks = {t.number: t for t in db.execute(select(BuildTask).where(BuildTask.project_id == project.id)).scalars()}
    updated, unknown = [], []
    for item in parsed:
        task = tasks.get(item["number"])
        if task is None:
            unknown.append(item["number"])
            continue
        new = (item["title"][:255], item["detail"], item["verify"])
        if (task.title, task.detail or "", task.verify or "") != new:
            task.title, task.detail, task.verify = new
            updated.append(task.number)
    missing = sorted(set(tasks) - {i["number"] for i in parsed}) if parsed else []
    if updated:
        db.commit()
        audit.record(db, actor, "plan.tasks.from_doc", project.name,
                     {"ref": ref, "updated": updated, "unknown": unknown, "missing": missing})
    return {"read": True, "ref": ref, "updated": updated, "unknown": unknown, "missing": missing}


def auto_pull_request(project: Project, branch: str, title: str, body: str = "") -> dict:
    """커밋 후 git 상태에 따라 PR 생성·머지를 자동 수행하고 그 결과를 반환한다.

    - 작업 브랜치가 곧 기본 브랜치면 커밋 자체가 반영이므로 PR을 만들지 않는다.
    - 그 외에는 PR을 만들고(이미 있으면 재사용) 머지 가능하면 머지한다.
    - 충돌 등으로 머지가 안 되면 PR을 열어둔 채 사람이 처리하도록 보고한다.
    커밋은 이미 성공했으므로 Gitea 연동 실패로 확정을 되돌리지는 않는다(skipped 보고).
    """
    if branch == project.branch:
        return {"action": "committed", "detail": f"기본 브랜치({project.branch})에 직접 커밋"}
    slug = gitea_service.repo_slug(project.git_url)
    if slug is None:
        # 왜 아닌지를 말해 준다 — 예전 문구("사내 Gitea 리포가 아니어서")는 사내 리포로
        # 작업하는 사람에게 사실과 어긋나 보여서 원인을 짚을 수 없었다. 주소 자체는 싣지
        # 않는다(git_url은 조직 밖 사용자에게 가려지는 값이다 — security.can_view_git_url).
        return {
            "action": "skipped",
            "detail": ("프로젝트 git_url이 사내 Gitea(PAAS_GITEA_URL) 아래의 "
                       "{owner}/{repo} 형태로 읽히지 않아 PR을 만들지 않았습니다 — "
                       "PAAS_GITEA_URL과 프로젝트 git_url의 호스트·경로를 확인하세요."),
        }
    owner, repo = slug
    try:
        # PR이 없으면 여기서 만든다(있으면 그 PR을 재사용).
        pr = gitea_service.ensure_pull_request(owner, repo, branch, project.branch, title, body)
    except gitea_service.GiteaNothingToMerge:
        return {"action": "committed",
                "detail": f"기본 브랜치({project.branch})에 이미 반영되어 있습니다."}
    except gitea_service.GiteaError as e:
        return {"action": "skipped", "detail": str(e)}

    number = pr.get("number")
    result = {"action": "pr_opened", "url": pr.get("html_url")}
    if number is None:
        result["detail"] = "PR 번호를 확인할 수 없어 자동 머지를 건너뜁니다."
        return result
    if pr.get("mergeable") is False:
        # Gitea가 mergeable=false라고만 말하는 단계다 — 충돌인지 브랜치 보호인지는
        # 여기서 알 수 없으므로 원인을 단정하지 않는다(예전 문구는 "충돌로"였다).
        result["detail"] = "Gitea가 이 PR을 머지 불가로 표시했습니다 — PR에서 원인을 확인하세요."
        return result
    try:
        merged, refusal = gitea_service.merge_pull_request(owner, repo, number, title=title)
    except gitea_service.GiteaNothingToMerge:
        # 반영할 것이 없어서 머지가 안 된 것은 실패가 아니다. 같은 작업 브랜치로 여러 번
        # 확정하면 앞선 PR이 이미 머지해 간 뒤라 차이가 0인 PR이 생긴다 — 그걸 "자동 머지
        # 거부"로 보고하면 없는 문제를 찾게 만든다.
        result["action"] = "committed"
        result["detail"] = f"기본 브랜치({project.branch})에 이미 반영되어 있습니다."
        return result
    except gitea_service.GiteaError as e:
        result["detail"] = str(e)
        return result
    if merged:
        result["action"] = "merged"
    else:
        # 거부 사유를 그대로 싣는다. 브랜치 보호·필수 승인·WIP 제목처럼 사람이 조치할
        # 수 있는 것들인데, 사유 없이 "거부됨"만 보면 무엇을 할지 알 수 없다.
        result["detail"] = (
            f"Gitea가 자동 머지를 거부했습니다: {refusal}" if refusal
            else "Gitea가 자동 머지를 거부했습니다(사유 없음) — PR에서 직접 머지하세요."
        )
    return result


def common_constraints(db: Session) -> list[str]:
    """관리자가 등록한 공통 제약사항(모든 프로젝트 적용, 등록 순)."""
    return [c.text for c in db.execute(
        select(PlanConstraint).order_by(PlanConstraint.id)
    ).scalars()]


def build_constraints(db: Session, project: Project) -> dict:
    """외부 빌드의 guardrail이 되는 '가용 모듈 제약' 데이터.

    기존 A2A 카드(모듈→능력·엔드포인트·env_prefix)와 가용 자원 목록에 게이트웨이 경유
    규칙을 더한다. 신규 데이터 소스 없이 기존 서비스 출력을 재사용한다.
    """
    # 주소는 **전체 URL**로 낸다. 이 문서를 받는 쪽은 외주 빌더의 기계이고, 거기에는
    # `/paas/...`의 기준이 없다 — 상대 경로를 적어 두면 사람이 호스트를 추측해야 한다.
    # 기준은 MCP 서버 목록과 같은 곳에서 온다(services/mcp_search.internal_base_url).
    base = mcp_search.internal_base_url()
    api = f"{base}/api/v1" if base else "/paas/api/v1"
    return {
        "project": project.name,
        # 프로젝트와 무관하게 늘 지켜야 하는 환경 제약 — 기획 각 단계에 함께 실린다.
        "common_constraints": common_constraints(db),
        "api_base_url": api,
        # 외주 빌더가 붙는 MCP 서버(작업 지시 조회·진행 보고·제약 확인). 이 주소가 없으면
        # 개발원칙에 "MCP로 보고한다"고만 적히고 어디로 보고하는지가 문서에 없다.
        "plan_mcp_url": f"{api}/plan/projects/{project.id}/mcp",
        # 이 프로젝트에 바인딩된 MCP 서버들의 전체 주소. **키는 싣지 않는다** — 문서와
        # LLM 컨텍스트로 나가는 값이다(키는 배포 시 환경변수로만 주입된다).
        "mcp_servers": [
            {"name": svr["name"], "url": svr["url"]}
            for svr in modules_service.mcp_servers_for_project(db, project) if svr.get("url")
        ],
        "rules": [
            "허용된 내부 도구/자원만 사용한다 — 아래 목록 밖의 자원은 사용 금지.",
            "외부 LLM API·외부 도구/DB URL을 직접 호출하지 않는다.",
            "모든 자원 접근은 중앙 PaaS 게이트웨이를 경유한다 "
            f"(LLM: {api}/proxy/llm, 도구: {api}/proxy/modules/{{module_name}}, "
            f"A2A: {api}/a2a/agents/{{agent_name}}/task).",
            "문서에 주소를 적을 때는 위와 같이 **전체 URL**로 적는다 — 상대 경로(`/paas/...`)는 "
            "받는 쪽에서 기준을 알 수 없다.",
            # 앱 화면의 사용자가 할 일을 알게 — 502 「call failed」로 뭉개면 기다리는 것 말고 할 일이 없다.
            "게이트웨이가 **503 + `error: \"sso_expired\"`**를 주면 LLM 자격증명이 만료된 것이다 — 사용자 화면에 "
            "`detail`(승인 주소가 든 문장)이나 `sso_login.verification_url`을 그대로 보여 주고, `Retry-After`초 뒤 "
            "(또는 사용자가 승인했다고 할 때) 다시 시도한다. 일반 오류로 숨기거나 무한 재시도하지 않는다.",
            # 이 제약은 MCP get_constraints로 외주 빌더에게도 그대로 간다 — 구현하는 쪽이
            # 알아야 하는 사실이라 문서만이 아니라 제약에도 싣는다.
            "앱은 서브패스(`/{조직}/{프로젝트}/`) 아래에서 서비스되고 URL rewrite는 플랫폼이 "
            "한다 — 앱에서 접두사를 붙이거나 벗기지 않는다. 자기 공개 경로는 실행 환경변수 "
            "`PAAS_BASE_PATH`로 오고(Vite는 빌드·dev 서버에 `--base`가 자동으로 붙는다), "
            "자원·API 주소를 절대 경로로 박으면 서브패스 배포에서 깨진다.",
        ],
        "bound_agents": a2a_service.list_project_a2a_cards(db, project),
        "available_resources": modules_service.available_resources(db, project),
        # 공용 DB에 이미 있는 표 — 있는 기준 정보를 다시 만들지 않고 읽어 쓰게(services/shareddb).
        "shared_db_schema": _shared_db_schema(db, project),
    }


def _shared_db_schema(db: Session, project: Project) -> str:
    from . import shareddb  # noqa: PLC0415 — 순환 import 회피

    return shareddb.schema_summary(db, project) if shareddb.configured() else ""


def render_constraints_doc(constraints: dict) -> str:
    """가용 모듈 제약을 마크다운 문서로 정형화(솔루션 구성 단계 컨텍스트·외부 빌드 guardrail용)."""
    lines = [
        f"# 가용 도구 제약 (프로젝트: {constraints['project']})",
        "",
        "## 규칙 (외부 빌드 제약)",
    ]
    lines += [f"- {r}" for r in constraints["rules"]]
    common = constraints.get("common_constraints") or []
    if common:
        lines += ["", "## 공통 제약사항 (모든 프로젝트 적용 — 각 단계에서 반드시 고려)"]
        lines += [f"- {c}" for c in common]
    lines += ["", "## 바인딩된 내부 도구(A2A 능력)"]
    agents = constraints.get("bound_agents") or []
    if agents:
        lines += ["", "```json", json.dumps(agents, indent=2, ensure_ascii=False), "```"]
    else:
        lines.append("- (바인딩된 도구 없음)")
    lines += ["", "## MCP 접속 주소 (전체 URL — 문서에도 이 형태로 적는다)"]
    lines.append(f"- 작업 지시·진행 보고(플랫폼): `{constraints.get('plan_mcp_url', '')}`")
    for svr in constraints.get("mcp_servers") or []:
        lines.append(f"- {svr['name']}: `{svr['url']}`")
    lines.append("- API 키는 문서에 적지 않는다 — 배포 시 환경변수로 주입된다.")
    lines += ["", "## 가용 자원 목록"]
    resources = constraints.get("available_resources") or []
    if resources:
        lines += ["", "```json", json.dumps(resources, indent=2, ensure_ascii=False), "```"]
    else:
        lines.append("- (가용 자원 없음)")
    schema = constraints.get("shared_db_schema") or ""
    if schema:
        lines += ["", "## 공용 DB의 표 (이미 있는 것은 다시 만들지 말고 읽어 쓴다 — 쓰기는 자기 표와 권한을 받은 표만)", schema]
    return "\n".join(lines) + "\n"
