"""HomeTax certificate protocol. No HIRA endpoints or HIRA CMS format are reused."""

import base64
import json
import re
import urllib.parse
from datetime import datetime
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.serialization import Encoding

from .counterparty_changes import CounterpartyChangeManager
from .errors import LoginError
from .financials import FinancialDataClient
from .invoice_operations import InvoiceOperations
from .invoices import TaxInvoiceClient

if TYPE_CHECKING:
    from .certificates import CertificateMaterial

BASE = "https://www.hometax.go.kr"
LOGIN_PAGE = BASE + "/websquare/websquare.wq?w2xPath=/ui/comm/a/b/UTXPPABA01.xml"
MAX_RESPONSE_BYTES = 1024 * 1024


def parse_login_result(text: str) -> bool:
    """Inspect markers without executing JavaScript; reject missing/duplicate markers."""
    if len(text) > 65536:
        return False
    if not text.lstrip().startswith("{") and "nts_loginSystemCallback(" not in text:
        return False
    markers = {}
    for key in ("code", "lgnRsltCd"):
        markers[key] = re.findall(rf"['\"]{key}['\"]\s*:\s*['\"]([^'\"]*)['\"]", text)
    return markers == {"code": ["S"], "lgnRsltCd": ["01"]}


# 로그인 거부 응답의 홈택스 오류 코드 → 우리 안내문.
# 오류에 홈택스 원문을 넣지 않는 원칙(README 「실패 처리」) 때문에 원문 errMsg 대신 코드만 꺼내고,
# 아는 코드는 여기 문구로, 모르는 코드는 코드만 알린다.
LOGIN_ERROR_GUIDE = {
    "ETINFZ0109": "홈택스에 등록되지 않은 인증서입니다"
    "(갱신·재발급한 인증서는 다시 등록해야 합니다). "
    "홈택스 웹에서 인증서 등록 후 다시 로그인하세요.",
}


def parse_login_error_code(text: str) -> str | None:
    """거부 응답 `errMsg` 맨 앞의 `[ETINFZ0109]` 같은 오류 코드만 꺼낸다.
    JavaScript 는 실행하지 않는다. errMsg 가 없거나 여럿이거나 코드 모양이 아니면 None."""
    if len(text) > 65536:
        return None
    found = re.findall(
        r"['\"]errMsg['\"]\s*:\s*(?:decodeURIComponent\(\s*)?['\"]([^'\"]{0,2000})", text
    )
    if len(found) != 1:
        return None
    match = re.match(r"\s*\[([A-Z]{2,10}[0-9]{2,8})\]", urllib.parse.unquote_plus(found[0]))
    return match.group(1) if match else None


def login_rejection_message(text: str) -> str:
    code = parse_login_error_code(text)
    if code is None:
        return "홈택스 로그인이 확인되지 않았습니다. 인증서 등록 상태 또는 추가 인증을 확인하세요."
    guide = LOGIN_ERROR_GUIDE.get(code, "인증서 등록 상태 또는 추가 인증을 확인하세요.")
    return f"홈택스 로그인이 거부됐습니다(홈택스 오류 {code}). {guide}"


