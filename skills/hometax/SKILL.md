---
name: hometax
description: 홈택스 전자세금계산서·사업용카드·카드매출·현금영수증·사업용계좌를 공동인증서로 조회하고 세금계산서를 발행한다. 트리거 — "/hometax", "세금계산서 조회", "매출 세금계산서", "매입 세금계산서", "사업용카드", "카드 매출", "현금영수증", "사업용계좌", "매입매출", "월별 매출", "YTD 매출", "거래처별 매입", "고정비", "예상 부가세", "부가세 얼마", "부가세 자료", "거래처 등록", "세금계산서 발행", "세금계산서 정정", "세금계산서 취소", "홈택스 로그인", "사업자 목록", "다른 사업자", "여러 회사". 조회는 바로, 쓰기는 미리보기 뒤 사용자 확인을 받고 실행한다.
argument-hint: "[조회 요청 또는 발행 요청]"
---

# /hometax — 홈택스 전자세금계산서

파일 기반 공동인증서(NPKI)로 홈택스에 로그인해 전자세금계산서와 등록 거래처를 다룬다.
국세청 공식 API가 아니라 홈택스 웹 화면의 내부 요청을 재현한 것이다. 포털 규격이 바뀌면
응답 검증에서 멈춘다(임의로 우회하지 않는다).

## 준비

```bash
uv tool install git+https://github.com/hjsh200219/hometax   # 또는 uv sync 후 uv run
export HOMETAX_PW='<인증서 비밀번호>'                        # 생략하면 실행 시 입력받음
hometax certs                                               # 인증서가 보이는지 먼저 확인
```

Windows(PowerShell)는 uv 설치(`powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`)
뒤 같은 `uv tool install`을 쓰고, 비밀번호는 `$env:HOMETAX_PW = '<인증서 비밀번호>'`로 지정한다.
Git Bash 에서는 위 `export` 그대로 된다. `--json` 결과를 UTF-8 로 받으려면 `PYTHONUTF8=1`을 함께 준다.

인증서는 `HOMETAX_NPKI_PATH`(지정 시 그것만), 없으면 `./NPKI`·`~/NPKI`·macOS 표준 경로·
`/Volumes/*/NPKI`, Windows `%USERPROFILE%\AppData\LocalLow\NPKI`·이동식 디스크 `X:\NPKI`에서 찾는다. 만료된 인증서는 후보에서 빠지고, 여러 개면 사람에게 묻는다.
한 번 고르면 `~/.hometax/config.toml`에 경로와 지문으로 기억하고, 같은 경로의 인증서가
갱신되면 다시 묻는다.

`hometax` 명령이 없고 저장소 clone 이 있으면 그 폴더에서 `uv run hometax ...` 로 실행한다. 비밀번호가 `.env` 에
있으면 값을 출력하지 말고 `set -a; . ./.env; set +a` 로 읽는다.

## 조회 순서 — 같은 사업자의 세션을 먼저 사용

1. `hometax list` 로 사업자를 고른다(홈택스 접속 없음). 사용자가 말한 사업자만, 말하지 않으면 기본 사업자 하나만
   조회한다. 인증서가 있다고 다른 사업자까지 조회하지 않는다.
2. 별도로 로그인하지 않고 요청한 조회 명령 하나를 실행한다. 예를 들어 2번 사업자의 올해 매출은
   `hometax summary --ytd --company 2`로 조회한다. 명령이 해당 인증서의 저장된 세션을 검증하고
   유효하면 재사용한다. 세션이 없거나 검증에 실패하면 명령 자체가 로그인을 시도한다.
3. 성공한 경우에만 같은 사업자 번호로 다음 조회를 실행한다. 여러 명령을 묶어 실행하지 않는다.
   인증 실패 시 남은 조회를 중단한다. 발행·정정·취소 실행 시 새 인증 절차는 그대로 지킨다.

### 최초 로그인 진단

- 실제 확인을 요청받으면 지정한 사업자로 한 번만 실행한다. 로그인 명령의 성공과 인증된 사용자
  정보 확인을 모두 요구한다. 사용자 식별값, 응답 원문, 쿠키는 출력하지 않는다.
