import { getKey, logout } from './auth';
import type {
  AgentProfileState,
  DataGrantOut,
  OrgDatabasesRow, DataDatabaseRow,
  ProjectSharedDb,
  ApiKeyIssued,
  ApiCatalogStatus,
  ApiCategory,
  ApiSearchResult,
  AuditRow,
  BuildProfile,
  BuildTaskOut,
  BuildTaskSync,
  C4Model,
  CodeMapOut,
  ComplianceOut,
  DeployCheckOut,
  GiteaSyncResult,
  HealthInfo,
  DeploymentOut,
  EnvVarRow,
  LlmProviderOut,
  InternalStorageUsage,
  AdminInfo,
  LlmTelemetry,
  LlmTurnDetail,
  LlmTurnList,
  McpDirectoryItem,
  ModuleOut,
  ModuleUsage,
  ModuleSummary,
  OntologyNeighborhood,
  OntologyNode,
  OntologyOverview,
  WorkflowAssessment,
  WorkflowExtracted,
  WorkflowMessageOut,
  WorkflowLink,
  WorkflowLinks,
  WorkflowOut,
  WorkflowProposal,
  WorkflowResources,
  WorkflowSpec,
  OntologyStore,
  OrgOut,
  PlanArtifactContent,
  PlanArtifactOut,
  PlanBuildStatus,
  PlanChatMessage,
  PlanConstraintOut,
  PlanBranchOut,
  PlanMergeOut,
  PlanMessageReply,
  PlanSessionOut,
  PlanSessionSummary,
  ProjectCreate,
  ProjectModuleReportOut,
  PlatformModuleReportOut,
  ProjectOut,
  ProjectType,
  ProviderCheck,
  QualityTelemetry,
  RedirectRule,
  SchedulerSnapshot,
  ReviewResult,
  ServerConfigOut,
  StartScriptOut,
  StartScriptUnitsOut,
  StatusSnapshot, TempJob,
  SourceCapabilities,
  SkillOut,
  SkillChange,
  SourceInventory,
  CoverageProposal,
  CoverageHarness,
  SkillRunResult,
  SourceCategory,
  SourceKind,
  SourceOut,
  SourceProgress,
  SourceQueries,
  SourceQueryScreen,
  SourceSaveResult,
  SourceSaveTarget,
  SourceScanRecord,
  PersonalManifest,
  MailLogin,
  MailLoginPoll,
  PersonalStatus,
  DepartmentWorkflow,
  SmartworkAgent,
  SmartworkContext,
  SmartworkOrgChoice,
  SmartworkSession,
  SmartworkSessionSummary,
  SmartworkAttachmentIn,
  SmartworkTurn,
  StorageListing,
  StorageStore,
  UserAccountOut,
  UserOrgOut, OntologyCleanse, SemanticForm, SemanticHit, SemanticMapping, SemanticMergeRules, SemanticTemplate, SemanticTemplateRules, SemanticNeighbors, SemanticGoldItem,
  OntologyQuality,
  OntologyOperations,
  SemanticGoldKind, SemanticGoldMetrics, SemanticTuneEntry, SemanticSchema, SemanticStatus, SemanticPaths,
  OntologyProgress,
} from './types';

// 백엔드 라우터는 모두 /paas 아래 마운트된다. /health, /status는 버전 prefix 없이
// /paas만 받는다(로드밸런서/k8s probe 및 로그인 프로브가 버전과 무관한 고정 경로를 기대함) —
// 나머지는 /paas/api/v1. app/main.py의 PAAS_PREFIX/API_PREFIX와 반드시 맞출 것.
const PAAS_PREFIX = '/paas';
const API_BASE = `${PAAS_PREFIX}/api/v1`;
const UNVERSIONED_PATHS = new Set(['/health', '/status']);

function apiUrl(path: string): string {
  return UNVERSIONED_PATHS.has(path) ? `${PAAS_PREFIX}${path}` : `${API_BASE}${path}`;
}

// 터미널은 WebSocket이라 fetch 경로(x-api-key 헤더)를 쓸 수 없다. 브라우저는 WebSocket
// 핸드셰이크에 임의 헤더를 붙일 수 없어서 키를 **서브프로토콜**로 싣는다 — 쿼리스트링으로
// 보내면 IIS/ARR 접근 로그에 관리자 키가 그대로 남는다. 서버는 비밀값이 아닌
// 'paas-terminal' 쪽을 골라 되돌려 준다(app/api/system.py의 WS_KEY_PREFIX).
export const TERMINAL_SUBPROTOCOL = 'paas-terminal';

export function openTerminalSocket(): WebSocket {
  const scheme = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  const url = `${scheme}//${window.location.host}${API_BASE}/system/powershell/ws`;
  return new WebSocket(url, [TERMINAL_SUBPROTOCOL, `paas-key.${getKey()}`]);
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, detail: string) {
    super(detail);
    this.status = status;
  }
}

/** SSO 토큰이 만료되면 서버가 로그인을 바로 시작하고 승인 주소를 실패 응답에 싣는다
 *  (app/api/llm.py provider_error). 어느 화면의 요청이든 같은 안내를 띄우도록 이벤트로 알린다. */
export type SsoLogin = {
  profile: string; verification_url: string; code_autofilled: boolean; user_code: string;
  /** 이 화면의 요청이 아니라 다른 경로(앱 게이트웨이·MCP·웹훅)에서 시작된 대기 중 로그인 — 탭을 저절로 열지 않는다 */
  quiet?: boolean;
};
export const SSO_LOGIN_EVENT = 'paas:sso-login';

/** 실패를 삼킨 응답(성공 포함)도 SSO 만료를 만났으면 서버가 로그인을 시작해 머리글에 싣는다
 *  (app/api/llm.py SsoWatchMiddleware) — 같은 안내(SsoLoginNotice)로 알린다. 같은 주소는 다시 열지 않는다.
 *  알렸으면 true. */
function noticeSsoHeader(res: Response): boolean {
  const raw = res.headers.get('x-paas-sso-login');
  if (!raw) return false;
  try {
    window.dispatchEvent(new CustomEvent<SsoLogin>(SSO_LOGIN_EVENT, { detail: JSON.parse(raw) as SsoLogin }));
    return true;
  } catch {
    return false;   /* 깨진 머리글 — 무시한다 */
  }
}

/** SSO 만료로 실패한(또는 실패를 삼킨) 요청 — 로그인이 끝난 뒤 다시 실행할지 사람이 정한다(SsoLoginNotice).
 *  retry는 같은 요청을 다시 보내 **원래 호출의 결과로** 돌려주고(화면이 스스로 다시 그려진다), dismiss는 원래의
 *  실패(또는 원래 응답)로 끝낸다. 그때까지 원래 호출은 기다린다. */
export type SsoRetry = { id: number; label: string; retry: () => void; dismiss: () => void };
export const SSO_RETRY_EVENT = 'paas:sso-retry';
let retryHosts = 0;
let retryIds = 0;

/** 다시 실행을 받아 줄 화면(SsoLoginNotice)이 떠 있는 동안만 붙잡는다 — 없는 화면(북마크 팝업 등)에서 붙잡으면
 *  원래 호출이 영영 끝나지 않는다. 돌려준 함수로 내린다. */
export function hostSsoRetries(): () => void {
  retryHosts += 1;
  return () => { retryHosts -= 1; };
}

function holdForRetry<T>(label: string, again: () => Promise<T>, settle: () => T | never): Promise<T> | null {
  if (retryHosts <= 0) return null;
  return new Promise<T>((resolve, reject) => {
    const entry: SsoRetry = {
      id: ++retryIds, label,
      retry: () => { again().then(resolve, reject); },
      dismiss: () => { try { resolve(settle()); } catch (e) { reject(e); } },
    };
    window.dispatchEvent(new CustomEvent<SsoRetry>(SSO_RETRY_EVENT, { detail: entry }));
  });
}

function ssoLoginOf(detail: unknown): SsoLogin | null {
  if (!detail || typeof detail !== 'object' || !('sso_login' in detail)) return null;
  return (detail as { sso_login: SsoLogin }).sso_login;
}

// FastAPI 422는 detail이 [{loc, msg, type}, ...] 배열 — String(array)는 "[object Object]"가
// 되어버리므로 사람이 읽을 수 있는 메시지로 풀어낸다. 나머지 에러(409 등)는 detail이
// 문자열이라 그대로 반환된다.
function formatDetail(detail: unknown): string {
  if (typeof detail === 'string') return detail;
  const login = ssoLoginOf(detail);
  if (login) {
    window.dispatchEvent(new CustomEvent<SsoLogin>(SSO_LOGIN_EVENT, { detail: login }));
    return String((detail as { message?: unknown }).message ?? '');
  }
  if (Array.isArray(detail)) {
    return detail
      .map((d) => {
        if (d && typeof d === 'object' && 'msg' in d) {
          const loc = Array.isArray((d as { loc?: unknown[] }).loc)
            ? (d as { loc: unknown[] }).loc.join('.')
            : '';
          const msg = String((d as { msg: unknown }).msg);
          return loc ? `${loc}: ${msg}` : msg;
        }
        return JSON.stringify(d);
      })
      .join('; ');
  }
  return JSON.stringify(detail);
}

