# LLM(Bedrock) 호출을 사용자 본인의 SSO 자격증명으로 — 계획

> 상태(2026-12-04): **P0·P1 구현**, P2 이후는 계획. 서명은 아직 공용(승인자) 그대로다.
> - P0 자격 확인 — `services/awsentitle.py`, 콘솔 상단 「AWS 자격 확인」, LLM 관리의 「AWS 자격 확인 현황」(14203a9)
> - P1 호출 기록 — `llm_calls.actor`, Bedrock `requestMetadata`, 작업 로그의 「사용자별」(7298a5c)
>
> AWS 쪽 역할·신뢰 정책 변경은 할 수 없다는 전제다. 모든 사용자의 자격 여부를 확인하기 전에는 P2를 켜지 않는다.

## 1. 지금 — 승인자 한 사람의 자격증명을 모두가 쓴다

| | 지금 동작 (코드) |
|---|---|
| 서명 | `services/bedrock.converse(profile=…)` → `_frozen(profile)` → SigV4. 프로필은 프로바이더의 `aws_profile`, 자격증명은 **서버 서비스 계정 홈**의 `~/.aws`(SSO 토큰 캐시 `~/.aws/sso/cache`) |
| 만료 | `aws sso login --use-device-code`를 서버에서 띄우고(`start_sso_login`), 만료를 만난 사람(콘솔·앱·MCP — `SsoWatchMiddleware`, `gateway_sso_response`)에게 승인 주소를 보낸다 |
| 승인 뒤 | 승인한 사람의 SSO 세션이 서버 토큰이 된다 → Identity Center 세션이 끝날 때까지 **모든 사용자의 호출이 그 사람 이름으로** 서명된다 |
| 플랫폼의 거르기 | 로그인·승인된 계정(`UserAccount.is_approved`), 부서 전용 프로바이더(`organization_id`). **사람별 AWS 자격은 보지 않는다** |
| 기록 | `llm_calls`에 경로·기능·모델·토큰 — **요청자 열이 없다** |

문제:
1. **권한 우회** — Identity Center에서 Bedrock 권한 세트를 받지 않은 사람도 플랫폼을 거치면 쓴다. AWS는 승인자 세션만 본다.
2. **책임 전가** — CloudTrail(`Converse`는 관리 이벤트로 기본 기록)의 `userIdentity`가 전부 승인자다.
3. **비용 배분 불가** — AWS 쪽에서 사람별로 나눌 수 없다.

AWS 역할 설정(호출 전용 역할 + `sts:SetSourceIdentity`)이 되면 공용 자격증명으로도 호출별 사용자를 CloudTrail에 남길 수
있지만, 그 길은 막혀 있다. **AWS 설정 없이** 사람별로 남기고 거르는 길은 호출을 그 사람 본인의 SSO로 서명하는 것뿐이다.

## 2. 목표

- 사람이 낸 호출(콘솔·개인 MCP 토큰)은 **그 사람의 SSO 세션**으로 서명한다 → CloudTrail `userIdentity`가
  `assumed-role/AWSReservedSSO_<권한 세트>_…/<본인>`이 된다.
- 권한 세트가 없는 사람은 **AWS가 거부한다**(`GetRoleCredentials` → Forbidden). 플랫폼은 공용 자격증명으로 대신 부르지 않는다.
- 사람이 없는 호출(앱 게이트웨이·웹훅·작업 큐)의 처리는 정책으로 정한다(§5).

## 3. 설계

### 3.1 사용자별 SSO 세션 받기 — CLI 대신 SSO OIDC API를 직접

`aws sso login`은 **실행한 OS 계정의 홈**(`~/.aws/sso/cache`)에 토큰을 쓴다 — 서비스 계정 하나로 도는 서버에서는 사람별로
나눌 수 없다. 그래서 botocore 클라이언트로 같은 흐름을 직접 밟고, 토큰은 DB에 사람별로 둔다.

1. `sso-oidc:RegisterClient`(플랫폼 하나, `scopes=["sso:account:access"]`) — 결과(client id/secret, 만료 90일)를 서버에 캐시
2. `sso-oidc:StartDeviceAuthorization`(startUrl = 프로필의 `sso_start_url`/`sso_session`, Identity Center 리전)
   → `verificationUriComplete`를 **그 사람의 화면에** 띄운다(지금의 `SsoLoginNotice`를 사람별로)
3. 폴링 `sso-oidc:CreateToken(grant_type=device_code)` → access token(약 1시간) + refresh token
4. 이후 `CreateToken(grant_type=refresh_token)`으로 갱신 — 끊기는 때는 Identity Center 세션 시간이 끝날 때

표(새 마이그레이션): `user_aws_sessions(email, sso_key, access_token_enc, refresh_token_enc, access_expires_at,
created_at, last_used_at)` — 토큰은 `security.encrypt_value`(Fernet)로 암호화, 원문은 남기지 않는다.

### 3.2 호출마다 서명

