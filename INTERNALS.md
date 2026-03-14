# script_briefing — 내부 구조 문서

> 이 문서는 이 코드베이스를 처음 접하는 AI 또는 개발자가 전체 맥락을 빠르게 파악할 수 있도록 작성됐다.
> 코드를 수정하기 전에 반드시 이 문서를 먼저 읽어라.

---

## 프로젝트 목적

RSS/Atom 피드를 주기적으로 수집해 **긴급 뉴스는 즉시**, **일반 뉴스는 하루 2회 정기 브리핑**으로 텔레그램에 발송하는 경량 자동화 시스템이다. 외부 의존성을 최소화하는 것이 원칙이었으나, 의미 기반 긴급도 판별을 위해 `sentence-transformers` 하나가 추가됐다.

---

## 파일 구조

```
script_briefing/
├── briefing.py                  # 메인 스크립트 (단일 파일로 모든 로직 포함)
├── requirements.txt             # sentence-transformers 의존성
├── config/
│   ├── sources.json             # RSS 피드 소스 정의
│   ├── runtime.json             # 점수 설정, 키워드, semantic 파라미터
│   └── semantic_refs.json       # semantic scoring 기준 문장 목록
├── state/                       # 런타임 상태 (git 제외)
│   ├── state.json               # seen_ids, last_check_at, last_digest_at
│   └── digest_queue.json        # 비긴급 아이템 큐
├── logs/                        # 실행 로그 (git 제외)
│   └── briefing.log
└── launchd/                     # macOS 스케줄러 설정
    ├── com.claw.scriptbriefing.check.plist      # 20분마다 check 실행
    ├── com.claw.scriptbriefing.digest.am.plist  # 오전 정기 브리핑
    └── com.claw.scriptbriefing.digest.pm.plist  # 저녁 정기 브리핑
```

`state/`와 `logs/`는 `.gitignore`에 포함돼 있어 로컬에만 존재한다.

---

## 실행 명령어

```bash
# 피드 수집 + 긴급 항목 즉시 발송
python briefing.py check --send

# 큐에 쌓인 항목 정기 브리핑 발송
python briefing.py digest --send

# 상태 스냅샷 출력 (AI 연동 훅 예약 포인트)
python briefing.py audit

# 텔레그램 발송 없이 결과만 출력 (테스트)
python briefing.py check
python briefing.py digest
```

글로벌 옵션:
- `--sources <path>` : 소스 파일 경로 (기본값: `config/sources.json`)
- `--runtime <path>` : 런타임 설정 파일 경로 (기본값: `config/runtime.json`)
- `--semantic-refs <path>` : semantic 기준 문장 파일 경로 (기본값: `config/semantic_refs.json`)

---

## 환경 변수

| 변수 | 설명 |
|---|---|
| `TG_BOT_TOKEN` | 텔레그램 봇 토큰 |
| `TG_CHAT_ID` | 텔레그램 채팅 ID |

두 변수 모두 없으면 `send_telegram()`에서 `RuntimeError` 발생. `--send` 없이 실행하면 텔레그램 호출 자체가 없으므로 환경 변수 불필요.

---

## 데이터 흐름

```
check 실행 (20분마다)
    │
    ├─ RSS/Atom 피드 fetch (fetch_url)
    ├─ XML 파싱 (parse_feed) → RSS + Atom 모두 처리
    ├─ 각 항목 점수 계산 (score_item)
    │       ├─ base_score (소스별 고정값)
    │       ├─ 키워드 매칭 점수 (global + 소스별)
    │       ├─ 속보 prefix 보너스
    │       ├─ 긴급 키워드 하드코딩 보너스
    │       └─ semantic 유사도 점수 (sentence-transformers)
    ├─ 중복 제거 (seen_ids SHA1 + normalize_title)
    ├─ score >= urgent_threshold → 즉시 텔레그램 발송
    └─ score < urgent_threshold  → digest_queue.json에 적재

digest 실행 (하루 2회)
    │
    ├─ digest_queue.json 로드
    ├─ 비어있으면 종료 (알림 없음)
    ├─ score 내림차순 정렬 → 최대 digest_max_items개 선택
    ├─ 카테고리별 그룹핑 → 텔레그램 발송
    └─ 큐 비우기 + last_digest_at 갱신
```

