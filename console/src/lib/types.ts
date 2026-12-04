// platform/app/schemas.py 미러 — 백엔드 스키마 변경 시 이 파일을 함께 갱신한다.

export type ProjectType = 'react' | 'python' | 'node' | 'llm' | 'html' | 'streamlit' | 'composite';
export type BuildProfile = 'development' | 'release';
export type DeploymentStatus = 'building' | 'running' | 'failed' | 'stopped';

// 리포에서 감지한 배포 단위 하나 — 빌드 한 번에 대응한다(app/services/structure.py).
// type이 null이면 판정 불가(추측성 기본값을 넣지 않는다).
export interface ProjectComponent {
  name: string;
  path: string; // 리포 루트 기준 상대 경로("."은 루트 자체)
  type: ProjectType | null;
}

export interface ProjectStructure {
  method: string; // deterministic
  source?: string; // repo | plan — 리포를 훑은 것인지 기획이 선언한 것인지
  detected_at?: string;
  git_sha?: string;
  components: ProjectComponent[];
}

export interface ProjectOut {
  id: number;
  name: string;
  type: ProjectType;
  organization_id: number | null;
  org_name?: string | null;
  // organization_id로 생성된 프로젝트는 비관리자에게 마스킹된 값이 온다
  git_url: string;
  branch: string;
  default_profile: BuildProfile;
  // 타입 하나로는 표현할 수 없는 복합 구성을 담는다. 아직 감지하지 않았으면 null —
  // 다음 배포나 '구조 다시 감지'에서 채워진다.
  structure: ProjectStructure | null;
  // 프로필별 자동배포 — 기본 development 켬, release 끔
  auto_deploy_release?: boolean;
  auto_deploy_development?: boolean;
  created_at: string;
}

export interface ProjectCreate {
  name: string;
  type: ProjectType;
  // 둘 중 하나만 — organization_id 지정 시 리포를 내부에서 자동 생성(git_url 불가)
  organization_id?: number | null;
  git_url?: string;
  branch: string;
  health_check_path?: string;
  default_profile?: BuildProfile;
}

export interface OrgOut {
  id: number;
  name: string;
  created_at: string;
  project_count: number;
  // 부서별 기본 LLM(비면 전역 기본) — 그 부서 사용자의 대화·자동 판단이 고르지 않으면 이것으로 돈다
  llm_provider_id?: number | null;
}

export interface GiteaSyncSkip {
  name: string;
  kind: 'org' | 'project';
  reason: string;
}

export interface GiteaSyncResult {
  orgs_created: string[];
  projects_created: string[];
  repos_created: string[];
  projects_deleted: string[];
  skipped: GiteaSyncSkip[];
}

export interface DeploymentOut {
  id: number;
  project_id: number;
  git_sha: string;
  image_tag: string;
  profile: BuildProfile;
  status: DeploymentStatus;
  host_port: number | null;
  error: string | null;
  created_at: string;
  finished_at: string | null;
  // composite 프로젝트에서만 값이 있음 — "backend" | "frontend"
  component?: string | null;
}

export interface EnvVarRow {
  key: string;
  is_secret: boolean;
  value: string; // 마스킹된 표시값
}

export interface ModuleOut {
  id: number;
  name: string;
  type: string;
  category: string | null;
  organization_id: number | null;
  config: Record<string, unknown>;
  egress: EgressVerdict;
}

/** GET /modules/{id}/usage — 이 모듈을 쓰는 에이전트. callers는 최근 days일 게이트웨이 호출(감사 기록)이다. */
export interface ModuleUsage {
  module_id: number;
  module_name: string;
  days: number;
  bindings: { project_id: number; project_name: string; env_prefix: string }[];
  workflows: { id: number; name: string; organization_id: number }[];
  callers: { actor: string; calls: number; last_called_at: string }[];
}

/**
 * 이 모듈로 나가는 **플랫폼 호출**에 내부 정보가 실리는지(services/egress.py).
 * 배포된 앱이 {PREFIX}_URL로 직접 부르는 것까지는 판정 범위가 아니다 — 배지 문구도
 * 그 범위로만 적는다.
 */
export interface EgressVerdict {
  scope: 'local' | 'internal' | 'external' | 'unknown';
  host: string | null;
  secured: boolean;
  findings: string[];
  platform_sends: string[];
}

// 계정 승인 — 가입은 신청일 뿐이고 관리자가 승인해야 로그인할 수 있다
export interface UserOrgOut {
  id: number;
  name: string;
}

export interface UserAccountOut {
  id: number;
  email: string;
  name: string;
  is_approved: boolean;
  is_admin: boolean;
  organization_id?: number | null;
  organization_name?: string | null;
  organizations?: UserOrgOut[];
}

// 파일 저장소 — 로컬 경로 대신 창구 URL로만 다룬다 (services/storage.py)
export interface StorageFile {
  path: string;
  size: number;
  mtime: number;   // 바뀐 때(초)
}

export interface StorageStore {
  name: string;
  root: string;
  organization_id: number | null;
  read_only: boolean;
  exists: boolean;
  url: string;
}

export interface StorageListing {
  store: string;
  read_only: boolean;
  url: string;
  files: StorageFile[];
}

// 바인딩된 모듈은 A2A Agent Card 모양으로 내려온다 (services/a2a.build_agent_card)
export interface ModuleSummary {
  agent_name: string;
  type: string;
  category: string;
  description: string;
  skills: string[];
  env_prefix: string;
  binding_id: number; // 이 프로젝트에서의 바인딩 식별자 — 해제(unbind) 시 사용
  module_id: number; // 바인딩된 모듈 — 설정 수정(PUT /modules/{id}) 시 사용
}

export interface LlmProviderOut {
  id: number;
  name: string;
  kind: 'external' | 'internal';
  base_url: string;
  model: string;
  has_api_key: boolean;
  // kind='aws'(Bedrock)가 서명에 쓰는 서버 ~/.aws 프로필 이름. 비밀이 아니라 어떤
  // 자격증명을 쓸지 고른 결과다 — 만료 시 어느 프로필로 재로그인할지 알아야 한다.
  aws_profile?: string | null;
  // 사람이 고르지 않아도 도는 판단(배포 점검·실패 원인·레포 검토)이 쓰는 모델. 하나만 참이다.
  is_default?: boolean;
  // 미지정(null) = 전역(모든 프로젝트에서 사용 가능), 지정 시 해당 조직 소속 프로젝트에서만 사용 가능
  organization_id?: number | null;
  org_name?: string | null;
}

// 에이전트 기획 (Agent Planning)
export interface PlanArtifactOut {
  stage: 'spec' | 'architecture' | 'solution' | 'principles' | 'tasks';
  title: string;
  repo_path: string;
  commit_sha: string | null;
  confirmed: boolean;
  default_request?: string; // 입력창 기본값(바로 생성 요청 가능)
  // 확정 시 git 상태에 따라 자동 수행된 결과
  git_action?: 'committed' | 'merged' | 'pr_opened' | 'skipped' | null;
  git_detail?: string | null;
  pull_request_url?: string | null;
}

export interface PlanSessionOut {
  id: number;
  branch: string;
  provider: string;
  project_id: number;
  project_name: string;
  // 「브랜치 머지」로 미반영분을 반영한 시각(기록용). 버튼을 보일지는 이 값이 아니라 미반영 커밋 수로
  // 정한다(api.planBranch). 작업 지시를 재생성하면 서버가 null로 되돌린다.
  merged_at: string | null;
  artifacts: PlanArtifactOut[];
}

export interface PlanMessageReply {
  summary: string; // 대화창에 보일 응답 개요
  document: string; // 산출물 편집기에 들어갈 문서 본문
  used_modules?: string[];
  context_files?: string[]; // 본문까지 참조한 리포 파일
  bound_modules?: string[]; // 솔루션 구성 단계에서 이번에 바인딩된 모듈
  compacted?: boolean; // 압축된 컨텍스트로 생성됐는지
  // 길이 제한에서 잘렸는지. 부분 결과는 그대로 온다 — 화면이 경고해 잘린 문서를
  // 확정하지 않게 한다(조용히 저장되면 문서 끝의 C4 블록이 사라진 채 확정된다).
  truncated?: boolean;
}

export interface PlanArtifactContent {
  stage: string;
  repo_path: string;
  content: string;
  confirmed: boolean;
  // session = 이 세션에서 확정 · repo = 리포에 이미 있던 문서
  // tasks = 작업 지시 목록에서 렌더한 문서(⑤단계) · '' = 없음
  source: 'session' | 'repo' | 'tasks' | '';
}

// 세션 마무리 — 작업 브랜치를 기본 브랜치로 반영한 결과
export interface PlanMergeOut {
  branch: string;
  action: 'merged' | 'pr_opened' | 'committed' | 'skipped';
  detail: string | null;
  pull_request_url: string | null;
  // 다 반영된 작업 브랜치를 지웠는지(정리)
  branch_deleted?: boolean;
}

// 작업 브랜치에 기본 브랜치로 아직 반영되지 않은 커밋 수 — 있을 때만 「브랜치 머지」를 보인다
export interface PlanBranchOut {
  branch: string;
  base: string;
  unmerged: number | null;
}

// 기획 세션 이력 — 재개·삭제 대상 선택용
export interface PlanSessionSummary {
  id: number;
  project_id: number;
  project_name: string;
  provider: string;
  branch: string;
  confirmed_stages: string[];
  task_count: number;
  created_at: string | null;
}

