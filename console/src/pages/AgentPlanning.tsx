import { useEffect, useState } from 'react';
import Async from '../components/Async';
import C4Diagram from '../components/C4Diagram';
import Modal from '../components/Modal';
import VscodeWorkButton from '../components/VscodeWorkButton';
import ZipDownloadButton from '../components/ZipDownloadButton';
import { ApiError, api } from '../lib/api';
import { getEmail } from '../lib/auth';
import { fmtDate } from '../lib/format';
import { renderMarkdown, stripC4Blocks } from '../lib/markdown';
import { useApi } from '../lib/hooks';
import type {
  BuildTaskOut, BuildTaskSync, ComplianceOut, PlanArtifactContent, PlanArtifactOut,
  PlanMergeOut, PlanSessionOut, PlanSessionSummary, ProjectOut,
} from '../lib/types';
import { CreateModal } from './Projects';

interface Msg {
  role: 'user' | 'assistant';
  content: string;
  usedModules?: string[];
  contextFiles?: string[];
  boundModules?: string[];
  compacted?: boolean;
  truncated?: boolean;
}

// 진행 중인 서버 작업. 팝업이 화면을 덮어 처리 중에는 다른 조작을 받지 않는다 —
// 생성 중에 단계를 옮기거나 생성을 다시 요청하면 요청이 엉키고, 먼저 온 응답이 나중
// 것을 덮어써 결과가 조용히 버려진다.
interface RunningTask {
  label: string;
  detail: string;
  controller: AbortController;
}

// 확정 시 git 상태에 따라 자동 수행된 결과의 표시 문구
const GIT_ACTION_LABEL: Record<string, string> = {
  committed: '기본 브랜치에 직접 커밋',
  merged: 'PR 생성 후 자동 머지 완료',
  pr_opened: 'PR 생성됨 (자동 머지 불가 — 확인 필요)',
  skipped: 'PR 미수행',
};

// 작업 지시 상태 — 외부 빌더가 MCP로 갱신하고, 콘솔은 표시만 한다(읽기 전용).
const TASK_STATUS: { key: BuildTaskOut['status']; label: string; color: string }[] = [
  { key: 'pending', label: '대기', color: 'var(--slate)' },
  { key: 'in_progress', label: '진행', color: 'var(--sky)' },
  { key: 'done', label: '완료', color: 'var(--emerald)' },
  { key: 'blocked', label: '차단', color: 'var(--amber)' },
];

const COMPLIANCE_RULE_LABEL: Record<string, string> = {
  llm_direct: '외부 LLM 직접 호출',
  hardcoded_secret: '코드에 박힌 자격증명',
  unknown_module: '가용 목록 밖 도구 호출',
};

// 에이전트 기획 5단계(진행단계 표시) — 순차 진행, 앞 단계 확정을 전제로 한다.
// ⑤ 작업 지시도 다른 단계와 같은 확정 단계다. 다만 본문을 대화로 쓰지 않고 작업 지시
// 목록에서 렌더한다 — 문서와 MCP(list_tasks)가 어긋나지 않게 원천을 하나로 둔다.
const TASK_STAGE = 'tasks';
const STAGES: { key: PlanArtifactOut['stage']; label: string }[] = [
  { key: 'spec', label: '① 기획서' },
  { key: 'architecture', label: '② 아키텍처 설계' },
  { key: 'solution', label: '③ 솔루션 구성' },
  { key: 'principles', label: '④ 개발원칙' },
  { key: TASK_STAGE, label: '⑤ 작업 지시' },
];

