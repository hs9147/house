import { useState } from 'react';
import { api } from '../lib/api';
import { useApi } from '../lib/hooks';
import Async from './Async';
import { ENTITLEMENT_CLASS, ENTITLEMENT_LABEL } from './AwsEntitlementModal';

/**
 * 사람·부서별 AWS(Bedrock) 자격 현황(관리자) — 사용자별 서명(docs/llm-per-user-sso.md P2)을 어느 부서부터 켤지 정하는 근거.
 * 확인하지 않은 사람은 「미확인」. AWS 쪽 사용자 이름이 플랫폼 계정과 다르면 표시한다(다른 사람의 AWS로 확인했을 수 있다).
 */
export default function AwsEntitlementOverview() {
  const state = useApi(() => api.awsEntitlements());
  const [filter, setFilter] = useState<'all' | 'unchecked' | 'not_entitled'>('all');

  return (
    <div className="panel">
      <h2>AWS 자격 확인 현황</h2>
      <p className="mutedtext" style={{ fontSize: 12, marginTop: 0 }}>
        각자 화면 위쪽 「AWS 자격 확인」에서 자기 SSO로 확인합니다. LLM 호출은 지금처럼 공용 자격증명으로 나가며, 이 결과는
        사용자별 자격증명으로 옮기기 전에 누가 자격이 있는지 보는 것입니다.
      </p>
      <Async state={state}>
        {(o) => o.profiles.length === 0 ? (
          <p className="mutedtext" style={{ fontSize: 12 }}>SSO 프로필을 쓰는 Bedrock 프로바이더가 없습니다.</p>
        ) : (
          <>
            <table style={{ fontSize: 12, marginBottom: 8 }}>
              <thead><tr><th>프로필</th><th>자격 있음</th><th>자격 없음</th><th>확인 실패</th><th>미확인</th></tr></thead>
              <tbody>
                {o.profiles.map((p) => (
                  <tr key={p}>
                    <td className="mono">{p}</td>
                    <td>{o.counts[p].entitled}</td>
                    <td>{o.counts[p].not_entitled}</td>
                    <td>{o.counts[p].error}</td>
                    <td>{o.counts[p].unchecked}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <div className="row" style={{ gap: 8, marginBottom: 6, fontSize: 12 }}>
              <label><input type="radio" checked={filter === 'all'} onChange={() => setFilter('all')} /> 전체</label>
              <label><input type="radio" checked={filter === 'unchecked'} onChange={() => setFilter('unchecked')} /> 미확인</label>
              <label><input type="radio" checked={filter === 'not_entitled'} onChange={() => setFilter('not_entitled')} /> 자격 없음</label>
              <button className="secondary small" onClick={() => state.reload()}>새로고침</button>
            </div>
            <table style={{ fontSize: 12 }}>
              <thead>
                <tr><th>사용자</th><th>부서</th>{o.profiles.map((p) => <th key={p} className="mono">{p}</th>)}<th /></tr>
              </thead>
              <tbody>
                {o.users
                  .filter((u) => filter === 'all'
                    || (filter === 'unchecked' && o.profiles.some((p) => !u.status[p]))
                    || (filter === 'not_entitled' && o.profiles.some((p) => u.status[p]?.status === 'not_entitled')))
                  .map((u) => (
                    <tr key={u.email}>
                      <td>{u.name ? `${u.name} · ` : ''}<span className="mono">{u.email}</span></td>
                      <td>{u.org || '-'}</td>
                      {o.profiles.map((p) => {
                        const s = u.status[p];
                        return (
                          <td key={p} title={s ? `${s.detail || ''} ${s.checked_at ? new Date(s.checked_at).toLocaleString() : ''}`.trim() : ''}>
                            {s ? <span className={`status ${ENTITLEMENT_CLASS[s.status] ?? ''}`}>{ENTITLEMENT_LABEL[s.status] ?? s.status}</span>
                              : <span className="mutedtext">미확인</span>}
                          </td>
                        );
                      })}
                      <td>
                        {u.mismatch && (
                          <span className="status warn" title="AWS 쪽 사용자 이름이 이 계정과 다릅니다 — 다른 사람의 AWS로 확인했을 수 있습니다">
                            AWS 계정 다름
                          </span>
                        )}
                      </td>
                    </tr>
                  ))}
              </tbody>
            </table>
          </>
        )}
      </Async>
    </div>
  );
}
