"""전용 Chrome(CDP)의 홈택스 공식 화면에서 공동인증서로 로그인한다.

브라우저에 이미 저장된 인증서만 쓴다. 비밀번호는 이 프로세스가 홈택스 인증서 창의
비밀번호 칸에 직접 넣고, 출력·오류·파일에 남기지 않는다. 가상키보드가 켜져 있으면
다루지 않고 멈춘다. 한 번 실패하면 중지 표시를 남겨 다시 시도하지 않는다.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import unicodedata
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from .cert_discovery import CertificateEntry, display_name, home_dir
from .errors import LoginError

DEFAULT_PORT = 9236
ALLOWED_HOSTS = frozenset({"hometax.go.kr", "www.hometax.go.kr"})
MAIN_URL = "https://hometax.go.kr/websquare/websquare.html?w2xPath=/ui/pp/index_pp.xml"
CERT_FRAME_PATH = "/NTSMagicLine4Web/ML4Web/"
LOGIN_BUTTON = "#mf_txppWframe_loginboxFrame_anchor22"
FIELD_ID = "input_cert_pw"
REGISTER_FIELD_ID = "add_browser_password"
NOTICE_POPUP = "UTXPPABC14"

LOGGED_IN_JS = """() => [...document.querySelectorAll('a,button')].some(
  e => e.getClientRects().length && /로그아웃/.test(e.innerText || ''))"""
FIELD_JS = """(id) => { const e = document.getElementById(id); return {
  keypad: typeof keyboardCheck !== 'undefined' && keyboardCheck === true,
  ready: !!e && e.type === 'password' && !e.disabled && !e.readOnly,
  focused: document.activeElement === e } }"""
LENGTH_JS = "([id, n]) => document.getElementById(id).value.length === n"
ALERT_JS = """() => { const e = document.getElementById('alert_msg');
  return e && e.getClientRects().length ? e.innerText.trim() : '' }"""


def _fail(code: str, message: str, status: int = 409) -> LoginError:
    return LoginError(code, message, status)


def _plain(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFC", text))


def is_hometax(url: str, path_prefix: str = "/") -> bool:
    parts = urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        return False
    return (
        parts.scheme == "https"
        and parts.hostname in ALLOWED_HOSTS
        and port in (None, 443)
        and parts.username is None
        and parts.path.startswith(path_prefix)
    )


# ------------------------------------------------------------------ 중지 표시


def stop_path(fingerprint: str) -> Path:
    return home_dir() / f"browser-stop-{fingerprint[:16]}.json"


def check_not_stopped(fingerprint: str) -> None:
    if stop_path(fingerprint).exists():
        raise _fail(
            "BROWSER_LOGIN_STOPPED",
            "지난 크롬 로그인이 성공으로 끝나지 않아 멈춰 있습니다. "
            "홈택스 웹에서 직접 로그인되는지 확인한 뒤 --clear-stop 으로 푸세요.",
        )


def mark_stop(fingerprint: str) -> None:
    path = stop_path(fingerprint)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump({"submitted_at": datetime.now(UTC).isoformat()}, handle)


def clear_stop(fingerprint: str) -> None:
    stop_path(fingerprint).unlink(missing_ok=True)


# ------------------------------------------------------------------ Chrome


def _port_open(port: int) -> bool:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/json/version", timeout=2) as response:
            return response.status == 200
    except OSError:
        return False


async def ensure_chrome(port: int, profile: Path) -> None:
    if await asyncio.to_thread(_port_open, port):
        return
    if sys.platform != "darwin":
        raise _fail(
            "BROWSER_NOT_RUNNING",
            f"Chrome 을 --remote-debugging-port={port} 와 전용 --user-data-dir 로 먼저 띄우세요.",
        )
    await asyncio.to_thread(profile.mkdir, mode=0o700, parents=True, exist_ok=True)
    # 비밀번호가 든 환경변수를 Chrome 쪽으로 넘기지 않는다.
    env = {k: v for k, v in os.environ.items() if not k.startswith("HOMETAX_")}
    command = ["open", "-gna", "Google Chrome", "--args"]
    command += [f"--remote-debugging-port={port}", f"--user-data-dir={profile}"]
    command += ["--no-first-run", "--no-default-browser-check", "about:blank"]
    await asyncio.to_thread(subprocess.run, command, env=env, check=False)
    for _ in range(20):
        if await asyncio.to_thread(_port_open, port):
            return
        await asyncio.sleep(0.5)
    raise _fail("BROWSER_NOT_RUNNING", "전용 Chrome 을 띄우지 못했습니다.", 503)


# ------------------------------------------------------------------ 로그인


async def _cert_frame(page, seconds: float = 25):
    for _ in range(int(seconds * 2)):
        for frame in page.frames:
            if is_hometax(frame.url, CERT_FRAME_PATH):
                try:
                    if await frame.locator(f"#{FIELD_ID}").count():
                        return frame
                except Exception:  # noqa: S110 - 프레임이 막 바뀌는 중이면 다시 찾는다
                    pass
        await asyncio.sleep(0.5)
    raise _fail("BROWSER_SCREEN_CHANGED", "홈택스 인증서 선택창이 뜨지 않았습니다.", 502)


async def _open_registration(page, frame, entry: CertificateEntry) -> None:
    """등록 창을 열고 인증서 파일까지만 고른다. 비밀번호는 사람이 가상키보드로 넣는다."""
    if not (is_hometax(page.url) and is_hometax(frame.url, CERT_FRAME_PATH)):
        raise _fail("BROWSER_WRONG_SITE", "홈택스 인증서 창이 아니어서 멈췄습니다.")
    await frame.locator("#in_browser").click(timeout=8_000)
    await frame.locator(f"#{REGISTER_FIELD_ID}").wait_for(state="visible", timeout=10_000)
    await frame.locator("#filefile2").set_input_files([entry.cert_path, entry.key_path])
    await page.bring_to_front()


async def _select_certificate(page, frame, entry: CertificateEntry) -> None:
    wanted = _plain(re.sub(r"\(.*", "", display_name(entry.common_name)))
    rows = frame.locator("#dataTable tbody tr")
    matches: list[int] = []
    for _ in range(10):
        texts = await rows.all_inner_texts()
        matches = [i for i, text in enumerate(texts) if wanted and wanted in _plain(text)]
        if matches:
            break
        await asyncio.sleep(0.5)
    if not matches:
        await _open_registration(page, frame, entry)
        raise _fail(
            "BROWSER_CERT_NOT_SAVED",
            "이 Chrome 에 인증서가 아직 없어 등록 창을 열고 인증서를 골라 두었습니다. "
            "「브라우저에 인증서 저장」을 켠 채 가상키보드로 비밀번호를 넣고 「확인」을 누르세요.",
        )
    if len(matches) > 1:
        raise _fail("BROWSER_CERT_AMBIGUOUS", "같은 이름의 인증서가 둘 이상이라 멈췄습니다.")
    await rows.nth(matches[0]).click()


async def _fill_field(page, frame, secret: str) -> None:
    field = frame.locator(f"#{FIELD_ID}")
    for _ in range(10):
        if (await frame.evaluate(FIELD_JS, FIELD_ID))["ready"]:
            break
        await asyncio.sleep(0.3)
    await field.focus()
    state = await frame.evaluate(FIELD_JS, FIELD_ID)
    if state["keypad"]:
        raise _fail("BROWSER_KEYPAD_REQUIRED", "홈택스가 가상키보드를 요구해 입력하지 않았습니다.")
    if not (state["ready"] and state["focused"]):
        raise _fail("BROWSER_SCREEN_CHANGED", "비밀번호 칸이 입력을 받지 않아 멈췄습니다.", 502)
    if not (is_hometax(page.url) and is_hometax(frame.url, CERT_FRAME_PATH)):
        raise _fail("BROWSER_WRONG_SITE", "홈택스 인증서 창이 아니어서 입력하지 않았습니다.")
    await page.keyboard.insert_text(secret)
    if not await frame.evaluate(LENGTH_JS, [FIELD_ID, len(secret)]):
        await field.fill("")
        raise _fail("BROWSER_INPUT_BLOCKED", "홈택스가 자동 입력을 받지 않아 멈췄습니다.")


async def login_on_page(page, entry: CertificateEntry, secret: str, wait: float = 40) -> str:
    """로그인 결과를 'already' 또는 'logged_in' 으로 돌려준다. 그 밖에는 LoginError."""
    messages: list[str] = []

    async def on_dialog(dialog):
        messages.append(dialog.message)
        await dialog.dismiss()

    async def on_popup(popup):
        if is_hometax(popup.url) and NOTICE_POPUP in popup.url:
            await popup.close()

    if is_hometax(page.url) and await page.evaluate(LOGGED_IN_JS):
        return "already"
    page.on("dialog", on_dialog)
    page.on("popup", on_popup)
    try:
        await page.goto(MAIN_URL, wait_until="domcontentloaded", timeout=30_000)
        await page.locator(LOGIN_BUTTON).click(timeout=30_000)
        frame = await _cert_frame(page)
        await _select_certificate(page, frame, entry)
        await _fill_field(page, frame, secret)
        mark_stop(entry.fingerprint)
        messages.clear()
        await frame.locator("#btn_confirm_iframe").click(timeout=5_000)
        for _ in range(int(wait * 2)):
            alert = ""
            try:
                if is_hometax(page.url) and await page.evaluate(LOGGED_IN_JS):
                    clear_stop(entry.fingerprint)
                    return "logged_in"
                if not frame.is_detached():
                    alert = await frame.evaluate(ALERT_JS)
            except Exception:  # noqa: S110 - 로그인 뒤 화면이 이동하는 중
                pass
            alert = alert or (messages[-1] if messages else "")
            if alert:
                shown = re.sub(r"\d{6,}", "***", alert)[:200]
                raise _fail("BROWSER_LOGIN_REJECTED", f"홈택스 안내로 멈췄습니다: {shown}", 401)
            await asyncio.sleep(0.5)
        raise _fail("BROWSER_LOGIN_UNKNOWN", "로그인 결과를 확인하지 못해 멈췄습니다.", 504)
    finally:
        page.remove_listener("dialog", on_dialog)
        page.remove_listener("popup", on_popup)


async def browser_login(
    entry: CertificateEntry, secret: str, port: int = DEFAULT_PORT, profile: Path | None = None
) -> str:
    check_not_stopped(entry.fingerprint)
    # Playwright 의 디버그 로그에는 입력값이 찍힐 수 있다.
    for name in ("DEBUG", "PWDEBUG", "DEBUG_FILE"):
        os.environ.pop(name, None)
    try:
        from playwright.async_api import Error as PlaywrightError
        from playwright.async_api import async_playwright
    except ImportError:
        raise _fail(
            "BROWSER_EXTRA_MISSING", "크롬 로그인에는 browser 추가 설치가 필요합니다(README 참고)."
        ) from None
    await ensure_chrome(port, profile or Path.home() / ".cache" / "chrome-hometax")
    try:
        async with async_playwright() as driver:
            browser = await driver.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            context = browser.contexts[0]
            pages = [p for p in context.pages if is_hometax(p.url) and "popup" not in p.url]
            page = pages[0] if pages else await context.new_page()
            return await login_on_page(page, entry, secret)
    except PlaywrightError:
        # 원래 오류 문구에는 화면 내용이 섞일 수 있어 옮기지 않는다.
        raise _fail("BROWSER_FAILED", "크롬 조작이 실패해 멈췄습니다.", 502) from None