- 인증서 전송 전 오류는 단계·HTTP 상태·응답 길이를 표시된 범위에서만 보고한다.
  `UPSTREAM_RESPONSE_CHANGED`이면 JSON 해석 실패와 인증값 누락을 구분하고 중단한다.
  규격 변경 여부는 공식 변경 안내나 검증된 호환성 자료로 확인한다. 오류 코드만으로 판단하지 않는다.

**`UPSTREAM_THROTTLED`(「로그인 첫 요청에 빈 응답」 오류)가 나오면 바로 멈춘다.**
- 사용자에게 “인증서 전송 전 홈택스가 빈 응답을 보내 조회하지 못했습니다(원인 미확정).”라고 알린다.
  오류 코드만으로 접속 제한, 비밀번호 오류, 인증서 만료를 단정하지 않는다.
- 로그인 문제의 원인만 물으면 재로그인하지 않는다. 도구와 웹 중 어느 경로에서 발생했는지 확인한다.
  2026-12-27 브라우저 대조에서 확인한 범위는 인증서 선택창이 열린 단계까지다.
- 반복문·예약 재시도를 걸지 않는다. 사용자가 다시 조회를 요청하면 로그인을 한 번만 시도한다(풀렸을 수 있다).
- User-Agent·TLS 지문을 브라우저로 위장해 통과하지 않는다. 주소·화면 번호·서명값·요청 순서는 이미 시험했으니
  되풀이하지 않는다(저장소 `docs/PROTOCOL.md` 끝).
