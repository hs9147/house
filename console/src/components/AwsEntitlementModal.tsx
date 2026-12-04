import { useEffect, useRef, useState } from 'react';
import { api, type AwsEntitlementResult, type AwsEntitlementStart } from '../lib/api';
import { useApi } from '../lib/hooks';
import Async from './Async';
import Modal from './Modal';

export const ENTITLEMENT_LABEL: Record<string, string> = {
  entitled: '자격 있음', not_entitled: '자격 없음', error: '확인 실패',
};
export const ENTITLEMENT_CLASS: Record<string, string> = { entitled: 'ok', not_entitled: 'bad', error: 'warn' };

/**
 * 내 AWS(Bedrock) 자격 확인 — 내 SSO로 로그인해 「이 프로필의 권한 세트를 받았는가」만 본다(app/services/awsentitle.py).
 *
 * LLM 호출은 지금처럼 공용 자격증명으로 나간다 — 이 확인은 사용자별 서명으로 옮기기 전에 누가 자격이 있는지 알려는 것이다
 * (docs/llm-per-user-sso.md P0). 로그인 토큰은 서버에 남지 않는다(확인 뒤 바로 폐기).
 */
export default function AwsEntitlementModal({ onClose }: { onClose: () => void }) {
  const mine = useApi(() => api.myAwsEntitlement());
  const [login, setLogin] = useState<AwsEntitlementStart | null>(null);
  const [state, setState] = useState<'' | 'pending' | 'done' | 'expired' | 'denied' | 'error'>('');
  const [results, setResults] = useState<AwsEntitlementResult[] | null>(null);
  const [error, setError] = useState('');
  const timer = useRef<number | undefined>(undefined);

  useEffect(() => () => window.clearTimeout(timer.current), []);

  const poll = (interval: number) => {
    timer.current = window.setTimeout(async () => {
      try {
        const out = await api.pollAwsEntitlement();
        if (out.state === 'pending') {
          poll(interval);
          return;
        }
        if (out.state === 'done') {
          setResults(out.results);
          setState('done');
          mine.reload();
        } else if (out.state === 'error') {
          setError(out.detail);
          setState('error');
        } else {
          setState(out.state === 'none' ? 'expired' : out.state);
        }
      } catch (e) {
        setError((e as Error).message);
        setState('error');
      }
    }, Math.max(interval, 3) * 1000);
  };

  const begin = async () => {
    setError('');
    setResults(null);
    // 창은 클릭 안에서 먼저 연다 — 응답을 기다린 뒤에 열면 팝업 차단에 걸린다
    const win = window.open('about:blank', '_blank');
    try {
      const started = await api.startAwsEntitlement();
      setLogin(started);
      setState('pending');
      if (win) win.location.href = started.verification_url;
      poll(started.interval);
    } catch (e) {
      win?.close();
      setError((e as Error).message);
    }
  };

  return (
    <Modal title="AWS 자격 확인 — 내 Bedrock 권한" onClose={onClose}>
      <p style={{ fontSize: 13, marginTop: 0 }}>
        내 AWS SSO 계정으로 로그인해, LLM(Bedrock) 프로필의 <b>권한 세트를 받았는지</b>만 확인합니다. LLM 호출 방식은 바뀌지
        않습니다. 로그인 토큰은 서버에 남지 않고 확인 뒤 바로 폐기되며, 결과만 남습니다.
      </p>
      <Async state={mine}>
        {(m) => (
          <>
            {m.profiles.length === 0 ? (
              <p className="mutedtext" style={{ fontSize: 12 }}>확인할 AWS(Bedrock) 프로필이 아직 없습니다.</p>
            ) : (
              <p className="mutedtext" style={{ fontSize: 12 }}>
                확인할 프로필: {m.profiles.map((p) => <span key={p} className="mono" style={{ marginRight: 6 }}>{p}</span>)}
              </p>
            )}
            <ResultTable rows={results ?? m.results} />
          </>
        )}
      </Async>

      {state === 'pending' && login && (
        <div className="panel" style={{ borderColor: 'var(--amber)' }}>
          <b>새 탭에서 AWS에 로그인한 뒤 「허용」을 눌러 주세요.</b>
          <div className="mutedtext" style={{ fontSize: 12, margin: '6px 0' }}>
            코드 <span className="mono">{login.user_code}</span> · 승인하면 이 창이 알아서 확인합니다
            ({Math.round(login.expires_in / 60)}분 안에).
          </div>
          <a href={login.verification_url} target="_blank" rel="noopener noreferrer">탭이 열리지 않았으면 여기를 누르세요</a>
        </div>
      )}
      {state === 'done' && <p className="status ok">확인했습니다.</p>}
      {state === 'expired' && <p className="error">승인 시간이 지났습니다 — 다시 확인해 주세요.</p>}
      {state === 'denied' && <p className="error">승인을 거부했습니다.</p>}
      {error && <p className="error">{error}</p>}

      <div className="row" style={{ marginTop: 10, gap: 8 }}>
        <button disabled={state === 'pending'} onClick={() => void begin()}>
          {state === 'pending' ? '승인 기다리는 중...' : 'AWS로 확인하기'}
        </button>
        <button className="secondary" onClick={onClose}>닫기</button>
      </div>
    </Modal>
  );
}

function ResultTable({ rows }: { rows: AwsEntitlementResult[] }) {
  if (rows.length === 0) return <p className="mutedtext" style={{ fontSize: 12 }}>아직 확인한 적이 없습니다.</p>;
  return (
    <table style={{ fontSize: 12 }}>
      <thead><tr><th>프로필</th><th>계정 · 역할</th><th>결과</th><th>AWS 사용자</th><th>확인</th></tr></thead>
      <tbody>
        {rows.map((r) => (
          <tr key={r.profile}>
            <td className="mono">{r.profile}</td>
            <td className="mono">{r.account_id} · {r.role_name}</td>
            <td>
              <span className={`status ${ENTITLEMENT_CLASS[r.status] ?? ''}`}>{ENTITLEMENT_LABEL[r.status] ?? r.status}</span>
              {r.detail && <div className="mutedtext" style={{ fontSize: 11 }}>{r.detail}</div>}
            </td>
            <td>{r.aws_user || '-'}</td>
            <td>{r.checked_at ? new Date(r.checked_at).toLocaleString() : '-'}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