async function request<T>(
  method: string,
  path: string,
  body?: unknown,
  query?: Record<string, string | number | undefined>,
  // 진행 중인 요청을 사용자가 취소할 수 있게 하는 통로. abort된 fetch는 name이
  // 'AbortError'인 예외를 던지므로 호출측이 실패와 취소를 구분할 수 있다.
  signal?: AbortSignal,
): Promise<T> {
  let url = apiUrl(path);
  if (query) {
    const params = new URLSearchParams();
    for (const [k, v] of Object.entries(query)) {
      if (v !== undefined && v !== '') params.set(k, String(v));
    }
    const qs = params.toString();
    if (qs) url += `?${qs}`;
  }
  const res = await fetch(url, {
    method,
    headers: {
      'x-api-key': getKey(),
      ...(body !== undefined ? { 'content-type': 'application/json' } : {}),
    },
    body: body !== undefined ? JSON.stringify(body) : undefined,
    signal,
  });
  const ssoNoticed = noticeSsoHeader(res);
  if (res.status === 401) {
    // 만료/무효 키 — 전역 단일 처리 지점
    logout();
    window.location.hash = '#/login';
    throw new ApiError(401, '인증이 만료되었습니다. 다시 로그인하세요.');
  }
  if (res.status === 204) return undefined as T;
  let data: unknown = null;
  try {
    data = await res.json();
  } catch {
    /* 본문 없는 응답 */
  }
  const label = `${method} ${path}`;
  const again = () => request<T>(method, path, body, query, signal);
  if (!res.ok) {
    const raw = data && typeof data === 'object' && 'detail' in data ? (data as { detail: unknown }).detail : undefined;
    const failure = new ApiError(res.status, raw !== undefined ? formatDetail(raw) : `HTTP ${res.status}`);
    // SSO 만료로 실패했다 — 로그인이 끝난 뒤 다시 실행할지 묻는다(닫으면 이 실패로 끝난다)
    if (ssoLoginOf(raw) || ssoNoticed) {
      const held = holdForRetry<T>(label, again, () => { throw failure; });
      if (held) return held;
    }
    throw failure;
  }
  // 실패를 삼킨 응답 — 다시 실행하면 LLM이 제대로 돈 결과로 바뀐다(닫으면 이 응답 그대로)
  if (ssoNoticed) {
    const held = holdForRetry<T>(label, again, () => data as T);
    if (held) return held;
  }
  return data as T;
}

async function requestMultipart<T>(path: string, formData: FormData): Promise<T> {
  const res = await fetch(apiUrl(path), {
    method: 'POST',
    headers: { 'x-api-key': getKey() },
    body: formData,
  });
  noticeSsoHeader(res);
  if (res.status === 401) {
    logout();
    window.location.hash = '#/login';
    throw new ApiError(401, '인증이 만료되었습니다. 다시 로그인하세요.');
  }
  let data: unknown = null;
  try {
    data = await res.json();
  } catch {
    /* 본문 없는 응답 */
  }
  if (!res.ok) {
    const detail =
      data && typeof data === 'object' && 'detail' in data
        ? formatDetail((data as { detail: unknown }).detail)
        : `HTTP ${res.status}`;
    throw new ApiError(res.status, detail);
  }
  return data as T;
}

// 바이너리를 받는다(GET) — 헤더로 인증해야 해서 <a href>나 <img src>로 바로 걸 수 없다.
async function requestGetBlob(path: string, query: Record<string, string>): Promise<Blob> {
  const res = await fetch(`${apiUrl(path)}?${new URLSearchParams(query)}`, {
    headers: { 'x-api-key': getKey() },
  });
  if (res.status === 401) {
    logout();
    window.location.hash = '#/login';
    throw new ApiError(401, '인증이 만료되었습니다. 다시 로그인하세요.');
  }
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const data = await res.json();
      if (data && typeof data === 'object' && 'detail' in data) detail = formatDetail(data.detail);
    } catch {
      /* 본문 없는 응답 */
    }
    throw new ApiError(res.status, detail);
  }
  return res.blob();
}

// html 보고서 → PDF(서버가 인쇄). 서버에 브라우저가 없으면 available이 false — 그때는 HTML 다운로드만 보인다.
export function smartworkReportPdfAvailable(): Promise<{ available: boolean }> {
  return request('GET', '/smartwork/report-pdf');
}
export function smartworkReportPdf(title: string, html: string): Promise<Blob> {
  return requestBlob('/smartwork/report-pdf',
    new Blob([JSON.stringify({ title, html })], { type: 'application/json' }), {});
}

// 본문을 그대로 보내고 바이너리(PDF 등)를 받는다 — request()는 응답을 JSON으로 읽는다.
async function requestBlob(path: string, body: Blob, query: Record<string, string>): Promise<Blob> {
  const res = await fetch(`${apiUrl(path)}?${new URLSearchParams(query)}`, {
    method: 'POST',
    headers: { 'x-api-key': getKey() },
    body,
  });
  if (res.status === 401) {
    logout();
    window.location.hash = '#/login';
    throw new ApiError(401, '인증이 만료되었습니다. 다시 로그인하세요.');
  }
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const data = await res.json();
      if (data && typeof data === 'object' && 'detail' in data) detail = formatDetail(data.detail);
    } catch {
      /* 본문 없는 응답 */
    }
    throw new ApiError(res.status, detail);
  }
  return res.blob();
}

// fetch는 올라간 바이트를 알려 주지 않는다 — 진행률이 필요한 본문 업로드만 XHR로 보낸다.
// XHR도 File을 디스크에서 흘려 보내므로 통째로 메모리에 올리지 않는다.
function uploadWithProgress<T>(
  method: string,
  path: string,
  file: Blob,
  query: Record<string, string | number>,
  onProgress?: (loaded: number, total: number) => void,
): Promise<T> {
  const qs = new URLSearchParams(Object.entries(query).map(([k, v]) => [k, String(v)]));
  return new Promise<T>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open(method, `${apiUrl(path)}?${qs}`);
    xhr.setRequestHeader('x-api-key', getKey());
    if (onProgress) xhr.upload.onprogress = (e) => onProgress(e.loaded, e.lengthComputable ? e.total : file.size);
    xhr.onerror = () => reject(new ApiError(0, '업로드 중 연결이 끊겼습니다.'));
    xhr.onload = () => {
      if (xhr.status === 401) {
        logout();
        window.location.hash = '#/login';
        reject(new ApiError(401, '인증이 만료되었습니다. 다시 로그인하세요.'));
        return;
      }
      let data: unknown = null;
      try {
        data = JSON.parse(xhr.responseText);
      } catch {
        /* 본문 없는 응답 */
      }
      if (xhr.status < 200 || xhr.status >= 300) {
        reject(new ApiError(xhr.status,
          data && typeof data === 'object' && 'detail' in data
            ? formatDetail((data as { detail: unknown }).detail)
            : `HTTP ${xhr.status}`));
        return;
      }
      resolve(data as T);
    };
    xhr.send(file);
  });
}