export interface PlanChatMessage {
  role: 'user' | 'assistant';
  content: string;
  created_at: string | null;
}

// 모든 프로젝트에 적용되는 공통 제약사항 — 기획 각 단계의 제약 문서에 함께 실린다
export interface PlanConstraintOut {
  id: number;
  text: string;
  created_at: string | null;
}

// 외주 빌드 작업 지시(work order)
export type BuildTaskStatus = 'pending' | 'in_progress' | 'done' | 'blocked';

export interface BuildTaskOut {
  id: number;
  // 프로젝트별 작업 번호 — 커밋 규약(`task #3`)에 쓰는 값. id는 API 식별자다.
  number: number;
  title: string;
  detail: string;
  verify: string; // 완료 판정 기준
  status: BuildTaskStatus;
  note: string;
  commit_sha: string | null;
}

// 진행 현황을 기본 브랜치 기준으로 맞춘 결과 — 보고가 아니라 반영된 커밋이 기준이다
export interface BuildTaskSync {
  base_ref: string; // 판정 기준 ref(예: origin/main) — 비어 있으면 판정하지 못함
  merged: number; // 기본 브랜치에 반영된 작업 수
  pending: number; // 커밋은 있지만 아직 반영되지 않은 작업 수
  // 판정 근거(커밋 메시지의 `task #N` 참조 또는 빌더가 보고한 sha)를 찾지 못한 작업 수.
  // 화면이 이걸 보여줘야 "반영 0건 · 대기 0건"이 판정할 게 없었던 것인지 구분된다.
  unmatched: number;
  // 기본 브랜치의 작업 지시 문서에서 본문을 고친 작업 번호 — 문서를 고쳐 main에 반영하면 본문이 따라간다
  doc_updated?: number[];
  tasks: BuildTaskOut[];
}

// 외주 빌드 결과의 LLM·모듈 사용 검증
export interface ComplianceFinding {
  rule: string;
  file: string;
  line: number;
  snippet: string;
  detail: string;
}

export interface ComplianceOut {
  project: string;
  findings: ComplianceFinding[];
  summary: Record<string, number>;
  builder_prompt: string;
}

export interface PlanBuildEvent {
  actor: string;
  action: string;
  detail: Record<string, unknown> | null;
  created_at: string | null;
}

export interface PlanBuildStatus {
  project: string;
  branch: string;
  events: PlanBuildEvent[];
}

// 단계별 C4 시각화 — 확정 산출물에 실린 mermaid C4 블록에서 서버가 읽어 온 그래프.
// 조회 가능한 레벨은 어느 단계가 확정됐는지에 달려 있다(app/services/c4.py).
export type C4Base = 'person' | 'system' | 'container' | 'component' | 'boundary';

export interface C4Element {
  kind: string; // 문서에 쓰인 선언 그대로(Person_Ext·ContainerDb 등)
  base: C4Base;
  alias: string;
  label: string;
  technology: string;
  description: string;
  external: boolean; // _Ext 선언 — 우리가 만들지 않는 사용자·시스템·솔루션
  shape: string;
  boundary_type: string;
  parent: string | null; // 이 요소를 감싼 경계의 alias
  link: string;
  tags: string;
  paths: string[]; // 이 component가 구현된 리포 파일 — code 레벨의 대상
}

export interface C4Relation {
  source: string;
  target: string;
  label: string;
  technology: string;
  bidirectional: boolean;
}

export interface C4Level {
  stage: string; // 이 그림이 실려 있던 단계
  // false = 편집 중 초안에서 읽은 그림(아직 확정 전). 그림은 확정을 검토하는 도구이므로
  // 초안에서도 보이고, 화면은 둘을 구분해 표시한다.
  confirmed: boolean;
  title: string;
  elements: C4Element[];
  relations: C4Relation[];
}

export interface C4Model {
  project_id: number;
  levels: Partial<Record<'context' | 'container' | 'component', C4Level>>;
}

export interface ReviewFinding {
  severity: string;
  file: string;
  comment: string;
}

export interface ReviewResult {
  findings: ReviewFinding[];
  max_severity: string;
}

// 온톨로지 전환 현황 — 문서가 그래프로 얼마나 옮겨졌는지(app/services/ontology_status.py).
// 퍼널의 각 단계는 직전 단계의 부분집합이다 — 그래야 "어디서 떨어졌나"가 읽힌다.
export interface OntologyStore {
  store: string;
  indexed: number;        // 색인 DB에 행이 있는 문서
  extracted: number;      // 본문을 읽어 낸 문서
  extract_failed: number;
  truncated: number;
  with_nodes: number;     // 노드가 하나라도 생긴 문서(= 전환됨)
  with_edges: number;
  no_nodes: number;       // 본문은 읽혔는데 노드가 없다 — 가장 조용한 실패
  nodes: number;
  edges: number;
  stale_nodes: number;    // 지금은 본문을 못 읽는 문서에 매달린 옛 노드
  node_kinds: Record<string, number>;
  edge_kinds: Record<string, number>;
  node_buckets: Record<string, number>;
  gap_paths: string[];
  table_schemas: { columns: string[]; documents: number; store: string }[];
  failure_reasons: Record<string, number>;
  by_suffix: Record<string, { indexed: number; failed: number }>;
  last_indexed_at: number | null;
  daily: { date: string; documents: number }[];
}

// 정보 조회(탐색) — 노드는 **문서를 넘어 이름으로 묶인** 단위다. 같은 표 양식이 320개
// 문서에 있으면 하나로 보고 documents로 센다(app/services/docsearch.node_search).
export interface OntologyNode {
  kind: string;
  name: string;
  documents: number;
  detail: string | null;
}

export interface OntologyNeighbor {
  rel: string;
  kind: string;
  name: string;
  documents: number;
  detail: string | null;
  sample_path: string | null;
}

export interface OntologyNeighborhood {
  node: { kind: string; name: string; documents: number; paths: string[] };
  out: OntologyNeighbor[];
  in: OntologyNeighbor[];
  // 상한을 넘은 이웃이 있다 — 없는 것처럼 보이게 하지 않는다.
  truncated: boolean;
}

export interface OntologyOverview {
  stores: OntologyStore[];
  errors: { store: string; error: string }[];
  totals: {
    stores: number;
    indexed: number;
    extracted: number;
    extract_failed: number;
    truncated: number;
    with_nodes: number;
    with_edges: number;
    no_nodes: number;
    nodes: number;
    edges: number;
    stale_nodes: number;
    conversion_rate: number;
    node_kinds: Record<string, number>;
    edge_kinds: Record<string, number>;
    node_buckets: Record<string, number>;
  };
  funnel: { stage: string; count: number; detail?: string }[];
  table_schemas: { columns: string[]; documents: number; store: string }[];
  failure_reasons: Record<string, number>;
  daily: { date: string; documents: number }[];
}

// 배포 전 점검 — 걸기 전에 알 수 있는 것(의존성 선언·실행 폴더·기동 스크립트 검증 등).
// 막지 않는다: 감지가 못 맞히는 구성이 있으므로 판단은 사람이 한다.
export interface DeployCheckItem {
  key: string;
  title: string;
  status: 'ok' | 'warn' | 'fail';
  detail: string;
  fix: string;
}

export interface DeployCheckOut {
  profile: string;
  detected: string;
  run_dir: string;
  items: DeployCheckItem[];
  summary: { ok: number; warn: number; fail: number };
  // 결정론 항목 위에 얹히는 기본 LLM의 판단. 못 받았으면 advice가 비고 error에 이유가 온다.
  advice: string;
  provider: string;
  error: string;
}

// 기동 스크립트(start.cmd). problems가 비어 있지 않으면 저장할 수 없다 — 이 스크립트는
// 서버에서 서비스 권한으로 실행되므로, 검증을 통과하지 못한 것을 경고만 하고 넘기지 않는다.
// 「LLM으로 작성」의 첫 단계 — 리포를 다시 감지한 배포 유닛(단일 배포면 비어 있다)
export interface StartScriptUnitsOut {
  components: string[];
  structure: string;
  changed: boolean;
  before: string;   // 바뀌었으면 이전 구조 요약
}

export interface StartScriptOut {
  script: string;
  // 작성할 때 참고한 지난 실패 배포(그 유닛의 마지막 배포가 실패였을 때)
  failure_deployment_id?: number | null;
  problems: string[];
  // 프롬프트에 실은 사실 — 무엇을 보고 쓴 것인지 사람이 확인할 수 있어야 한다.
  facts: string;
  source: 'template' | 'project';
  // 이 스크립트가 어느 유닛의 것인지(''는 단일 배포), 그리고 고를 수 있는 컴포넌트 목록.
  component: string;
  components: string[];
  // 프로필도 따로다 — 개발 배포는 dev 서버로, 운영 배포는 빌드본으로 뜬다.
  profile: BuildProfile;
  // LLM이 몇 번 썼는지(2 = 검증 문구를 돌려주고 한 번 고친 것).
  attempts: number;
}

// 코드 구조 시각화 — 정적 파싱으로 만든 파일→클래스/함수 계층 트리(요청 1)
export interface CodeMapNode {
  kind: 'class' | 'function' | 'method';
  name: string;
  signature: string;
  doc: string;
  lineno: number;
  // class 노드의 상위 클래스 이름들 — code 레벨 다이어그램의 상속선 근거.
  // signature 문자열에도 들어 있지만, 표시용 문자열을 다시 파싱하면 문구가 바뀔 때
  // 조용히 선이 사라진다(services/codemap.py 참고).
  bases?: string[];
  children: CodeMapNode[];
}