---

## 점수 계산 상세 (score_item)

점수는 가산 방식이며, 모든 단계가 누적된다.

| 단계 | 조건 | 점수 |
|---|---|---|
| 1 | `source_cfg["base_score"]` | 소스마다 다름 (8~12) |
| 2 | global + 소스별 키워드 매칭 | 매칭 키워드 수 × `keyword_score` (기본 35) |
| 3 | 제목이 `"breaking"` 또는 `"속보"`로 시작 | +25 |
| 4 | 하드코딩 긴급 토큰 포함 여부 | +30 |
| 5 | semantic 유사도 (선택적) | 0 ~ `semantic_weight` (기본 최대 40) |

**최종 판정:** `score >= urgent_threshold` (기본 70) → `urgent=True`

### 주의: 키워드 중복 문제

4단계 하드코딩 토큰 목록이 `runtime.json`의 `urgent_keywords`와 상당 부분 겹친다.
예: `explosion`이 포함된 기사는 2단계(+35)와 4단계(+30) 모두에서 가산돼 사실상 +65를 받는다.
이 동작은 의도된 것이 아니며, 추후 정리가 필요하다.

### Semantic Scoring

`sentence-transformers` 라이브러리를 통해 의미 기반 긴급도를 보조 점수로 추가한다.

- **모델:** `paraphrase-multilingual-MiniLM-L12-v2` (~120MB, 한국어/영어 지원)
- **기준 문장:** `config/semantic_refs.json` (커스텀 가능)
- **계산:** `title + summary`를 인코딩 → 기준 문장들과 코사인 유사도 계산 → 최대값 사용
- **점수 공식:** `(max_sim - threshold) / (1.0 - threshold) * weight`
  - 유사도 < `semantic_threshold` (기본 0.5): 0점
  - 유사도 1.0: `semantic_weight`점 (기본 40)
- **모델 캐시:** 프로세스 내 전역 변수 `_semantic_model`에 캐시 (매 check마다 재로드 없음)
- **폴백:** `sentence-transformers` 미설치 또는 `semantic_enabled: false`이면 이 단계 건너뜀

---

## 설정 파일 레퍼런스

### config/sources.json

```json
[
  {
    "name": "표시 이름",
    "category": "카테고리 (텔레그램 그룹핑에 사용)",
    "url": "RSS/Atom 피드 URL",
    "base_score": 10,
    "urgent_keywords": ["소스 전용 긴급 키워드"]
  }
]
```

현재 소스 (2026-03-14 기준):

| name | category | base_score | 비고 |
|---|---|---|---|
| BBC World | world | 10 | 영문 국제 뉴스 |
| BBC Business | markets | 8 | 영문 경제/금융 |
| Yonhap English | korea | 12 | 연합뉴스 영문판 |
| Hankyung | korea/markets | 11 | 한국경제 전체 뉴스 |

> **RSS 미지원 확인 완료:** Reuters (2020년 종료), AP News (공식 RSS 없음), 네이버 뉴스 (2022년 종료), 다음 뉴스 (서비스 종료)

### config/runtime.json

| 키 | 기본값 | 설명 |
|---|---|---|
| `http_timeout_sec` | 15 | 피드 fetch 타임아웃 (초) |
| `max_items_per_feed` | 10 | 피드당 최대 처리 항목 수 |
| `max_seen_ids` | 2000 | seen_ids 최대 보관 수 (오래된 것부터 제거) |
| `keyword_score` | 35 | 키워드 1개당 가산 점수 |
| `urgent_threshold` | 70 | 이 점수 이상이면 긴급 판정 |
| `digest_max_items` | 12 | 정기 브리핑 최대 항목 수 |
| `semantic_enabled` | true | semantic scoring 활성화 여부 |
| `semantic_model` | `paraphrase-multilingual-MiniLM-L12-v2` | 사용할 모델명 |
| `semantic_weight` | 40 | semantic 최대 가산 점수 |
| `semantic_threshold` | 0.5 | 이 유사도 미만이면 0점 |
| `urgent_keywords` | [...] | 전역 긴급 키워드 목록 |

