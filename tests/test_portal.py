"""設定画面（wifi_portal）：画面の JavaScript、パスワードと保護、登録済み WiFi の読み取り"""
import re
import shutil
import subprocess

import pytest

import wifi_portal as wp


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(wp, "_load_config", lambda: {"airport": "narita"})
    monkeypatch.setattr(wp, "_login_fail", {"count": 0, "until": 0.0})
    wp.app.config["TESTING"] = True
    return wp.app.test_client()


# ---------------------------------------------------------------- 画面の JavaScript
@pytest.mark.parametrize("page", ["HTML", "DIAG_HTML", "SHOTS_HTML"])
def test_page_javascript_has_no_syntax_error(page, tmp_path):
    """画面の JavaScript は Python の文字列の中に書くので、\\n のエスケープ漏れ 1 つで全部動かなくなる
    （更新ボタンの開発中に実際に起きた）。node で構文だけ確かめる"""
    node = shutil.which("node")
    if not node:
        pytest.skip("node が無い環境")
    js = "\n".join(re.findall(r"<script>(.*?)</script>", getattr(wp, page), re.S))
    assert js.strip()
    f = tmp_path / "page.js"
    f.write_text(js, encoding="utf-8")
    r = subprocess.run([node, "--check", str(f)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_pages_are_served_without_password(client):
    assert "天気サイネージ 設定" in client.get("/").get_data(as_text=True)
    assert "天気サイネージ 診断" in client.get("/diag").get_data(as_text=True)
    assert "スクリーンショット" in client.get("/shots").get_data(as_text=True)
    assert "/shots" in client.get("/").get_data(as_text=True)            # 設定画面のメニューから行ける


# ---------------------------------------------------------------- パスワードと保護
@pytest.mark.parametrize("url", ["/scan", "/wifi/list", "/diag/data", "/diag/verify.csv", "/shots/list", "/shots/file/screen_20261013_215945.png"])
def test_protected_reads_need_login(client, url):
    assert client.get(url).status_code == 401


@pytest.mark.parametrize("url", ["/wifi/delete", "/wifi/order", "/save", "/shots/take"])
def test_protected_writes_need_login(client, url):
    assert client.post(url, json={}).status_code == 401


def test_login_then_diag(client, monkeypatch):
    import diagnostics
    monkeypatch.setattr(diagnostics, "diagnose", lambda: {"overall": "ok", "items": []})
    assert client.post("/login", json={"password": "0000"}).status_code == 403
    assert client.post("/login", json={"password": "1048"}).status_code == 200
    r = client.get("/diag/data")
    assert r.status_code == 200 and r.get_json()["overall"] == "ok"


def test_password_from_config(client, monkeypatch):
    monkeypatch.setattr(wp, "_load_config", lambda: {"admin_password": "5678"})
    assert client.post("/login", json={"password": "1048"}).status_code == 403
    assert client.post("/login", json={"password": "5678"}).status_code == 200


def test_lock_after_5_failures(client):
    for _ in range(4):
        assert client.post("/login", json={"password": "x"}).status_code == 403
    assert "60秒ロック" in client.post("/login", json={"password": "x"}).get_data(as_text=True)
    assert client.post("/login", json={"password": "1048"}).status_code == 429     # 正しくてもロック中


# ---------------------------------------------------------------- 登録済み WiFi の読み取り（nmcli -t）
@pytest.mark.parametrize("line, fields", [
    ("abc:802-11-wireless:office:10:yes", ["abc", "802-11-wireless", "office", "10", "yes"]),
    (r"abc:802-11-wireless:my\:wifi:0:no", ["abc", "802-11-wireless", "my:wifi", "0", "no"]),   # SSID に ':'
    (r"abc:802-11-wireless:a\\b:0:no", ["abc", "802-11-wireless", r"a\b", "0", "no"]),
])
def test_split_terse(line, fields):
    assert wp._split_terse(line) == fields


def test_saved_wifi_order_and_flags(monkeypatch):
    show = "\n".join([
        "u1:802-11-wireless:office:10:no",
        "u2:802-11-wireless:setup-hotspot:-10:no",
        "u3:802-3-ethernet:Wired connection 1:-999:yes",          # 有線は一覧に出さない
        r"u4:802-11-wireless:Buffalo-G-52B8:100:yes",
        r"u5:802-11-wireless:my\:home:10:no",
    ])
    ssid = {"u1": "office", "u2": "MyPhone", "u4": "Buffalo-G-52B8", "u5": "my:home"}

    def fake_run(cmd, *a, **k):
        if cmd[:2] == ["nmcli", "-t"]:
            return subprocess.CompletedProcess(cmd, 0, show + "\n", "")
        return subprocess.CompletedProcess(cmd, 0, ssid[cmd[-1]] + "\n", "")
    monkeypatch.setattr(wp.subprocess, "run", fake_run)
    items = wp._saved_wifi()
    assert [w["ssid"] for w in items] == ["Buffalo-G-52B8", "my:home", "office", "MyPhone"]   # 優先度順、テザリングは最後
    assert items[0]["active"] and not items[1]["active"]
    assert items[-1]["hotspot"] and not any(w["hotspot"] for w in items[:-1])


def test_cannot_delete_active_wifi(client, monkeypatch):
    client.post("/login", json={"password": "1048"})
    monkeypatch.setattr(wp, "_saved_wifi", lambda: [{"uuid": "u4", "ssid": "Buffalo", "active": True, "hotspot": False}])
    calls = []
    monkeypatch.setattr(wp.subprocess, "run", lambda cmd, *a, **k: calls.append(cmd))
    r = client.post("/wifi/delete", json={"uuid": "u4"})
    assert r.status_code == 400 and not calls                 # 接続中は消さない（nmcli を呼ばない）



# ---------------------------------------------------------------- スクリーンショット
@pytest.fixture
def shots_dir(tmp_path, monkeypatch):
    import screenshots
    monkeypatch.setattr(screenshots, "SCREENSHOT_DIR", str(tmp_path))
    return tmp_path


def test_shots_take_list_and_file(client, shots_dir, monkeypatch):
    import screenshots

    def fake_take():
        p = shots_dir / "screen_20261013_215945.png"
        p.write_bytes(b"\x89PNG fake")
        return str(p), "表示プログラムの画面"
    monkeypatch.setattr(screenshots, "take", fake_take)
    client.post("/login", json={"password": "1048"})
    r = client.post("/shots/take")
    assert r.status_code == 200 and "screen_20261013_215945.png" in r.get_data(as_text=True)
    d = client.get("/shots/list").get_json()
    assert d["shots"] == ["screen_20261013_215945.png"] and d["max"] == 10
    r = client.get("/shots/file/screen_20261013_215945.png")
    assert r.status_code == 200 and r.mimetype == "image/png" and r.data.startswith(b"\x89PNG")


@pytest.mark.parametrize("name", ["..%2Fconfig.json", "config.json", "screen_x.png", "screen_20261013_215945.png.bak"])
def test_shots_file_only_screenshots(client, shots_dir, name):
    """スクリーンショット以外のファイル（config.json など）は返さない"""
    client.post("/login", json={"password": "1048"})
    assert client.get(f"/shots/file/{name}").status_code == 404


def test_shots_take_failure_message(client, shots_dir, monkeypatch):
    import screenshots
    monkeypatch.setattr(screenshots, "take", lambda: (_ for _ in ()).throw(FileNotFoundError("fb0 なし")))
    client.post("/login", json={"password": "1048"})
    r = client.post("/shots/take")
    assert r.status_code == 500 and "撮れませんでした" in r.get_data(as_text=True)


def test_verify_csv_download(client, monkeypatch):
    """予報の精度の記録を CSV でダウンロード（Excel で開けるよう BOM 付き・ファイル名に Pi の名前と空港）"""
    import verify
    monkeypatch.setattr(verify, "export_csv", lambda: ("obs_time,icao\n2026-10-24 10:00,RJTT\n", 1))
    monkeypatch.setattr(wp, "_load_config", lambda: {"airport": "haneda"})
    assert client.post("/login", json={"password": "1048"}).status_code == 200
    r = client.get("/diag/verify.csv")
    assert r.status_code == 200 and r.headers["Content-Type"].startswith("text/csv")
    assert "_RJTT_" in r.headers["Content-Disposition"] and r.data.startswith("\ufeff".encode("utf-8"))
    assert b"2026-10-24 10:00,RJTT" in r.data


def test_save_layout(client, monkeypatch):
    """表の形は空港と同じくパスワードなしで変えられる。知らない値は断る"""
    saved, cmds = {}, []
    monkeypatch.setattr(wp, "_save_config", lambda u: saved.update(u))
    monkeypatch.setattr(wp.subprocess, "Popen", lambda cmd, *a, **k: cmds.append(cmd))
    r = client.post("/save-layout", json={"table_layout": "insert"})
    assert r.status_code == 200 and saved == {"table_layout": "insert", "day_start_hour": 5} and "restart main01" in cmds[0][-1]
    r = client.post("/save-layout", json={"table_layout": "fixed", "day_start_hour": 5})
    assert r.status_code == 200 and saved["day_start_hour"] == 5
    assert client.post("/save-layout", json={"table_layout": "fixed", "day_start_hour": 4}).status_code == 400
    assert client.post("/save-layout", json={"table_layout": "x"}).status_code == 400


def test_now_page_and_icons_without_login(client, monkeypatch):
    """子機用のページ・データ・アイコンはパスワードなしで見られる。アイコンは番号の名前だけ"""
    import now_page
    assert client.get("/now").status_code == 200 and "今の天気" in client.get("/now").get_data(as_text=True)
    monkeypatch.setattr(now_page, "read", lambda path=None: None)
    assert client.get("/now.json").status_code == 503
    monkeypatch.setattr(now_page, "read", lambda path=None: {"airport": "中部空港"})
    assert client.get("/now.json").get_json()["airport"] == "中部空港"
    assert client.get("/icon/100.png").status_code == 200
    assert client.get("/icon/1000A.png").status_code == 200
    assert client.get("/icon/..%2Fconfig.png").status_code == 404
    assert client.get("/icon/abc.png").status_code == 404


def test_status_has_hostname_for_child_page(client, monkeypatch):
    """子機用のページは「名前.local」で開けるよう、設定画面に Pi の名前を渡す"""
    monkeypatch.setattr(wp, "_hostname", lambda: "raspi2w")
    html = client.get("/").get_data(as_text=True)
    assert ".local:8080/now" in html and "openNow()" in html
    assert "location.href = '/now'" in html                       # ボタンは名前ではなく今のアドレス（IP）で開く


def test_now_json_tells_parent_and_child_numbers(client, monkeypatch):
    """子機用のページの隅に「P112／C125」（親と子機の IP の最後の数字）を出すためのデータ"""
    import now_page
    monkeypatch.setattr(now_page, "read", lambda path=None: {"now": None, "ahead": [], "week": []})
    monkeypatch.setattr(wp, "_hostname", lambda: "raspi2w")
    d = client.get("/now.json", environ_base={"REMOTE_ADDR": "127.0.0.1"}).get_json()
    assert d["peer"]["child"] == "1" and d["peer"]["parent"] == "1" and d["peer"]["host"] == "raspi2w"
    assert wp._ip_tail("192.168.10.125") == "125" and wp._ip_tail("::ffff:192.168.0.5") == "5"
    assert "P' + (pe.parent" in client.get("/now").get_data(as_text=True)


def test_now_page_does_not_use_flex_gap():
    """子機用のページは flex の gap を使わない（iOS 12 の古い iPad では効かず、間隔が詰まる）"""
    assert "gap:" not in wp.NOW_HTML


def test_verify_import_and_autocorrect_csv(client, monkeypatch):
    """ほかの Pi の記録の取り込み（パスワードが必要）と、自動補正の毎日の結果のダウンロード"""
    import io
    import autocorrect
    import verify
    got = {}
    monkeypatch.setattr(verify, "import_csv", lambda text: (got.update(text=text), (5, 2))[1])
    data = {"file": (io.BytesIO("obs_time,icao\n".encode()), "x.csv")}
    assert client.post("/diag/verify-import", data=data, content_type="multipart/form-data").status_code == 401
    client.post("/login", json={"password": "1048"})
    r = client.post("/diag/verify-import", data={"file": (io.BytesIO("obs_time,icao\n".encode()), "x.csv")},
                    content_type="multipart/form-data")
    assert r.status_code == 200 and "5 件" in r.get_data(as_text=True) and got["text"].startswith("obs_time")
    monkeypatch.setattr(verify, "import_csv", lambda text: (_ for _ in ()).throw(ValueError("違う CSV")))
    r = client.post("/diag/verify-import", data={"file": (io.BytesIO(b"a,b\n"), "x.csv")},
                    content_type="multipart/form-data")
    assert r.status_code == 400
    monkeypatch.setattr(autocorrect, "history_csv", lambda: "date,icao\n2026-11-10,RJAA\n")
    r = client.get("/diag/autocorrect.csv")
    assert r.status_code == 200 and b"2026-11-10,RJAA" in r.data
    assert "importRecords()" in client.get("/diag").get_data(as_text=True)


def test_now_page_view_is_chosen_in_settings(client, monkeypatch, tmp_path):
    """子機用のページの表示（今日の天気・サイネージと同じ画面・週間天気）は設定画面で選ぶ。初期値は今日の天気。
    子機のページには切り替えボタンが無い（⚙ だけ）"""
    import now_page
    saved = {}
    monkeypatch.setattr(wp, "_load_config", lambda: dict(saved))
    monkeypatch.setattr(wp, "_save_config", lambda u: saved.update(u))
    monkeypatch.setattr(now_page, "read", lambda path=None: {"now": None, "ahead": [], "week": []})
    assert client.get("/now.json").get_json()["view"] == "card"
    assert client.post("/save-now-view", json={"now_view": "signage"}).status_code == 200 and saved["now_view"] == "signage"
    assert client.get("/now.json").get_json()["view"] == "signage"
    assert client.post("/save-now-view", json={"now_view": "x"}).status_code == 400
    html = client.get("/now").get_data(as_text=True)
    assert "setView(d.view)" in html and "nowView" not in html and "vbtn" not in html and 'aria-label="設定"' in html
    assert "gap:" not in html
    assert 'id="now-view"' in client.get("/").get_data(as_text=True)


def test_screen_image_marks_wanted(client, monkeypatch, tmp_path):
    """サイネージと同じ画面の画像：読まれたら「見られている」印。まだ無ければ 503"""
    import mirror
    monkeypatch.setattr(mirror, "SCREEN_FILE", str(tmp_path / "screen.jpg"))
    monkeypatch.setattr(mirror, "WANT_FILE", str(tmp_path / "wanted"))
    assert client.get("/screen.jpg").status_code == 503 and (tmp_path / "wanted").exists()
    (tmp_path / "screen.jpg").write_bytes(b"\xff\xd8\xff\xe0jpeg")
    r = client.get("/screen.jpg")
    assert r.status_code == 200 and r.headers["Content-Type"].startswith("image/jpeg")



def test_now_page_reloads_itself_when_parent_updated(client, monkeypatch):
    """子機用のページの版を now.json に付け、ページの版と違えば子機が自分で読み込み直す"""
    import now_page
    monkeypatch.setattr(now_page, "read", lambda path=None: {"now": None, "ahead": [], "week": []})
    ver = client.get("/now.json").get_json()["page_ver"]
    html = client.get("/now").get_data(as_text=True)
    assert len(ver) == 8 and f"const PAGE_VER = '{ver}'" in html and "location.reload()" in html


def test_serve_host_listens_on_ipv6_when_available(monkeypatch):
    """IPv6 が使えれば "::"（IPv4 と IPv6 の両方で待つ）、使えなければ "0.0.0.0"（名前で開くと IPv6 の住所が返るため）"""
    import socket

    class OK:
        def __init__(self, *a): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def setsockopt(self, *a): pass
        def bind(self, addr): pass

    class NG(OK):
        def bind(self, addr): raise OSError(97, "Address family not supported")

    monkeypatch.setattr(socket, "socket", OK)
    assert wp.serve_host() == "::"
    monkeypatch.setattr(socket, "socket", NG)
    assert wp.serve_host() == "0.0.0.0"


def test_now_json_gives_parent_ip_and_allows_ip_access(client, monkeypatch):
    """子機は親の IPv4 を覚えておき、名前で引けないときは IP で読む（now.json に parent_ip・どこからでも読める）"""
    import now_page
    monkeypatch.setattr(now_page, "read", lambda path=None: {"now": None, "ahead": [], "week": []})
    r = client.get("/now.json", environ_base={"REMOTE_ADDR": "127.0.0.1"})
    assert r.headers["Access-Control-Allow-Origin"] == "*" and r.get_json()["parent_ip"] == "127.0.0.1"
    html = client.get("/now").get_data(as_text=True)
    assert "localStorage.getItem('parentIp')" in html and "BASE + '/icon/'" in html and "visibilitychange" in html
    assert "if (!BASE && d.page_ver" in html
    assert wp._peer_numbers("::ffff:192.168.1.107")["parent_ip"].count(".") == 3


# ---------------------------------------------------------------- /now の ?view= 指定
_NOW_HARNESS = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[2], 'utf8');
const search = process.argv[3];
const els = {};
function el(id) {
  if (els[id]) return els[id];
  const cls = new Set();
  const o = { id, style: {}, dataset: {}, innerHTML: '', textContent: '', children: [],
    classList: { add: c => cls.add(c), remove: c => cls.delete(c),
      toggle: (c, on) => { if (on === undefined ? !cls.has(c) : on) cls.add(c); else cls.delete(c); },
      contains: c => cls.has(c) },
    addEventListener() {}, appendChild() {}, setAttribute() {} };
  return (els[id] = o);
}
global.document = { getElementById: el, body: el('body'), documentElement: el('html'),
  querySelector: () => el('q'), querySelectorAll: () => [], addEventListener() {}, title: '' };
global.location = { search, hostname: 'tenki.local', port: '8080', reload() {} };
global.localStorage = { getItem: () => null, setItem() {} };
global.fetch = () => Promise.reject(new Error('stub'));
global.setTimeout = () => 0;
global.setInterval = () => 0;
global.window = global;
global.addEventListener = () => {};
process.on('unhandledRejection', () => {});
new Function(src)();
const hidden = id => el(id).classList.contains('hidden');
console.log(JSON.stringify({ vt: hidden('vt'), vc: hidden('vc'), vs: hidden('vs'), scr: el('scr').src || '' }));
"""


@pytest.mark.parametrize("query,shown", [
    ("", "vc"),
    ("?view=card", "vc"),
    ("?view=table", "vt"),
    ("?view=signage", "vs"),
])
def test_now_page_script_runs_with_forced_view(query, shown, tmp_path):
    """?view=signage だと最初の setView が loadScreen → BASE を使うので、BASE の宣言が後ろにあると
    ReferenceError（TDZ）でスクリプト全体が止まり、「準備しています…」のままになる"""
    node = shutil.which("node")
    if not node:
        pytest.skip("node が無い環境")
    import json
    js = "\n".join(re.findall(r"<script>(.*?)</script>", wp.NOW_HTML.replace("__PAGE_VER__", "t"), re.S))
    (tmp_path / "now.js").write_text(js, encoding="utf-8")
    (tmp_path / "h.js").write_text(_NOW_HARNESS, encoding="utf-8")
    r = subprocess.run([node, str(tmp_path / "h.js"), str(tmp_path / "now.js"), query],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    state = json.loads(r.stdout.strip().splitlines()[-1])
    for v in ("vt", "vc", "vs"):
        assert state[v] == (v != shown), (v, state)
    if shown == "vs":
        assert state["scr"].startswith("/screen.jpg?t=")