export interface CodeMapFile {
  path: string;
  lang: string;
  summary: string;
  children: CodeMapNode[];
}

export interface CodeMapOut {
  files: CodeMapFile[];
}

// 외부 API 디렉터리 검색 결과(요청 3)
/** 외부 API 디렉터리에 실제로 있는 카테고리와 그 개수(고정 표가 아니다). */
export interface ApiCategory {
  name: string;
  count: number;
}

export interface ApiSearchResult {
  id: string;
  title: string;
  description: string;
  provider: string;
  categories: string[];
  homepage: string;
  spec_url: string;
  /** 어느 카탈로그에서 온 항목인지(apisguru | publicdata). 검색 조건으로도 쓴다. */
  source: string;
}

/** 수집 현황 — 소스별 건수. 한 번도 못 받은 소스도 0건으로 내려온다(enabled로 구분). */
export interface ApiCatalogSource {
  label: string;
  /** 서버에 그 소스의 주소가 설정돼 있는가. false면 애초에 부르지 않는다. */
  enabled: boolean;
  total: number;
  removed: number;
  updated_at: string | null;
}

export interface ApiCatalogStatus {
  total: number;
  sources: Record<string, ApiCatalogSource>;
}

// composite 프로젝트의 컴포넌트별 상태 — 서버구성 표 + 토폴로지 다이어그램이 함께 쓴다
export interface ComponentStatus {
  name: string; // "backend" | "frontend"
  status: string;
  internal_port: number | null;
}

export interface RedirectRuleSummary {
  from_path: string;
  to_path: string;
  kind: 'redirect' | 'rewrite';
  status_code: number;
}

// 서버구성 시각화 — 런타임/프록시 백엔드 + 등록된 사이트(라우팅 항목) 목록
export interface ServerConfigSite {
  project_id: number;
  project_name: string;
  profile: BuildProfile;
  domain: string;
  path_prefix: string;
  status: string;
  // 프록시가 실제로 전달하는 업스트림 — 떠 있지 않으면 null
  internal_host: string | null;
  internal_port: number | null;
  // 이 프로필에 진행 중인 배포가 있는지 — 있으면 배포 버튼이 「재배포」
  deploying?: boolean;
  redirect_count: number;
  redirects: RedirectRuleSummary[];
  // composite 프로젝트만 채워짐 — 일반 프로젝트는 null
  components: ComponentStatus[] | null;
  // 프록시 설정(IIS web.config 등)에 실제로 라우팅이 구성됐는지 — 추적하지 않는
  // 백엔드(caddy/apache)에서는 null
  in_proxy: boolean | null;
  // 이 프로필의 자동배포가 켜져 있는지
  auto_deploy?: boolean;
}

export interface UnregisteredSite {
  name: string;
  rewrite_targets: string[];
}

export interface WindowsServiceInfo {
  name: string;
  state: string;
  project_name: string | null;
  profile: BuildProfile | null;
  slot: string | null;
  // 같은 프로젝트·프로필의 슬롯이 둘 다 남아 있음 — 다음 배포를 막던 상태
  duplicate_slot: boolean;
}

export interface ServerConfigOut {
  runtime_backend: string;
  proxy_backend: string;
  sites: ServerConfigSite[];
  // 프록시 설정(web.config)에만 있고 DB 프로젝트로 등록되지 않은 항목 (추적 백엔드만)
  unregistered: UnregisteredSite[];
  // 실제로 등록된 Windows Service (windows_service 런타임에서만 채워짐)
  windows_services: WindowsServiceInfo[];
}

export interface RedirectRule {
  id: number;
  project_id: number;
  from_path: string;
  to_path: string;
  kind: 'redirect' | 'rewrite';
  status_code: number;
  created_at: string;
}

export interface AuditRow {
  actor: string;
  action: string;
  target: string;
  detail: Record<string, unknown> | null;
  at: string;
}

/** 작업 로그 대시보드가 읽는 LLM 호출 집계 — 셈은 서버가 한다(api/telemetry.py). */
export interface LlmCallBucket {
  /** 묶은 이름 — 모델별이면 "프로바이더 / 모델", 경로별이면 요청 경로, 일별이면 날짜. */
  key: string;
  calls: number;
  failed: number;
  avg_ms: number;
  tokens: number;
  /** 단가를 아는 호출만 더한 비용(USD) — 하나도 모르면 null. */
  cost_usd: number | null;
  priced_calls: number;
}

export interface LlmTelemetry {
  days: number;
  /** 창 안의 행이 상한을 넘어 최근 것만 센 경우 — 숫자를 그대로 믿지 말라는 표시. */
  truncated: boolean;
  totals: {
    calls: number;
    failed: number;
    p50_ms: number;
    p95_ms: number;
    prompt_tokens: number;
    completion_tokens: number;
    /** 서버가 직접 단가를 얻은 프로바이더(지금은 Azure)의 호출만 더한 비용. 하나도 없으면 null. */
    cost_usd: number | null;
    priced_calls: number;
  };
  /** 비용 계산에 쓴 단가 — 출처(Azure Retail Prices API)·미터·적용일. */
  prices: { provider: string; input: number; cached_input: number; output: number; unit: string; source: string;
            tier: string; effective: string; meters: Record<string, string> }[];
  by_model: LlmCallBucket[];
  by_route: LlmCallBucket[];
  /** 누가 냈는지 — 사람 이메일·앱 키(app-…)·작업을 맡긴 사람. Bedrock은 승인자 한 사람으로 서명해 CloudTrail로는 못 나눈다. */
  by_actor: LlmCallBucket[];
  /** 프롬프트 판(「모듈.상수@해시」)별 — 같은 이름에 해시가 둘이면 고친 앞뒤다. signals는 실패 신호 수. */
  by_prompt: (LlmCallBucket & { signals: number })[];
  /** 응답을 받은 뒤에 안 실패(JSON 아님·지어낸 주소·맞지 않는 동작)별 호출 수. */
  signals: { key: string; calls: number }[];
  daily: LlmCallBucket[];
  /** 입력 구성 — 구간(system·tools·history·tool_call·tool_result·image)별 **추정** 토큰. */
  composition: { key: string; tokens: number }[];
  /** 입력의 세부 — "구간:이름"(지시문의 구역·대화의 구역·자료 출처)별 추정 토큰, 상위만. */
  composition_detail: { key: string; tokens: number }[];
  /** 도구 결과가 차지한 입력 — 자료 출처별(사내 문서 · 저장소, 내 문서…, 추정). */
  tool_results: { key: string; tokens: number }[];
  /** 출력 구성 — "글 답" 또는 도구 이름(show_report 등)별 추정 토큰. */
  output: { key: string; tokens: number }[];
  /** 출력 상한에 걸려 잘린 호출 수 — 그 출력은 "원래 더 길었을" 값이다. */
  truncated_calls: number;
  /** 결과 종류별, 읽어 들인 도구 결과 구간마다의 출력 중앙값(비교이지 인과가 아니다). */
  outcomes: {
    outcome: string;
    turns: number;
    median_input: number;
    median_output: number;
    bins: { label: string; turns: number; median_output: number }[];
  }[];
  /** 읽은 자료가 결과에 쓰였는지 — 출처별. 경로는 내려오지 않는다. */
  citations: { source: string; reads: number; cited: number; chars: number; uncited_chars: number }[];
  /** 최근 턴 — 도구 왕복을 묶은 한 번의 요청. round_inputs는 왕복마다의 입력 토큰. */
  turns: {
    turn_id: string;
    at: string;
    route: string;
    model: string;
    rounds: number;
    prompt_tokens: number;
    completion_tokens: number;
    cached_tokens: number;
    round_inputs: number[];
    tool_calls: number;
    outcome: string;
  }[];
  cached_tokens: number;
  failures: {
    at: string;
    model: string;
    provider: string;
    route: string;
    path: string;
    error: string | null;
    actor: string;
  }[];
}

/** 평가 탭이 읽는 답변 평가 집계 — 누가 매겼는지는 내려오지 않는다(사람 수만). */
export interface QualityTelemetry {
  days: number;
  totals: { rated: number; good: number; poor: number; raters: number };
  by_model: { key: string; rated: number; good: number; poor: number }[];
  recent_poor: { at: string; model: string; provider: string; reason: string; turn_id: string }[];
}

/** 작업 로그 「추적」의 턴 한 줄 — 수치와 이름뿐(본문 없음). */
export interface LlmTurnRow {
  turn_id: string;
  at: string;
  label: string;
  models: string[];
  prompts: string[];
  rounds: number;
  ms: number;
  prompt_tokens: number;
  completion_tokens: number;
  cached_tokens: number;
  tool_calls: number;
  failed: number;
  signals: string[];
  truncated: boolean;
  outcome: string;
}

export interface LlmTurnList {
  days: number;
  truncated: boolean;
  total: number;
  turns: LlmTurnRow[];
  options: { labels: string[]; models: string[]; outcomes: string[]; signals: string[] };
}

export interface LlmTurnDetail {
  turn_id: string;
  label: string;
  feature: string;
  route: string;
  trace_id: string | null;
  outcome: string;
  reads: { source: string; reads: number; cited: number; chars: number; uncited_chars: number }[];
  rounds: {
    id: number; at: string; round: number; provider: string; model: string; path: string; ok: boolean; ms: number;
    error: string | null; prompt_tokens: number; completion_tokens: number; cached_tokens: number; tool_calls: number;
    finish_reason: string; prompt: string; signals: string[];
    parts: { part: string; name?: string; tokens: number }[];
    output_parts: { part: string; name?: string; tokens: number }[];
  }[];
  /** 그 답에 매긴 평가 — 누가 매겼는지는 내려오지 않는다. */
  ratings: { at: string; score: number; reason: string }[];
}

