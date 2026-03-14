# script_briefing

AI 주기 브리핑을 대체하는 **스크립트 우선** 점검기.

핵심 원칙:
- 자주 도는 수집/판단은 Python 스크립트가 담당
- **긴급 항목만 즉시 전송**
- 긴급하지 않은 항목은 큐에 쌓아두고, **하루 2회 정도 digest**로만 전송 가능
- 큐가 비어 있으면 **아무 메시지도 보내지 않음** (`없음 보고` 금지)
- AI는 나중에 `audit` 단계에서 저빈도로 붙일 수 있도록 자리만 남겨둠

## 파일

- `briefing.py` — 메인 엔트리포인트
- `config/sources.json` — RSS/Atom 소스 목록
- `config/runtime.json` — 임계치/점수 정책
- `state/state.json` — 중복방지 및 마지막 실행 상태 (배포 repo에는 보통 제외)
- `state/digest_queue.json` — 정기 digest 후보 큐 (배포 repo에는 보통 제외)
- `launchd/*.plist` — 설치 전 검토용 예시 plist
- `run_check.sh`, `run_digest.sh` — launchd/cron용 래퍼
- `.gitignore` — 로그/상태파일 제외 규칙
- `DEPLOY.md` — GitHub 배포용 메모

## 요구사항

- Python 3.10+
- 외부 패키지 불필요 (표준 라이브러리만 사용)
- Telegram 전송 시 환경변수 필요:
  - `TG_BOT_TOKEN`
  - `TG_CHAT_ID`

## 사용법

### 1) 수동 점검

```bash
cd /Users/clawra/.openclaw/workspace/tools/script_briefing
python3 briefing.py check
```

긴급 항목이 있으면 stdout에 출력하고, 없으면 JSON 요약만 출력합니다.

### 2) 실제 전송 포함 점검

```bash
cd /Users/clawra/.openclaw/workspace/tools/script_briefing
TG_BOT_TOKEN=... TG_CHAT_ID=... python3 briefing.py check --send
```

API 모드 메시지라는 표시를 붙이고 싶으면:

```bash
TG_BOT_TOKEN=... TG_CHAT_ID=... python3 briefing.py check --send --api-prefix
```

이 경우 메시지 앞에 `[clawra] [API]` 가 붙습니다. (`--api-prefix` 없이 보내도 스크립트 발송문에는 기본적으로 `[clawra]` 가 붙습니다.)

### 3) 정기 digest 발송

```bash
cd /Users/clawra/.openclaw/workspace/tools/script_briefing
TG_BOT_TOKEN=... TG_CHAT_ID=... python3 briefing.py digest --send --api-prefix
```

- 큐가 비어 있으면 **전송하지 않고 종료**
- 전송 후 큐를 비움

### 4) 미래 AI 감사 훅용 상태 점검

```bash
python3 briefing.py audit
```

현재는 AI 호출 없이, 나중에 하루 2회 정도 붙일 수 있는 상태 요약만 출력합니다.

## 운영 권장안

- `check`: 10~20분 간격
- `digest`: 하루 2회 (예: 08:30, 18:30)
- `audit`: 하루 2회 이하, 나중에 AI 붙일 때 사용

## launchd 설치

예시 plist는 `launchd/` 폴더에 있습니다.

주의:
- **이 저장소는 plist를 자동 설치하지 않습니다.**
- 기존 `com.claw.monitor.079550` 주가 모니터와는 별도 라벨을 사용하세요.
- 가능하면 토큰을 plist에 직접 박지 말고, shell wrapper 또는 별도 env 파일에서 주입하세요.

## 충돌/중복 방지

- RSS 항목 GUID/링크 기반 SHA1으로 중복 방지
- 이미 본 항목은 `state/state.json`에 저장
- 긴급이 아닌 항목은 digest 큐에만 적재
- 비어 있으면 전송 안 함

## 커스터마이즈

- 감시 대상을 늘리려면 `config/sources.json`에 RSS/Atom 추가
- 민감도를 조정하려면 `config/runtime.json`의 `urgent_threshold`, `urgent_keywords` 수정

## 한계

- 현재는 RSS/Atom 중심
- 웹페이지 DOM scraping, 증권 API, 날씨 API 등은 아직 별도 collector로 붙이지 않음
- 점수화는 규칙 기반이므로 완벽하지 않음. 대신 예측 가능하고 저비용입니다.