class HometaxClient:
    """One HTTP client/cookie jar per login session; no shared global cookie jar."""

    def __init__(self, *, transport=None, timeout: float = 20):
        self.http = httpx.AsyncClient(
            base_url=BASE,
            transport=transport,
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
            headers={
                "User-Agent": "Mozilla/5.0",
                "Accept": "application/json, text/plain, */*",
                "Origin": BASE,
                "Referer": LOGIN_PAGE,
            },
        )
        self.invoices = TaxInvoiceClient(self)
        self.financials = FinancialDataClient(self)
        self.counterparty_changes = CounterpartyChangeManager(self.invoices)
        self.signing_certificate_fingerprint: str | None = None
        self.invoice_wire_encoding: str | None = None
        # signedinfo 웹 동등 모드(CLI --trust-signed-info 로만 켬)와 그 결과 표시.
        self.invoice_signed_info_trust_web = False
        self.invoice_signed_info_unverified = False
        self.invoice_operations = InvoiceOperations(self)

    async def close(self):
        self.invoices.references.clear()
        self.invoices.business_profile.clear()
        self.counterparty_changes.clear()
        self.invoice_operations.clear()
        self.signing_certificate_fingerprint = None
        self.http.cookies.clear()
        await self.http.aclose()

    async def _request(self, method: str, path: str, **kwargs) -> str:
        # Every path is an internal constant; callers cannot proxy arbitrary URLs.
        try:
            async with self.http.stream(method, path, **kwargs) as response:
                if response.status_code != 200:
                    raise LoginError(
                        "UPSTREAM_RESPONSE_CHANGED",
                        "홈택스가 요청을 거부했거나 로그인 절차가 변경됐습니다.",
                    )
                chunks = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(chunks) + len(chunk) > MAX_RESPONSE_BYTES:
                        raise LoginError(
                            "UPSTREAM_RESPONSE_CHANGED", "응답 크기가 예상과 다릅니다."
                        )
                    chunks.extend(chunk)
                return chunks.decode("utf-8", errors="replace")
        except httpx.TimeoutException:
            raise LoginError("UPSTREAM_TIMEOUT", "홈택스 응답 시간이 초과됐습니다.", 504) from None
        except httpx.HTTPError:
            raise LoginError("UPSTREAM_UNAVAILABLE", "홈택스에 연결하지 못했습니다.") from None

    @staticmethod
    def _json(text: str) -> dict:
        try:
            result = json.loads(text)
        except (ValueError, TypeError):
            raise LoginError(
                "UPSTREAM_RESPONSE_CHANGED", "홈택스 응답 형식을 확인할 수 없습니다."
            ) from None
        if not isinstance(result, dict):
            raise LoginError("UPSTREAM_RESPONSE_CHANGED", "홈택스 응답 형식이 변경됐습니다.")
        return result

    async def login(self, material: "CertificateMaterial", login_type: str) -> dict:
        if not material.random_number:
            raise LoginError(
                "CERT_RANDOM_MISSING",
                "홈택스 서명용 randomNum이 없습니다. NPKI der/key 인증서를 사용하세요.",
                422,
            )
        if login_type not in {"03", "04"}:
            raise LoginError("INVALID_LOGIN_TYPE", "지원하지 않는 로그인 구분입니다.", 422)
        await self._request("GET", "/")
        challenge_text = await self._request(
            "POST",
            "/wqAction.do",
            params={"actionId": "ATXPPZXA001R01", "screenId": "UTXPPABA01"},
            json={
                "pageNo": "",
                "pageRef": "",
                "pageOrder": "",
                "pageCl": "",
                "pageExcelYn": "",
                "map": {},
            },
        )
        evidence = (
            f"인증서 전송 전, HTTP 200, UTF-8 변환 후 {len(challenge_text.encode('utf-8'))}바이트, "
            "원인 미확정"
        )
        if not challenge_text.strip():
            # 2026-12-10에는 몇 분 만에 풀렸지만 2026-12-27에는 첫 로그인부터 20분 넘게 지속됐다.
            # 빈 본문만으로 원인을 구분할 수 없다. 자동으로 재시도하지 않는다.
            raise LoginError(
                "UPSTREAM_THROTTLED",
                f"홈택스가 로그인 첫 요청에 빈 응답을 보냈습니다({evidence}). "
                "재시도를 중단하고 홈택스 웹에서 확인하세요.",
                503,
            )
        try:
            challenge_response = self._json(challenge_text)
        except LoginError:
            raise LoginError(
                "UPSTREAM_RESPONSE_CHANGED", f"인증 응답이 JSON 객체가 아닙니다({evidence})."
            ) from None
        challenge = challenge_response.get("pkcEncSsn")
        if not isinstance(challenge, str) or not 1 <= len(challenge) <= 8192 or "$" in challenge:
            raise LoginError(
                "UPSTREAM_RESPONSE_CHANGED", f"인증 응답에 유효한 챌린지가 없습니다({evidence})."
            )
        signed = base64.b64encode(material.sign(challenge.encode("utf-8"))).decode("ascii")
        serial_number = material.certificate.serial_number
        serial = serial_number.to_bytes((serial_number.bit_length() + 7) // 8, "big").hex()
        timestamp = datetime.now(ZoneInfo("Asia/Seoul")).strftime("%Y%m%d%H%M%S")
        envelope = base64.b64encode(f"{challenge}${serial}${timestamp}${signed}".encode()).decode(
            "ascii"
        )
        result = await self._request(
            "POST",
            "/pubcLogin.do",
            params={"domain": "hometax.go.kr", "mainSys": "Y"},
            data={
                "logSgnt": envelope,
                "cert": material.certificate.public_bytes(Encoding.PEM).decode("ascii"),
                "randomEnc": base64.b64encode(material.random_number).decode("ascii"),
                "pkcLoginYnImpv": "Y",
                "pkcLgnClCd": login_type,
                "ssoStatus": "",
                "portalStatus": "",
                "scrnId": "UTXPPABA01",
                "userScrnRslnXcCnt": "1920",
                "userScrnRslnYcCnt": "1080",
            },
        )
        if not parse_login_result(result):
            # Do not replay authentication attempts or try to bypass protective responses.
            raise LoginError(
                "LOGIN_REJECTED",
                login_rejection_message(result),
                401,
            )
        identity = await self.verify()
        self.signing_certificate_fingerprint = material.certificate.fingerprint(
            hashes.SHA256()
        ).hex()
        return identity

    async def verify(self) -> dict[str, str]:
        text = await self._request(
            "POST",
            "/permission.do",
            params={"screenId": "index_pp"},
            content=b'<map id="postParam"><popupYn>false</popupYn></map>',
            headers={"Content-Type": "application/xml; charset=UTF-8"},
        )
        data = self._json(text)
        result = data.get("resultMsg")
        if not isinstance(result, dict):
            raise LoginError("SESSION_NOT_AUTHENTICATED", "인증된 홈택스 세션이 아닙니다.", 401)
        session = result.get("sessionMap")
        if not isinstance(session, dict) or result.get("errorMsg"):
            raise LoginError(
                "SESSION_NOT_AUTHENTICATED", "홈택스 세션이 만료됐거나 미인증 상태입니다.", 401
            )
        user_id = session.get("userId") or session.get("pubcUserNo")
        if not isinstance(user_id, str) or not user_id.strip():
            raise LoginError(
                "SESSION_NOT_AUTHENTICATED", "로그인 사용자 정보를 확인하지 못했습니다.", 401
            )
        name = session.get("userNm")
        return {"user_id": user_id, "user_name": name if isinstance(name, str) else ""}