- 결과를 0건으로 집계하지 않는다. [홈택스 웹](https://www.hometax.go.kr/)에서 직접 조회하는 경로를
  안내한다. 목록 정리가 필요하면 웹에서 내려받은 엑셀을 사용할 수 있다고 설명한다.

## 조회 명령

```bash
hometax list                                    # 조회할 수 있는 사업자(인증서) 목록
hometax login --company 2                       # 새 로그인을 명시적으로 요청한 경우에만 사용
hometax summary --ytd                           # 올해 매출 합계
hometax summary --ytd --direction purchases     # 매입
hometax revenue 2026                            # 매입매출 월별 + 누계(연도 생략 시 올해)
hometax revenue -ytd 2026                       # 누계만
hometax revenue 2026 --by counterparty          # 세금계산서 거래처 × 월(* = 3개월 이상 반복)
hometax vat 2026-2                              # 예상 부가세(생략 시 현재 과세기간)
hometax invoices --from 2026-07-01 --to 2026-09-12 --json
hometax counterparties --name 휴맥스
hometax cards --ytd --deduction deductible
hometax registered-cards
hometax card-sales --year 2026 --quarter-from 1 --quarter-to 3
hometax cash-purchases --from 2026-07-01 --to 2026-09-12
hometax cash-sales --year 2026
hometax business-accounts
hometax status / hometax logout
```

- 홈택스는 한 번에 3개월까지만 조회한다. `--ytd`나 긴 기간은 자동으로 나눠 부르고 합산한다.
- `--basis issued|written|transmitted`로 기준일을 바꾼다(기본 발급일).
- `--json`을 붙이면 집계·가공용 출력이 된다.
- `/hometax revenue 2026`처럼 인자가 하위 명령이면 그대로 실행한다. 월별 매입매출은 `revenue <연도>`, YTD 누계만은 `revenue -ytd <연도>`로 답한다.
- `revenue` 금액은 부가세 포함 합계금액이고, 세금계산서는 작성일 기준으로 월에 넣는다(`--basis issued`로 변경). 결과표는 그대로 보여 주고 출처별 0원은 "홈택스에 자료 없음"이지 누락이 아니다.
- `/hometax list`는 `hometax list`를 실행해 번호·인증서·종류·별칭·만료일을 보여 준다. 사업자가 여럿이면 모든 조회 명령에 `--company <번호|별칭|상호 일부>`를 붙인다. 사용자가 회사 이름으로 말하면 `list`로 번호를 확인한 뒤 고른다. 별칭은 `hometax alias <이름> <번호>`, 별칭별 비밀번호는 `HOMETAX_PW_<별칭>`. 사업자를 말하지 않으면 기본 사업자로 조회하고, 기본을 바꾸려면 `hometax login --company <번호|별칭> --remember`.
- 개인 인증서(종류 "개인")로는 사업자 자료가 조회되지 않는다. 세무대리인(수임) 로그인은 지원하지 않는다.
- 거래처별·고정비·"이 달 왜 튀었나" 질문은 `revenue <연도> --by counterparty`로 답한다. 예상 부가세는 `vat`이고, 출력 끝의 미반영 항목(불공제·신용카드매출 세액공제·예정고지)을 결과와 함께 전한다.
- 일반 은행 입출금 거래내역은 별도 연동한다. PG 경유 카드매출은 홈택스가 제공하는 판매·결제대행분까지 포함하며, 제출 지연·범위 차이는 정산자료와 대조한다.

## 쓰기 — 반드시 두 단계

**모든 쓰기 명령은 기본이 미리보기다.** `--yes`를 붙인 실행만 홈택스로 전송한다.
사람이 미리보기를 확인하기 전에 `--yes`를 붙이지 말 것.

```bash
hometax add-counterparty --business-number 1234567890 --name 예시상사      # 미리보기
hometax add-counterparty --business-number 1234567890 --name 예시상사 --yes # 전송
hometax edit-counterparty --business-number 1234567890 --file patch.json
hometax remove-counterparty --business-number 1234567890
hometax issue  --file draft.json  [--wire signedinfo] [--yes]
hometax correct --approval <승인번호> --file draft.json [--yes]
hometax cancel  --approval <승인번호> --reason contract_cancellation|duplicate_issue [--yes]
```

- 미리보기와 전송은 한 번의 실행 안에서만 이어진다. 미리보기 id는 프로세스 밖으로 나가지 않는다.
- 발행 계열 전송은 `--wire`가 필수다. 신규 발행은 `signedinfo`(홈택스 웹과 같은 방식)를 쓴다.
  `raw`·`base64`는 실발행에서 서명 검증 실패(`ETICMZ0008`)로 거절됐다. 형식을 추측하지 않는다.
- `--trust-signed-info`는 SignedInfo 다이제스트 미대조로 서명하는 옵트인이다. 사용자가 그 의미를 듣고 고른 경우에만 붙인다.
- 중복 전송은 `~/.hometax/writes.sqlite3` 저널이 막는다. 결과가 불확실하면 같은 대상을 차단하며,
  **저널을 지워서 우회하지 말 것**. 먼저 홈택스에서 실제 반영 여부를 확인한다.
- 신규 단건 발행은 2026-11-05 실계정 1건으로 확인했다(`--wire signedinfo --trust-signed-info`).
  정정·취소의 실제 홈택스 전송은 아직 검증되지 않았다. 처음 쓰는 계정에서는 소액 1건으로 확인한 뒤 사용한다.

## 특이한 집계는 라이브러리로

정형 명령으로 표현하기 어려운 분석은 패키지를 직접 부른다.

```python
import asyncio
from hometax_login.cert_discovery import discover, usable
from hometax_login.certificates import load_certificate
from hometax_login.invoices import InvoiceQuery
from hometax_login.protocol import HometaxClient
```

## 알아둘 것

- 매입 목록에는 상호가 비어 오는 행이 있다. `counterparty_name`이 `null`일 수 있다.
- 종사업장이 있는 거래처는 자동 선택하지 않고 `COUNTERPARTY_BRANCH_UNSUPPORTED`로 멈춘다.
- 상세 조회는 같은 세션에서 목록으로 확인한 승인번호만 허용한다.
- 로그인 거부는 홈택스 오류 코드를 함께 보여 준다. `ETINFZ0109`는 홈택스에 등록되지 않은 인증서다
  (갱신·재발급 직후 흔함) — 사용자가 홈택스 웹에서 인증서를 등록해야 하며 도구로 우회하지 않는다.
- 비밀번호는 명령 인자로 받지 않는다. `HOMETAX_PW` 또는 프롬프트만 쓴다.
- **본인 자료만 다룬다.** 타인 자료를 대신 조회하는 용도로 쓰려면 국세청 사전협의가 필요하다
  (개인정보처리방침 제5조 ⑩ — 대리인의 자동화 도구를 통한 본인정보 전송은 협의 대상).
- 국세청이 자동화 접근을 기술적으로 차단하면 조회가 실패한다. 우회하지 말고 사용자에게 알린다.
- 세션 쿠키는 `~/.hometax/sessions/<지문 16자>.json`(0600, Windows 는 사용자 프로필 권한)에 10분간 보관한다. `hometax logout`으로 지운다.