export interface GpuInfo {
  index: number;
  name: string;
  vram_total: number;
  vram_used: number;
  util_percent: number;
}

export interface StatusSnapshot {
  host_os?: string;
  // 지금 유효한 런타임(k8s | windows_service | docker)과 리버스프록시 — OS가 아니라
  // 실제 구성이다. enterprise 티어는 PAAS_RUNTIME_BACKEND와 무관하게 k8s다.
  runtime_backend?: string;
  proxy_backend?: string;
  // 이 구성에서 GPU를 배정할 수 있는가(런타임 + OS 능력). 실제 장치 유무는 gpus가 말한다.
  gpu_supported?: boolean;
  // Docker 라이선스 안내 — Docker 런타임이 아니면 빈 값이다.
  docker_hint?: string;
  cpu_percent?: number;
  memory?: { total: number; used: number; percent: number };
  disk?: { total: number; used: number; percent: number };
  // 주요 점유 항목(services/monitor) — 프로세스는 누가 쓰는지로 묶는다(배포한 앱·플랫폼·그 밖의 프로세스).
  // 폴더 크기는 뒤에서 재고 10분 동안 둔다 — 처음에는 measuring이 참이고 items가 비어 있다.
  top?: {
    cpu: TopConsumer[];
    memory: TopConsumer[];
    disks: { mount: string; total: number; used: number; percent: number }[];
    folders: { items: TopFolder[]; measured_at: string | null; measuring: boolean };
  };
  gpus: GpuInfo[];
  system?: string;
  // 백엔드 인스턴스(services/monitor.backend_instance) — 하나다(스케줄러·작업 상태가 프로세스 안에 있다).
  backend?: {
    instances: number; pid: number; llm_turns: number; scheduler: boolean;
    background: { analysis: number; tasks: number };
    request_threads?: { busy: number; limit: number };
    started_at?: string; uptime_seconds?: number; memory?: number; threads?: number;
  };
}

/** 임시 작업 — 코드에 둔 운영 스크립트(services/tempjobs). 현황은 스케줄러 job, 이력은 한 일이 있을 때만. */
/** 대시보드 「관리자 정보」 — 관리자 계정·관리자 키(이름만)와 메일 발송 설정(GET /system/admin-info). */
export interface AdminInfo {
  admins: { email: string; name: string; approved: boolean; created_at: string | null }[];
  admin_keys: { name: string; created_at: string | null }[];
  pending_users: number;
  mail: {
    configured: boolean;
    smtp_host: string;
    smtp_port: number;
    smtp_starttls: boolean;
    mail_from: string;
    allowed_domains: string[];
    max_per_hour: number;
    max_recipients: number;
    max_bytes: number;
    register_notify_to: string[];
  };
}

/** 대시보드 「내부 저장소」 — PAAS_STORAGE_ROOT를 플랫폼이 실제로 쓰는 것(.infosource)과 그 밖의 맨 위 항목. */
export interface InternalStorageUsage {
  root: string;
  exists: boolean;
  platform_files: number;
  platform_bytes: number;
  groups: {
    purpose: string;
    source_id: number | null;
    source: string;
    count: number;
    bytes: number;
    modified: string | null;
    files: { path: string; size: number; modified: string }[];
  }[];
  others: { name: string; dir: boolean; size: number | null; store: string | null; trash: boolean }[];
  others_truncated: boolean;
  /** 내부 저장소와 겹치는 문서 저장소 — inside면 내부 저장소 아래에 있다. */
  overlaps: { store: string; root: string; inside: boolean }[];
}

export interface TempJob {
  id: string;
  title: string;
  description: string;
  events: string[];
  job: {
    id: number; enabled: boolean; interval_seconds: number; last_run_at: string | null;
    last_status: 'ok' | 'failed' | 'skipped' | null; last_detail: Record<string, unknown> | null;
    consecutive_failures: number;
  } | null;
  history: { at: string; actor: string; detail: Record<string, unknown> | null }[];
}

export interface TopConsumer {
  kind: 'app' | 'platform' | 'process';
  label: string;
  cpu: number;      // 전체 CPU 대비 %
  memory: number;   // 바이트(RSS)
  count: number;    // 묶인 프로세스 수
}

export interface TopFolder {
  kind: 'app' | 'platform';
  label: string;
  path: string;
  bytes: number;
  complete: boolean;  // 항목이 너무 많아 다 재지 못했으면 false — 실제는 이보다 크다
}

export interface HealthInfo {
  ok: boolean;
  // 모델에는 있는데 DB에는 없는 컬럼(`테이블.컬럼`). 비어 있지 않으면 그 테이블을 읽는
  // 화면이 전부 500이 된다 — 마이그레이션이 덜 돌았다는 뜻이다.
  schema_missing?: string[];
  // DB 리비전과 코드 리비전 — 다르면(behind) 마이그레이션이 덜 돌았다(빠진 열이 없어도 자료 옮기기가 건너뛰어졌을 수 있다)
  schema_revision?: { db: string[]; code: string[]; behind: boolean };
  schema_recovery?: string;
  // 이 백엔드 프로세스가 **적재한** 커밋(기동 시점에 읽는다). SW 업데이트가 실제로
  // 반영됐는지를 이것 하나로 확인한다 — 디스크가 아니라 돌고 있는 쪽을 말한다.
  // .git이 없는 설치본에서는 빈 문자열.
  revision?: string;
  branch?: string;
  platform_name?: string;
  tier: string;
  host_os: string;
  features: string[];
  gitea_url: string | null;
  base_domain: string;
  // 배포된 앱 주소의 스킴(PAAS_PLATFORM_PUBLIC_URL 기준). 미설정이면 null —
  // 콘솔이 자기 자신이 열린 스킴을 쓴다.
  public_scheme: string | null;
  // 배포된 앱의 공개 경로 접두사(프로필마다) — dev_suffix는 두 접두사가 같을 때만 붙는 형제 이름(~dev)
  app_paths?: { release: string; development: string; dev_suffix: string };
}

export interface ApiKeyIssued {
  name: string;
  key: string;
  is_admin: boolean;
}

export interface McpDirectoryItem {
  id: string;
  name: string;
  category: string;
  description: string;
  url: string;
  vendor: string;
  /** 기준 주소(PAAS_MCP_INTERNAL_BASE_URL)가 없을 때 url은 비고 경로만 온다. */
  path: string;
}

export interface ModuleUsageItem {
  id: number;
  name: string;
  type: string;
  category?: string | null;
  env_prefix: string;
  injected_env_keys: string[];
}

