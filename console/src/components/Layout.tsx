import { useEffect, useState } from 'react';
import { NavLink, Outlet, useNavigate } from 'react-router-dom';
import { api } from '../lib/api';
import { getEmail, isAdmin, logout } from '../lib/auth';
import { currentTheme, setTheme, storedTheme, THEME_EVENT, type Theme } from '../lib/theme';
import { useApi } from '../lib/hooks';
import AgentRelay from './AgentRelay';
import AwsEntitlementModal from './AwsEntitlementModal';
import McpAccessModal from './McpAccessModal';
import SsoLoginNotice from './SsoLoginNotice';
import TaskTray from './TaskTray';

export default function Layout() {
  const navigate = useNavigate();
  const admin = isAdmin();
  const email = getEmail();
  // 토큰은 사람에게 속한다 — 과제와 무관하게 여기서 발급한다.
  const [mcpOpen, setMcpOpen] = useState(false);
  const [awsOpen, setAwsOpen] = useState(false);
  // 테마를 바꾸면 이 컴포넌트가 다시 그려지며 화면(차트 포함)도 새 색으로 그려진다
  const [theme, setThemeState] = useState<Theme>(currentTheme());
  // 토글뿐 아니라 OS 설정이 바뀌어 테마가 바뀐 때도(고른 값이 없을 때) 아이콘·화면을 맞춘다
  useEffect(() => {
    const sync = () => setThemeState(currentTheme());
    window.addEventListener(THEME_EVENT, sync);
    return () => window.removeEventListener(THEME_EVENT, sync);
  }, []);
  const toggleTheme = () => setTheme(theme === 'light' ? 'dark' : 'light');
  const following = storedTheme() === null;   // 브라우저 설정을 따르는 중인가(표시용)



  // 설치 빌드옵션(기능 모듈·호스트 OS)에 맞춰 메뉴를 구성한다
  const health = useApi(() => api.health());
  const me = useApi(() => api.me());
  const features = health.data?.features ?? [];
  const has = (f: string) => features.includes(f);
  const systemName = health.data?.platform_name || (import.meta as any).env?.VITE_SYSTEM_NAME || 'house';

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="sidebar-title">
          <h1 style={{ marginBottom: 0 }}>{systemName} 콘솔</h1>
          {/* 아이콘은 지금 상태 — 라이트 ☀ · 다크 ☾. 누르면 반대로 */}
          <button className="secondary small theme-toggle" onClick={toggleTheme}
            title={`${theme === 'light' ? '라이트' : '다크'} 모드${following ? '(브라우저 설정)' : ''} — 누르면 ${theme === 'light' ? '다크' : '라이트'} 모드로`}
            aria-label={`${theme === 'light' ? '라이트' : '다크'} 모드 — 누르면 ${theme === 'light' ? '다크' : '라이트'} 모드로`}
            aria-pressed={theme === 'light'}>
            {theme === 'light' ? '☀' : '☾'}
          </button>
        </div>

        {/* 🏢 소속 조직 다수 뱃지 표시 */}
        <div style={{ padding: '0 0 12px 0', borderBottom: '1px solid color-mix(in srgb, var(--ink) 10%, transparent)', marginBottom: 12 }}>
          <div style={{ fontSize: 11, color: 'var(--gray)', marginBottom: 4 }}>소속 조직</div>
          <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
            {me.data?.organizations && me.data.organizations.length > 0 ? (
              me.data.organizations.map((o) => (
                <span
                  key={o.id}
                  style={{
                    fontSize: 11,
                    padding: '2px 8px',
                    borderRadius: 12,
                    background: 'color-mix(in srgb, var(--sky) 15%, transparent)',
                    color: 'var(--sky)',
                    border: '1px solid color-mix(in srgb, var(--sky) 30%, transparent)',
                    fontWeight: 600,
                  }}
                >
                  🏢 {o.name}
                </span>
              ))
            ) : (
              <span style={{ fontSize: 12, fontWeight: 600, color: 'var(--sky)' }}>
                🏢 {me.data?.organization_name || '기본 조직'}
              </span>
            )}
          </div>
        </div>

        <nav>
          {admin && <NavLink to="/">대시보드</NavLink>}
          {admin && <NavLink to="/smartwork">스마트워크</NavLink>}
          {admin && <NavLink to="/accounts">계정 관리</NavLink>}
          {admin && <NavLink to="/orgs">조직 관리</NavLink>}
          {admin && <NavLink to="/workflows">워크플로 관리</NavLink>}
          {has('workspace') && <NavLink to="/planning">에이전트 기획</NavLink>}
          <NavLink to="/projects">프로젝트 관리</NavLink>
          {admin && has('workspace') && <NavLink to="/providers">LLM 관리</NavLink>}
          {admin && <NavLink to="/modules">도구 관리</NavLink>}
          {admin && <NavLink to="/sources">데이터 수집</NavLink>}
          {admin && <NavLink to="/storage">저장소 관리</NavLink>}
          {admin && <NavLink to="/ontology">온톨로지 관리</NavLink>}
          {admin && has('deploy') && <NavLink to="/server-config">서버구성</NavLink>}
          {admin && <NavLink to="/powershell">서버연결</NavLink>}
          {admin && <NavLink to="/audit">작업 로그</NavLink>}
        </nav>
        <div className="sidebar-footer">
          {health.data && (
            <span className="status dim" title={`tier=${health.data.tier}`}>
              {health.data.host_os}
            </span>
          )}
          <span className="mutedtext" style={{ fontSize: 12, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={email || (admin ? 'admin' : 'member')}>
            {email || (admin ? 'admin' : 'member')}
          </span>
          <button className="secondary small" title="AI 도구(Claude Code·Desktop, Codex, VS Code…)에 플랫폼 MCP를 등록합니다"
            onClick={() => setMcpOpen(true)}>
            MCP 연결설정
          </button>
          <button className="secondary small" title="내 AWS SSO로 LLM(Bedrock) 권한 세트를 받았는지 확인합니다 — 호출 방식은 바뀌지 않습니다"
            onClick={() => setAwsOpen(true)}>
            AWS 자격 확인
          </button>
          <button
            className="secondary small"
            onClick={() => {
              logout();
              navigate('/login');
            }}
          >
            로그아웃
          </button>
        </div>
      </aside>
      <main>
        {/* DB 스키마가 코드보다 뒤처지면 그 테이블을 읽는 화면이 전부 500이 된다. 기동
            로그에만 적었더니 로그를 보지 않는 사람은 "Internal Server Error"만 봤다 —
            같은 일을 세 번 겪었으니(projects.structure · chat_sessions.merged_at ·
            build_tasks.number) 어느 화면에 있든 보이게 띄운다. 막지는 않는다:
            나머지 화면은 동작하고, 복구도 이 콘솔(터미널)로 해야 한다. */}
        {health.data?.schema_revision?.behind && (health.data?.schema_missing?.length ?? 0) === 0 && (
          <div className="panel" style={{ borderColor: 'var(--amber)', marginBottom: 12 }}>
            <strong style={{ color: 'var(--amber)' }}>
              ⚠️ DB 마이그레이션이 덜 돌았습니다 — DB는 <span className="mono">{health.data.schema_revision.db.join(', ') || '(없음)'}</span>,
              코드는 <span className="mono">{health.data.schema_revision.code.join(', ')}</span>
            </strong>
            <div className="mutedtext" style={{ fontSize: 12, marginTop: 4 }}>
              화면은 동작하지만 자료를 옮기는 단계가 건너뛰어졌을 수 있습니다. 복구:{' '}
              <span className="mono">{health.data.schema_recovery}</span>
            </div>
          </div>
        )}
        {(health.data?.schema_missing?.length ?? 0) > 0 && (
          <div className="panel" style={{ borderColor: 'var(--amber)', marginBottom: 12 }}>
            <strong style={{ color: 'var(--amber)' }}>
              ⚠️ DB 스키마가 코드보다 뒤처졌습니다 — 아래 컬럼이 없어 해당 화면이 500으로
              실패합니다
            </strong>
            <ul style={{ margin: '6px 0', fontSize: 12 }}>
              {health.data?.schema_missing?.map((c) => (
                <li key={c} className="mono">{c}</li>
              ))}
            </ul>
            <div className="mutedtext" style={{ fontSize: 12 }}>
              복구: <span className="mono">{health.data?.schema_recovery}</span>
            </div>
          </div>
        )}
        <SsoLoginNotice />
        <Outlet />
      </main>
      <TaskTray />
      <AgentRelay />
      {mcpOpen && <McpAccessModal onClose={() => setMcpOpen(false)} />}
      {awsOpen && <AwsEntitlementModal onClose={() => setAwsOpen(false)} />}
    </div>
  );
}