export default function AgentPlanning() {
  const me = useApi(() => api.me());
  const projects = useApi(() => api.listProjects());
  const providers = useApi(() => api.listProviders());

  const userOrgs = me.data?.organizations ?? [];
  const userOrgIds = userOrgs.map((o) => o.id);

  // 관리자만 모든 조직의 프로젝트를 본다. 일반 사용자는 소속 조직 프로젝트 +
  // 조직 미지정(전역) 프로젝트만 — 소속이 없다고 해서 다른 조직 프로젝트가 보이면 안 된다.
  const availableProjects = (projects.data ?? []).filter((p) => {
    if (me.data?.is_admin) return true;
    return p.organization_id == null || userOrgIds.includes(p.organization_id);
  });

  const [projectId, setProjectId] = useState('');
  const [providerId, setProviderId] = useState('');
  const [branch, setBranch] = useState('');
  const [session, setSession] = useState<PlanSessionOut | null>(null);
  const [activeStage, setActiveStage] = useState<PlanArtifactOut['stage']>('spec');
  const [messages, setMessages] = useState<Msg[]>([]);
  const [input, setInput] = useState('');
  const [draft, setDraft] = useState('');
  // 산출물은 마크다운 뷰어로 본다(기본) — 고칠 때만 편집 칸으로
  const [artifactView, setArtifactView] = useState<'view' | 'edit'>('view');
  const [task, setTask] = useState<RunningTask | null>(null);
  const busy = task !== null;
  const [error, setError] = useState('');
  // 취소처럼 실패가 아닌 알림 — 빨간 경고와 섞으면 사고인지 아닌지 구분되지 않는다.
  const [notice, setNotice] = useState('');
  const [gitResult, setGitResult] = useState<PlanArtifactOut | null>(null);
  const [tasks, setTasks] = useState<BuildTaskOut[]>([]);
  const [taskSync, setTaskSync] = useState<BuildTaskSync | null>(null);
  const [compliance, setCompliance] = useState<ComplianceOut | null>(null);
  const [mergeResult, setMergeResult] = useState<PlanMergeOut | null>(null);
  const [draftSource, setDraftSource] = useState<PlanArtifactContent['source']>('');
  const history = useApi(() => api.listPlanSessions());
  // 공통 제약사항은 누구나 본다(어떤 제약 아래서 기획되는지 알 수 있게) — 등록·삭제·레포 검토는 관리자만.
  // 서버도 조회는 누구나, 등록·삭제는 관리자만 받는다(api/planning).
  const commonConstraints = useApi(() => api.listCommonConstraints());
  const [constraintText, setConstraintText] = useState('');
  // 등록된 레포 검토 결과 — 누를 때만 조회한다(리포를 훑으므로 화면을 열 때마다 돌릴 일이 아니다).
  const [advice, setAdvice] = useState<Awaited<ReturnType<typeof api.planAdvice>> | null>(null);
  const [advising, setAdvising] = useState(false);
  // 프로젝트 페이지와 동일한 CreateModal(빈 프로젝트 옵션 포함)을 재사용한다.
  const [showCreate, setShowCreate] = useState(false);

  const handleProjectCreated = (created?: ProjectOut) => {
    setShowCreate(false);
    projects.reload();
    if (created) setProjectId(String(created.id)); // 생성 즉시 선택
  };

  // 대화에 찍히는 사용자 식별자 — 계정 로그인은 이메일, API 키는 키 이름이 곧 id다.
  const userLabel = me.data?.name || getEmail() || '사용자';

  const artifactOf = (stage: string) => session?.artifacts.find((a) => a.stage === stage);
  const isConfirmed = (stage: string) => !!artifactOf(stage)?.confirmed;
  // 서버가 내려준 단계별 기본 생성 요청 — 입력창 기본값이라 바로 '생성 요청'을 누를 수 있다.
  const defaultRequestOf = (s: PlanSessionOut | null, stage: string) =>
    s?.artifacts.find((a) => a.stage === stage)?.default_request ?? '';
  const stageIndex = (stage: string) => STAGES.findIndex((s) => s.key === stage);
  // 앞 단계가 모두 확정돼야 진입 가능(진행단계 순차 강제).
  const stageUnlocked = (stage: string) =>
    STAGES.slice(0, stageIndex(stage)).every((s) => isConfirmed(s.key));

  // 작업 브랜치에 기본 브랜치로 아직 반영되지 않은 커밋 수 — 단계 확정마다 PR·머지를 시도하므로 보통 0이다.
  // 있을 때만(브랜치 보호·필수 승인 등으로 PR이 열린 채 남았을 때) 「브랜치 머지」를 보인다. null = 판정 못 함.
  const [unmerged, setUnmerged] = useState<number | null>(null);
  const refreshBranch = async (id = session?.id) => {
    if (!id) return;
    try {
      setUnmerged((await api.planBranch(id)).unmerged);
    } catch {
      setUnmerged(null);
    }
  };
  useEffect(() => {
    setUnmerged(null);
    if (session?.id) void refreshBranch(session.id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [session?.id]);

  // 기획서부터 작업 지시까지 모두 확정됐으면 진행 현황을 본다.
  const allConfirmed = STAGES.every((s) => isConfirmed(s.key));
  // ⑤ 단계에서 지금 강조할 버튼 — 작업 지시 생성 → 단계 확정 → 진행 현황 순.
  const taskStep: 'generate' | 'confirm' | 'progress' =
    tasks.length === 0 ? 'generate' : !allConfirmed ? 'confirm' : 'progress';

  const start = async (e: React.FormEvent) => {
    e.preventDefault();
    setError('');
    try {
      const s = await api.createPlanSession(Number(projectId), Number(providerId), branch.trim() || undefined);
      setSession(s);
      setActiveStage('spec');
      setMessages([]);
      setDraft('');
      setGitResult(null);
      setMergeResult(null); // 이전 세션의 머지 결과 문구가 남지 않게
      setInput(defaultRequestOf(s, 'spec'));
      await loadArtifact(s.id, 'spec'); // 리포에 이미 기획 문서가 있으면 그대로 불러온다
      history.reload();
    } catch (err) {
      setError((err as Error).message);
    }
  };

  // 기존 산출물이 있으면 편집기를 그 내용으로 채운다(없으면 비운다).
  const loadArtifact = async (sessionId: number, stage: string) => {
    try {
      const a = await api.planArtifactContent(sessionId, stage);
      setDraft(a.content);
      setDraftSource(a.source);
    } catch {
      setDraft('');
      setDraftSource('');
    }
  };

  // 세션을 재개하면 위의 카드(에이전트 기획·공통 제약사항·기획 세션 이력)를 접는다 — 이어서 할 일은 단계 대화다.
  // 머리줄은 남기고 「펼치기」로 다시 연다.
  const [foldIntro, setFoldIntro] = useState(false);
  const [foldHistory, setFoldHistory] = useState(false);
  // 공통 제약사항은 사용자에게는 접힌 채로 시작한다(열람만 하는 카드) — 누르기 전(null)에는 권한으로 정한다.
  const [foldConstraintsPick, setFoldConstraints] = useState<boolean | null>(null);
  const foldConstraints = foldConstraintsPick ?? !me.data?.is_admin;

  // 이력에서 세션을 다시 연다 — 대화·산출물을 복원하고 첫 미확정 단계로 이동한다.
  const resume = async (row: PlanSessionSummary) => {
    setError('');
    try {
      const [s, msgs] = await Promise.all([
        api.getPlanSession(row.id),
        api.planSessionMessages(row.id),
      ]);
      const next = STAGES.find((st) => !s.artifacts.find((a) => a.stage === st.key)?.confirmed)
        ?? STAGES[STAGES.length - 1];
      setSession(s);
      setActiveStage(next.key);
      setMessages(msgs.map((m) => ({ role: m.role, content: m.content })));
      setGitResult(null);
      setMergeResult(null); // 이전 세션의 머지 결과 문구가 남지 않게
      setCompliance(null);
      setInput(defaultRequestOf(s, next.key));
      await loadArtifact(row.id, next.key);
      setTasks(await api.listPlanTasks(row.id));
      setFoldIntro(true);
      setFoldHistory(true);
      setFoldConstraints(true);
    } catch (err) {
      setError((err as Error).message);
    }
  };

  const removeSession = async (row: PlanSessionSummary) => {
    // confirm은 이 컴포넌트의 '단계 확정' 함수와 이름이 겹친다 — window.confirm을 명시한다.
    if (!window.confirm(
      `기획 세션 #${row.id} (${row.project_name})을(를) 삭제하시겠습니까?\n` +
      `대화·단계 확정 기록·작업 지시와 작업 브랜치(${row.branch})가 삭제됩니다.\n` +
      '기본 브랜치로 머지된 산출물 문서와 감사 로그는 남습니다.',
    )) return;
    try {
      await api.deletePlanSession(row.id);
      if (session?.id === row.id) setSession(null);
      history.reload();
    } catch (err) {
      setError((err as Error).message);
    }
  };

  // 리포를 훑어 제안을 받는다. 서버는 아무것도 바꾸지 않는다 — 여기서 골라 추가한다.
  const runAdvice = async () => {
    setAdvising(true);
    setError('');
    try {
      setAdvice(await api.planAdvice());
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setAdvising(false);
    }
  };

  // 제안을 공통 제약사항으로 등록한다 — 기존 등록 경로를 그대로 쓴다.
  const acceptProposal = async (text: string) => {
    try {
      await api.addCommonConstraint(text);
      commonConstraints.reload();
      // 채택한 것은 목록에서 뺀다 — 다시 누르면 같은 제약이 두 번 등록된다.
      setAdvice((prev) => (prev
        ? { ...prev, proposals: prev.proposals.filter((p) => p.text !== text) }
        : prev));
    } catch (err) {
      setError((err as Error).message);
    }
  };

  const addConstraint = async (e: React.FormEvent) => {
    e.preventDefault();
    const text = constraintText.trim();
    if (!text) return;
    setError('');
    try {
      await api.addCommonConstraint(text);
      setConstraintText('');
      commonConstraints.reload();
    } catch (err) {
      setError((err as Error).message);
    }
  };

  // 수정 중인 항목 — 한 번에 하나만 연다.
  const [editingConstraint, setEditingConstraint] = useState<{ id: number; text: string } | null>(null);

  const saveConstraint = async () => {
    if (!editingConstraint) return;
    const text = editingConstraint.text.trim();
    if (!text) return;
    setError('');
    try {
      await api.updateCommonConstraint(editingConstraint.id, text);
      setEditingConstraint(null);
      commonConstraints.reload();
    } catch (err) {
      setError((err as Error).message);
    }
  };

  const removeConstraint = async (id: number, text: string) => {
    // 모든 프로젝트의 기획·빌드에 실리는 규범이라 지우기 전에 무엇을 지우는지 보여 주고 묻는다.
    const preview = text.length > 200 ? `${text.slice(0, 200)}…` : text;
    if (!window.confirm(`이 공통 제약사항을 삭제할까요? 모든 프로젝트에서 빠집니다.\n\n${preview}`)) return;
    setError('');
    try {
      await api.deleteCommonConstraint(id);
      commonConstraints.reload();
    } catch (err) {
      setError((err as Error).message);
    }
  };

  const refreshSession = async () => {
    if (!session) return;
    setSession(await api.getPlanSession(session.id));
  };

  // 진행 중 작업을 등록하고 취소용 신호를 돌려준다 — 팝업은 이 상태를 보고 뜬다.
  const begin = (label: string, detail: string): AbortSignal => {
    const controller = new AbortController();
    setTask({ label, detail, controller });
    setError('');
    setNotice('');
    return controller.signal;
  };

  const isCancel = (err: unknown) => (err as Error).name === 'AbortError';

  // 취소는 **이 화면의 기다림만** 끊는다. 서버에서 시작된 일(LLM 호출·Gitea 커밋)은
  // 계속될 수 있으므로, 화면이 사실과 어긋나지 않게 세션 상태를 다시 읽는다.
  const afterCancel = async () => {
    setNotice('취소했습니다 — 서버에서 이미 시작된 작업은 계속될 수 있습니다. '
      + '화면을 서버 상태로 다시 맞췄습니다.');
    try {
      await refreshSession();
      if (session) await loadArtifact(session.id, activeStage);
    } catch {
      /* 재동기화 실패는 취소 자체를 되돌리지 않는다 */
    }
  };

  const selectStage = (stage: PlanArtifactOut['stage']) => {
    if (!stageUnlocked(stage) || !session) return;
    setActiveStage(stage);
    setMessages([]);
    setError('');
    // ⑤ 산출물은 작업 지시 목록에서 렌더되므로 목록도 함께 불러온다.
    if (stage === TASK_STAGE) {
      void api.listPlanTasks(session.id).then(setTasks).catch(() => setTasks([]));
    }
    setInput(defaultRequestOf(session, stage));
    void loadArtifact(session.id, stage); // 확정된 산출물이 있으면 그대로 보여준다
  };

  const send = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!session || !input.trim()) return;
    const content = input.trim();
    setMessages((prev) => [...prev, { role: 'user', content }]);
    setInput('');
    const stageLabel = STAGES.find((s) => s.key === activeStage)?.label ?? activeStage;
    const signal = begin(
      `${stageLabel} 생성 중`,
      'LLM이 앞 단계 확정 문서와 가용 도구 제약을 읽고 산출물을 작성하고 있습니다. '
      + '문서 길이에 따라 수십 초가 걸릴 수 있습니다.',
    );
    try {
      // 편집 중인 산출물을 함께 보낸다 — 새로 쓰지 않고 이것을 고치게 한다.
      let res;
      try {
        res = await api.sendPlanMessage(session.id, activeStage, content, draft, false, signal);
      } catch (err) {
        // 413 = 컨텍스트가 모델 한도를 넘었다 — 압축해서 다시 시도할지 묻는다.
        if ((err as ApiError).status !== 413) throw err;
        if (!window.confirm(
          `${(err as Error).message}\n\n` +
          '압축하면 앞 단계 문서는 제목만 싣고 코드 구조·참조 파일 본문은 빠집니다.\n' +
          '컨텍스트를 압축해 다시 실행할까요?',
        )) {
          setMessages((prev) => prev.slice(0, -1)); // 보낸 요청을 되돌린다
          setInput(content);
          setTask(null);
          return;
        }
        res = await api.sendPlanMessage(session.id, activeStage, content, draft, true, signal);
      }
      setMessages((prev) => [...prev, {
        role: 'assistant', content: res.summary,
        usedModules: res.used_modules, contextFiles: res.context_files,
        boundModules: res.bound_modules, compacted: res.compacted,
        truncated: res.truncated,
      }]);
      setDraft(res.document); // 문서 본문은 산출물 란으로
      setDraftSource('session');
    } catch (err) {
      if (isCancel(err)) {
        setMessages((prev) => prev.slice(0, -1)); // 보낸 요청을 되돌린다
        setInput(content);
        await afterCancel();
      } else {
        setError((err as Error).message);
      }
    } finally {
      setTask(null);
    }
  };

  const confirm = async () => {
    if (!session || !draft.trim()) return;
    const stageLabel = STAGES.find((s) => s.key === activeStage)?.label ?? activeStage;
    const signal = begin(
      `${stageLabel} 확정 중`,
      '산출물을 Gitea 리포에 커밋하고, 작업 브랜치면 PR 생성·자동 머지까지 시도합니다.',
    );
    try {
      let confirmed;
      try {
        confirmed = await api.confirmPlanStage(session.id, activeStage, draft, false, signal);
      } catch (err) {
        // 412 = 리포에 이미 다른 내용의 같은 문서가 있다 — 덮어쓸지 확인하고 재시도한다.
        if ((err as ApiError).status !== 412) throw err;
        if (!window.confirm(`${(err as Error).message}\n\n덮어쓰고 확정할까요?`)) {
          setTask(null);
          return;
        }
        confirmed = await api.confirmPlanStage(session.id, activeStage, draft, true, signal);
      }
      setGitResult(confirmed); // 커밋 후 자동 수행된 PR/머지 결과
      await refreshSession();
      void refreshBranch();
      // 다음 단계로 자동 이동. 마지막 단계면 그 자리에 남아 머지로 이어진다.
      const next = STAGES[stageIndex(activeStage) + 1];
      setMessages([]);
      if (next) {
        setActiveStage(next.key);
        setInput(defaultRequestOf(session, next.key));
        await loadArtifact(session.id, next.key);
        if (next.key === TASK_STAGE) setTasks(await api.listPlanTasks(session.id));
      } else {
        setDraftSource('session');
      }
    } catch (err) {
      if (isCancel(err)) await afterCancel();
      else setError((err as Error).message);
    } finally {
      setTask(null);
    }
  };

  // 진행 현황은 기본 브랜치(main) 기준으로 갱신한다 — 빌더의 보고가 아니라 거기에
  // 반영된 커밋이 완료의 근거다.
  const loadBuildStatus = async () => {
    if (!session) return;
    const signal = begin(
      '진행 현황 확인 중',
      '기본 브랜치를 최신화하고, 보고된 커밋이 거기에 반영됐는지 판정합니다.',
    );
    try {
      // 진행 현황의 판정은 이 호출 하나가 한다(리포를 보고 판정한다). 감사 이벤트 목록을
      // 함께 받던 호출은 그 목록을 화면에서 없애면서 같이 뺐다.
      const sync = await api.syncPlanTasks(session.id, signal);
      setTasks(sync.tasks);
      setTaskSync(sync);
    } catch (err) {
      if (isCancel(err)) await afterCancel();
      else setError((err as Error).message);
    } finally {
      setTask(null);
    }
  };

  const generateTasks = async () => {
    if (!session) return;
    const signal = begin(
      '작업 지시 생성 중',
      'LLM이 확정 산출물을 외주 빌드 단위로 나누고 있습니다.',
    );
    try {
      setTasks(await api.generatePlanTasks(session.id, signal));
      // 산출물 문서는 이 목록을 렌더한 것이다 — 편집기도 새 목록으로 맞춘다.
      await loadArtifact(session.id, TASK_STAGE);
      setMergeResult(null);
      await refreshSession();
    } catch (err) {
      if (isCancel(err)) await afterCancel();
      else setError((err as Error).message);
    } finally {
      setTask(null);
    }
  };

  const mergeSession = async () => {
    if (!session) return;
    const signal = begin(
      '브랜치 머지 중',
      '작업 브랜치에 남은 커밋을 기본 브랜치로 반영하고(PR 생성·머지), 다 반영되면 작업 브랜치를 정리합니다.',
    );
    try {
      setMergeResult(await api.mergePlanSession(session.id, signal));
      await refreshSession();
      await refreshBranch();
      history.reload();
    } catch (err) {
      if (isCancel(err)) await afterCancel();
      else setError((err as Error).message);
    } finally {
      setTask(null);
    }
  };

  const runCompliance = async () => {
    if (!session) return;
    const signal = begin(
      'LLM·도구 사용 검증 중',
      '커밋된 코드가 게이트웨이를 우회하거나 가용 목록 밖 도구를 쓰는지 훑습니다.',
    );
    try {
      setCompliance(await api.planCompliance(session.project_id, signal));
    } catch (err) {
      if (isCancel(err)) await afterCancel();
      else setError((err as Error).message);
    } finally {
      setTask(null);
    }
  };

  // 단계 확정 버튼과 커밋 결과 — ①~④는 산출물 보기·편집 옆, ⑤는 작업 지시 버튼 줄(생성 → 확정 → 진행 현황)
  const confirmControls = (
    <>
      <button
        className={activeStage === TASK_STAGE && taskStep !== 'confirm' ? 'small secondary' : 'small primary'}
        onClick={confirm}
        disabled={busy || !draft.trim()}
      >
        ✅ 이 단계 확정 (Gitea 커밋)
      </button>
      {/* 작업 지시는 대화가 아니라 이 버튼이 문서를 만든다 — 만드는 버튼과
          확정하는 버튼이 같은 줄에 있어야 순서가 보인다. */}
      {gitResult?.git_action && (
        <span className="mutedtext" style={{ fontSize: 12 }}>
          {gitResult.title} 커밋 · {GIT_ACTION_LABEL[gitResult.git_action] ?? gitResult.git_action}
          {gitResult.pull_request_url && (
            <> · <a href={gitResult.pull_request_url} target="_blank" rel="noreferrer">PR 열기</a></>
          )}
          {gitResult.git_detail && <> · {gitResult.git_detail}</>}
        </span>
      )}
    </>
  );

  return (
    <>
      <div className="panel">
        <div className="row" style={{ alignItems: 'center', gap: 10 }}>
          <h2 style={{ margin: 0 }}>🧭 에이전트 기획 (Agent Planning)</h2>
          <span style={{ fontSize: 12, padding: '2px 8px', borderRadius: 4, background: 'color-mix(in srgb, var(--sky) 15%, transparent)', color: 'var(--sky)', border: '1px solid color-mix(in srgb, var(--sky) 30%, transparent)' }}>
            기획 단계 순차 수행 · 산출물 Gitea 저장
          </span>
          {foldIntro && session && (
            <span className="mutedtext" style={{ fontSize: 12 }}>
              세션 #{session.id} · 브랜치 <span className="mono">{session.branch}</span> · {session.provider}
            </span>
          )}
          <div className="spacer" />
          <button className="secondary small" onClick={() => setFoldIntro(!foldIntro)}>
            {foldIntro ? '펼치기' : '접기'}
          </button>
          <button onClick={() => setShowCreate(true)}>+ 새 프로젝트</button>
        </div>
        {!foldIntro && (<>
        <p className="mutedtext" style={{ fontSize: 12, marginTop: 6, marginBottom: 12 }}>
          코딩 전에 기획서 → 아키텍처 → 솔루션 구성 → 개발원칙 → 작업 지시 5단계를 순서대로 확정합니다.
          확정할 때마다 기본 브랜치로 반영됩니다. ⑤ 작업 지시는 대화 대신 앞 단계 확정 산출물에서
          외주 빌드 단위를 뽑아 문서로 확정합니다. 각 단계는 앞 단계의 확정 문서를 참조하며, 확정 산출물은
          프로젝트 Gitea 리포에 커밋되어 외부 개발도구(VSCode·Claude·Antigravity)에서 그대로 활용합니다.
        </p>

        <form className="row" onSubmit={start}>
          <select value={projectId} onChange={(e) => setProjectId(e.target.value)} required>
            <option value="">프로젝트 선택...</option>
            {availableProjects.map((p) => (
              <option key={p.id} value={p.id}>{p.org_name ? `[${p.org_name}] ${p.name}` : p.name}</option>
            ))}
          </select>
          <select value={providerId} onChange={(e) => setProviderId(e.target.value)} required>
            <option value="">LLM 프로바이더 선택...</option>
            {(providers.data ?? []).map((p) => (
              <option key={p.id} value={p.id}>{p.name} ({p.kind})</option>
            ))}
          </select>
          <input
            className="mono"
            placeholder="작업 브랜치 (선택)"
            value={branch}
            onChange={(e) => setBranch(e.target.value)}
            style={{ width: 200 }}
          />
          <button type="submit">신규 기획 세션 시작</button>
          {session && (
            <span className="mutedtext" style={{ fontSize: 12 }}>
              세션 #{session.id} · 브랜치 <span className="mono">{session.branch}</span> · {session.provider}
            </span>
          )}
        </form>
        </>)}
      </div>

      {/* 공통 제약사항 — 프로젝트와 무관하게 늘 지켜야 하는 환경 제약. 서버가 각 단계 컨텍스트에
          실어 준다(services/planning.build_constraints). 사용자는 열람만 하고, 등록·삭제·레포 검토는 관리자만. */}
      <div className="panel">
          <div className="row" style={{ justifyContent: 'space-between', alignItems: 'center' }}>
            <h3 style={{ margin: 0 }}>📌 공통 제약사항 (에이전트 개발 제한 · 모든 프로젝트 적용)</h3>
            <div className="row" style={{ gap: 6 }}>
              {/* 무엇이 반복되는 실수인지는 등록된 레포에 이미 남아 있다 — 사람이 매번
                  발견해 문구를 손으로 고치는 대신 근거와 함께 제안받는다. */}
              {!foldConstraints && (<>
                {me.data?.is_admin && <button className="secondary small" onClick={runAdvice} disabled={advising}>
                  {advising ? '레포 검토 중...' : '🔎 등록된 레포 검토'}
                </button>}
                <button className="secondary small" onClick={() => commonConstraints.reload()}>새로고침</button>
              </>)}
              <button className="secondary small" onClick={() => setFoldConstraints(!foldConstraints)}>
                {foldConstraints ? '펼치기' : '접기'}
              </button>
            </div>
          </div>
          {!foldConstraints && (<>
          <p className="mutedtext" style={{ fontSize: 12, marginTop: 6 }}>
            여기에 등록한 제약은 기획 ①~⑤ 각 단계의 제약 문서에 함께 실려 매 단계에서 고려되고,
            작업 지시 생성과 외주 빌더(MCP <span className="mono">get_constraints</span>)·
            위반 검사 수정 지시에도 그대로 전달됩니다.
            {!me.data?.is_admin && ' 등록·삭제는 관리자만 할 수 있습니다.'}
          </p>
          {/* 검토 결과 — 근거 없는 제안은 지켜야 할 이유를 설명할 수 없어서, 어느 프로젝트의
              어느 파일 때문인지 함께 보여 준다. */}
          {me.data?.is_admin && advice && (
            <div style={{ margin: '8px 0 12px', padding: 10, borderRadius: 8,
                          background: 'color-mix(in srgb, var(--ink) 3%, transparent)' }}>
              <div className="mutedtext" style={{ fontSize: 12, marginBottom: 6 }}>
                검토한 레포 {advice.inspected.length}개
                {advice.skipped.length > 0 && (
                  <> · 보지 못함 {advice.skipped.length}개 ({advice.skipped.join(', ')})</>
                )}
                {Object.keys(advice.type_counts).length > 0 && (
                  <> · 타입 {Object.entries(advice.type_counts)
                    .map(([k, v]) => `${k} ${v}`).join(', ')}</>
                )}
              </div>
              {advice.proposals.length === 0 ? (
                <p className="mutedtext" style={{ fontSize: 12, margin: 0 }}>
                  더할 제안이 없습니다
                  {advice.skipped.length > 0 && ' (보지 못한 레포가 있어 확정은 아닙니다)'}.
                </p>
              ) : advice.proposals.map((p, i) => (
                <div key={i} style={{ marginBottom: 10, fontSize: 13 }}>
                  <span
                    style={{
                      fontSize: 10, padding: '1px 6px', borderRadius: 4, marginRight: 6,
                      background: p.kind === 'common_constraint'
                        ? 'color-mix(in srgb, var(--emerald) 20%, transparent)' : 'color-mix(in srgb, var(--amber) 20%, transparent)',
                      color: p.kind === 'common_constraint' ? 'var(--emerald)' : 'var(--amber)',
                    }}
                  >
                    {p.kind === 'common_constraint' ? '공통 제약사항' : `단계 프롬프트 · ${p.stage}`}
                  </span>
                  <span style={{ whiteSpace: 'pre-wrap' }}>{p.text}</span>
                  <div className="mutedtext" style={{ fontSize: 12, marginTop: 2 }}>
                    근거: {p.reason} — {p.evidence.join(' · ')}
                    {p.evidence_count > p.evidence.length && ` 외 ${p.evidence_count - p.evidence.length}건`}
                  </div>
                  {p.kind === 'common_constraint' ? (
                    <button className="small" style={{ marginTop: 4 }}
                            onClick={() => acceptProposal(p.text)}>
                      + 제약사항으로 추가
                    </button>
                  ) : (
                    /* 단계 프롬프트는 코드 상수다(services/planning.STAGES) — 플랫폼이 제
                       소스를 고치면 무엇이 왜 바뀌었는지 git에 남지 않는다. 문구만 준다. */
                    <div className="mutedtext" style={{ fontSize: 12, marginTop: 2 }}>
                      단계 프롬프트는 코드에 있습니다 — 이 문구를 개발에 전달해
                      <span className="mono"> services/planning.STAGES</span>에 반영하세요.
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
          {me.data?.is_admin && <form onSubmit={addConstraint} className="row" style={{ alignItems: 'flex-start', marginBottom: 8 }}>
            <textarea
              style={{ flex: 1, minHeight: 60, fontFamily: 'inherit' }}
              placeholder="예: 기업 내부 에이전트이므로 외부 솔루션은 사용하지 않는다(Redis 등 불필요)."
              value={constraintText}
              onChange={(e) => setConstraintText(e.target.value)}
            />
            <button type="submit" disabled={!constraintText.trim()}>+ 추가</button>
          </form>}
          <Async state={commonConstraints} empty="등록된 공통 제약사항이 없습니다.">
            {(rows) => (
              <ul style={{ margin: 0, paddingLeft: 16, fontSize: 13 }}>
                {rows.map((r) => (
                  <li key={r.id} style={{ marginBottom: 6 }}>
                    {editingConstraint?.id === r.id ? (
                      <div className="row" style={{ gap: 6, alignItems: 'flex-start' }}>
                        <textarea
                          style={{ flex: 1, minHeight: 60, fontFamily: 'inherit' }}
                          value={editingConstraint.text}
                          onChange={(e) => setEditingConstraint({ id: r.id, text: e.target.value })}
                        />
                        <button className="small" disabled={!editingConstraint.text.trim()
                          || editingConstraint.text.trim() === r.text}
                          onClick={() => void saveConstraint()}>저장</button>
                        <button className="small secondary" onClick={() => setEditingConstraint(null)}>취소</button>
                      </div>
                    ) : (
                      <>
                        <span style={{ whiteSpace: 'pre-wrap' }}>{r.text}</span>
                        {me.data?.is_admin && (
                          <>
                            <button
                              className="small secondary"
                              style={{ marginLeft: 8 }}
                              onClick={() => setEditingConstraint({ id: r.id, text: r.text })}
                            >
                              수정
                            </button>
                            <button
                              className="small danger"
                              style={{ marginLeft: 4 }}
                              onClick={() => void removeConstraint(r.id, r.text)}
                            >
                              삭제
                            </button>
                          </>
                        )}
                      </>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </Async>
          </>)}
        </div>

      {/* 기획 세션 이력 — 재개·삭제 */}
      <div className="panel">
        <div className="row" style={{ justifyContent: 'space-between', alignItems: 'center' }}>
          <h3 style={{ margin: 0 }}>🗂️ 기획 세션 이력</h3>
          <div className="row" style={{ gap: 6 }}>
            {!foldHistory && <button className="secondary small" onClick={() => history.reload()}>새로고침</button>}
            <button className="secondary small" onClick={() => setFoldHistory(!foldHistory)}>
              {foldHistory ? '펼치기' : '접기'}
            </button>
          </div>
        </div>
        {!foldHistory && <Async state={history} empty="기획 세션이 없습니다.">
          {(rows) => {
            // 목록에 보이는 프로젝트(조직 범위)의 세션만 노출한다.
            const visible = rows.filter((r) =>
              availableProjects.some((p) => p.id === r.project_id));
            if (visible.length === 0) {
              return <p className="mutedtext" style={{ fontSize: 12 }}>기획 세션이 없습니다.</p>;
            }
            return (
              <table>
                <thead>
                  <tr>
                    <th>세션</th><th>프로젝트</th><th>브랜치</th>
                    <th>확정 단계</th><th>작업</th><th>생성일</th><th />
                  </tr>
                </thead>
                <tbody>
                  {visible.map((r) => (
                    <tr key={r.id} style={{ background: session?.id === r.id ? 'color-mix(in srgb, var(--sky) 8%, transparent)' : undefined }}>
                      <td className="mono">#{r.id}</td>
                      <td>{r.project_name}</td>
                      <td className="mono" style={{ fontSize: 12 }}>{r.branch}</td>
                      <td style={{ fontSize: 12 }}>
                        {r.confirmed_stages.length}/{STAGES.length}
                        {r.confirmed_stages.length > 0 && (
                          <span className="mutedtext">
                            {' '}({STAGES.filter((s) => r.confirmed_stages.includes(s.key))
                              .map((s) => s.label.replace(/^[①-⑤]\s*/, '')).join(', ')})
                          </span>
                        )}
                      </td>
                      <td style={{ fontSize: 12 }}>{r.task_count}</td>
                      <td className="mono" style={{ fontSize: 12 }}>{fmtDate(r.created_at)}</td>
                      <td>
                        <div className="row" style={{ gap: 6 }}>
                          <button className="small" onClick={() => resume(r)}>재개</button>
                          <button className="small danger" onClick={() => removeSession(r)}>삭제</button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            );
          }}
        </Async>}
      </div>

      {session && (
        <div className="plan-grid">{/* 좌: 단계 대화·산출물 · 우: 그림·빌드 모니터링(콘솔 2단 규약) */}
          {/* 진행단계 표시 */}
          <div className="panel plan-stages">
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              {STAGES.map((s) => {
                const confirmed = isConfirmed(s.key);
                const unlocked = stageUnlocked(s.key);
                const active = s.key === activeStage;
                return (
                  <button
                    key={s.key}
                    onClick={() => selectStage(s.key)}
                    disabled={!unlocked}
                    className={active ? 'primary small' : 'secondary small'}
                    style={{ opacity: unlocked ? 1 : 0.45 }}
                    title={unlocked ? '' : '앞 단계를 먼저 확정하세요'}
                  >
                    {confirmed ? '✅ ' : unlocked ? '' : '🔒 '}{s.label}
                  </button>
                );
              })}
            </div>
          </div>

          {/* 오른쪽 칸 — 그림 아래에 외부 빌드 모니터링을 쌓는다(왼쪽 작업 영역과 줄 높이를 나눠 쓰지 않게 한 칸으로) */}
          <div className="plan-right">
            {/* 단계별 시각화 — 산출물에 실린 mermaid C4 블록이 그림의 원천이다.
                어느 레벨이 열리는지는 문서가 정한다(app/services/c4.py): 기획서의
                C4Context → 사용자·외부 환경, 아키텍처 설계의 C4Container·C4Component,
                솔루션 구성이 같은 레벨을 다시 그리면 그것으로 구체화된다.
                **확정을 기다리지 않는다** — 편집 중인 초안을 함께 넘겨 바로 그린다.
                그림은 확정 여부를 검토하기 위한 도구이고, 확정은 그 검토의 결과다. */}
            <div className="panel">
              <h3 style={{ margin: 0 }}>🗺️ 단계별 시각화 (C4 모델)</h3>
              <C4Diagram
                // 세션을 바꾸면 보고 있던 레벨·선택 컴포넌트를 초기화한다 — 이전 세션의
                // 컴포넌트 코드가 새 세션 화면에 남으면 안 된다.
                key={session.id}
                sessionId={session.id}
                projectId={session.project_id}
                reloadKey={session.artifacts
                  .filter((a) => a.confirmed).map((a) => a.commit_sha ?? '').join(',')}
                stage={activeStage}
                draft={draft}
                stageLabels={Object.fromEntries(STAGES.map((s) => [s.key, s.label]))}
              />
            </div>

            {/* 외부 빌드 모니터링 — 진행 현황과 결과 검증을 한 화면에 둔다.
                둘은 같은 질문의 두 면이다: 외주 빌더가 무엇을 했고(이벤트·커밋), 그것이
                제약을 지켰는지(LLM·도구 사용). 패널을 갈라 두면 커밋이 올라온 것을 보고도
                검증은 다른 자리에서 따로 눌러야 해서 그냥 넘어가기 쉽다. */}
            {/* 작업 지시(⑤)를 확정한 뒤에만 — 그 전에는 외주 빌더가 할 일이 정해지지 않아 볼 것이 없다. */}
            {isConfirmed(TASK_STAGE) && (
              <div className="panel">
                <div className="row" style={{ justifyContent: 'space-between', alignItems: 'center' }}>
                  <h3 style={{ margin: 0 }}>🛠️ 외부 빌드 모니터링</h3>
                  <div className="row" style={{ gap: 6 }}>
                    <button className="secondary small" onClick={runCompliance} disabled={busy}>
                      🔍 LLM·도구 사용 검증
                    </button>
                  </div>
                </div>
                <p className="mutedtext" style={{ fontSize: 12, marginTop: 6 }}>
                  빌드는 외부 개발도구에서 수행됩니다. 커밋(Gitea 웹훅)과 도구 사용·진행 보고(MCP)가
                  아래에 집계되고, 커밋된 코드가 게이트웨이를 우회하거나 가용 목록 밖 도구를 쓰는지도
                  여기서 검증합니다.
                </p>

                <div style={{ fontSize: 12, fontWeight: 600, margin: '16px 0 4px' }}>
                  LLM·도구 사용 검증
                  {!compliance && (
                    <span className="mutedtext" style={{ fontWeight: 400 }}>
                      {' '}— 아직 검사하지 않았습니다 (위 버튼으로 실행)
                    </span>
                  )}
                </div>
                {compliance && (compliance.findings.length === 0 ? (
                  <p style={{ fontSize: 13, color: 'var(--emerald)' }}>✅ 위반 없음 — 제약을 지켰습니다.</p>
                ) : (
                  <>
                    <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 8 }}>
                      {Object.entries(compliance.summary).map(([rule, count]) => (
                        <span key={rule} style={{ fontSize: 11, padding: '2px 8px', borderRadius: 4, background: 'color-mix(in srgb, var(--danger) 15%, transparent)', color: 'var(--danger)', border: '1px solid color-mix(in srgb, var(--danger) 30%, transparent)' }}>
                          {COMPLIANCE_RULE_LABEL[rule] ?? rule} {count}건
                        </span>
                      ))}
                    </div>
                    <ul style={{ margin: '0 0 12px', paddingLeft: 16, fontSize: 12 }}>
                      {compliance.findings.map((f, i) => (
                        <li key={i}>
                          <span className="mono">{f.file}:{f.line}</span> — {COMPLIANCE_RULE_LABEL[f.rule] ?? f.rule}
                          {' '}(<span className="mono">{f.detail}</span>)
                        </li>
                      ))}
                    </ul>
                    <div style={{ fontSize: 12, fontWeight: 600, marginBottom: 4 }}>
                      📤 외주 빌더 전달용 수정 지시 프롬프트
                    </div>
                    <textarea
                      className="mono"
                      readOnly
                      style={{ width: '100%', minHeight: 180, fontSize: 12 }}
                      value={compliance.builder_prompt}
                    />
                  </>
                ))}
              </div>
            )}
          </div>

          {/* 단계 작업 영역 — ①~④는 대화로, ⑤는 작업 지시 목록으로 산출물을 만든다 */}
          <div className="panel plan-main">
            <div className="row" style={{ justifyContent: 'space-between', alignItems: 'center' }}>
              <h3 style={{ margin: 0 }}>
                {STAGES.find((s) => s.key === activeStage)?.label} 단계
                {isConfirmed(activeStage) && <span style={{ color: 'var(--emerald)', fontSize: 13 }}> · 확정됨 ({artifactOf(activeStage)?.commit_sha?.substring(0, 7)})</span>}
              </h3>
              <span className="mutedtext" style={{ fontSize: 12 }}>
                저장 경로 <span className="mono">{artifactOf(activeStage)?.repo_path}</span>
              </span>
            </div>

            {activeStage !== TASK_STAGE ? (
              <>
                <div style={{ display: 'flex', flexDirection: 'column', gap: 12, margin: '12px 0' }}>
                  {messages.map((m, i) => (
                    <div
                      key={i}
                      style={{
                        alignSelf: m.role === 'user' ? 'flex-end' : 'flex-start',
                        maxWidth: '90%',
                        background: m.role === 'user' ? 'color-mix(in srgb, var(--blue) 15%, transparent)' : 'var(--panel-bg)',
                        border: '1px solid var(--border)',
                        borderRadius: 8,
                        padding: 12,
                      }}
                    >
                      <div className="mutedtext" style={{ fontSize: 11, marginBottom: 4 }}>
                        {m.role === 'user' ? `👤 ${userLabel}` : '🧭 기획 에이전트'}
                      </div>
                      {/* 잘린 문서를 확정하면 문서 끝의 C4 블록이 사라진 채 확정된다 —
                          실제로 그렇게 두 단계가 확정된 사례가 있다. 눈에 띄게 세운다. */}
                      {m.truncated && (
                        <div
                          style={{
                            marginBottom: 8, padding: '6px 8px', borderRadius: 6, fontSize: 12,
                            background: 'color-mix(in srgb, var(--amber) 15%, transparent)', color: 'var(--amber)',
                          }}
                        >
                          ⚠️ 응답이 길이 제한에서 잘렸습니다 — 아래 산출물은 <b>문장 중간에서
                          끝난 부분 결과</b>입니다. 확정하지 말고 범위를 좁혀 다시 생성하세요
                          (문서 끝의 C4 다이어그램 블록이 빠집니다).
                        </div>
                      )}
                      {m.usedModules && m.usedModules.length > 0 && (
                        <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap', marginBottom: 8 }}>
                          <span className="mutedtext" style={{ fontSize: 11 }}>참조된 도구:</span>
                          {m.usedModules.map((mod) => (
                            <span key={mod} style={{ fontSize: 10, padding: '1px 6px', borderRadius: 4, background: 'color-mix(in srgb, var(--sky) 20%, transparent)', color: 'var(--sky)' }}>{mod}</span>
                          ))}
                        </div>
                      )}
                      {m.boundModules && m.boundModules.length > 0 && (
                        <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap', marginBottom: 8 }}>
                          <span className="mutedtext" style={{ fontSize: 11 }}>이번에 바인딩된 도구:</span>
                          {m.boundModules.map((mod) => (
                            <span key={mod} style={{ fontSize: 10, padding: '1px 6px', borderRadius: 4, background: 'color-mix(in srgb, var(--emerald) 20%, transparent)', color: 'var(--emerald)' }}>🔗 {mod}</span>
                          ))}
                        </div>
                      )}
                      {m.contextFiles && m.contextFiles.length > 0 && (
                        <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap', marginBottom: 8 }}>
                          <span className="mutedtext" style={{ fontSize: 11 }}>자동 참조된 파일:</span>
                          {m.contextFiles.map((f) => (
                            <span key={f} className="mono" style={{ fontSize: 10, padding: '1px 6px', borderRadius: 4, background: 'color-mix(in srgb, var(--slate) 20%, transparent)' }}>{f}</span>
                          ))}
                        </div>
                      )}
                      <div style={{ whiteSpace: 'pre-wrap', fontSize: 13 }}>{m.content}</div>
                    </div>
                  ))}
                </div>

                <form onSubmit={send} style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                  <div className="row">
                    <textarea
                      style={{ flex: 1, minHeight: 70, fontFamily: 'inherit' }}
                      placeholder={`${STAGES.find((s) => s.key === activeStage)?.label} 생성·수정을 요청하세요...`}
                      value={input}
                      onChange={(e) => setInput(e.target.value)}
                    />
                    <button type="submit" className="primary" disabled={busy || !input.trim()}>
                      {busy ? '처리 중...' : '생성 요청'}
                    </button>
                  </div>
                </form>
              </>
            ) : (
              <>
                {/* ⑤ 작업 지시 — 산출물 본문은 이 목록을 렌더한 것이다(대화 없음).
                    지금 할 일 하나만 강조한다: 생성 → 단계 확정 → 진행 현황.
                    지난 단계 버튼은 남겨 두되(재생성·재머지가 필요할 수 있다) 강조는 뺀다. */}
                <div className="row" style={{ gap: 8, marginTop: 12 }}>
                  {/* 작업 지시 생성·재생성 — ⑤ 단계의 첫 일이라 이 줄 맨 앞(VS Code로 작업 왼쪽)에 둔다. */}
                  <button
                    className={taskStep === 'generate' ? 'primary small' : 'secondary small'}
                    onClick={generateTasks}
                    disabled={busy}
                  >
                    {tasks.length === 0 ? '확정 산출물에서 작업 지시 생성' : '작업 지시 재생성'}
                  </button>
                  {confirmControls}
                  {/* 작업 지시까지 나오면 다음은 실제 구현이다 — 이 세션의 프로젝트
                      리포를 바로 VS Code로 받게 한다. 세션에는 project_id만 있으므로
                      목록에서 프로젝트를 찾아 넘긴다. */}
                  <VscodeWorkButton
                    project={availableProjects.find((p) => p.id === session?.project_id)}
                  />
                  <ZipDownloadButton
                    project={availableProjects.find((p) => p.id === session?.project_id)}
                  />
                  {/* 기획서~작업 지시가 모두 확정되면 진행 현황을 본다. 확정마다 기본 브랜치로 반영되므로
                      따로 마무리할 일은 없다 — 미반영 커밋이 남았을 때만 위에 「브랜치 머지」가 보인다. */}
                  {allConfirmed && (
                    <button
                      className={taskStep === 'progress' ? 'primary small' : 'secondary small'}
                      onClick={loadBuildStatus}
                      disabled={busy}
                    >
                      🔄 진행 현황 업데이트
                    </button>
                  )}
                </div>
                {/* 미반영 커밋이 있을 때만 — 작업 지시 버튼 줄 아래(단계 확정마다 반영되므로 보통은 없다) */}
                {unmerged != null && unmerged > 0 && (
                  <div className="row" style={{ gap: 8, alignItems: 'center', marginTop: 8, flexWrap: 'wrap' }}>
                    <span className="status warn">미반영</span>
                    <span style={{ fontSize: 12 }}>
                      작업 브랜치 <span className="mono">{session.branch}</span>에 기본 브랜치로 반영되지 않은 커밋{' '}
                      {unmerged}개가 있습니다.
                    </span>
                    <button className="primary small" onClick={mergeSession} disabled={busy}>🔀 브랜치 머지</button>
                  </div>
                )}
                {mergeResult && (
                  <p style={{ fontSize: 12, marginTop: 6, color: mergeResult.action === 'merged' ? 'var(--emerald)' : 'var(--amber)' }}>
                    {mergeResult.branch} → {GIT_ACTION_LABEL[mergeResult.action] ?? mergeResult.action}
                    {mergeResult.pull_request_url && (
                      <> · <a href={mergeResult.pull_request_url} target="_blank" rel="noreferrer">PR 열기</a></>
                    )}
                    {mergeResult.detail && <> · {mergeResult.detail}</>}
                    {mergeResult.branch_deleted && <> · 작업 브랜치를 정리했습니다(다음 확정 때 다시 만들어집니다)</>}
                  </p>
                )}
                <p className="mutedtext" style={{ fontSize: 12, marginTop: 6 }}>
                  외부 빌더가 MCP(<span className="mono">list_tasks·update_task·submit_build_result</span>)로
                  집어가고 상태를 갱신합니다. 막히면 <span className="mono">request_clarification</span>으로
                  질의가 이 기획 세션에 남습니다. 진행 현황은 빌더의 보고가 아니라
                  <b> 기본 브랜치에 반영된 커밋</b>을 기준으로 갱신됩니다 — 빌더가 작업 브랜치를 push하면
                  기본 브랜치로 가는 PR이 자동 생성되고, 그 PR이 머지되면 완료로 바뀝니다.
                  {' '}<b>상태는 여기서 직접 바꾸지 않습니다</b> — 손으로 고쳐도 다음 갱신이
                  같은 기준으로 다시 판정해 되돌립니다.
                </p>
                {taskSync && (
                  <p style={{ fontSize: 12, marginTop: 6 }}>
                    {taskSync.base_ref ? (
                      <>
                        <span className="mono">{taskSync.base_ref}</span> 기준 ·
                        <span style={{ color: 'var(--emerald)' }}> 반영 {taskSync.merged}건</span> ·
                        <span style={{ color: 'var(--amber)' }}> 머지 대기 {taskSync.pending}건</span>
                        {(taskSync.doc_updated ?? []).length > 0 && (
                          <> · 문서에서 본문 갱신 {(taskSync.doc_updated ?? []).map((n) => `#${n}`).join(', ')}</>
                        )}
                        {/* 근거를 못 찾은 작업을 드러낸다 — 이게 없으면 "반영 0건 · 대기
                            0건"이 찍혀서, 판정할 것이 없었던 것과 반영이 없는 것이
                            구분되지 않는다(동작하는 것처럼 보이면서 아무 일도 안 한다). */}
                        {taskSync.unmatched > 0 && (
                          <>
                            {' · '}
                            <span style={{ color: 'var(--slate)' }}>
                              근거 없음 {taskSync.unmatched}건
                            </span>
                            <span className="mutedtext">
                              {' '}— 커밋 메시지에 <span className="mono">task #번호</span>를
                              넣으면 그 커밋이 기본 브랜치에 반영될 때 자동으로 완료가 됩니다
                            </span>
                          </>
                        )}
                      </>
                    ) : (
                      <span className="mutedtext">
                        기본 브랜치를 읽지 못해 진행 현황을 판정하지 못했습니다 (워킹카피 없음).
                      </span>
                    )}
                  </p>
                )}
                {tasks.length === 0 ? (
                  <p className="mutedtext" style={{ fontSize: 12 }}>작업 지시가 없습니다.</p>
                ) : (
                  <table>
                    <thead>
                      {/* 번호를 보여줘야 커밋 규약(`task #N`)을 쓸 수 있다 — 번호가
                          없으면 무엇을 적어야 할지 알 방법이 화면에 없다. */}
                      <tr><th>번호</th><th>작업</th><th>완료 판정</th><th>상태</th><th>커밋</th></tr>
                    </thead>
                    <tbody>
                      {tasks.map((t) => (
                        <tr key={t.id}>
                          {/* 커밋 메시지에 그대로 붙여 쓰는 값이다 — 복사하기 쉽게 mono로 */}
                          <td
                            className="mono"
                            style={{ fontSize: 12, whiteSpace: 'nowrap' }}
                            title="커밋 메시지에 이 문구를 넣으면 기본 브랜치 반영 시 자동으로 완료가 됩니다"
                          >
                            task #{t.number}
                          </td>
                          <td>
                            <div style={{ fontWeight: 600 }}>{t.title}</div>
                            {t.detail && <div className="mutedtext" style={{ fontSize: 12 }}>{t.detail}</div>}
                            {t.note && (
                              <div style={{ fontSize: 12, color: 'var(--amber)' }}>💬 {t.note}</div>
                            )}
                          </td>
                          <td className="mutedtext" style={{ fontSize: 12 }}>{t.verify}</td>
                          {/* 손으로 고쳐 두면 다음 '진행 현황 업데이트'가 되돌린다 — 표시만 한다 */}
                          <td style={{ fontSize: 12, color: TASK_STATUS.find((s) => s.key === t.status)?.color }}>
                            {TASK_STATUS.find((s) => s.key === t.status)?.label ?? t.status}
                          </td>
                          {/* 근거 커밋도 사람이 넣지 않는다 — '진행 현황 업데이트'가
                              리포를 보고 채운다(커밋 메시지의 `task #N` 또는 빌더 보고).
                              손으로 고르게 두면 다음 갱신이 조용히 덮어써서, 넣은 사람은
                              반영됐다고 믿는다. 표시만 한다. */}
                          <td
                            className="mono"
                            style={{ fontSize: 11, whiteSpace: 'nowrap' }}
                            title={t.commit_sha ?? '커밋 메시지에 task #번호를 넣으면 자동으로 연결됩니다'}
                          >
                            {t.commit_sha
                              ? t.commit_sha.substring(0, 7)
                              : <span className="mutedtext">—</span>}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </>
            )}

            {/* 확정용 산출물 편집기 — ①~④ 단계. 여기서 확정하면 Gitea에 커밋된다. ⑤ 작업 지시는 위 목록이 곧
                산출물이라 숨기고, 확정 버튼은 작업 지시 버튼 줄에 둔다. */}
            {activeStage !== TASK_STAGE && (
            <div style={{ marginTop: 16 }}>
              <div style={{ fontSize: 12, fontWeight: 600, marginBottom: 4 }}>
                📄 산출물 (마크다운) — 검토·수정 후 확정하면 Gitea에 커밋됩니다. 생성 요청 시 이 내용이 수정
                대상으로 함께 전달됩니다
                {draftSource === 'repo' && (
                  <span style={{ marginLeft: 6, fontWeight: 400, color: 'var(--amber)' }}>
                    · 리포에 이미 있는 문서를 불러왔습니다 (이 세션에서는 아직 미확정)
                  </span>
                )}
              </div>
              <div className="row viewtabs" role="tablist" style={{ marginBottom: 6 }}>
                {([['view', '보기'], ['edit', '편집']] as const).map(([key, label]) => (
                  <button key={key} role="tab" aria-selected={artifactView === key}
                    className={artifactView === key ? 'small' : 'small secondary'}
                    onClick={() => setArtifactView(key)}>
                    {label}
                  </button>
                ))}
                {confirmControls}
              </div>
              {artifactView === 'view' ? (
                draft.trim() ? (
                  // 저장소 미리보기와 같은 뷰어(lib/markdown — 먼저 이스케이프하고 서식을 입힌다)
                  <div className="report-md"
                    // 펼친 채로 — 안쪽 스크롤 없이 문서 끝까지 보인다
                    style={{ border: '1px solid var(--border)', borderRadius: 6, padding: '8px 12px' }}
                    // C4 다이어그램 블록은 오른쪽 「단계별 시각화」가 그린다 — 본문에서는 빼고 한 줄로 알린다
                    dangerouslySetInnerHTML={{ __html: renderMarkdown(stripC4Blocks(
                      draft, '> C4 다이어그램은 오른쪽 「단계별 시각화」에 있습니다.').text) }} />
                ) : (
                  <p className="mutedtext" style={{ fontSize: 12 }}>
                    생성 요청 결과가 여기에 들어옵니다. 직접 쓰려면 「편집」을 누르세요.
                  </p>
                )
              ) : (
                <textarea
                  className="mono"
                  style={{ width: '100%', minHeight: 220, fontSize: 12 }}
                  value={draft}
                  onChange={(e) => setDraft(e.target.value)}
                  placeholder="생성 요청 결과가 여기에 들어옵니다. 직접 편집해도 됩니다."
                />
              )}
            </div>
            )}
          </div>

        </div>
      )}

      {error && (
        <div style={{ padding: 12, borderRadius: 6, background: 'color-mix(in srgb, var(--danger) 15%, transparent)', color: 'var(--danger)', border: '1px solid color-mix(in srgb, var(--danger) 30%, transparent)', marginTop: 16 }}>
          ⚠️ {error}
        </div>
      )}
      {notice && (
        <div style={{ padding: 12, borderRadius: 6, background: 'color-mix(in srgb, var(--sky) 12%, transparent)', color: 'var(--sky)', border: '1px solid color-mix(in srgb, var(--sky) 30%, transparent)', marginTop: 16 }}>
          ℹ️ {notice}
        </div>
      )}

      {/* 처리 중에는 이 팝업이 화면을 덮는다 — 진행 상황을 보여 주는 동시에 다른 조작을
          막는 것이 목적이다. 생성 중에 단계를 옮기거나 다시 생성을 요청하면 요청이
          엉키고, 먼저 온 응답이 나중 것을 덮어써 결과가 조용히 버려진다. */}
      {task && (
        <ProgressModal task={task} onCancel={() => task.controller.abort()} />
      )}

      {/* 프로젝트 페이지와 동일한 생성 UI(빈 프로젝트 옵션 포함) */}
      {showCreate && (
        <CreateModal onClose={() => setShowCreate(false)} onCreated={handleProjectCreated} />
      )}
    </>
  );
}

// 진행 중 팝업. 닫기 버튼이 없다(closable=false) — 창만 닫고 다른 조작을 하게 두면
// 막는 의미가 없다. 나가는 길은 '취소' 하나다.
//
// 퍼센트를 보여 주지 않는다. LLM 호출은 서버가 진행률을 알려 주지 않으므로 진행률을
// 그리면 그건 지어낸 숫자다 — 대신 무엇을 하는 중인지와 경과 시간을 보여 준다.
function ProgressModal({ task, onCancel }: { task: RunningTask; onCancel: () => void }) {
  const [seconds, setSeconds] = useState(0);
  const [cancelling, setCancelling] = useState(false);

  useEffect(() => {
    const timer = setInterval(() => setSeconds((s) => s + 1), 1000);
    return () => clearInterval(timer);
  }, []);

  return (
    <Modal title={task.label} onClose={onCancel} closable={false}>
      <p style={{ marginTop: 0, fontSize: 13 }}>{task.detail}</p>
      <div className="progress-indeterminate"><div /></div>
      <p className="mutedtext" style={{ fontSize: 12 }}>
        {seconds}초 경과 · 처리가 끝날 때까지 다른 조작을 받지 않습니다.
      </p>
      <div className="row" style={{ justifyContent: 'flex-end', marginTop: 12 }}>
        <button
          className="secondary"
          disabled={cancelling}
          onClick={() => { setCancelling(true); onCancel(); }}
        >
          {cancelling ? '취소 중...' : '취소'}
        </button>
      </div>
      {cancelling && (
        <p className="mutedtext" style={{ fontSize: 11, marginBottom: 0 }}>
          취소는 이 화면의 기다림을 끊습니다. 서버에서 이미 시작된 작업(LLM 호출·Gitea
          커밋)은 끝까지 진행될 수 있어, 취소 후 화면을 서버 상태로 다시 맞춥니다.
        </p>
      )}
    </Modal>
  );
}
