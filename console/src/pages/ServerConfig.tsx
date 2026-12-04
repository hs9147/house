import { useState } from 'react';
import Async from '../components/Async';
import Split from '../components/Split';
import Tabs from '../components/Tabs';
import DeployProgressModal from '../components/DeployProgressModal';
import Modal from '../components/Modal';
import AutoDeployMark from '../components/AutoDeployMark';
import StatusPill from '../components/StatusPill';
import TopologyDiagram from '../components/TopologyDiagram';
import { api, ApiError } from '../lib/api';
import { useApi } from '../lib/hooks';
import type { BuildProfile, RedirectRule } from '../lib/types';

export default function ServerConfig() {
  const state = useApi(() => api.serverConfig());
  const [rulesFor, setRulesFor] = useState<{ id: number; name: string } | null>(null);
  const [deployFor, setDeployFor] =
    useState<{ projectId: number; ids: number[]; name: string; profile: BuildProfile } | null>(null);
  const [busyKey, setBusyKey] = useState('');
  const [error, setError] = useState('');
  // 우측 현황에서 고른 경로. 동작은 좌측 한 자리에서만 한다 — 표에 버튼을 심어 두면
  // 열이 넓어져 정작 봐야 할 주소·상태가 밀린다(동작 열 하나가 280px이었다).
  const [picked, setPicked] = useState<string>('');

  // 배포는 큐(비블로킹)로 한 번만 요청하고, 받은 레코드 id를 진행 로그 모달에 넘겨
  // 폴링으로 진행 상황을 보여준다.
  // redeploy — 그 프로필에 진행 중인 배포가 있을 때(버튼이 「재배포」): 취소를 요청하고 멈추면 새로 배포한다.
  const startDeploy = async (projectId: number, name: string, profile: BuildProfile, redeploy = false) => {
    setBusyKey(`${projectId}-${profile}-deploy`);
    setError('');
    try {
      const result = await api.deployQueued(projectId, profile, undefined, redeploy);
      const records = Array.isArray(result) ? result : [result];
      setDeployFor({ projectId, ids: records.map((r) => r.id), name, profile });
    } catch (e) {
      const err = e as ApiError;
      // 409는 진행 중인 배포가 있을 때다(두 프로필은 동시에 떠 있을 수 있다) — 서버가 준
      // 메시지를 그대로 보여준다. 한 문구로 뭉치면 무엇을 해야 하는지 알 수 없다.
      setError(err.message || '이미 배포가 진행 중입니다. 잠시 후 다시 시도하세요.');
    } finally {
      setBusyKey('');
    }
  };

  const stopProject = async (projectId: number, profile: BuildProfile) => {
    setBusyKey(`${projectId}-${profile}-stop`);
    setError('');
    try {
      await api.stop(projectId, profile);
      state.reload();
    } catch (e) {
      setError((e as ApiError).message);
    } finally {
      setBusyKey('');
    }
  };

  const site = state.data?.sites.find((x) => `${x.project_id}-${x.profile}` === picked);

  // 좌: 동작(고른 경로에 대해 실제로 누르는 것) · 우: 현황(표 카드, 경로 목록 카드).
  // 표 안에 버튼을 심지 않는 이유는 폭이다 — 동작 열 하나가 280px을 먹어 주소와 상태가
  // 밀렸다. 동작을 한 자리에 모으면 "무엇에 대해 무엇을 하는지"도 한 번에 읽힌다.
  const actions = (
    <div className="panel">
      <h3 style={{ marginTop: 0 }}>동작</h3>
      {!site ? (
        <p className="mutedtext" style={{ fontSize: 12, margin: 0 }}>
          오른쪽 표에서 경로를 고르면 그 배포에 대한 동작이 여기 나옵니다.
        </p>
      ) : (
        <>
          <div style={{ fontSize: 14, fontWeight: 600 }}>{site.project_name}</div>
          <div className="mutedtext mono" style={{ fontSize: 12, marginBottom: 8 }}>
            {site.profile} · {site.path_prefix || '/'}
            <br />
            {site.internal_port
              ? `→ ${site.internal_host ?? '127.0.0.1'}:${site.internal_port}`
              : '→ 떠 있지 않음(포트 없음)'}
          </div>
          <div className="row" style={{ gap: 8, flexWrap: 'wrap' }}>
            <button className="small"
                    disabled={busyKey === `${site.project_id}-${site.profile}-deploy`}
                    title={site.deploying ? '진행 중인 배포를 취소하고, 멈추면 처음부터 다시 배포합니다' : undefined}
                    onClick={() => startDeploy(site.project_id, site.project_name, site.profile, !!site.deploying)}>
              {site.deploying ? '재배포' : '배포'}
            </button>
            <button className="small danger"
                    disabled={busyKey === `${site.project_id}-${site.profile}-stop`}
                    onClick={() => stopProject(site.project_id, site.profile)}>
              중지
            </button>
            <button className="small secondary"
                    onClick={() => setRulesFor({ id: site.project_id,
                                                 name: site.project_name })}>
              리다이렉트 규칙 ({site.redirect_count})
            </button>
          </div>
          {site.in_proxy === false && (
            <p className="mutedtext" style={{ fontSize: 12, marginTop: 8 }}>
              프록시 설정(web.config)에 이 경로가 없습니다 — 배포하면 함께 구성됩니다.
            </p>
          )}
        </>
      )}
      {error && <p className="error" style={{ fontSize: 12 }}>{error}</p>}
    </div>
  );

  const status = (
    <div className="panel">
      <div className="row" style={{ marginBottom: 10 }}>
        <h2 style={{ margin: 0 }}>서버구성</h2>
        <div className="spacer" />
        {state.data && (
          <>
            <span className="status info" title="실행 런타임">
              runtime: {state.data.runtime_backend}
            </span>
            <span className="status info" title="리버스프록시">
              proxy: {state.data.proxy_backend}
            </span>
          </>
        )}
      </div>
      <p className="mutedtext" style={{ fontSize: 12 }}>
        프로젝트별 라우팅(URL)·실행 상태·리다이렉트 규칙 수를 한눈에 봅니다. 배포는
        기본적으로 서브패스로 구성됩니다 — release는 <code>/apps/조직/프로젝트/</code>, development는
        <code>/dev/조직/프로젝트/</code>(접두사는 PAAS_RELEASE_PATH_PREFIX·PAAS_DEV_PATH_PREFIX), 조직이 없는 프로젝트는
        조직 자리가 <code>_</code>입니다.
        커스텀 도메인을 지정한 release 배포만 예외로 그 도메인 루트를 그대로 씁니다.
        리다이렉트/재작성 규칙은 프로젝트당 하나로 관리되며 다음 배포·롤백부터
        반영됩니다. 복합(백엔드+프론트엔드) 프로젝트는 같은 경로 아래 <code>api/*</code>
        (백엔드)·나머지(프론트엔드)로 자동 라우팅됩니다 — 아래 다이어그램에서
        컴포넌트별 상태를 볼 수 있습니다.
      </p>
      <Async state={state} empty="등록된 프로젝트가 없습니다.">
        {(cfg) => {
          // 같은 호스트 포트가 두 유닛에 보이면 한쪽 주소는 틀린 것이다 — 대장(services/ports)이 원천이라
          // 정상이면 생기지 않는다. 생기면 칸에 ⚠로 보이고 위에 알린다.
          const owners = new Map<number, string[]>();
          cfg.sites.forEach((x) => {
            const units = x.components?.length
              ? x.components.map((u) => [u.internal_port, `${x.project_name}·${x.profile}·${u.name}`] as const)
              : [[x.internal_port, `${x.project_name}·${x.profile}`] as const];
            units.forEach(([port, who]) => { if (port) owners.set(port, [...(owners.get(port) ?? []), who]); });
          });
          const clash = [...owners.entries()].filter(([, who]) => who.length > 1);
          const clashed = (port: number | null | undefined) => !!port && (owners.get(port)?.length ?? 0) > 1;
          // 서버가 내부 호스트를 localhost로 표기한다(app/api/server.py — 127.0.0.1과 같은 루프백).
          const url = (port: number) => `http://localhost:${port}`;
          return (
          <>
          {clash.length > 0 && (
            <p className="error" style={{ fontSize: 12 }}>
              ⚠ 같은 내부 주소를 둘 이상의 유닛이 가리킵니다 — {clash.map(([port, who]) => `:${port}(${who.join(', ')})`).join(' / ')}
            </p>
          )}
          <table>
            <thead>
              <tr>
                <th>프로젝트</th>
                <th>프로필</th>
                <th>내부 URL</th>
                <th>상태</th>
                <th>자동배포</th>
                <th>리다이렉트</th>
              </tr>
            </thead>
            <tbody>
              {cfg.sites.map((s) => {
                return (
                  <tr key={`${s.project_id}-${s.profile}`}
                      onClick={() => setPicked(`${s.project_id}-${s.profile}`)}
                      style={{
                        cursor: 'pointer',
                        background: picked === `${s.project_id}-${s.profile}`
                          ? 'color-mix(in srgb, var(--sky) 10%, transparent)' : undefined,
                      }}>
                    <td>{s.project_name}</td>
                    <td><StatusPill value={s.profile} /></td>
                    {/* 공개 주소가 아니라 프록시가 실제로 전달하는 곳을 보여준다 —
                        라우팅이 어디로 꽂혀 있는지 확인하는 화면이다. 떠 있지 않으면
                        할당된 포트가 없다. */}
                    <td className="mono">
                      {/* 복합 프로젝트는 유닛마다 주소가 따로다 — 유닛별로 나열한다. */}
                      {s.components?.length
                        ? s.components.map((u) => (
                          <div key={u.name}>
                            {u.name} → {u.internal_port ? url(u.internal_port) : '-'}{clashed(u.internal_port) && ' ⚠'}
                          </div>
                        ))
                        : s.internal_port ? <>{url(s.internal_port)}{clashed(s.internal_port) && ' ⚠'}</> : '-'}
                    </td>
                    <td><StatusPill value={s.status} /></td>
                    <td><AutoDeployMark enabled={s.auto_deploy} /></td>
                    <td>{s.redirect_count}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          </>
          );
        }}
      </Async>
    </div>
  );

  // 경로 목록 — 그림(어떤 경로가 어디로 가나)과 진단용 목록 둘(nssm 서비스·프록시에만 있는 라우트)을
  // 한 카드의 탭으로. 이상 징후(슬롯 중복·잔여 서비스·미등록 라우트)가 있으면 탭 이름에 ⚠로 보인다 —
  // 탭 뒤에 숨어도 볼 것이 있다는 것은 알 수 있게.
  const svc = state.data?.windows_services ?? [];
  const loose = state.data?.unregistered ?? [];
  const svcWarn = svc.some((w) => w.duplicate_slot || w.project_name === null);
  const routes = (
    <div className="panel">
      <h3 style={{ marginTop: 0 }}>경로 목록</h3>
      <Tabs tabs={[
        { key: 'routes', label: '경로 목록', content: (
          state.data ? <TopologyDiagram cfg={state.data} /> : null
        ) },
        { key: 'services', label: `등록 서비스 (${svc.length})${svcWarn ? ' ⚠' : ''}`, content: (
          <>
          <p className="mutedtext" style={{ fontSize: 12, marginTop: 0 }}>
            nssm에 실제로 등록돼 있는 서비스입니다. 배포마다 -a / -b 슬롯을 번갈아 쓰므로 프로젝트·프로필당
            하나만 있는 것이 정상입니다.
          </p>
          {svc.length === 0 ? <p className="mutedtext" style={{ fontSize: 12 }}>등록된 서비스가 없습니다.</p> : (
          <table>
            <thead>
              <tr>
                <th>서비스</th>
                <th>상태</th>
                <th>프로젝트</th>
                <th>프로필</th>
                <th>비고</th>
              </tr>
            </thead>
            <tbody>
              {svc.map((w) => (
                <tr key={w.name}>
                  <td className="mono">{w.name}</td>
                  <td><StatusPill value={w.state} /></td>
                  <td>{w.project_name ?? '-'}</td>
                  <td>{w.profile ? <StatusPill value={w.profile} /> : '-'}</td>
                  <td className="mutedtext" style={{ fontSize: 12 }}>
                    {w.duplicate_slot
                      ? '슬롯 중복 — 다음 배포가 자동으로 정리합니다'
                      : w.project_name === null
                        ? '등록된 프로젝트 없음 — 삭제된 프로젝트의 잔여 서비스'
                        : ''}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          )}
          </>
        ) },
        { key: 'unregistered', label: `미등록 라우트 (${loose.length})${loose.length ? ' ⚠' : ''}`, content: (
          <>
          <p className="mutedtext" style={{ fontSize: 12, marginTop: 0 }}>
            프록시 설정(web.config)에는 있으나 프로젝트로 등록되지 않은 항목입니다 — 이름과 rewrite 대상
            주소만 표시합니다.
          </p>
          {loose.length === 0 ? <p className="mutedtext" style={{ fontSize: 12 }}>미등록 라우트가 없습니다.</p> : (
          <table>
            <thead>
              <tr>
                <th>이름</th>
                <th>rewrite 주소</th>
              </tr>
            </thead>
            <tbody>
              {loose.map((u) => (
                <tr key={u.name}>
                  <td className="mono">{u.name}</td>
                  <td className="mono">
                    {u.rewrite_targets.length > 0 ? u.rewrite_targets.join(', ') : '-'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          )}
          </>
        ) },
      ]} />
    </div>
  );

  return (
    <>
      <Split leftLabel="동작" left={actions} right={<>{status}{routes}</>} leftWidth={360} />
          {rulesFor && (
            <RedirectRulesModal
              projectId={rulesFor.id}
              projectName={rulesFor.name}
              onClose={() => setRulesFor(null)}
              onChanged={() => state.reload()}
            />
          )}
          {deployFor && (
            <DeployProgressModal
              projectId={deployFor.projectId}
              projectName={deployFor.name}
              profile={deployFor.profile}
              deploymentIds={deployFor.ids}
              onClose={() => {
                setDeployFor(null);
                state.reload();
              }}
            />
          )}
    </>
  );
}

function RedirectRulesModal({
  projectId,
  projectName,
  onClose,
  onChanged,
}: {
  projectId: number;
  projectName: string;
  onClose: () => void;
  onChanged: () => void;
}) {
  const rules = useApi(() => api.listRedirects(projectId), [projectId]);
  const [fromPath, setFromPath] = useState('');
  const [toPath, setToPath] = useState('');
  const [kind, setKind] = useState<'redirect' | 'rewrite'>('redirect');
  const [statusCode, setStatusCode] = useState(302);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  const add = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError('');
    try {
      await api.createRedirect(projectId, fromPath.trim(), toPath.trim(), kind, statusCode);
      setFromPath('');
      setToPath('');
      rules.reload();
      onChanged();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const remove = async (id: number) => {
    setBusy(true);
    try {
      await api.deleteRedirect(id);
      rules.reload();
      onChanged();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal title={`${projectName} — 리다이렉트/재작성 규칙`} onClose={onClose}>
      <Async state={rules} empty="등록된 규칙이 없습니다.">
        {(list: RedirectRule[]) => (
          <table style={{ marginBottom: 14 }}>
            <thead>
              <tr>
                <th>From</th>
                <th>To</th>
                <th>종류</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {list.map((r) => (
                <tr key={r.id}>
                  <td className="mono">{r.from_path}</td>
                  <td className="mono">{r.to_path}</td>
                  <td>
                    <StatusPill value={r.kind} />
                    {r.kind === 'redirect' && (
                      <span className="mutedtext" style={{ marginLeft: 6, fontSize: 11 }}>
                        {r.status_code}
                      </span>
                    )}
                  </td>
                  <td>
                    <button className="small danger" disabled={busy} onClick={() => remove(r.id)}>
                      삭제
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Async>
      <form onSubmit={add} style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <div className="row">
          <label className="field" style={{ flex: 1 }}>
            From 경로
            <input
              className="mono"
              value={fromPath}
              onChange={(e) => setFromPath(e.target.value)}
              placeholder="/old"
              required
            />
          </label>
          <label className="field" style={{ flex: 1 }}>
            To 경로
            <input
              className="mono"
              value={toPath}
              onChange={(e) => setToPath(e.target.value)}
              placeholder="/new"
              required
            />
          </label>
        </div>
        <div className="row">
          <label className="field">
            종류
            <select value={kind} onChange={(e) => setKind(e.target.value as 'redirect' | 'rewrite')}>
              <option value="redirect">redirect (브라우저 리다이렉트)</option>
              <option value="rewrite">rewrite (내부 재작성)</option>
            </select>
          </label>
          {kind === 'redirect' && (
            <label className="field">
              상태 코드
              <select value={statusCode} onChange={(e) => setStatusCode(Number(e.target.value))}>
                <option value={301}>301 Permanent</option>
                <option value={302}>302 Found</option>
                <option value={307}>307 Temporary</option>
              </select>
            </label>
          )}
        </div>
        {error && <p className="error">{error}</p>}
        <div className="row" style={{ justifyContent: 'flex-end' }}>
          <button type="button" className="secondary" onClick={onClose}>
            닫기
          </button>
          <button type="submit" disabled={busy}>
            {busy ? '추가 중...' : '규칙 추가'}
          </button>
        </div>
      </form>
    </Modal>
  );
}