export const api = {
  // 시스템
  health: () => request<HealthInfo>('GET', '/health'),
  status: () => request<StatusSnapshot>('GET', '/status'),
  tempJobs: () => request<{ tasks: TempJob[] }>('GET', '/temp-jobs'),
  internalStorage: () => request<InternalStorageUsage>('GET', '/system/internal-storage'),
  adminInfo: () => request<AdminInfo>('GET', '/system/admin-info'),
  runTempJob: (id: string) =>
    request<{ job: string; status: string; ms: number; detail: Record<string, unknown> }>('POST', `/temp-jobs/${id}/run`),
  audit: (limit = 100) => request<AuditRow[]>('GET', '/audit', undefined, { limit }),
  // 대시보드가 읽는 LLM 호출 집계 — 화면이 행을 더하지 않는다(서버가 센다).
  llmTelemetry: (days = 7) =>
    request<LlmTelemetry>('GET', '/telemetry/llm', undefined, { days }),
  // 평가 탭이 읽는 답변 평가 집계 — 창이 넓어서 기본 30일이다(평가는 호출보다 드물다).
  qualityTelemetry: (days = 30) =>
    request<QualityTelemetry>('GET', '/telemetry/quality', undefined, { days }),
  // 작업 로그 「추적」 — 턴 목록(거르기)과 턴 하나의 왕복 흐름
  telemetryTurns: (q: { days: number; label: string; model: string; outcome: string; signal: string; failed: boolean }) =>
    request<LlmTurnList>('GET', '/telemetry/turns', undefined, { ...q, failed: q.failed ? 'true' : undefined }),
  telemetryTurn: (turnId: string) =>
    request<LlmTurnDetail>('GET', `/telemetry/turns/${encodeURIComponent(turnId)}`),
  issueKey: (name: string, is_admin: boolean) =>
    request<ApiKeyIssued>('POST', '/keys', { name, is_admin }),

  // 주기 갱신 모니터 — 목록은 서버가 저장소·모듈 현황에서 만든다(사람이 등록하지 않는다).
  schedulerSnapshot: () => request<SchedulerSnapshot>('GET', '/scheduler'),
  runScheduledJob: (id: number) =>
    request<{ job: string; status: string; ms: number; detail: Record<string, unknown> }>(
      'POST', `/scheduler/jobs/${id}/run`),
  toggleScheduledJob: (id: number) =>
    request<{ id: number; name: string; enabled: boolean }>(
      'POST', `/scheduler/jobs/${id}/toggle`),

  // 프로젝트
  listProjects: () => request<ProjectOut[]>('GET', '/projects'),
  createProject: (body: ProjectCreate) => request<ProjectOut>('POST', '/projects', body),
  // 프로젝트 삭제(admin) — Gitea 리포는 남고 플랫폼 등록 정보만 지워진다.
  deleteProject: (id: number) => request<void>('DELETE', `/projects/${id}`),

  // zip/폴더 업로드로 프로젝트 등록 (조직 필수 — 사내 Gitea 리포로 최초 push)
  uploadProject: (
    form: {
      name: string;
      type: ProjectType;
      organization_id: number;
      branch: string;
      health_check_path?: string;
      default_profile: BuildProfile;
      deploy_after_upload: boolean;
    },
    source: { kind: 'zip'; file: File } | { kind: 'folder'; files: FileList },
  ) => {
    const fd = new FormData();
    fd.append('name', form.name);
    fd.append('type', form.type);
    fd.append('organization_id', String(form.organization_id));
    fd.append('branch', form.branch);
    fd.append('health_check_path', form.health_check_path ?? '/');
    fd.append('default_profile', form.default_profile);
    fd.append('deploy_after_upload', String(form.deploy_after_upload));
    if (source.kind === 'zip') {
      fd.append('zip_file', source.file);
    } else {
      Array.from(source.files).forEach((f) => {
        fd.append('files', f, f.webkitRelativePath || f.name);
      });
    }
    return requestMultipart<ProjectOut>('/projects/upload', fd);
  },
  getProjectModuleReport: (id: number) =>
    request<ProjectModuleReportOut>('GET', `/projects/${id}/module-report`),

  // 조직 (사내 Gitea 작업공간)
  listOrgs: () => request<OrgOut[]>('GET', '/orgs'),
  createOrg: (name: string) => request<OrgOut>('POST', '/orgs', { name }),
  // 부서별 기본 LLM — null이면 전역 기본(관리자)
  setOrgLlm: (orgId: number, llmProviderId: number | null) =>
    request<OrgOut>('PUT', `/orgs/${orgId}/llm`, { llm_provider_id: llmProviderId }),
  syncOrgsFromGitea: (onMissingRepo: 'create' | 'delete' = 'create') =>
    request<GiteaSyncResult>('POST', '/orgs/sync', undefined, { on_missing_repo: onMissingRepo }),
  // 비블로킹 배포 — 즉시 building 레코드(들)를 받아 진행 상황을 폴링으로 추적한다.
  // composite 프로젝트는 backend/frontend 두 레코드를 배열로 돌려준다. 콘솔의 모든
  // 배포 진입점(서버구성·프로젝트 개요)이 이 경로로 통일돼 DeployProgressModal로
  // 같은 진행 팝업을 보여준다.
  // redeploy — 진행 중인 배포에 취소를 요청하고, 그것이 멈추면 새로 배포한다(배포 중일 때의 「재배포」)
  deployQueued: (id: number, profile?: BuildProfile, git_sha?: string, redeploy = false) =>
    request<DeploymentOut | DeploymentOut[]>('POST', `/projects/${id}/deploy`, {
      profile: profile ?? null,
      git_sha: git_sha || null,
      wait: false,
      redeploy,
    }),
  rollback: (id: number, profile: BuildProfile) =>
    request<DeploymentOut>('POST', `/projects/${id}/rollback`, undefined, { profile }),
  stop: (id: number, profile: BuildProfile) =>
    request<void>('POST', `/projects/${id}/stop`, undefined, { profile }),
  deployments: (id: number) => request<DeploymentOut[]>('GET', `/projects/${id}/deployments`),
  // 진행 중(building)인 배포의 현재 로그 tail — 빌드/설치가 오래 걸리거나 멈춰 있어도
  // 지금까지 실행된 명령과 출력을 볼 수 있다(DeployProgressModal이 폴링).
  deploymentBuildLog: (projectId: number, deploymentId: number, tail = 200) =>
    request<{ content: string; done: boolean }>(
      'GET', `/projects/${projectId}/deployments/${deploymentId}/build-log`, undefined, { tail },
    ),
  logs: (id: number, profile: BuildProfile, tail: number) =>
    request<{ logs: string }>('GET', `/projects/${id}/logs`, undefined, { profile, tail }),
  // 프로필별 자동배포 켜고 끄기
  setAutoDeploy: (id: number, profile: BuildProfile, enabled: boolean) =>
    request<ProjectOut>('PUT', `/projects/${id}/auto-deploy`, { profile, enabled }),
  projectStatus: (id: number) =>
    request<Record<BuildProfile, string>>('GET', `/projects/${id}/status`),
  // 배포 실패 진단 — 원인과 고칠 것을 돌려준다(바꾸지는 않는다). 적용·재시도는 사람이 확인한다.
  diagnoseDeploy: (id: number, profile: BuildProfile) =>
    request<{
      deployment_id: number; status: string; profile: string;
      source_subdir: string; detected: string;
      cause: string; detail: string; log_tail: string;
      fix: { kind: 'source_subdir'; value: string; options: string[] }
        | { kind: 'repo'; needs: string[] } | null;
    }>('GET', `/projects/${id}/deploy/diagnose`, undefined, { profile }),
  // 진행 중인 배포를 실제로 취소한다 — 돌고 있는 설치 프로세스를 끝낸다.
  cancelDeployment: (id: number, deploymentId: number) =>
    request<{
      deployment_id: number; requested: boolean; pipeline_running: boolean; detail: string;
    }>('POST', `/projects/${id}/deployments/${deploymentId}/cancel`),
  // 배포 전 점검 — 아무것도 바꾸지 않고, 걸기 전에 알 수 있는 것만 돌려준다.
  deployCheck: (id: number, profile: BuildProfile) =>
    request<DeployCheckOut>('GET', `/projects/${id}/deploy/check`, undefined, { profile }),
  // LLM이 로그·리포를 읽고 원인을 설명한다 — 아무것도 바꾸지 않는다(글만 돌려준다).
  // 결정론 진단이 짚지 못한 경우(build_failed 등)에 사람이 로그를 읽던 일을 대신한다.
  explainDeployFailure: (id: number, provider_id: number, profile: BuildProfile) =>
    request<{
      deployment_id: number; profile: string; cause: string;
      analysis: string; facts: string;
    }>('POST', `/projects/${id}/deploy/diagnose/explain`,
      // 0이면 보내지 않는다 — 서버가 기본 프로바이더를 고른다.
      { provider_id: provider_id || null }, { profile }),
  // 진단이 제안한 빌드 대상 폴더를 적용한다 — 다음 배포에서 스크립트가 다시 만들어진다.
  setSourceSubdir: (id: number, source_subdir: string) =>
    request<ProjectOut>('PUT', `/projects/${id}/source-subdir`, { source_subdir }),

  // 기동 스크립트(start.cmd). 복합 배포는 컴포넌트마다 따로다 — component를 비우면 단일.
  // propose는 **저장하지 않는다**: 이 스크립트는 서버에서 서비스 권한으로 실행되므로
  // 사람이 읽고 확인한 뒤 setStartScript로 저장한다.
  startScript: (id: number, profile: BuildProfile, component = '') =>
    request<StartScriptOut>('GET', `/projects/${id}/start-script`, undefined,
      { component, profile }),
  // 「LLM으로 작성」 첫 단계 — 리포를 최신으로 두고 배포 유닛을 다시 감지한다
  startScriptUnits: (id: number) => request<StartScriptUnitsOut>('POST', `/projects/${id}/start-script/units`),
  // analysis — 배포 진단 창의 LLM 원인 분석(그 창에서 재작성으로 왔을 때). 지난 실패 기록은 서버가 붙인다.
  proposeStartScript: (id: number, provider_id: number, profile: BuildProfile, component = '', analysis = '') =>
    request<StartScriptOut>(
      'POST', `/projects/${id}/start-script/propose`, { provider_id, analysis }, { component, profile }),
  setStartScript: (id: number, script: string, profile: BuildProfile, component = '') =>
    request<StartScriptOut>('PUT', `/projects/${id}/start-script`, { script },
      { component, profile }),
  resetStartScript: (id: number, profile: BuildProfile, component = '') =>
    request<StartScriptOut>('DELETE', `/projects/${id}/start-script`, undefined,
      { component, profile }),
  // 워크플로 관리 — 조직 단위. 구성은 대화로 하고 **저장은 사람이 누른다**(제안은 저장되지 않는다).
  listWorkflows: (organization_id?: number) =>
    request<WorkflowOut[]>('GET', '/workflows', undefined,
      organization_id === undefined ? undefined : { organization_id }),
  createWorkflow: (organization_id: number, name: string, description = '') =>
    request<WorkflowOut>('POST', '/workflows', { organization_id, name, description }),
  getWorkflow: (id: number) => request<WorkflowOut>('GET', `/workflows/${id}`),
  saveWorkflow: (id: number, spec: WorkflowSpec, extracted?: WorkflowExtracted,
                 name?: string, description?: string) =>
    request<WorkflowOut>('PUT', `/workflows/${id}`, { spec, extracted, name, description }),
  // 이름·설명만 — 스펙을 다시 검증하지 않고 판(version)도 올리지 않는다.
  renameWorkflow: (id: number, name: string, description?: string) =>
    request<WorkflowOut>('PATCH', `/workflows/${id}`, { name, description }),
  deleteWorkflow: (id: number) => request<void>('DELETE', `/workflows/${id}`),
  // 저장소 온톨로지와의 연결 — 설계·실행·이름·색인(다시 계산), LLM 제안(확인해야 쓰임)
  workflowLinks: (id: number) => request<WorkflowLinks>('GET', `/workflows/${id}/links`),
  refreshWorkflowLinks: (id: number) => request<WorkflowLinks>('POST', `/workflows/${id}/links/refresh`),
  suggestWorkflowLinks: (id: number) => request<WorkflowLinks>('POST', `/workflows/${id}/links/suggest`),
  confirmWorkflowLink: (id: number, linkId: number, confirmed: boolean) =>
    request<WorkflowLink>('PATCH', `/workflows/${id}/links/${linkId}`, { confirmed }),
  deleteWorkflowLink: (id: number, linkId: number) =>
    request<void>('DELETE', `/workflows/${id}/links/${linkId}`),
  workflowResources: (organization_id: number) =>
    request<WorkflowResources>('GET', '/workflows/resources', undefined, { organization_id }),
  workflowMessages: (id: number) =>
    request<WorkflowMessageOut[]>('GET', `/workflows/${id}/messages`),
  workflowChat: (id: number, text: string) =>
    request<WorkflowProposal>('POST', `/workflows/${id}/chat`, { request: text }),
  // 평가 — LLM 호출이므로 POST다. 저장하지 않는다(스펙이 바뀌면 평가도 옛것이다).
  assessWorkflow: (id: number) =>
    request<WorkflowAssessment>('POST', `/workflows/${id}/assessment`),
  // 온톨로지 관리 — 문서→그래프 전환 현황(읽기)과 재색인(전환을 진행시키는 유일한 수단).
  ontologyOverview: () => request<OntologyOverview>('GET', '/ontology/overview'),
  ontologyStore: (store: string) =>
    request<OntologyStore & { index_bytes: number }>(
      'GET', `/ontology/stores/${encodeURIComponent(store)}`),
  // 정보 조회 — 찾고(search) 이웃만 한 걸음씩 펼친다. 전체 그래프를 받는 창구는 없다.
  searchOntologyNodes: (store: string, q: string, kind = '', limit = 20) =>
    request<{ nodes: OntologyNode[] }>(
      'GET', `/ontology/stores/${encodeURIComponent(store)}/graph`, undefined,
      { q, kind, limit }),
  // 내용 온톨로지(services/semantic) — 제안은 뒤에서 돌고(202) status의 task로 끝을 본다.
  semanticStatus: (store: string) =>
    request<SemanticStatus>('GET', `/ontology/stores/${encodeURIComponent(store)}/semantic`),
  semanticProposeSchema: (store: string) =>
    request<{ started: boolean }>('POST', `/ontology/stores/${encodeURIComponent(store)}/semantic/schema/propose`),
  semanticConfirmSchema: (store: string, schema: SemanticSchema) =>
    request<SemanticSchema>('PUT', `/ontology/stores/${encodeURIComponent(store)}/semantic/schema`, schema),
  semanticForms: (store: string) =>
    request<{ forms: SemanticForm[] }>('GET', `/ontology/stores/${encodeURIComponent(store)}/semantic/forms`),
  semanticProposeForm: (store: string, form: string) =>
    request<{ started: boolean }>('POST', `/ontology/stores/${encodeURIComponent(store)}/semantic/forms/propose`, { form }),
  semanticConfirmForm: (store: string, form: string, mapping: SemanticMapping) =>
    request<SemanticForm>('PUT', `/ontology/stores/${encodeURIComponent(store)}/semantic/forms`, { form, mapping }),
  semanticTemplates: (store: string) =>
    request<{ templates: SemanticTemplate[] }>('GET', `/ontology/stores/${encodeURIComponent(store)}/semantic/templates`),
  semanticProposeTemplate: (store: string, template: string) =>
    request<{ started: boolean }>('POST', `/ontology/stores/${encodeURIComponent(store)}/semantic/templates/propose`, { template }),
  semanticConfirmTemplate: (store: string, template: string, rules: SemanticTemplateRules) =>
    request<SemanticTemplate['confirmed']>('PUT', `/ontology/stores/${encodeURIComponent(store)}/semantic/templates`, { template, rules }),
  semanticPaths: (store: string) =>
    request<SemanticPaths>('GET', `/ontology/stores/${encodeURIComponent(store)}/semantic/paths`),
  semanticConfirmPaths: (store: string,
                         slots: { key: string; cls: string; name_from: 'value' | 'tail' | 'link'; link_store?: string }[]) =>
    request<{ confirmed: SemanticPaths['confirmed']; applied: SemanticPaths['applied'] }>(
      'PUT', `/ontology/stores/${encodeURIComponent(store)}/semantic/paths`, { slots }),
  semanticGold: (store: string, kind: SemanticGoldKind) =>
    request<{ items: SemanticGoldItem[] }>('GET', `/ontology/stores/${encodeURIComponent(store)}/semantic/gold`, undefined, { kind }),
  semanticLabel: (store: string, kind: SemanticGoldKind, item: string, label: boolean) =>
    request<SemanticGoldMetrics>('POST', `/ontology/stores/${encodeURIComponent(store)}/semantic/gold`, { kind, item, label }),
  semanticTune: (store: string) =>
    request<SemanticTuneEntry>('POST', `/ontology/stores/${encodeURIComponent(store)}/semantic/tune`),
  semanticAnalyze: (store: string, action: 'start' | 'stop' | 'resume') =>
    request<{ running: boolean }>('POST', `/ontology/stores/${encodeURIComponent(store)}/semantic/analyze`, undefined, { action }),
  semanticMerge: (store: string) =>
    request<{ started: boolean }>('POST', `/ontology/stores/${encodeURIComponent(store)}/semantic/merge`),
  semanticMergeRules: (store: string, rules: Partial<SemanticMergeRules>) =>
    request<SemanticMergeRules>('PUT', `/ontology/stores/${encodeURIComponent(store)}/semantic/merge-rules`, { rules }),
  semanticUnmerge: (store: string, cls: string, alias: string) =>
    request<void>('DELETE', `/ontology/stores/${encodeURIComponent(store)}/semantic/aliases`, undefined, { cls, alias }),
  semanticSearch: (store: string, cls: string, q: string) =>
    request<{ nodes: SemanticHit[] }>('GET', `/ontology/stores/${encodeURIComponent(store)}/semantic/search`, undefined, { cls, q }),
  semanticNeighbors: (store: string, cls: string, name: string, asOf = '') =>
    request<SemanticNeighbors>('GET', `/ontology/stores/${encodeURIComponent(store)}/semantic/neighbors`, undefined,
      { cls, name, as_of: asOf || undefined }),
  ontologyOperations: (store: string) =>
    request<OntologyOperations>('GET', `/ontology/stores/${encodeURIComponent(store)}/operations`),
  ontologyQuality: (store: string) =>
    request<OntologyQuality>('GET', `/ontology/stores/${encodeURIComponent(store)}/quality`),
  // 재구성 — 내용 그래프 지우기(facts: 추출 결과만 · all: 확정한 것까지), 형식 그래프의 판 정보 다시 만들기
  ontologyRebuild: (store: string, scope: 'facts' | 'all') =>
    request<{ scope: string; removed: Record<string, number> }>(
      'POST', `/ontology/stores/${encodeURIComponent(store)}/rebuild`, { scope }),
  ontologyRegraph: (store: string) =>
    request<{ rebuilt: number; remaining: number; done: boolean }>(
      'POST', `/ontology/stores/${encodeURIComponent(store)}/regraph`),
  ontologyNeighbors: (store: string, kind: string, name: string, limit = 40) =>
    request<OntologyNeighborhood>(
      'GET', `/ontology/stores/${encodeURIComponent(store)}/graph/neighbors`, undefined,
      { kind, name, limit }),
  // 클린징 — 색인 디렉터리의 파생 데이터 찌꺼기. GET은 세기만(미리보기), POST가 지운다(같은 함수).
  ontologyProgress: () => request<OntologyProgress>('GET', '/ontology/progress'),
  ontologyCleansePreview: () => request<OntologyCleanse>('GET', '/ontology/cleanse'),
  ontologyCleanse: () => request<OntologyCleanse>('POST', '/ontology/cleanse'),
  reindexOntology: (store: string, force = false) =>
    request<{ done: boolean; indexed?: number; remaining?: number; retried?: number }>(
      'POST', `/ontology/stores/${encodeURIComponent(store)}/reindex`, undefined,
      // query 값은 문자열·숫자만 받는다(boolean은 타입에서 걸린다) — 서버는 "true"를 읽는다.
      { force: force ? 'true' : undefined }),
  listEnv: (id: number) => request<EnvVarRow[]>('GET', `/projects/${id}/env`),
  setEnv: (id: number, key: string, value: string, is_secret: boolean) =>
    request<void>('PUT', `/projects/${id}/env`, { key, value, is_secret }),
  // 지우면 **다음 배포부터** 주입되지 않는다(떠 있는 프로세스의 환경은 그대로다).
  deleteEnv: (id: number, key: string) =>
    request<void>('DELETE', `/projects/${id}/env/${encodeURIComponent(key)}`),

  // 코드 구조 트리 (정적 파싱 — 확대/축소 시각화 + 채팅 LLM 컨텍스트와 동일 소스)
  projectCodemap: (id: number) => request<CodeMapOut>('GET', `/projects/${id}/codemap`),

  // 모듈
  listModules: () => request<ModuleOut[]>('GET', '/modules'),
  getPlatformModuleReport: () =>
    request<PlatformModuleReportOut>('GET', '/modules/usage-report'),
  // 외부 API 카탈로그 검색 + external_api 모듈 자동 추가 (admin)
  searchApis: (keyword: string, category?: string, source?: string, page = 1, perPage = 30) =>
    // 검색은 수집해 둔 표만 읽는다(아웃바운드 아님). warnings = 카탈로그가 비어 있다는
    // 사실. 결과가 적은 것이 "그런 API가 없다"인지 "아직 수집하지 않았다"인지 화면에서
    // 구분되어야 한다.
    // 나눠 받는다 — total은 조건에 맞는 전체 건수(공공데이터 오픈 API만 1만 2천 건이다).
    request<{ results: ApiSearchResult[]; warnings: string[]; total: number; page: number; per_page: number }>(
      'GET', '/modules/search', undefined, {
      keyword,
      page,
      per_page: perPage,
      // 빈 값이면 조건을 안 건다(= 전체). 서버 기본값과 같은 뜻이라 굳이 보내지 않는다.
      ...(category ? { category } : {}),
      ...(source ? { source } : {}),
    }),
  // 소스별 수집 현황 — 검색 화면의 소스 선택지가 여기서 나온다.
  apiCatalogStatus: () => request<ApiCatalogStatus>('GET', '/modules/search/status'),
  listApiCategories: () =>
    request<{ categories: ApiCategory[]; uncategorized_label: string }>(
      'GET', '/modules/search/categories'),
  // 카탈로그 수집 — **여기가 유일한 아웃바운드 경로다**(검색은 표만 읽는다).
  // 평소에는 하루 한 번 백그라운드로 돌고, 이 버튼은 그 사이에 당겨 쓰는 자리다.
  refreshApiCatalog: (source?: string) =>
    request<{
      added: number; updated: number; restored: number; removed: number; unchanged: number;
      sources: string[]; skipped: string[]; warnings: string[];
    }>('POST', '/modules/search/refresh', undefined, { ...(source ? { source } : {}) }),
  importApiModule: (name: string, url: string, category?: string) =>
    request<ModuleOut>('POST', '/modules/import', { name, url, category: category || null }),

  // 사내 MCP 서버 검색 + mcp 모듈 자동 추가 (admin) — 목록은 이 플랫폼이 노출하는 서버다
  searchMcpDirectory: (q?: string) =>
    request<McpDirectoryItem[]>('GET', `/mcp/search?q=${encodeURIComponent(q || '')}`),
  // 등록된 mcp 모듈이 실제로 응답하는지 확인(tools/list 1회). 실패도 200으로 오고
  // ok/error로 구분한다 — 여러 모듈을 나열하며 표시하기 때문이다.
  checkMcpModule: (moduleId: number) =>
    request<{ module_id: number; name: string; url: string; ok: boolean; error: string | null;
              tool_count: number; tools: string[];
              // 사내 서버인데 키가 비어 있다 = 그 자리에서 발급할 수 있다. 오류 문구를
              // 파싱해 판단하면 문구를 다듬을 때마다 버튼이 조용히 사라진다.
              can_issue_key: boolean }>('POST', `/modules/${moduleId}/mcp-check`),
  // 이미 등록된 사내 mcp 모듈에 전용 키를 발급해 넣는다. 모듈을 지웠다 다시 만들면
  // 바인딩된 프로젝트를 잃으므로, 그 자리에서 고칠 수 있어야 한다.
  issueMcpModuleKey: (moduleId: number) =>
    request<{ id: number; name: string; key_issued: boolean; config: Record<string, unknown> }>(
      'POST', `/modules/${moduleId}/mcp-key`),
  importMcpModule: (name: string, url: string, category?: string) =>
    request<ModuleOut>('POST', '/modules/import-mcp', { name, url, category: category || null }),
  createModule: (
    name: string,
    type: string,
    config: Record<string, unknown>,
    category?: string,
    organization_id?: number,
  ) =>
    request<ModuleOut>('POST', '/modules', {
      name, type, config,
      category: category || null,
      organization_id: organization_id ?? null,
    }),
  // 설정은 서버가 기존 값에 덮어 합친다 — 바꾼 항목만 보낸다(비밀 항목은 빈칸이면 그대로). 관리자·모듈 조직 사람만.
  updateModule: (m: ModuleOut, config: Record<string, unknown>) =>
    request<ModuleOut>('PUT', `/modules/${m.id}`, {
      name: m.name, type: m.type, category: m.category, organization_id: m.organization_id, config,
    }),
  // 이 모듈을 쓰는 에이전트(바인딩·워크플로·최근 호출 키) — 지우거나 이름·범위를 바꾸기 전에 본다. 관리자만.
  moduleUsage: (id: number) => request<ModuleUsage>('GET', `/modules/${id}/usage`),
  // 쓰는 에이전트가 있으면 서버가 confirm(모듈 이름) 없이는 409로 거절한다.
  deleteModule: (id: number, confirm = '') =>
    request<void>('DELETE', `/modules/${id}${confirm ? `?confirm=${encodeURIComponent(confirm)}` : ''}`),

  me: () =>
    request<{ name: string; is_admin: boolean; allowed_email_domain: string | null; organization_id: number | null; organization_name: string | null; organizations?: UserOrgOut[] }>('GET', '/auth/me'),
  listAccounts: () => request<UserAccountOut[]>('GET', '/auth/accounts'),
  approveAccount: (id: number) => request<UserAccountOut>('POST', `/auth/accounts/${id}/approve`),
  updateAccountOrganization: (id: number, organization_id: number | null) =>
    request<UserAccountOut>('POST', `/auth/accounts/${id}/organization`, { organization_id }),
  modifyAccountOrganization: (id: number, organization_id: number, action: 'add' | 'remove') =>
    request<UserAccountOut>('POST', `/auth/accounts/${id}/organizations/modify`, { organization_id, action }),
  rejectAccount: (id: number) => request<void>('DELETE', `/auth/accounts/${id}`),

  // 파일 저장소 — 목록은 환경변수(PAAS_STORAGE_ROOT·PAAS_DOC_ROOTS)가 정한다
  listStorageStores: () => request<StorageStore[]>('GET', '/storage/stores'),
  createStorageStore: (body: { name: string; root: string; organization_id: number; read_only: boolean }) =>
    request<StorageStore>('POST', '/storage/stores', body),
  updateStorageStore: (name: string, body: { organization_id: number; read_only: boolean }) =>
    request<StorageStore>('PATCH', `/storage/stores/${encodeURIComponent(name)}`, body),
  // 저장소 관리 — 파일 조회와 미리보기. 내용을 꺼내는 요청은 서버가 감사에 남긴다.
  listStorageFiles: (store: string) =>
    request<StorageListing>('GET', `/storage/${encodeURIComponent(store)}/files`),
  storageFileBlob: (store: string, path: string) =>
    requestGetBlob(`/storage/${encodeURIComponent(store)}/files/content`, { path }),
  // 워드·파워포인트 → PDF(서버의 LibreOffice)
  storagePreviewPdf: (store: string, path: string) =>
    requestGetBlob(`/storage/${encodeURIComponent(store)}/files/preview`, { path }),
  // 브라우저가 열지 못하는 형식(hwp 등)의 본문 텍스트(마크다운)
  storageFileText: (store: string, path: string) =>
    request<{ text: string; truncated: boolean }>('GET', `/storage/${encodeURIComponent(store)}/files/text`,
      undefined, { path }),
  // 삭제 — 지우지 않고 저장소 안 .trash로 옮긴다(되돌릴 수 있다)
  deleteStorageFile: (store: string, path: string) =>
    request<void>('DELETE', `/storage/${encodeURIComponent(store)}/files`, undefined, { path }),
  // extract=true면 zip을 풀어 저장한다(path는 풀 폴더, 비우면 zip 이름의 폴더)
  uploadStorageFile: (store: string, file: File, path?: string, extract = false) => {
    const fd = new FormData();
    fd.append('file', file);
    if (path) fd.append('path', path);
    if (extract) fd.append('extract', 'true');
    return requestMultipart<{
      path: string; extracted?: number; replaced?: number;
      skipped?: { path: string; reason: string }[]; files?: string[];
    }>(`/storage/${store}/files`, fd);
  },

  // 정보 업데이트 — 헤더는 "Name: value" 줄로 보내고, 돌려받는 것은 이름뿐이다.
  // 수정에서 headers를 빼면(undefined) 그대로 두고, ''이면 지운다.
  sourceCapabilities: () => request<SourceCapabilities>('GET', '/sources/capabilities'),
  listSources: () => request<SourceOut[]>('GET', '/sources'),
  createSource: (body: { name: string; kind: SourceKind; url: string; note: string }) =>
    request<SourceOut>('POST', '/sources', body),
  getSource: (id: number) => request<SourceOut>('GET', `/sources/${id}`),
  updateSource: (id: number, body: { name?: string; url?: string; note?: string; headers?: string }) =>
    request<SourceOut>('PATCH', `/sources/${id}`, body),
  deleteSource: (id: number) => request<void>('DELETE', `/sources/${id}`),
  scanSource: (id: number) => request<SourceOut>('POST', `/sources/${id}/scan`),
  // 유형마다 위치 — 빠진 유형은 저장하지 않는다.
  saveSource: (id: number, targets: Partial<Record<SourceCategory, SourceSaveTarget>>) =>
    request<SourceSaveResult>('POST', `/sources/${id}/save`, { targets }),
  sourceScans: (id: number) => request<SourceScanRecord[]>('GET', `/sources/${id}/scans`),
  // 스캔하는 동안의 진행 기록 — after 뒤의 것만 이어 받는다
  sourceProgress: (id: number, after: number) =>
    request<SourceProgress>('GET', `/sources/${id}/progress`, undefined, { after }),
  sourceQueries: (id: number) => request<SourceQueries>('GET', `/sources/${id}/queries`),
  saveSourceQueries: (id: number, screens: SourceQueryScreen[]) =>
    request<SourceQueries>('PUT', `/sources/${id}/queries`, { screens }),
  // 북마크의 「녹화」가 내려받은 JSON — 수집 조건의 화면 하나가 된다
  uploadSourceRecording: (id: number, file: File) => {
    const fd = new FormData();
    fd.append('file', file);
    return requestMultipart<SourceQueries>(`/sources/${id}/queries/recording`, fd);
  },
  // 막힌 화면의 고칠 길 — 저장하지 않는다(적용 후 저장)
  repairSourceQuery: (id: number, url: string) =>
    request<{ kind: 'step' | 'fields'; change: string; reason: string; via: 'llm' | 'similar'; screen: SourceQueryScreen }>(
      'POST', `/sources/${id}/queries/repair`, { url }),
  // LLM 제안 — 저장하지 않는다
  // 서버 봇 — 수집 조건 전부를 서버 브라우저에서(결과는 스캔 결과로)
  runSourceBot: (id: number) => request<SourceOut>('POST', `/sources/${id}/bot`),
  chatSourceSkill: (id: number, messages: { role: 'user' | 'assistant'; content: string }[],
                    screens: SourceQueryScreen[]) =>
    request<{ reply: string; changes: SkillChange[]; notes: string[] }>(
      'POST', `/sources/${id}/skills/chat`, { messages, screens }),
  sourceInventory: () => request<SourceInventory>('GET', '/sources/inventory'),
  startSourceCoverage: (id: number) => request<{ started: boolean }>('POST', `/sources/${id}/coverage`),
  sourceCoverage: (id: number) =>
    request<{ proposal: CoverageProposal | null; progress: { running: boolean; steps: { text: string }[] };
              harness: CoverageHarness }>('GET', `/sources/${id}/coverage`),
  coverageRound: (id: number) => request<CoverageHarness>('POST', `/sources/${id}/coverage/round`),
  decideCoverage: (id: number, url: string, status: string) =>
    request<CoverageHarness>('POST', `/sources/${id}/coverage/decide`, { url, status }),
  confirmSourceCoverage: (id: number, urls: string[]) =>
    request<{ added: string[]; skills: string[]; source: SourceOut }>('POST', `/sources/${id}/coverage/confirm`, { urls }),
  listSkills: () => request<{ skills: SkillOut[]; runnable: boolean; reason: string }>('GET', '/skills'),
  runSkill: (skill: string, params: Record<string, string>) =>
    request<SkillRunResult>('POST', '/skills/run', { skill, params }),
  // 사람의 브라우저에서 — 로그인이 필요한 스킬(서버가 409와 #/skill-run 주소를 준다)
  prepareSkill: (skill: string, params: Record<string, string>) =>
    request<{ skill: string; description: string; params: Record<string, string>;
              source: { id: number; name: string; url: string; origin: string }; screen: SourceQueryScreen;
              version: string }>('POST', '/skills/prepare', { skill, params }),
  skillBrowserResult: (skill: string, params: Record<string, string>, file: File) => {
    const fd = new FormData();
    fd.append('skill', skill);
    fd.append('params', JSON.stringify(params));
    fd.append('file', file);
    return requestMultipart<SkillRunResult>('/skills/browser-result', fd);
  },
  // 북마크릿이 사용자 브라우저에서 내려받은 JSON 파일
  uploadBrowserScan: (id: number, file: File) => {
    const fd = new FormData();
    fd.append('file', file);
    return requestMultipart<SourceOut>(`/sources/${id}/browser-result`, fd);
  },
  // 캡처는 <img src>로 바로 걸 수 없다(키가 헤더로 가야 한다) — 받아서 object URL로 만든다.
  sourceShotUrl: async (id: number, n: number): Promise<string> => {
    const res = await fetch(apiUrl(`/sources/${id}/shots/${n}`), { headers: { 'x-api-key': getKey() } });
    if (!res.ok) throw new ApiError(res.status, `HTTP ${res.status}`);
    return URL.createObjectURL(await res.blob());
  },
  // 실패 기록(trace.zip)도 키가 헤더로 가야 해서 받아서 내려받기로 넘긴다.
  downloadSourceTrace: async (id: number): Promise<void> => {
    const res = await fetch(apiUrl(`/sources/${id}/trace`), { headers: { 'x-api-key': getKey() } });
    if (!res.ok) throw new ApiError(res.status, `HTTP ${res.status}`);
    const a = document.createElement('a');
    a.href = URL.createObjectURL(await res.blob());
    a.download = `trace-${id}.zip`;
    a.click();
    URL.revokeObjectURL(a.href);
  },
  // 스마트워크
  // 스마트워크가 이 앱을 고르는 근거 — LLM이 배포된 커밋을 읽고 쓴 용도.
  agentProfile: (projectId: number) =>
    request<AgentProfileState>('GET', `/projects/${projectId}/agent-profile`),
  reviewAgentProfile: (projectId: number) =>
    request<AgentProfileState>('POST', `/projects/${projectId}/agent-profile/review`),
  // 공용 DB — 이 과제의 스키마·읽을 수 있는 표·준 권한. 권한을 주고 거두는 것은 관리자만.
  projectSharedDb: (projectId: number) =>
    request<ProjectSharedDb>('GET', `/projects/${projectId}/shared-db`),
  createDataGrant: (body: { schema_name: string; table: string; project_id: number; privilege: string;
    expires_at: string | null }) => request<DataGrantOut>('POST', '/shared-db/grants', body),
  deleteDataGrant: (id: number) => request<void>('DELETE', `/shared-db/grants/${id}`),
  // 부서가 쓰는 자료 DB(관리자) — 여럿, 앞의 것이 기본. 새 이름이면 서버에 만든다.
  sharedDbDatabases: () =>
    request<{ configured: boolean; organizations: OrgDatabasesRow[]; databases: DataDatabaseRow[] }>('GET', '/shared-db/databases'),
  deleteDatabase: (name: string, force = false) =>
    request<DataDatabaseRow[]>('DELETE', `/shared-db/databases/${encodeURIComponent(name)}`, undefined,
      force ? { force: 'true' } : undefined),
  setOrgDatabases: (orgId: number, databases: string[]) =>
    request<OrgDatabasesRow[]>('PUT', `/shared-db/organizations/${orgId}/databases`, { databases }),
  smartworkAgents: () => request<SmartworkAgent[]>('GET', '/smartwork/agents'),
  // 업무 제안의 근거 — 소속 조직(부서)의 워크플로
  smartworkWorkflows: () => request<DepartmentWorkflow[]>('GET', '/smartwork/workflows'),
  // 세션 = 업무 하나. 맥락·참여자·삭제는 소유자만, 대화는 참여자 누구나.
  smartworkOrgs: () => request<SmartworkOrgChoice[]>('GET', '/smartwork/orgs'),
  listSessions: () => request<SmartworkSessionSummary[]>('GET', '/smartwork/sessions'),
  createSession: (body: { title?: string; organization_id?: number | null; workflow_id?: number | null }) =>
    request<SmartworkSession>('POST', '/smartwork/sessions', body),
  // after를 주면 그 뒤의 메시지만 온다 — 공유 세션을 주기적으로 다시 읽을 때
  getSession: (id: number, after = 0) =>
    request<SmartworkSession>('GET', `/smartwork/sessions/${id}`, undefined, { after: after || undefined }),
  // 보낸 필드만 바뀐다 — null은 '고르지 않음'
  updateSession: (id: number, changes: { title?: string; organization_id?: number | null; workflow_id?: number | null }) =>
    request<SmartworkSession>('PATCH', `/smartwork/sessions/${id}`, changes),
  deleteSession: (id: number) => request<void>('DELETE', `/smartwork/sessions/${id}`),
  addSessionMember: (id: number, email: string) =>
    request<void>('POST', `/smartwork/sessions/${id}/members`, { email }),
  removeSessionMember: (id: number, email: string) =>
    request<void>('DELETE', `/smartwork/sessions/${id}/members/${encodeURIComponent(email)}`),
  setSessionContext: (id: number, context: SmartworkContext) =>
    request<SmartworkContext>('PUT', `/smartwork/sessions/${id}/context`, context),
  // 빈 content는 여는 턴(업무 맥락을 보고 할 일을 제안하며 시작한다) — 대화가 없을 때만
  sendSessionMessage: (id: number, content: string, attachments: SmartworkAttachmentIn[] = [],
    provider_id: number | null = null) =>
    request<SmartworkTurn>('POST', `/smartwork/sessions/${id}/messages`,
      { content, attachments, provider_id }),
  // 답을 만드는 동안의 진행 과정 — 기다리는 동안 짧은 간격으로 읽어 대화에 보인다.
  sessionProgress: (id: number) =>
    request<{ running: boolean; author: string; steps: { label: string; at: string }[] }>(
      'GET', `/smartwork/sessions/${id}/progress`),
  // 답변 하나에 좋음(+1)·아쉬움(-1) — 그 세션 참여자만, 다시 누르면 덮어쓴다.
  rateAnswer: (messageId: number, score: number, reason = '') =>
    request<{ message_id: number; score: number; reason: string }>(
      'POST', `/smartwork/messages/${messageId}/rating`, { score, reason }),
  // 개인 업무 맥락 — 로그인한 그 사람의 것만. 경로에 누구의 것인지 고르는 자리가 없다.
  personalStatus: () => request<PersonalStatus>('GET', '/smartwork/personal'),
  personalConsent: () => request<PersonalStatus>('POST', '/smartwork/personal/consent'),
  personalRevoke: () => request<void>('DELETE', '/smartwork/personal'),
  // 폴더 이름은 쿼리로 싣는다 — 한글·&·%가 든 이름을 URL 경로에 넣으면 IIS/ARR이 400으로 막는다.
  personalManifest: (folder: string, entries: { path: string; size: number; mtime: number }[]) =>
    request<PersonalManifest>('POST', '/smartwork/personal/folders/manifest', { entries }, { folder }),
  // 파일 하나를 본문 그대로 PUT한다 — File을 body로 주면 브라우저가 디스크에서 흘려 보내고,
  // 서버도 임시 파일로 흘려 받는다(한 요청에 여러 파일·통째 메모리 적재가 없다).
  // onProgress는 올라간 바이트다 — 다 올라간 뒤에도 서버가 변환을 마칠 때까지 응답이 없다.
  personalUpload: (folder: string, item: { file: File; path: string; mtime: number },
                   onProgress?: (loaded: number, total: number) => void) =>
    uploadWithProgress<{ path: string; status: 'saved' | 'skipped' | 'failed'; error?: string }>(
      'PUT', '/smartwork/personal/folders/file', item.file,
      { folder, path: item.path, mtime: item.mtime }, onProgress),
  // doc·docx·ppt·pptx → PDF. 서버는 변환만 하고 아무것도 남기지 않는다.
  officePreview: (name: string, file: Blob) => requestBlob('/smartwork/files/preview', file, { name }),
  personalRemoveFolder: (folder: string) =>
    request<void>('DELETE', '/smartwork/personal/folders', undefined, { folder }),
  // 메일은 브라우저가 Graph에서 읽어 온 것(lib/msgraph.ts)을 보낸다 — 토큰은 싣지 않는다.
  mailLogin: () => request<MailLogin>('POST', '/smartwork/personal/mail/login'),
  mailLoginPoll: () => request<MailLoginPoll>('POST', '/smartwork/personal/mail/login/poll'),
  mailDisconnect: () => request<void>('DELETE', '/smartwork/personal/mail'),
  // 웹 Outlook 북마크가 화면에서 읽은 메일(lib/mailAgent.js) — 개인 저장소에만
  saveWebMail: (items: { subject: string; header: string; body: string }[]) =>
    request<{ new: number; saved: { subject: string; path: string; new: boolean }[] }>(
      'POST', '/smartwork/personal/mail/web', { items }),
  projectModules: (id: number) => request<ModuleSummary[]>('GET', `/projects/${id}/modules`),
  // 바인딩 **생성**은 화면에서 하지 않는다 — 기획 "솔루션 구성" 단계가 문서와 함께 정한다
  // (감사 기록: 34건 중 32건이 그 경로, 손으로 만든 2건은 같은 날 해제됐다). 서버의
  // POST .../bind 엔드포인트는 그대로 있다: 에이전트·API 클라이언트가 쓴다.
  unbindModule: (projectId: number, bindingId: number) =>
    request<void>('DELETE', `/projects/${projectId}/modules/bindings/${bindingId}`),

  // 개인 MCP 토큰 — 외주 개발 에이전트는 API 키가 없다. 로그인한 사람이 자기 몫을
  // 발급하고, 접근 권한은 그 사람의 조직으로 판정된다. 원문은 발급 응답에 한 번만 온다.
  createMcpToken: (label: string, project?: string) =>
    request<{ token: string; url: string; gateway_base_url: string; ttl_days: number }>(
      'POST', '/mcp/tokens', { label, project }),
  listMcpTokens: () =>
    request<{
      id: number; label: string; created_at: string; expires_at: string;
      last_used_at: string | null; is_expired: boolean;
    }[]>('GET', '/mcp/tokens'),
  revokeMcpToken: (id: number) => request<void>('DELETE', `/mcp/tokens/${id}`),
  // GPAX 로그인으로 승인한 MCP 연결(OAuth) — enabled가 false면 이 서버는 그 길이 꺼져 있다.
  listMcpGrants: () =>
    request<{ enabled: boolean; grants: McpGrant[] }>('GET', '/mcp/oauth/grants'),
  revokeMcpGrant: (id: number) => request<void>('DELETE', `/mcp/oauth/grants/${id}`),
  // 내 토큰으로 붙을 수 있는 MCP 서버 — 공용 서버와, 기획 MCP를 붙일 수 있는 내 과제.
  myMcpServers: () =>
    request<{
      base_url: string; gateway_base_url: string;
      servers: { name: string; url: string; description: string }[];
      projects: { name: string; url: string }[];
    }>('GET', '/mcp/tokens/servers'),

  // LLM
  listProviders: () => request<LlmProviderOut[]>('GET', '/llm/providers'),
  // 기본 프로바이더 — 배포 점검·실패 원인 분석·레포 검토가 이 모델로 돈다.
  setDefaultProvider: (id: number) =>
    request<LlmProviderOut>('POST', `/llm/providers/${id}/default`),
  // 등록 화면은 받아 적기만 한다 — 실제로 답하는지는 눌러 봐야 안다.
  checkProvider: (id: number) =>
    request<ProviderCheck>('POST', `/llm/providers/${id}/check`),
  deleteProvider: (id: number) => request<void>('DELETE', `/llm/providers/${id}`),
  createProvider: (body: {
    name: string; kind: string; base_url: string; api_key?: string; model: string;
    aws_profile?: string; organization_id?: number | null;
  }) => request<LlmProviderOut>('POST', '/llm/providers', body),
  // 고치기 — api_key는 비우면 그대로, clear_api_key면 지운다(서버는 키 원문을 다시 내보내지 않는다).
  updateProvider: (id: number, body: {
    name: string; kind: string; base_url: string; api_key?: string; model: string;
    aws_profile?: string; organization_id?: number | null; clear_api_key?: boolean;
  }) => request<LlmProviderOut>('PUT', `/llm/providers/${id}`, body),
  // Bedrock이 쓸 AWS 자격증명 프로필과 지금 유효한지. 사내 SSO 토큰은 보통 8시간이면
  // 만료되므로 '재로그인 필요'와 그 명령까지 서버가 말해 준다.
  // 로그인된 자격증명으로 지금 부를 수 있는 모델 — 손으로 적으면 틀리는 값이다
  // (온디맨드가 안 되는 리전에서는 inference profile ID를 넣어야 한다).
  listAwsModels: (profile: string, base_url: string) =>
    request<{
      region: string;
      models: { id: string; name: string; kind: 'inference_profile' | 'on_demand' }[];
    }>('GET', `/llm/aws/models?profile=${encodeURIComponent(profile)}`
      + `&base_url=${encodeURIComponent(base_url)}`),
  // 서버에서 SSO 로그인을 시작한다 — 완전 무인은 불가능하다(사람이 브라우저에서 승인해야
  // 토큰이 나온다). 없애는 것은 서버에 원격 접속해 명령을 치는 일이다. 토큰은 서비스 계정의
  // 홈에 떨어지므로 "내 계정으로 로그인했는데 서비스는 못 본다"도 같이 풀린다.
  startAwsSsoLogin: (profile: string) =>
    request<{
      profile: string; verification_url: string; user_code: string;
      // 주소에 코드가 박혀 있으면 사람이 옮겨 적을 것이 없다 — 승인 클릭 하나만 남는다.
      code_autofilled: boolean;
      log_path: string; log_tail: string;
    }>('POST', `/llm/aws/login?profile=${encodeURIComponent(profile)}`),
  // 자동 로그인 승인이 끝났는지 — 관리자가 아니어도 부른다(쓸 수 있는지만 답한다).
  // 승인을 기다리는 서버 로그인 — 어디서 시작됐든(앱 게이트웨이·MCP·웹훅). SsoLoginNotice가 주기적으로 본다.
  awsLoginPending: () => request<{ pending: SsoLogin[] }>('GET', '/llm/aws/login/pending'),
  // 사람별 AWS(Bedrock) 자격 확인 — 내 SSO로 권한 세트를 받았는지만 본다(서명은 그대로, docs/llm-per-user-sso.md P0)
  myAwsEntitlement: () => request<AwsEntitlementMine>('GET', '/llm/aws/entitlement'),
  startAwsEntitlement: () => request<AwsEntitlementStart>('POST', '/llm/aws/entitlement/start'),
  pollAwsEntitlement: () => request<AwsEntitlementPoll>('POST', '/llm/aws/entitlement/poll'),
  awsEntitlements: () => request<AwsEntitlementOverview>('GET', '/llm/aws/entitlements'),
  awsLoginStatus: (profile: string) =>
    request<{ profile: string; ok: boolean }>('GET', '/llm/aws/login/status', undefined, { profile }),
  listAwsProfiles: () => request<{
    botocore_available: boolean;
    config_path: string; // 어디를 읽었는지 — 서비스 계정이면 홈이 달라 목록이 빈다
    config_exists: boolean;      // 파일 자체가 없는 것과 프로필만 없는 것은 대처가 다르다
    credentials_exists: boolean;
    python: string;              // 어느 인터프리터가 찾고 있는지 — 설치 대상을 특정한다
    profiles: {
      name: string; region: string; sso_session: string; sso_start_url: string;
      ok: boolean | null; reason: string;
      // SSO 액세스 토큰 만료. 갱신 토큰이 있으면(refreshable) 1시간짜리라 곧 지나지만 그때 끊기지 않는다 —
      // 없을 때만(구형 프로필) 재로그인이 필요해지는 시각이다.
      expires_at: string | null;
      refreshable: boolean;
      login_command: string;
    }[];
  }>('GET', '/llm/aws/profiles'),
  review: (projectId: number, provider_id: number, diff?: string, base_ref?: string) =>
    request<ReviewResult>('POST', `/projects/${projectId}/review`, {
      provider_id, diff: diff || null, base_ref: base_ref || null,
    }),

  // 에이전트 기획 (Agent Planning)
  createPlanSession: (project_id: number, provider_id: number, branch?: string) =>
    request<PlanSessionOut>('POST', '/plan/sessions', {
      project_id, provider_id, branch: branch || null,
    }),
  getPlanSession: (sessionId: number) =>
    request<PlanSessionOut>('GET', `/plan/sessions/${sessionId}`),
  // 세션 이력 — 목록·대화 복원(재개)·삭제
  listPlanSessions: () => request<PlanSessionSummary[]>('GET', '/plan/sessions'),
  planSessionMessages: (sessionId: number) =>
    request<PlanChatMessage[]>('GET', `/plan/sessions/${sessionId}/messages`),
  deletePlanSession: (sessionId: number) =>
    request<void>('DELETE', `/plan/sessions/${sessionId}`),
  // 참조 파일은 서버가 요청 문장을 보고 고른다 — 경로를 사람이 적지 않는다.
  // compact=true는 컨텍스트 한도 초과(413) 후 재시도할 때만.
  sendPlanMessage: (sessionId: number, stage: string, content: string, draft: string,
                    compact = false, signal?: AbortSignal) =>
    request<PlanMessageReply>('POST', `/plan/sessions/${sessionId}/stages/${stage}/messages`,
      { content, draft, compact }, undefined, signal),
  // 단계 산출물 본문 — 세션 재개·단계 이동 시 편집기를 채운다
  planArtifactContent: (sessionId: number, stage: string) =>
    request<PlanArtifactContent>('GET', `/plan/sessions/${sessionId}/stages/${stage}/artifact`),
  // 단계별 C4 시각화 모델 — 산출물의 mermaid C4 블록에서 뽑은 그래프.
  // stage·draft를 주면 **확정 전 초안**까지 반영해 그린다 — 그림은 확정을 검토하는
  // 도구이므로 확정을 기다리면 정작 검토에 쓸 수 없다. 초안 본문이 커서 GET 쿼리에
  // 실을 수 없어 POST를 쓴다(읽기지만 본문이 필요한 계산 조회다).
  // 프로젝트의 C4 모델 — 기획 세션 없이 기본 브랜치의 기획 산출물로(프로젝트 화면 「모델」 탭)
  projectC4: (projectId: number) => request<C4Model>('GET', `/plan/projects/${projectId}/c4`),
  planC4: (sessionId: number, stage = '', draft = '', signal?: AbortSignal) =>
    request<C4Model>('POST', `/plan/sessions/${sessionId}/c4`,
      { stage, draft }, undefined, signal),
  // overwrite=true는 리포에 이미 있는 문서를 덮어쓸 때만(412 확인 후 재시도)
  confirmPlanStage: (sessionId: number, stage: string, content: string, overwrite = false,
                     signal?: AbortSignal) =>
    request<PlanArtifactOut>('POST', `/plan/sessions/${sessionId}/stages/${stage}/confirm`,
      { content, overwrite }, undefined, signal),
  // 미반영 브랜치 정리 — 남은 커밋을 기본 브랜치로 반영하고, 다 반영됐으면 작업 브랜치를 지운다
  mergePlanSession: (sessionId: number, signal?: AbortSignal) =>
    request<PlanMergeOut>('POST', `/plan/sessions/${sessionId}/merge`,
      undefined, undefined, signal),
  planBranch: (sessionId: number) => request<PlanBranchOut>('GET', `/plan/sessions/${sessionId}/branch`),
  planBuildStatus: (sessionId: number, signal?: AbortSignal) =>
    request<PlanBuildStatus>('GET', `/plan/sessions/${sessionId}/build-status`,
      undefined, undefined, signal),
  // 등록된 레포를 검토해 공통 제약사항·단계 프롬프트에 더할 것을 제안한다(관리자).
  // 아무것도 바꾸지 않는다 — 적용은 사람이 고른다.
  planAdvice: () =>
    request<{
      inspected: string[];
      skipped: string[];
      type_counts: Record<string, number>;
      proposals: {
        kind: 'common_constraint' | 'stage_prompt';
        stage: string; text: string; reason: string;
        evidence: string[]; evidence_count: number;
      }[];
    }>('GET', '/plan/advice'),
  planConstraints: (projectId: number) =>
    request<{ document: string }>('GET', `/plan/projects/${projectId}/constraints`),
  // 모든 프로젝트에 적용되는 공통 제약사항 — 등록·수정·삭제는 관리자만
  listCommonConstraints: () => request<PlanConstraintOut[]>('GET', '/plan/constraints'),
  addCommonConstraint: (text: string) =>
    request<PlanConstraintOut>('POST', '/plan/constraints', { text }),
  updateCommonConstraint: (id: number, text: string) =>
    request<PlanConstraintOut>('PUT', `/plan/constraints/${id}`, { text }),
  deleteCommonConstraint: (id: number) =>
    request<void>('DELETE', `/plan/constraints/${id}`),
  // 외주 빌드 작업 지시(work order)
  generatePlanTasks: (sessionId: number, signal?: AbortSignal) =>
    request<BuildTaskOut[]>('POST', `/plan/sessions/${sessionId}/tasks/generate`,
      undefined, undefined, signal),
  listPlanTasks: (sessionId: number) =>
    request<BuildTaskOut[]>('GET', `/plan/sessions/${sessionId}/tasks`),
  // 진행 현황을 기본 브랜치(main) 기준으로 갱신 — 보고가 아니라 반영된 커밋이 기준이다
  syncPlanTasks: (sessionId: number, signal?: AbortSignal) =>
    request<BuildTaskSync>('POST', `/plan/sessions/${sessionId}/tasks/sync`,
      undefined, undefined, signal),
  // 외주 결과의 LLM·모듈 사용 검증
  planCompliance: (projectId: number, signal?: AbortSignal) =>
    request<ComplianceOut>('GET', `/plan/projects/${projectId}/compliance`,
      undefined, undefined, signal),

  // 서버구성 (런타임/프록시 백엔드 시각화 + redirect/rewrite 규칙)
  serverConfig: () => request<ServerConfigOut>('GET', '/server-config'),
  listRedirects: (projectId: number) =>
    request<RedirectRule[]>('GET', `/projects/${projectId}/redirects`),
  createRedirect: (
    projectId: number, from_path: string, to_path: string, kind: string, status_code: number,
  ) =>
    request<RedirectRule>('POST', `/projects/${projectId}/redirects`, {
      from_path, to_path, kind, status_code,
    }),
  deleteRedirect: (id: number) => request<void>('DELETE', `/redirects/${id}`),

  // 계정 회원가입
  registerUser: (body: { email: string; name: string; password: string }) =>
    request<{ name: string; email: string; key: string; is_admin: boolean }>('POST', '/auth/register', body),

  // PowerShell 터미널 & 서버 로그
  // 터미널 버튼을 보일지 — ConPTY(Server 2019 이상)나 POSIX pty가 있는 서버만
  terminalSupport: () =>
    request<{ supported: boolean; build: number | null; reason: string }>('GET', '/system/terminal/support'),
  terminalPreflight: () =>
    request<{
      shell: string;
      backend: string;
      // 설정이 'auto'일 때 실제로 골라진 백엔드 — Server 2016에서 무엇이 쓰였는지가
      // 여기서만 드러난다.
      resolved_backend: string;
      ok: boolean;
      // 기계가 읽는 사유 코드(pty_terminal.REASON_*). 화면에는 error·hint를 그대로
      // 띄우면 되지만, 서버에서 도는 진단 스크립트는 한글 문장을 쓸 수 없어 이걸 본다.
      reason: string;
      exit_status: number | null;
      error: string;
      hint: string;
    }>('GET', '/system/terminal/preflight'),

  execPowerShell: (command: string) =>
    request<{ command: string; returncode: number; output: string }>('POST', '/system/powershell/exec', { command }),
  // 세션 다시 시작 — 멈춘 명령째 끝낸다(다음 명령이 새 세션을 띄운다)
  resetPowerShell: () =>
    request<{ killed: number | null; note: string }>('POST', '/system/powershell/reset'),
  listServerLogs: () =>
    request<{ files: { filename: string; relative_path: string; size_bytes: number; mtime: number }[]; log_dir: string }>('GET', '/system/server-logs'),
  getServerLogContent: (filename: string, tail_lines = 1000) =>
    request<{ filename: string; total_lines: number; tail_lines: number; content: string }>('GET', `/system/server-logs/content?filename=${encodeURIComponent(filename)}&tail_lines=${tail_lines}`),
  // 응답 형태는 app/api/system.py의 sw_update와 맞춘다(실패는 HTTP 500 + detail).
  swUpdate: () =>
    request<{ status: string; message: string; error: string | null; services: string[] }>(
      'POST', '/system/sw-update'),
  // git pull 없이 백엔드만 재기동. 터미널에 직접 치는 것과 같은 헬퍼를 서버가 실행한다
  // (infra/restart-paas.ps1) — 서버가 리포 경로·포트·인터프리터를 알고 있으므로
  // 콘솔이 경로를 짜맞출 필요가 없다.
  systemRestart: () =>
    request<{
      status: string; message: string; error: string | null;
      port: number | null; services: string[];
    }>('POST', '/system/restart'),
};

export type McpGrant = {
  id: number; client_name: string; resource: string; created_at: string; expires_at: string;
  last_used_at: string | null; is_expired: boolean;
};

export type AwsEntitlementStatus = 'entitled' | 'not_entitled' | 'error';
export type AwsEntitlementResult = {
  profile: string; account_id: string; role_name: string; status: AwsEntitlementStatus;
  aws_user: string; detail: string; checked_at?: string | null;
};
export type AwsEntitlementStart = {
  verification_url: string; user_code: string; expires_in: number; interval: number; profiles: string[];
};
export type AwsEntitlementMine = {
  profiles: string[]; results: AwsEntitlementResult[]; pending: AwsEntitlementStart | null;
};
export type AwsEntitlementPoll =
  | { state: 'none' | 'pending' | 'expired' | 'denied' }
  | { state: 'error'; detail: string }
  | { state: 'done'; results: AwsEntitlementResult[] };
export type AwsEntitlementOverview = {
  profiles: string[];
  counts: Record<string, { entitled: number; not_entitled: number; error: number; unchecked: number }>;
  users: { email: string; name: string; org: string; status: Record<string, AwsEntitlementResult | null>; mismatch: boolean }[];
};
