"""크롬 로그인: 가짜 홈택스 화면(네트워크 없음)과 합성 비밀번호로만 확인한다."""

from types import SimpleNamespace

import pytest

from hometax_login import browser, cli
from hometax_login.errors import LoginError

SECRET = "synthetic-secret"
ENTRY = SimpleNamespace(common_name="예시상사(YESI)0001234567890", fingerprint="f" * 64)

MAIN = """<a id="mf_txppWframe_loginboxFrame_anchor22" href="#" onclick="openCert()">공동인증</a>
<a id="out" style="display:none">로그아웃</a>
<script>function openCert(){const f=document.createElement('iframe');
f.src='/NTSMagicLine4Web/ML4Web/Child.html';document.body.append(f)}</script>"""

CERT = """<meta charset="utf-8"><script>var keyboardCheck=%(keypad)s;</script>
<table id="dataTable"><tbody>%(rows)s</tbody></table>
<input type="password" id="input_cert_pw" disabled>
<button id="btn_confirm_iframe" onclick="ok()">확인</button>
<div id="alert_msg" style="display:none"></div>
<button id="in_browser" onclick="add_browser_password.style.display='block'">인증서 찾기</button>
<input type="file" id="filefile2" multiple style="display:none">
<input type="password" id="add_browser_password" style="display:none">
<script>
document.querySelectorAll('tr').forEach(r=>r.onclick=()=>{input_cert_pw.disabled=false});
let n=0;function ok(){n++;parent.submits=n;
 if(input_cert_pw.value==='%(good)s'){parent.document.getElementById('out').style.display='block'}
 else{alert_msg.style.display='block';alert_msg.innerText='비밀번호가 틀렸습니다.'}}
</script>"""

ROW = "<tr><td>예시상사 (YESI)</td><td>2027-01-01</td></tr>"


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOMETAX_HOME", str(tmp_path))


@pytest.fixture
async def fake_site():
    api = pytest.importorskip("playwright.async_api")
    async with api.async_playwright() as driver:
        try:
            chrome = await driver.chromium.launch(channel="chrome")
        except api.Error:
            pytest.skip("Chrome 이 없습니다")
        page = await chrome.new_page()

        async def serve(keypad="false", rows=ROW, good=SECRET):
            body = CERT % {"keypad": keypad, "rows": rows, "good": good}

            async def route(handler):
                html = body if "ML4Web" in handler.request.url else MAIN
                await handler.fulfill(
                    content_type="text/html; charset=utf-8", body=f"<!doctype html>{html}"
                )

            await page.context.route("**/*", route)
            return page

        yield serve
        await chrome.close()


async def test_login_succeeds_and_leaves_no_stop_mark(fake_site):
    page = await fake_site()
    assert await browser.login_on_page(page, ENTRY, SECRET, wait=5) == "logged_in"
    assert not browser.stop_path(ENTRY.fingerprint).exists()
    assert await browser.login_on_page(page, ENTRY, SECRET, wait=5) == "already"


async def test_rejection_submits_once_and_blocks_next_attempt(fake_site):
    page = await fake_site(good="other")
    with pytest.raises(LoginError) as caught:
        await browser.login_on_page(page, ENTRY, SECRET, wait=5)
    assert caught.value.code == "BROWSER_LOGIN_REJECTED"
    assert SECRET not in caught.value.message
    assert await page.evaluate("submits") == 1
    mark = browser.stop_path(ENTRY.fingerprint)
    assert SECRET not in mark.read_text()
    with pytest.raises(LoginError) as blocked:
        await browser.browser_login(ENTRY, SECRET)
    assert blocked.value.code == "BROWSER_LOGIN_STOPPED"


@pytest.mark.parametrize(
    ("options", "code"),
    [
        ({"keypad": "true"}, "BROWSER_KEYPAD_REQUIRED"),
        ({"rows": ROW + ROW}, "BROWSER_CERT_AMBIGUOUS"),
    ],
)
async def test_stops_before_typing(fake_site, options, code):
    page = await fake_site(**options)
    with pytest.raises(LoginError) as caught:
        await browser.login_on_page(page, ENTRY, SECRET, wait=5)
    assert caught.value.code == code
    assert await page.evaluate("window.submits") is None
    frame = page.frames[-1]
    assert await frame.evaluate("input_cert_pw.value.length") == 0
    assert not browser.stop_path(ENTRY.fingerprint).exists()


async def test_unsaved_certificate_opens_registration_without_password(fake_site, tmp_path):
    cert, key = tmp_path / "signCert.der", tmp_path / "signPri.key"
    cert.write_bytes(b"c")
    key.write_bytes(b"k")
    entry = SimpleNamespace(cert_path=cert, key_path=key, **vars(ENTRY))
    page = await fake_site(rows="")
    with pytest.raises(LoginError) as caught:
        await browser.login_on_page(page, entry, SECRET, wait=5)
    assert caught.value.code == "BROWSER_CERT_NOT_SAVED"
    frame = page.frames[-1]
    names = await frame.evaluate("[...filefile2.files].map(f => f.name)")
    assert names == ["signCert.der", "signPri.key"]
    # 가상키보드 화면이므로 비밀번호 칸은 비워 두고 확인도 누르지 않는다.
    assert await frame.evaluate("add_browser_password.value + input_cert_pw.value") == ""
    assert await page.evaluate("window.submits") is None
    assert not browser.stop_path(ENTRY.fingerprint).exists()


async def test_never_types_outside_hometax(fake_site):
    page = await fake_site()
    await page.goto("https://example.com/NTSMagicLine4Web/ML4Web/Child.html")
    await page.locator("tr").first.click()
    with pytest.raises(LoginError) as caught:
        await browser._fill_field(page, page.main_frame, SECRET)
    assert caught.value.code == "BROWSER_WRONG_SITE"
    assert await page.evaluate("input_cert_pw.value.length") == 0


@pytest.mark.parametrize(
    "url",
    [
        "http://hometax.go.kr/",
        "https://hometax.go.kr.example.com/",
        "https://hometax.go.kr@example.com/",
        "https://user@hometax.go.kr/",
        "https://hometax.go.kr:8443/",
        "https://evil-hometax.go.kr/",
        "about:blank",
    ],
)
def test_rejects_lookalike_urls(url):
    assert not browser.is_hometax(url)


def test_accepts_only_certificate_window_path():
    assert browser.is_hometax("https://hometax.go.kr/x")
    assert not browser.is_hometax("https://hometax.go.kr/x", browser.CERT_FRAME_PATH)


def test_wrong_password_never_reaches_browser(monkeypatch, tmp_path, capsys):
    key = tmp_path / "k"
    key.write_bytes(b"x")
    entry = SimpleNamespace(cert_path=key, key_path=key, **vars(ENTRY))
    called = []

    def reject(*_args):
        raise LoginError("invalid_password", "인증서 비밀번호가 맞지 않습니다.", 401)

    async def record(*_args):
        called.append(True)

    monkeypatch.setenv("HOMETAX_PW", SECRET)
    monkeypatch.setattr(cli, "pick_certificate", lambda _args: entry)
    monkeypatch.setattr(cli, "load_certificate", reject)
    monkeypatch.setattr(cli, "browser_login", record)
    assert cli.main(["browser-login"]) == 1
    assert not called
    output = capsys.readouterr()
    assert SECRET not in output.out + output.err