export interface ModuleHistoryItem {
  id: number;
  actor: string;
  action: string;
  target: string;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface ProjectModuleReportOut {
  project_id: number;
  project_name: string;
  org_name?: string | null;
  total_active_modules: number;
  total_injected_envs: number;
  active_modules: ModuleUsageItem[];
  history: ModuleHistoryItem[];
}

export interface GlobalModuleUsageSummary {
  module_id: number;
  module_name: string;
  type: string;
  category?: string | null;
  organization_name?: string | null;
  bound_project_count: number;
  bound_projects: string[];
  created_at: string;
}

export interface PlatformModuleReportOut {
  total_modules: number;
  total_bindings: number;
  modules: GlobalModuleUsageSummary[];
  recent_history: ModuleHistoryItem[];
}

// 주기 갱신 모니터 — 대시보드가 읽는 값(app/services/scheduler.py)
export interface ScheduledJobRow {
  id: number;
  name: string;
  kind: string;
  target: string;
  enabled: boolean;
  interval_seconds: number;
  last_run_at: string | null;
  last_status: 'ok' | 'failed' | 'skipped' | null;
  last_ms: number | null;
  last_detail: Record<string, unknown> | null;
  consecutive_failures: number;
  /** 주기가 지났는데 아직 안 돈 것 — "밀렸다"가 모니터의 첫 질문이다. */
  overdue: boolean;
}

export interface SchedulerSnapshot {
  running: boolean;
  tick_seconds: number;
  failing: number;
  never_run: number;
  jobs: ScheduledJobRow[];
}

// --- 워크플로 (조직 단위, LLM 대화로 구성, 플랫폼 자원을 엮어 실행) ---
// 표현은 작은 JSON 스펙이다(app/services/workflow.py에 스키마와 검증기). 그림은 파생물 —
// 스펙이 원천이고 화면이 dagre로 배치해 그린다.
export interface WorkflowNode {
  id: string;
  type: string;
  label?: string;
  // 종류마다 쓰는 항목이 다르다(store·query·prompt·module·tool·when·title…).
  [field: string]: unknown;
}

export interface WorkflowEdge {
  from: string;
  to: string;
  // 분기에서 나가는 연결에만 있다.
  case?: '참' | '거짓';
}

export interface WorkflowSpec {
  nodes: WorkflowNode[];
  edges: WorkflowEdge[];
}

// 대화에서 LLM이 읽어 낸 업무 — 스펙과 **따로** 내놓게 해서 사람이 검토한다.
// 그럴듯한 스펙이 내 업무가 아닌 경우를 스펙만 보고는 알아볼 수 없다.
export interface WorkflowExtracted {
  entities?: { name: string; note?: string }[];
  states?: { entity: string; name: string; note?: string }[];
  transitions?: { from: string; to: string; trigger?: string; node?: string }[];
  constraints?: { text: string; origin?: string; node?: string }[];
}

// 워크플로 ↔ 저장소 온톨로지 연결(services/workflowlinks)
export interface WorkflowLink {
  id: number;
  subject_kind: 'workflow' | 'step' | 'entity' | 'state' | 'constraint';
  subject: string;
  rel: 'uses' | 'read' | 'matches' | 'mentions' | 'grounded_in';
  store: string;
  target_kind: 'store' | 'document' | 'section' | 'term' | 'table';
  target: string;
  path: string;
  detail: string;
  source: 'spec' | 'run' | 'name' | 'index' | 'llm';
  confirmed: boolean;
}

export interface WorkflowLinks {
  stores: string[];
  links: WorkflowLink[];
  graph: {
    nodes: { id: string; label: string; kind: string; store?: string; path?: string }[];
    links: { source: string; target: string; label: string; link_id?: number; confirmed?: boolean }[];
  };
  unground_rules: string[];
  counts?: Record<string, number>;
  suggested?: number;
  note?: string;
  skipped?: string[];
}

export interface WorkflowOut {
  id: number;
  organization_id: number;
  org_name: string;
  name: string;
  description: string;
  spec: WorkflowSpec;
  extracted: WorkflowExtracted;
  version: number;
  summary: { node_count: number; human_steps: number; types: string[] };
  created_at: string;
  updated_at: string;
  // 상세 조회에만 있다 — 저장된 스펙이 **지금도** 유효한가(저장소·모듈이 사라질 수 있다).
  problems?: string[];
  // 상세 조회에만 — 이 워크플로가 지켜야 하는 제약(스스로 읽어 둔 것).
  constraints?: string[];
}

export interface WorkflowNodeType {
  type: string;
  label: string;
  help: string;
  required: string[];
  optional: string[];
}

export interface WorkflowResources {
  organization: string;
  stores: { name: string; read_only: boolean; exists: boolean }[];
  modules: { name: string; type: string; category: string }[];
  providers: { name: string; model: string; is_default: boolean }[];
  default_provider: string;
  node_types: WorkflowNodeType[];
  branch_kinds: string[];
  cases: string[];
}

export interface WorkflowProposal {
  summary: string;
  spec: WorkflowSpec;
  extracted: WorkflowExtracted;
  // 비어 있지 않으면 저장할 수 없다(검증 실패).
  problems: string[];
  // 읽어 낸 것과 스펙이 맞물리는지에 대한 **검토 메모** — 막지는 않는다.
  review: string[];
  attempts: number;
  provider: string;
  facts: string;
}

export interface WorkflowMessageOut {
  role: 'user' | 'assistant';
  content: string;
  created_at: string;
}

// 워크플로 평가 — 사람이 하는 일을 에이전트로 옮길 수 있는가, 옮기려면 무엇을 바꿔야 하는가.
// 판정은 LLM이 하고 **셈은 서버가 다시 한다**(모델의 숫자를 믿지 않는다).
export type AgentVerdict = 'agent' | 'partial' | 'human';

export interface WorkflowStepAssessment {
  id: string;
  type: string;
  verdict: AgentVerdict;
  why: string;
  // 바꿔 넣을 노드 종류 — 쓸 수 있는 종류만 남는다(없는 도구 제안은 걸러진다).
  becomes: string[];
  change: string;
  // 그러려면 있어야 하는 것. 비어 있으면 지금 바로 가능하다.
  needs: string[];
  ready_now: boolean;
}

export interface WorkflowAssessment {
  provider: string;
  summary: string;
  steps: WorkflowStepAssessment[];
  metrics: {
    total: number;
    human: number;
    assessed: number;
    agent: number;
    partial: number;
    human_only: number;
    ready_now: number;
    // 사람 단계 중 손을 떠날 수 있다고 본 비율(%)
    shift_rate: number;
  };
  missing: string[];
  risks: string[];
  // 서버가 붙이는 검토 메모(모델이 빠뜨린 사람 단계, 스펙에 없는 단계를 가리킨 항목 등)
  notes: string[];
  facts: string;
  // 이 평가를 그대로 다음 구성 요청으로 쓸 수 있게 만든 문장. 비어 있으면 당장 할 것이 없다.
  change_request: string;
}

// 정보 업데이트 — app/api/sources.py의 _out과 services/infosource.py의 scan 결과에 맞춘다.
// 헤더는 **이름만** 온다(값은 서버 밖으로 나오지 않는다).
export type SourceKind = 'web' | 'api' | 'mcp';

export interface SourceMenuItem {
  label: string;
  url: string;
  children: SourceMenuItem[];
}

export interface SourcePage {
  url: string;
  title: string;
  kind: string;
  info: string;
  filters: string[];
  tables: string[][];
  headings: string[];
  fields: string[];
  requires_login: boolean;
  text: string;
  shot?: number;
  change?: SourceChange;
}

// 지난 스캔(같은 방법)과 견준 표시
export type SourceChange = 'new' | 'changed' | 'same';

// 저장 유형 — services/infosource.CATEGORIES
export type SourceCategory = 'pages' | 'documents' | 'sheets' | 'slides' | 'captures';

export interface SourceFile {
  url: string;
  name: string;
  text: string;
  page: string;
  ext: string;
  sha: string;
  size: number;
  category: Exclude<SourceCategory, 'pages'>;
  change?: SourceChange;
}

export interface SourceEndpoint {
  method: string;
  path: string;
  summary: string;
  params: string[];
  fields: string[];
  read_only: boolean;
}

export interface SourceTool {
  name: string;
  description: string;
  params: string[];
  read_only: boolean;
}

export interface SourceScan {
  summary: string;
  keywords: string[];
  notes: string[];
  // web
  origin?: string;
  menu?: SourceMenuItem[];
  pages?: SourcePage[];
  files?: SourceFile[];
  gone?: string[];
  skipped?: { url: string; reason: string; status?: string }[];
  sitemap?: number;
  browser?: boolean;
  // 서버 스캔이 열지 못한 화면이 있어 실패 기록(Playwright trace)을 남겼다 — /sources/{id}/trace
  trace?: boolean;
  via?: 'browser';
  // 수집 결과 — 화면마다 결과 행·연 상세·받은 파일, 어떻게 열었는지, 막혔으면 막힌 곳의 보고,
  // 조회 응답으로 받은 목록의 보고(data — 받은 건수·전체 건수·빠짐없음·멈춘 까닭·요청의 모양)
  collected?: {
    screen: string; url: string; rows: number; details: number; files: number; notes: string[];
    via: 'open' | 'path' | 'url' | ''; repair?: { kind: 'step' | 'fields' };
    collect?: SourceCollect; pages?: number;   // 「페이지」로 받은 화면이면 담은 페이지 수
    data?: { via: 'api'; got: number; total: number | null; complete: boolean; end: string; key: string; since: string };
  }[];
  // 화면마다 누적한 목록(services/infosource.merge_dataset) — 이번에 받은 건수와 누적, 다음 증분의 시작일(last)
  datasets?: {
    screen: string; url: string; key: string; last: string; rows: number; got: number; total: number | null;
    complete: boolean; since: string; new: number; changed: number;
  }[];
  // api
  openapi?: string;
  title?: string;
  description?: string;
  endpoints?: SourceEndpoint[];
  sample_shape?: unknown;
  // mcp
  tools?: SourceTool[];
}

export interface SourceTarget {
  mode: 'existing' | 'new';
  store: string;
  path?: string;
  reason: string;
  evidence: { store: string; hits: number; keywords: string[]; read_only: boolean }[];
}

// 저장 요청의 유형 하나 — skip이면 그 유형은 쓰지도, 지난번 것을 치우지도 않는다.
export interface SourceSaveTarget {
  mode: 'existing' | 'new' | 'skip';
  store?: string;
  path?: string;
  organization_id?: number;
}

export interface SourceProposal {
  targets: Partial<Record<SourceCategory, SourceTarget>>;
}

export interface SourceOut {
  id: number;
  name: string;
  kind: SourceKind;
  url: string;
  note: string;
  headers: string[];
  status: 'new' | 'scanning' | 'scanned' | 'failed' | 'saved';
  error: string | null;
  target_store: string;
  created_at: string;
  scanned_at: string | null;
  saved_at: string | null;
  counts: { pages: number; endpoints: number; tools: number; files: number };
  scan?: SourceScan | null;
  proposal?: SourceProposal | null;
  // 수집 조건과 그 판 — 북마크가 싣는다(lib/scanAgent.js). 옛 판의 북마크로 돌면 올릴 때 알린다.
  queries?: SourceQueryScreen[];
  queries_version?: string;
}

export interface SourceQueryCondition {
  field: string;
  value: string;
}

// 녹화·메뉴 탐색이 남긴 요소 — 북마크가 여러 특징으로 다시 찾는다(lib/scanAgent.js 「위치 찾기」)
export interface SourceLocator {
  tag: string;
  text?: string;
  id?: string;
  name?: string;
  title?: string;
  code?: string;
  href?: string;
  cls?: string;
  xpath?: string;
}

export interface SourceQueryScreen {
  screen: string;
  url: string;
  conditions: SourceQueryCondition[];
  why?: string;
  // 화면으로 가는 길 — 시작 화면에서 누른 메뉴들(주소로는 열리지 않는 화면)
  path?: { frame: unknown[]; target: SourceLocator }[];
  start?: string;
  frame?: unknown[];
  search?: SourceLocator;
  export?: SourceLocator;
  detail?: { col: number; tag: string };
  // LLM 분석 — 본문에서 읽은 버튼 글자(녹화가 남긴 위치가 없을 때 북마크가 쓴다)와 수집 방법
  hints?: { search?: string; export?: string };
  plan?: { method: SourceQueryMethod; reason: string; risks: string[] };
  // 받을 것 — 파일(엑셀·결과 표·상세의 첨부, 기본)·페이지(결과 목록과 상세의 본문 자체), 페이지의 저장 형태
  collect?: SourceCollect;
  page_format?: 'md' | 'md_html';
  // 스킬 — 이 화면을 에이전트가 골라 부르는 일로(services/skills)
  skill?: SourceSkill;
}

export type SourceCollect = 'files' | 'page';

/** 수집 스킬 — 화면 하나에 붙는 이름·용도·입력(조건 값의 {이름} 자리)·결과 열·공개 범위(조직 id, 비면 관리자만). */
export interface SourceSkill {
  name: string;
  description: string;
  when: string;
  params: { name: string; description: string; default: string; required: boolean }[];
  outputs: { name: string; description: string }[];
  audience: number[];
}

/** 정보 현황 — 출처마다 관리하는 데이터의 종류·유형(GET /sources/inventory). */
export interface SourceInventory {
  sources: {
    id: number; name: string; kind: SourceKind; url: string; status: string; scanned_at: string | null;
    saved_at: string | null;
    screens: { screen: string; url: string; collect: string; type: string; skill: string; conditions: number;
               dataset: { rows: number; last: string; updated: string; columns: string[] } | null }[];
    files: { category: string; label: string; count: number; stores: string[] }[];
    endpoints: number; tools: number;
  }[];
  totals: Record<string, number>;
  files: Record<string, number>;
  kinds: Record<string, number>;
  store_shapes: StoreShapes;
}

/** 저장소의 경로 틀 한 칸(services/pathshape) — 폴더·파일 이름에서 뜻을 가진 자리. */
export interface PathSlot {
  where: 'folder' | 'file';
  role: 'identifier' | 'year' | 'category';
  pattern?: string; share?: number; count?: number; siblings?: number; files?: number; documents?: number;
  parent?: string; groups?: string[]; tail?: 'number' | 'name'; tail_values?: Record<string, number>;
  values?: number; names?: string[]; example?: string; examples?: string[]; outside?: string[];
  repeats_folder?: boolean;
}

export interface StoreShapes {
  stores: { store: string; kind: string; documents: number; folders: number; slots: PathSlot[];
            marked: { folder: string; role: 'year' | 'version' | 'raw'; documents: number }[] }[];
  links: { pattern: string; stores: Record<string, number>; shared: number; examples: string[] }[];
  error?: string;
}

/** 사이트에서 받을 수 있는 정보 하나와 판정 — managed(이 출처가 받는다)·duplicate(같은 정보를 관리)·similar·new. */
export interface CoverageItem {
  type: string; url: string; title: string; info: string; fields?: string[]; columns?: string[];
  addable: boolean; status: 'managed' | 'duplicate' | 'similar' | 'new'; reason: string;
}

/** 하네스 — 출처의 발견과 저장소의 유형을 서로 교정하며 되풀이한 최신 라운드와 이력(services/coverage.run_round). */
export interface CoverageHarness {
  round?: { at: string; trigger: string; counts: Record<CoverageItem['status'], number>; items: number; gaps: number;
            issues: number; changed: number; decided: number };
  items?: (CoverageItem & { decided?: boolean;
                            store_match?: { store: string; kind: string; name: string; documents: number; overlap: number } })[];
  gaps?: { store: string; kind: string; name: string; documents: number }[];          // 저장소에 있는데 출처 미확인
  issues?: { url: string; screen: string; kind: string; detail: string; at?: string }[]; // 교정할 것
  /** 목록 ↔ 저장소 건 폴더를 식별자로 — 확보한 건(shared)·목록에만 있는 신규(new)·저장소에만 있는 건. */
  id_matches?: { screen: string; url: string; column: string; store: string; where: string; pattern: string; list: number;
                 store_values: number; shared: number; new: number; new_examples: string[]; only_in_store: number }[];
  changed?: { url: string; from: string | null; to: string }[];
  rounds: NonNullable<CoverageHarness['round']>[];
  decisions: Record<string, { status: CoverageItem['status']; by: string; at: string }>;
}

/** 정보 현황 분석의 제안 — 사람 입력 없이 LLM이 만든 것. running이면 아직 만드는 중, error면 실패. */
export interface CoverageProposal {
  source_id: number;
  running?: boolean;
  error?: string;
  created_at?: string;
  judged_by?: 'llm' | 'rule';
  counts?: Record<CoverageItem['status'], number>;
  items?: CoverageItem[];
  proposed?: { url: string; title: string; type: string; reason: string; by?: 'rule' | 'llm' | 'human';
               screen: SourceQueryScreen }[];
  notes?: string[];
}

/** 스킬 대화(POST /sources/{id}/skills/chat)가 낸 고칠 것 — 화면 하나. skill이 null이면 스킬을 빼고, new면 더할 화면. */
export interface SkillChange {
  url: string;
  conditions: SourceQueryCondition[];
  skill?: SourceSkill | null;
  new: boolean;
  screen?: string;
  path?: SourceQueryScreen['path'];
  start?: string;
  frame?: unknown[];
}

/** GET /skills — 부를 수 있는 스킬. id는 「출처/스킬」. 결과 열에는 고정(지식)·변경(정보) 판정이 붙는다. */
export interface SkillOut extends Omit<SourceSkill, 'outputs'> {
  outputs: { name: string; description: string; volatility?: 'fixed' | 'changing' | 'unknown'; change_rate?: number | null }[];
  id: string;
  source_id: number;
  source: string;
  screen: string;
  url: string;
  collect: SourceCollect;
  has_path: boolean;
  session: boolean;   // 출처에 맡긴 세션(요청 헤더)이 있는가 — 없으면 로그인 없이 열리는 화면만
}

/** POST /skills/run — 결과 목록(열·행·전체 건수)·담은 페이지·받은 파일의 본문. */
export interface SkillRunResult {
  skill: string;
  screen: string;
  params: Record<string, string>;
  lists: { screen: string; columns: string[]; rows: Record<string, unknown>[]; got: number; total: number | null;
           complete: boolean }[];
  pages: { title: string; url: string; markdown: string }[];
  files: { name: string; size: number; text: string }[];
  notes: string[];
  seconds: number;
  cached: boolean;
  via?: 'server' | 'browser';
}

// 화면을 여는 길 — 열어 둔 화면 · 메뉴 길(탐색·녹화가 찾은) · 주소 · 녹화 필요
export type SourceQueryMethod = 'open' | 'path' | 'url' | 'record';

export interface SourceQueries {
  screens: SourceQueryScreen[];
  // 조건을 채울 수 있는 화면 — 스캔에서 조회 칸이 보인 화면
  candidates: {
    url: string; title: string; kind: string; info: string; fields: string[];
    path?: SourceQueryScreen['path']; start?: string; frame?: unknown[];
  }[];
  updated_by: string;
  updated_at: string | null;
}

export interface SourceProgress {
  running: boolean;
  total: number;
  steps: { at: string; text: string }[];
}

export interface SourceCapabilities {
  browser: boolean;
  llm: boolean;
  unattended?: boolean;
  bot?: boolean;   // 서버 봇·스킬 실행(서버 브라우저에서 북마크와 같은 엔진)
  limits: { pages: number; depth: number; shots: number };
}

export interface SourceSaveResult {
  stores: { store: string; root: string; created: boolean }[];
  created: boolean;
  files: string[];      // 새로 쓰거나 덮어쓴 것
  same: string[];       // 내용이 같아 그대로 둔 것
  held: string[];       // "저장소:경로" — 저장소의 다른 자리에 같은 내용이 이미 있어 쓰지 않은 것
  removed: string[];    // "저장소:경로" — 사이트에서 없어져 휴지통으로 옮긴 것
  source: SourceOut;
}

export interface SourceScanRecord {
  id: number;
  via: 'server' | 'browser';
  status: 'done' | 'failed';
  started_at: string | null;
  finished_at: string;
  pages: number;
  files: number;
  changes: { new: number; changed: number; same: number; gone: number } | null;
  error: string | null;
}

// 스마트워크
export interface SmartworkAgent {
  name: string;
  org: string | null;
  type: string;
  domain: string;
  path: string;
  reason?: string;
  // LLM이 리포를 읽고 쓴 용도(services/agentreview) — 비었으면 아직 검토 전이다.
  purpose?: string;
  does?: string[];
  does_not?: string[];
}

export interface AgentProfile {
  git_sha: string;
  purpose: string;
  does: string[];
  does_not: string[];
  inputs: string[];
  sources: string[];
  provider: string;
  model: string;
  error: string | null;
  reviewed_at: string;
}

/** 공용 DB의 표 하나 — 이름·설명·주인 과제(행은 읽지 않는다). */
export interface SharedDbTable {
  schema: string;
  table: string;
  comment: string;
  project_id: number | null;
  project_name: string;
  db_name: string;
  privilege?: string;
}

/** 부서가 쓰는 자료 DB(관리자 설정) — 여럿, 앞의 것이 기본. 고르지 않으면 기본 DB 하나. */
export interface OrgDatabasesRow {
  organization_id: number;
  name: string;
  databases: string[];
  schemas: number;
}

/** 자료 DB 하나 — 용도 설명은 LLM이 실제 쓰임을 보고 적고 고친다(사람이 입력하지 않는다). */
export interface DataDatabaseRow {
  name: string;
  description: string;
  described_by: string;   // planning(기획에서 고를 때) | llm(쓰임을 보고 다시 씀)
  described_at: string | null;
  organizations: string[];
  schemas: number;
}

export interface DataGrantOut {
  id: number;
  schema: string;
  table: string;
  project_id: number;
  project_name: string;
  privilege: string;
  expires_at: string | null;
  granted_by: string;
  created_at: string;
}

/** 이 과제의 공용 DB(services/shareddb) — 비밀번호는 내려오지 않는다. */
export interface ProjectSharedDb {
  configured: boolean;
  bound: boolean;
  env_key: string;
  schemas: { profile: string; schema: string; db_name: string }[];
  // 부서가 쓰는 DB와 용도 설명(LLM이 적은 것) — current가 이 과제의 스키마가 있는(둘) DB
  databases: { name: string; description: string; current: boolean }[];
  tables: { own: SharedDbTable[]; shared: SharedDbTable[]; granted: SharedDbTable[] };
  given: DataGrantOut[];
  error: string;
}

/** release_sha가 비면 에이전트가 아니다(release로 떠 있지 않다). */
export interface AgentProfileState {
  release_sha: string;
  stale: boolean;
  profile: AgentProfile | null;
}

export interface DepartmentWorkflow {
  org: string;
  name: string;
  description: string;
  steps: string[];
  constraints: string[];
  // 사람 단계에서 멈춘 과제 수(과제 미지정 실행 포함) — 같은 과제를 여러 번 돌려도 한 건
  waiting_tasks: number;
  // 과제마다 멈춘 단계(과제마다 다를 수 있다). runs는 그 과제의 대기 중 실행 수
  waiting: { task: string; kind: string; steps: string[]; runs: number; since: string | null }[];
  // 과제 없이 시작한 대기 중 실행 — 묶을 수 없어 수만 센다
  waiting_unassigned: number;
  // 다루는 업무 단위(워크플로 대화에서 읽어 낸 entities)와 그 상태 — 제안이 찾을 대상의 종류
  targets: { kind: string; note: string; states: string[] }[];
  transitions: string[];
}

export type ReportFormat = 'md' | 'html' | 'csv';

export interface SmartworkReport {
  title: string;
  format: ReportFormat;
  content: string;
}

/** 오른쪽 화면의 웹 페이지 — 사람의 브라우저(그 사람의 로그인)로 열린다. */
export interface SmartworkWeb {
  url: string;
  reason: string;
}

/** 모델의 수정안 — 글은 find→replace, 시트는 cell(시트!B3)→value. 사람이 보고 적용한다. */
export interface SmartworkFileEdit {
  find?: string;
  replace?: string;
  cell?: string;
  value?: string;
  why: string;
}

export type SmartworkFileFormat = 'doc' | 'docx' | 'ppt' | 'pptx' | 'xls' | 'xlsx' | 'csv' | 'txt';

/**
 * 파일 뷰어에 띄울 것. personal = 이 업무에 고른 내 PC 문서(내용은 브라우저가 PC에서 연다),
 * generated = 모델이 만든 결과(내용이 함께 온다).
 */
export interface SmartworkFile {
  source: 'personal' | 'generated';
  name: string;
  format: SmartworkFileFormat;
  folder?: string;
  path?: string;
  content?: string;
  sheets?: { name: string; rows: string[][] }[];
  edits?: SmartworkFileEdit[];
}

/** 파일 뷰어가 열 수 있는 내 문서 — 동기화 때 서버가 적어 둔 경로·크기·수정 시각. */
export interface SmartworkSuggestion {
  title: string;
  prompt: string;
  // 진행할 업무 단위 한 건 — 대상 없는 제안은 서버가 버린다
  target: { kind: string; name: string; state: string };
  // 근거가 된 부서 워크플로 이름(부서에 없는 이름은 서버가 비운다)
  workflow: string;
  why: string;
}

// 세션 = 업무 하나(app/services/worksession.py). 맥락(조직·워크플로)은 소유자가 고르고,
// 공유받은 참여자는 대화만 한다. 개인 맥락(폴더·메일)은 참여자마다 자기 것만 고른다.
export interface SmartworkSessionSummary {
  id: number;
  title: string;
  owner: string;
  organization_id: number | null;
  organization: string | null;
  workflow_id: number | null;
  workflow: string | null;
  updated_at: string;
  members: number;
}

// 실행 전에 확인받는 선택지(ask_user) — 누르면 prompt가 다음 요청이 된다
export interface SmartworkChoice {
  label: string;
  prompt: string;
}

// 대화 첨부 — 보낼 때는 base64, 대화에 남는 것은 이름과 읽어 낸 글(이미지는 이름만)
export interface SmartworkAttachmentIn {
  name: string;
  type: string;
  data: string;
}
export interface SmartworkAttachment {
  name: string;
  kind: 'document' | 'image';
  text: string;
}

export interface SmartworkSessionMessage {
  id: number;
  role: 'user' | 'assistant';
  // 말한 사람(assistant는 그 턴을 보낸 사람)
  author: string;
  content: string;
  agent?: SmartworkAgent | null;
  report?: SmartworkReport | null;
  web?: SmartworkWeb | null;
  file?: SmartworkFile | null;
  suggestions?: SmartworkSuggestion[];
  choices?: SmartworkChoice[];
  attachments?: SmartworkAttachment[];
  tools?: string[];
  // 어느 모델이 답했는지 — 대화마다 고를 수 있어서 설정만 보면 알 수 없다(평가의 바탕).
  model?: string;
  provider?: string;
  // 내가 매긴 평가(+1 좋음 / -1 아쉬움 / 0 아직). 남이 매긴 것은 내려오지 않는다.
  my_rating?: number;
  // 이 답을 만들며 거친 단계(도구 호출 하나가 한 줄) — 「진행 과정」으로 접어 보인다.
  steps?: string[];
  created_at: string;
}

export interface SmartworkSession extends Omit<SmartworkSessionSummary, 'members'> {
  is_owner: boolean;
  members: { email: string; is_owner: boolean }[];
  my_context: SmartworkContext;
  messages: SmartworkSessionMessage[];
}

export interface SmartworkContext {
  folders: string[];
  mail: boolean;
}

export interface SmartworkOrgChoice {
  id: number;
  name: string;
  workflows: { id: number; name: string; description: string }[];
}

export interface SmartworkTurn {
  reply: string;
  agent: SmartworkAgent | null;
  report: SmartworkReport | null;
  web: SmartworkWeb | null;
  file: SmartworkFile | null;
  suggestions: SmartworkSuggestion[];
  choices: SmartworkChoice[];
  tools: string[];
  provider: string;
  message: SmartworkSessionMessage;
}

export interface PersonalFolder {
  name: string;
  files: number;
  synced_at: string;
}

export interface PersonalStatus {
  consented: boolean;
  consented_at?: string;
  folders: PersonalFolder[];
  index: { total: number; indexed: number; failed: number } | null;
  mail: {
    configured: boolean;
    connected: boolean;
    account: string;
    synced_at: string | null;
    // 웹 Outlook 북마크로 넣은 메일 수
    web?: number;
  };
}

// 메일 로그인(Device Code) — 사람이 주소를 열어 코드를 넣고 승인한다
export interface MailLogin {
  verification_url: string;
  user_code: string;
  expires_in: number;
  interval: number;
}

export type MailLoginPoll =
  | { status: 'pending' }
  | { status: 'done'; account: string; fetched: number; new: number };

export interface PersonalManifest {
  folder: string;
  files: number;
  needed: string[];
  removed: number;
}

/** 프로바이더 점검 결과 — 실제로 한 번 불러 본 것(도구를 붙여서). */
export type ProviderCheck = {
  ok: boolean;
  elapsed_ms: number;
  reply: string;
};


// --- 내용 온톨로지(services/semantic) ---
/** 층위 — 고정부(지식)와 변경부(정보)를 뜻의 역할 × 변화 속도로(services/semantic.LAYERS). */
export type SemanticLayer = 'reference' | 'entity' | 'state' | 'event';
export interface SemanticSchema {
  classes: { name: string; description: string; layer?: SemanticLayer; examples: string[] }[];
  relations: { name: string; from: string; to: string; description: string; temporal?: boolean }[];
  version?: string;
  confirmed_at?: string;
  confirmed_by?: string;
}
export interface SemanticIssue { target?: string; column?: string; problem: string; suggestion?: string }
export interface SemanticReview { verdict?: string; issues?: SemanticIssue[] }
export interface SemanticMapping {
  columns: Record<string, string | null>;
  relations: { from: string; rel: string; to: string }[];
}
export interface SemanticForm {
  name: string;
  columns: string[];
  documents: number;
  draft?: { proposal: SemanticMapping; review: SemanticReview; revised: SemanticMapping; problems: string[];
            sample_rows: Record<string, string>[]; created_at: string };
  confirmed?: SemanticMapping & { version: string; schema_version: string; confirmed_at: string };
}
// 같은 틀로 되풀이되는 문서(템플릿)의 추출 규칙 — 필드는 정규식(첫 괄호 묶음이 이름), 관계는 필드 번호를 잇는다
export interface SemanticTemplateRules {
  fields: { class: string; pattern: string; required: boolean; note?: string }[];
  relations: { from: number; rel: string; to: number }[];
}
export interface SemanticTemplateEval {
  precision: number;
  recall: number;
  escalated?: number;
  docs: { path: string; found?: number; expected?: number; hit?: number; extra: string[]; missed: string[];
          missing_required: number[] }[];
}
/** 전환 현황 — 저장소마다 정보 조회 → 내용 분석 → 워크플로 연결과 다음 할 일(GET /ontology/progress). */
export interface OntologyProgressStore {
  store: string;
  formal: { indexed: number; extracted: number; extract_failed: number; with_nodes: number; no_nodes: number;
            nodes: number; edges: number };
  semantic: {
    schema: { version: string; classes: number; relations: number; layered: boolean } | null;
    forms: { total: number; confirmed: number };
    templates: { total: number | null; confirmed: number };
    paths: { candidates: number; confirmed: number; stale: boolean; mismatches: number;
             applied: { nodes: number; documents: number; outside: number } | null };
    documents: number; analyzed: Record<string, number>; paused: string | null; running: boolean;
    nodes: Record<string, number>; edges: number; aliases: number; content_docs: number; path_docs: number;
  } | null;
  workflow: { links: number; workflows: number; documents: number; by_source: Record<string, number>; pending: number };
  next: { stage: string; text: string; tab: '' | 'semantic' | 'workflows' };
}

export interface OntologyProgress {
  stores: OntologyProgressStore[];
  totals: { stores: number; indexed: number; extracted: number; with_nodes: number; analyzed: number;
            content_docs: number; path_docs: number; schemas: number; paths_confirmed: number; paths_possible: number;
            workflow_docs: number; workflow_links: number; linked_workflows: number };
  errors: { store: string; stage: string; error: string }[];
}

/** ②-3 경로 틀의 칸 하나 — 후보(pathshape의 식별자 칸)와 개념 대응 제안(값이 겹치는 개념). */
export interface SemanticPathSlot extends PathSlot {
  key: string;
  sample: { value: string; tail: string }[];
  hits: Record<string, number>;      // 개념 → 값이 그 개념의 개체 이름과 겹친 수
  suggested: string;
  /** 확신 정도 — 그 값의 문서 중 분석이 끝난 값(checked) 가운데 그 개념으로 나온 것(matched). */
  confidence?: { cls: string; checked: number; matched: number; share: number | null };
  name_from: 'value' | 'tail' | 'link';
  /** 같은 식별자 폴더에 이름이 붙어 있는 다른 저장소(credit의 KR######_회사명) — 이름을 거기서 가져올 수 있다. */
  links: { store: string; parent: string; shared: number; values: number; names: number }[];
}

export interface SemanticPaths {
  candidates: SemanticPathSlot[];
  confirmed: { slots: { key: string; where: string; parent: string; pattern: string; cls: string;
                         name_from: 'value' | 'tail' | 'link'; link?: { store: string; parent: string } }[];
               version: string; schema_version: string; confirmed_at: string; confirmed_by: string } | null;
  stale: boolean;
  applied: { nodes: number; documents: number; outside: number; at?: string } | null;
  mismatches: { documents: number; examples: { path: string; cls: string; path_says: string; content_says: string }[] };
}

export interface SemanticTemplate {
  id: string;
  label: string;
  skeleton: string[];
  documents: number;
  example: string;
  draft: { proposal: SemanticTemplateRules; first: SemanticTemplateEval | null; revised: SemanticTemplateRules;
           evaluation: SemanticTemplateEval | null; problems: string[]; precision_needed: number; train: string[];
           check: { path: string }[]; created_at: string } | null;
  confirmed: { rules: SemanticTemplateRules; version: string; schema_version: string; precision: number; recall: number;
               confirmed_by: string; confirmed_at: string } | null;
  suspended?: { reason: string; at: string } | null;     // 기준 다시 배우기가 멈춘 규칙 — 그 문서들은 LLM이 읽는다
}
// 사람 정답 — 짝은 「같은 대상인가」, 개체·관계는 「맞게 뽑았나」
export type SemanticGoldKind = 'pair' | 'node' | 'edge';
export interface SemanticGoldItem {
  kind: SemanticGoldKind;
  item: string;
  cls?: string; a?: string; b?: string; decision?: string; source?: string; score?: number; reason?: string;
  a_evidence?: { evidence: string; path: string } | null; b_evidence?: { evidence: string; path: string } | null;
  path?: string; name?: string; src?: string; rel?: string; dst?: string; evidence?: string; origin?: string;
  /** 묻는 까닭 — 불확실한 것부터(애매한 짝 · 근거 문장에 이름이 없음 · 폴더와 내용이 어긋난 문서 · 한 문서에만 나옴) · 점검(무작위) */
  why?: string;
}
export type SemanticGoldMetrics = Record<SemanticGoldKind, {
  labeled: number; by: Record<string, { n: number; correct: number; accuracy: number }> }>;
export interface SemanticTuneEntry {
  at: string;
  actor: string;
  merge: { status: 'promoted' | 'kept' | 'skipped'; reason: string;
           champion?: { n: number; wrong: number; gray: number }; challenger?: { n: number; wrong: number; gray: number };
           previous?: Partial<SemanticMergeRules>; version?: string };
  templates: { id: string; status: 'kept' | 'suspended'; check_precision: number | null; human_precision: number | null;
               human_labels: number }[];
}
export interface SemanticStatus {
  store: string;
  documents: number;
  analyzed: Record<string, number>;     // ok·form·failed별 문서 수
  running: boolean;
  task: { label?: string; running: boolean; done?: boolean; error?: string | null; started_at?: string; finished_at?: string;
          progress?: string; step?: number | null; steps?: number | null };   // 단계·문구 — 작업 트레이가 읽는다
  schema_draft: { proposal: SemanticSchema; review: SemanticReview; revised: SemanticSchema; problems: string[];
                  samples: string[]; provider: string; created_at: string } | null;
  schema: SemanticSchema | null;
  paused: string | null;
  review: { items: number; wrong: number; error_rate: number | null; stop_rate: number;
            notes: { path: string; item: string; evidence: string; problem: string; sampled?: boolean }[];
            check_items: number; check_wrong: number };   // 이름이 근거에 없는 항목의 검토(오류율에 넣지 않는다)
  last_run: (Record<string, unknown> & { at: string }) | null;
  outside: Record<string, number>;
  last_merge: { applied: { cls: string; alias: string; canonical: string; reason: string }[];
                rejected: { cls: string; a: string; b: string; reason: string }[];
                stats?: Record<'pairs' | 'id' | 'rule' | 'llm' | 'human' | 'cached' | 'gray' | 'llm_calls', number>;
                rules_version?: string; at: string } | null;
  merge_rules: SemanticMergeRules;
  merge_rules_draft: { translit: Record<string, string>; strip: string[]; from_pairs: number; created_at: string } | null;
  pairs: Record<string, number>;        // 「출처:결정」별 짝 수 — id·rule·llm·human × same·different
  gold: SemanticGoldMetrics;
  tune_history: SemanticTuneEntry[];
  aliases: { cls: string; alias: string; canonical: string; reason: string }[];
  failed: { path: string; error: string }[];
  counts: { nodes: Record<string, number>; edges: Record<string, number> };
}
// 같은 개체 묶기의 기준(JSON) — 식별자 패턴·떼어 낼 꼬리·음역표·점수 가중치·문턱(services/semantic_merge)
export interface SemanticMergeRules {
  id_patterns: string[];
  strip: string[];
  translit: Record<string, string>;
  weights: Record<string, number>;
  thresholds: { merge: number; reject: number };
  version: string;
  confirmed_by?: string;
  confirmed_at?: string;
}
export interface SemanticHit { cls: string; name: string; documents: number; aliases: string[] }
export interface SemanticNeighbors {
  cls: string;
  name: string;
  layer?: string;
  as_of?: string;
  // temporal(시점에 매인 관계)이면 current — 같은 관계·방향에서 가장 늦게 본 값. latest는 가장 늦게 본 날
  relations: { rel: string; direction: 'out' | 'in'; cls: string; name: string; layer?: string; temporal?: boolean;
               current?: boolean; latest?: string;
               evidence: { path: string; text: string; origin: string; observed_at?: string; valid_from?: string;
                           valid_to?: string }[] }[];
  mentions: { path: string; evidence: string; origin: string; observed_at?: string }[];
}

/** 온톨로지 운영 기준 점검 — 기준마다 수치·판정·조치(GET /ontology/stores/{s}/operations). */
export interface OntologyOperations {
  store: string;
  checks: { key: string; label: string; level: 'ok' | 'warn' | 'fail'; value: string; target: string; action: string }[];
  summary: Record<'ok' | 'warn' | 'fail', number>;
}

/** 품질 점검 — 개정 계열(지금 판·대체된 판)과 정의가 갈리는 용어(GET /ontology/stores/{s}/quality). */
export interface OntologyQuality {
  revisions: { family: string; docs: { path: string; effective: string; current: boolean }[] }[];
  conflicts: { term: string; variants: number; definitions: { path: string; definition: string; documents: number }[] }[];
}

export interface OntologyCleanse {
  applied: boolean;
  total: number;
  orphan_index: { store: string; bytes: number; error?: string }[];   // 색인 대상이 아닌 저장소의 색인 파일
  orphan_ready: { store: string; bytes: number }[];                   // 그 저장소의 .ready 폴더
  stores: Record<string, { stale_nodes: number; stale_edges: number; stale_semantic: number;
                           stale_ready: number; stale_ready_bytes: number }>;
}