- `bedrock.converse(profile=…, principal=…)` — `_frozen(profile)` 자리에 `_frozen_for(principal, profile)`:
  `sso:GetRoleCredentials(accountId=프로필의 sso_account_id, roleName=sso_role_name, accessToken=본인 것)` →
  STS 임시 자격증명을 **사람별로 메모리에 캐시**(만료 5분 전까지)
- 주체는 요청에서 온다 — 콘솔 세션·개인 MCP 토큰의 이메일(`ApiKey.name`). `chat_completion`까지 넘기는 길이 필요하다
  (지금은 `db`만 넘긴다 — 컨텍스트 변수로 요청 주체를 두는 편이 호출부 30여 곳을 고치지 않는다)
- 실패 구분:
  - 세션 없음·만료 → 그 사람에게 본인 로그인을 띄운다(서버 로그인이 아니다)
  - `GetRoleCredentials` Forbidden → 「이 계정에는 Bedrock 권한(권한 세트 X)이 없습니다」 — **공용으로 넘기지 않는다**

### 3.3 프로바이더 단위로 켠다

`LlmProvider`에 `credential_mode: shared | per_user`(기본 `shared`). 켜기 전까지는 지금과 똑같이 돈다 — 부서·프로바이더별로
옮겨 갈 수 있다.

## 4. 단계

| 단계 | 내용 | 서명 변화 |
|---|---|---|
| **P0 자격 확인** | 사용자가 본인 SSO로 한 번 로그인 → `sso:ListAccountRoles`로 그 계정에 필요한 권한 세트가 있는지 확인해 「자격 확인됨/없음/미확인」을 사람별로 저장. 관리자 화면에 사람·부서별 현황 | **없음**(공용 그대로) |
| **P1 호출 기록** | `llm_calls`에 요청자(이메일·앱 키·기능) 열, Bedrock `requestMetadata`(user·app·route — 모델 호출 로그가 켜져 있으면 보인다) | 없음 |
| **P2 사람 호출은 본인 서명** | `credential_mode=per_user` 프로바이더에서 콘솔·MCP 호출을 본인 SSO로. 자격 없는 사람은 거부 | 사람 호출만 |
| **P3 사람 없는 호출 정책** | §5 결정 적용 | 앱·웹훅·작업 큐 |
| **P4 승인자 경로 정리** | 공용 자격증명이 남는 곳만 서버 로그인(승인자) 유지. 승인 안내는 운영 담당자에게만 | — |

P0 결과로 P2를 켤지(어느 부서부터)를 정한다 — 자격 없는 사람이 많으면 켜는 날 그 사람들의 LLM 기능이 멈춘다.

## 5. 정해야 할 것

1. **앱 게이트웨이 호출**(negowith 등 — 앱에 로그인이 없어 사람을 모른다): (a) 공용 자격증명 유지 + 앱 단위 허용(과제
   바인딩된 프로바이더만) (b) 앱이 플랫폼 SSO로 로그인을 붙이고 사용자를 넘길 때만 허용 — 앱마다 작업이 필요하다
2. **웹훅·작업 큐·스케줄러**(배포 점검·원인 분석 등): 공용 자격증명(운영 담당자)을 둘지, 작업을 만든 사람의 세션을 쓸지
   (그 사람 세션이 끝나면 작업이 멈춘다)
3. **사람이 시작한 긴 작업**(의미 분석·정보 업데이트): 시작한 사람의 세션으로 끝까지 — 도중에 끊기면 재개 방식
4. **Identity Center 세션 시간** — 짧으면 사람마다 하루 여러 번 승인한다
5. **refresh token의 범위** — `sso:account:access`는 그 사람이 받은 **모든 계정·역할**에 닿는다. 보관 기간·폐기(본인·관리자)·
   감사 기록을 함께 정한다

## 6. 위험과 대응

| 위험 | 대응 |
|---|---|
| 사람별 refresh token 보관(범위가 넓다) | Fernet 암호화, 쓰지 않으면 지움(예: 14일), 본인 「AWS 연결 끊기」, 관리자 일괄 폐기, 발급·갱신·폐기 감사 |
| 켜는 날 자격 없는 사람의 기능이 멈춤 | P0로 먼저 현황을 보고, 부서·프로바이더 단위로 켠다(`credential_mode`) |
| 사람마다 승인이 늘어 불편 | 갱신 토큰으로 세션 시간 동안은 묻지 않는다. 만료 안내는 그 사람 화면에만 |
| 작업 큐가 사람 세션에 묶임 | §5-2·3 결정. 기본은 공용 유지 |

## 7. 참고 (확인한 문서)

- Bedrock CloudTrail: `InvokeModel`·`Converse`·`ConverseStream`은 **관리 이벤트**로 기본 기록, `userIdentity`는 서명한 자격증명
- Converse `requestMetadata`: 최대 16쌍, 키·값 256자, 「invocation logs를 거르는 데 쓴다」(CloudTrail이 아니다)
- IAM SourceIdentity: 역할을 이어 써도 유지되고 바꿀 수 없다 — AWS 역할 설정이 가능해지면 공용 자격증명 + 사용자별
  `AssumeRole(SourceIdentity=이메일)`이 더 가벼운 대안이다(이 문서의 전제 밖)