### config/semantic_refs.json

긴급 상황을 표현하는 기준 문장 배열. 한국어와 영어를 혼합해 사용한다.
이 문장들과 기사의 의미적 유사도가 높을수록 점수가 올라간다.
문장을 추가/제거해 긴급도 판별 기준을 조정할 수 있다.

---

## 상태 파일 스키마

### state/state.json

```json
{
  "seen_ids": ["sha1hex", ...],
  "last_check_at": "2026-03-14T10:00:00+00:00",
  "last_digest_at": "2026-03-14T08:30:00+00:00",
  "last_errors": ["Yonhap English: <오류 메시지>"]
}
```

- `seen_ids`: 처리된 아이템의 SHA1 해시 목록. 중복 방지용. GUID → link → title 순으로 해시 소스를 결정.
- `last_errors`: 마지막 check에서 발생한 피드 에러. 에러 없으면 키 자체가 없거나 빈 배열.

### state/digest_queue.json

```json
{
  "items": [
    {
      "item_id": "sha1hex",
      "title": "기사 제목",
      "link": "https://...",
      "source": "BBC World",
      "category": "world",
      "published_at": "2026-03-14T09:00:00+00:00",
      "summary": "기사 요약",
      "score": 45,
      "urgent": false,
      "matched_keywords": ["explosion"],
      "raw_guid": "원본 GUID"
    }
  ]
}
```

`urgent: false`인 아이템만 여기 쌓인다. digest 발송 후 `items: []`로 초기화.

---

## 중복 제거 로직

두 가지 방법을 조합한다.

1. **item_id (SHA1):** `raw_guid` (GUID → link → title 순 폴백)를 SHA1 해시. `state.json`의 `seen_ids`와 비교.
2. **normalize_title:** 제목에서 `(n번째 보도)`, `1st LD`, `2nd LD` 같은 연합뉴스식 업데이트 prefix를 제거한 뒤 소문자로 비교. 같은 기사의 재보도를 걸러낸다.

`seen_ids`는 최대 2000개까지 보관하며 오래된 것부터 제거된다.

---

## 텔레그램 메시지 형식

### 긴급 알림

```
[clawra] [긴급] <제목>
출처 <소스> | <발행시각> | score <점수>
키워드: <매칭된 키워드>
<링크>
```

### 정기 브리핑

```
[clawra] [정기 브리핑] N건
- <카테고리>
  1. <제목> (<소스>)
     <링크>
```

`--api-prefix` 플래그 사용 시 `[clawra]` 뒤에 `[API]`가 추가된다.

---

## audit 커맨드 (예약 포인트)

`cmd_audit()`은 현재 큐 상태를 JSON으로 출력하는 것 외에 아무 동작도 하지 않는다.
향후 LLM 연동 시 이 커맨드를 진입점으로 사용하는 것을 상정하고 예약해 둔 훅이다.

```json
{
  "generated_at": "2026-03-14T10:00:00+00:00",
  "queue_count": 5,
  "last_check_at": "...",
  "last_digest_at": "..."
}
```

---

## 알려진 개선 필요 사항

1. **4단계 하드코딩 키워드** (`score_item` L221): `runtime.json`의 `urgent_keywords`와 중복. 코드에서 제거하고 설정 파일로 통합해야 한다.
2. **summary 없는 피드 처리**: 한국경제 등 summary가 짧거나 없는 피드는 제목만으로 점수가 계산된다. 신뢰도 표시나 패널티 로직이 없다.
3. **소스별 urgent_threshold**: 현재 모든 소스가 동일한 임계값(70)을 사용한다. 카테고리별 민감도 조정이 없다.
4. **시간 가중치 없음**: 오래된 기사도 동일하게 점수가 계산된다.
