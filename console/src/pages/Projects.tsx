import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import Async from '../components/Async';
import GitBrowseButton from '../components/GitBrowseButton';
import TypeBadges from '../components/TypeBadges';
import Modal from '../components/Modal';
import StatusPill from '../components/StatusPill';
import GitCopyButton from '../components/GitCopyButton';
import VscodeWorkButton from '../components/VscodeWorkButton';
import ZipDownloadButton from '../components/ZipDownloadButton';
import { api } from '../lib/api';
import { fmtDate } from '../lib/format';
import { useApi } from '../lib/hooks';
import { resolveTargetOrgId } from '../lib/projectOrg';
import type { BuildProfile, ProjectCreate, ProjectOut, ProjectType } from '../lib/types';

export default function Projects() {
  const me = useApi(() => api.me());
  const state = useApi(() => api.listProjects());
  const [showCreate, setShowCreate] = useState(false);
  const navigate = useNavigate();

  const userOrgs = me.data?.organizations ?? [];
  const userOrgIds = userOrgs.map((o) => o.id);
  const canDelete = !!me.data?.is_admin;

  const remove = async (p: ProjectOut) => {
    const ok = confirm(
      `정말로 프로젝트 '${p.name}'을(를) 삭제하시겠습니까?\n` +
      '배포본이 정지되고 배포 이력·환경변수·도구 바인딩·기획 세션이 함께 삭제됩니다.\n' +
      'Git 리포지토리와 소스는 삭제되지 않습니다.',
    );
    if (!ok) return;
    try {
      await api.deleteProject(p.id);
      state.reload();
    } catch (err) {
      alert((err as Error).message);
    }
  };

  return (
    <div className="panel">
      <div className="row" style={{ marginBottom: 12, alignItems: 'center', gap: 12 }}>
        <h2 style={{ margin: 0 }}>프로젝트</h2>
        <div className="spacer" />
        <button onClick={() => setShowCreate(true)}>+ 새 프로젝트</button>
      </div>
      <Async state={state} empty="프로젝트가 없습니다.">
        {(projects) => {
          // 사용자가 소속 조직을 가지고 있는 경우, 속해 있는 모든 조직의 프로젝트들을 노출
          const filtered = (userOrgIds.length > 0 && !me.data?.is_admin)
            ? projects.filter((p) => p.organization_id !== null && p.organization_id !== undefined && userOrgIds.includes(p.organization_id))
            : projects;

          return (
            <table>
              <thead>
                <tr>
                  <th>이름</th>
                  <th>타입</th>
                  {/* Git 주소를 보여 주는 칸이 아니라 리포로 하는 작업(조회·주소 복사·VS Code·ZIP)을
                      모아 둔 칸이다 — 열 이름도 그대로 '작업'이다. */}
                  <th>작업</th>
                  <th>기본 프로필</th>
                  <th>생성일</th>
                  {canDelete && <th />}
                </tr>
              </thead>
              <tbody>
                {filtered.map((p) => (
                  <tr key={p.id} className="clickable" onClick={() => navigate(`/projects/${p.id}`)}>
                    <td>{p.name}</td>
                    {/* 타입 하나가 아니라 감지된 배포 단위를 배지로 나열한다 */}
                    <td><TypeBadges project={p} /></td>
                    {/* 주소 자체는 길어서 표를 밀어낸다 — 리포는 'Git 조회'로 새 창에서 본다. */}
                    <td>
                      <span className="row" style={{ alignItems: 'center', gap: 8 }}>
                        <GitBrowseButton project={p} />
                        <GitCopyButton project={p} />
                        <VscodeWorkButton project={p} />
                        <ZipDownloadButton project={p} />
                      </span>
                    </td>
                    <td><StatusPill value={p.default_profile} /></td>
                    <td className="mono">{fmtDate(p.created_at)}</td>
                    {canDelete && (
                      <td>
                        {/* 행 클릭은 상세로 이동하므로 삭제 버튼에서는 전파를 막는다 */}
                        <button
                          className="small danger"
                          onClick={(e) => { e.stopPropagation(); void remove(p); }}
                        >
                          삭제
                        </button>
                      </td>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          );
        }}
      </Async>
      {showCreate && (
        <CreateModal
          onClose={() => setShowCreate(false)}
          onCreated={() => {
            setShowCreate(false);
            state.reload();
          }}
        />
      )}
    </div>
  );
}

export function CreateModal({ onClose, onCreated }: { onClose: () => void; onCreated: (created?: ProjectOut) => void }) {
  const me = useApi(() => api.me());
  const health = useApi(() => api.health());
  const [form, setForm] = useState({
    name: '',
    type: 'react' as ProjectType,
    organization_id: '',
    git_url: '',
    branch: 'main',
    health_check_path: '/',
    default_profile: 'release' as BuildProfile,
  });
  const [sourceMode, setSourceMode] = useState<'upload' | 'git' | 'empty'>('empty'); // 기본값: 빈 프로젝트
  const [uploadKind, setUploadKind] = useState<'zip' | 'folder' | 'files'>('zip');
  const [zipFile, setZipFile] = useState<File | null>(null);
  const [folderFiles, setFolderFiles] = useState<FileList | null>(null);
  const [singleFiles, setSingleFiles] = useState<FileList | null>(null);
  // 기본은 체크 해제 — 백엔드 기본값(schemas.ProjectUploadForm.deploy_after_upload=False)과
  // 맞추고, 등록만 하려던 사람이 모르는 사이 배포가 돌지 않게 한다.
  const [deployAfterUpload, setDeployAfterUpload] = useState(false);
  const [gitUrlEdited, setGitUrlEdited] = useState(false);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  const set = (k: string, v: string) => setForm((f) => ({ ...f, [k]: v }));
  
  // 사용자의 소속 조직 목록 추출
  const userOrgs = me.data?.organizations && me.data.organizations.length > 0
    ? me.data.organizations
    : (me.data?.organization_id && me.data?.organization_name ? [{ id: me.data.organization_id, name: me.data.organization_name }] : []);

  // 빈 값 = 아직 직접 고르지 않음. 실제 조직 결정은 resolveTargetOrgId가 매 렌더마다
  // 최신 userOrgs로 다시 계산한다(projectOrg.ts 주석 참고 — 왜 useState 초기값으로
  // 한 번만 계산하면 안 되는지).
  const [selectedOrgId, setSelectedOrgId] = useState('');

  const targetOrgId = resolveTargetOrgId(selectedOrgId, userOrgs);

  // Git 주소 예시는 설정된 사내 Gitea URL(PAAS_GITEA_URL)을 반영한다. 미설정 시 일반 예시.
  const giteaBase = (health.data?.gitea_url || '').replace(/\/+$/, '');
  const exampleOrg = userOrgs.find((o) => String(o.id) === targetOrgId)?.name || userOrgs[0]?.name || 'org';
  const gitExample = giteaBase
    ? `${giteaBase}/${exampleOrg}/${form.name || 'repo'}.git`
    : 'https://github.com/user/repo.git';
  // 예시를 입력값 기본값으로 쓴다 — 손대지 않으면 이 주소가 그대로 제출된다.
  // 직접 고치기 전까지는 이름·조직 변경을 따라 계속 갱신된다.
  const gitUrl = gitUrlEdited ? form.git_url : gitExample;

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError('');

    // git 모드는 조직 없이도 만들 수 있다(레거시 직접 지정 경로) — 그 외는 조직이
    // 반드시 필요하다. 아직 확인되지 않았는데 그냥 제출하면 엉뚱한 조직으로 만들어질
    // 수 있으므로, 확정되기 전에는 막는다.
    if (sourceMode !== 'git' && !targetOrgId) {
      setError('소속 조직 정보를 아직 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.');
      return;
    }

    if (sourceMode === 'upload') {
      let source: { kind: 'zip'; file: File } | { kind: 'folder'; files: FileList } | null = null;

      if (uploadKind === 'zip') {
        if (!zipFile) {
          setError('ZIP 압축 파일을 선택해 주세요.');
          return;
        }
        source = { kind: 'zip', file: zipFile };
      } else if (uploadKind === 'folder') {
        if (!folderFiles || folderFiles.length === 0) {
          setError('업로드할 폴더를 선택해 주세요.');
          return;
        }
        source = { kind: 'folder', files: folderFiles };
      } else {
        if (!singleFiles || singleFiles.length === 0) {
          setError('업로드할 소스 파일을 선택해 주세요.');
          return;
        }
        source = { kind: 'folder', files: singleFiles };
      }

      setBusy(true);
      try {
        const created = await api.uploadProject(
          {
            name: form.name,
            type: form.type,
            organization_id: Number(targetOrgId),
            branch: form.branch,
            health_check_path: form.health_check_path,
            default_profile: form.default_profile,
            deploy_after_upload: deployAfterUpload,
          },
          source,
        );
        onCreated(created);
      } catch (err) {
        setError((err as Error).message);
        setBusy(false);
      }
      return;
    }

    setBusy(true);
    // 빈 프로젝트: 조직에 빈 리포 자동 생성(git_url 없음). 외부 Git: git_url 연동(조직 없음).
    const payload: ProjectCreate = sourceMode === 'git'
      ? {
          name: form.name,
          type: form.type,
          branch: form.branch,
          health_check_path: form.health_check_path,
          default_profile: form.default_profile,
          git_url: gitUrl,
        }
      : {
          name: form.name,
          type: form.type,
          branch: form.branch,
          health_check_path: form.health_check_path,
          default_profile: form.default_profile,
          organization_id: Number(targetOrgId),
        };
    try {
      const created = await api.createProject(payload);
      onCreated(created);
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  };

  return (
    <Modal title="새 프로젝트 생성" onClose={onClose}>
      <form
        onSubmit={submit}
        style={{
          display: 'flex',
          flexDirection: 'column',
          gap: 12,
          // 가장 큰 '소스 업로드' 모드가 스크롤 없이 다 들어가도록 minHeight로 고정하고,
          // 스크롤바가 생기지 않게 overflow는 두지 않는다. 다른 모드는 이 높이에 맞춰 안정된다.
          width: 520,
          minHeight: 620,
        }}
      >
        {userOrgs.length > 1 ? (
          <label className="field">
            소속 조직 선택 (다수 소속 조직 중 프로젝트를 생성할 조직을 선택하세요)
            <select
              value={targetOrgId}
              onChange={(e) => setSelectedOrgId(e.target.value)}
              style={{ fontSize: 13, padding: '6px 8px' }}
            >
              {userOrgs.map((o) => (
                <option key={o.id} value={o.id}>
                  🏢 {o.name}
                </option>
              ))}
            </select>
          </label>
        ) : (
          <div style={{ fontSize: 12, padding: '6px 10px', borderRadius: 4, background: 'color-mix(in srgb, var(--sky) 10%, transparent)', color: 'var(--sky)', border: '1px solid color-mix(in srgb, var(--sky) 20%, transparent)' }}>
            {userOrgs[0]?.name || me.data?.organization_name ? (
              <>🏢 소속 조직: <strong>{userOrgs[0]?.name || me.data?.organization_name}</strong> (사용자의 소속 조직으로 등록됩니다)</>
            ) : (
              <>⚠️ 소속 조직 정보를 아직 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.</>
            )}
          </div>
        )}
        <label className="field">
          프로젝트 이름 — 빈칸 없이 소문자·숫자·하이픈만 사용 (예: my-web-app)
          <input
            value={form.name}
            onChange={(e) => set('name', e.target.value)}
            pattern="[a-z0-9][a-z0-9-]{1,40}"
            title="빈칸 없이 소문자·숫자·하이픈만 사용하세요 (예: my-web-app)"
            placeholder="my-web-app"
            required
            autoFocus
          />
        </label>
        
        <label className="field">
          프로젝트 타입
          <select value={form.type} onChange={(e) => set('type', e.target.value)}>
            <option value="react">react</option>
            <option value="python">python (FastAPI)</option>
            <option value="streamlit">streamlit</option>
            <option value="node">node</option>
            <option value="html">html (정적 웹)</option>
            <option value="llm">llm</option>
            <option value="composite">복합 — 백엔드+프론트엔드</option>
          </select>
        </label>

        {/* 소스 등록 방식 선택 탭 */}
        <div className="panel" style={{ padding: 12, margin: 0, backgroundColor: 'color-mix(in srgb, var(--ink) 3%, transparent)' }}>
          <span style={{ fontSize: 13, fontWeight: 600, color: 'var(--gray)', marginBottom: 8, display: 'block' }}>
            소스 등록 방식 선택
          </span>
          <div className="row" style={{ gap: 16, marginBottom: 10 }}>
            <label style={{ display: 'flex', alignItems: 'center', gap: 6, cursor: 'pointer', fontSize: 14 }}>
              <input
                type="radio"
                name="sourceMode"
                checked={sourceMode === 'empty'}
                onChange={() => setSourceMode('empty')}
              />
              📦 빈 프로젝트
            </label>
            <label style={{ display: 'flex', alignItems: 'center', gap: 6, cursor: 'pointer', fontSize: 14 }}>
              <input
                type="radio"
                name="sourceMode"
                checked={sourceMode === 'upload'}
                onChange={() => setSourceMode('upload')}
              />
              📁 소스 업로드
            </label>
            <label style={{ display: 'flex', alignItems: 'center', gap: 6, cursor: 'pointer', fontSize: 14 }}>
              <input
                type="radio"
                name="sourceMode"
                checked={sourceMode === 'git'}
                onChange={() => setSourceMode('git')}
              />
              🔗 Git 연동
            </label>
          </div>

          {sourceMode === 'empty' ? (
            <div style={{ fontSize: 13, color: 'var(--gray)', marginTop: 6 }}>
              소스 없이 <strong>빈 리포지토리</strong>가 조직에 생성됩니다. 이후 에이전트 기획을 진행할 수 있습니다.
            </div>
          ) : sourceMode === 'upload' ? (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 10, marginTop: 6 }}>
              <div className="row" style={{ gap: 12 }}>
                <label style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 13, cursor: 'pointer' }}>
                  <input
                    type="radio"
                    name="uploadKind"
                    checked={uploadKind === 'zip'}
                    onChange={() => setUploadKind('zip')}
                  />
                  ZIP 압축파일
                </label>
                <label style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 13, cursor: 'pointer' }}>
                  <input
                    type="radio"
                    name="uploadKind"
                    checked={uploadKind === 'folder'}
                    onChange={() => setUploadKind('folder')}
                  />
                  전체 폴더
                </label>
                <label style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 13, cursor: 'pointer' }}>
                  <input
                    type="radio"
                    name="uploadKind"
                    checked={uploadKind === 'files'}
                    onChange={() => setUploadKind('files')}
                  />
                  개별 파일
                </label>
              </div>

              {uploadKind === 'zip' && (
                <input
                  type="file"
                  accept=".zip,.tar.gz"
                  onChange={(e) => setZipFile(e.target.files?.[0] ?? null)}
                  required
                />
              )}
              {uploadKind === 'folder' && (
                <input
                  type="file"
                  multiple
                  ref={(el) => {
                    if (el) el.setAttribute('webkitdirectory', '');
                  }}
                  onChange={(e) => setFolderFiles(e.target.files)}
                  required
                />
              )}
              {uploadKind === 'files' && (
                <input
                  type="file"
                  multiple
                  onChange={(e) => setSingleFiles(e.target.files)}
                  required
                />
              )}

              <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 13, marginTop: 4 }}>
                <input
                  type="checkbox"
                  checked={deployAfterUpload}
                  onChange={(e) => setDeployAfterUpload(e.target.checked)}
                />
                업로드 즉시 자동 빌드 및 배포
              </label>
            </div>
          ) : (
            <label className="field" style={{ marginTop: 6 }}>
              Git 주소 (HTTPS/SSH)
              <input
                value={gitUrl}
                onChange={(e) => {
                  setGitUrlEdited(true);
                  set('git_url', e.target.value);
                }}
                placeholder={gitExample}
                required={sourceMode === 'git'}
              />
            </label>
          )}
        </div>

        <div className="row">
          <label className="field" style={{ flex: 1 }}>
            브랜치
            <input value={form.branch} onChange={(e) => set('branch', e.target.value)} />
          </label>
          <label className="field" style={{ flex: 1 }}>
            기본 프로필
            <select
              value={form.default_profile}
              onChange={(e) => set('default_profile', e.target.value)}
            >
              <option value="release">release</option>
              <option value="development">development</option>
            </select>
          </label>
        </div>
        <label className="field">
          헬스체크 경로
          <input
            value={form.health_check_path}
            onChange={(e) => set('health_check_path', e.target.value)}
          />
        </label>
        {error && <p className="error">{error}</p>}
        <div className="row" style={{ justifyContent: 'flex-end' }}>
          <button type="button" className="secondary" onClick={onClose}>
            취소
          </button>
          <button type="submit" disabled={busy}>
            {busy ? (sourceMode === 'upload' ? '업로드 중...' : '생성 중...') : '생성'}
          </button>
        </div>
      </form>
    </Modal>
  );
}
