"""Pi に配る設定ファイルと、それを配置する setup.sh / update.sh の対応"""
import configparser
import os

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(path):
    with open(os.path.join(REPO, path), encoding="utf-8") as f:
        return f.read()


def test_wifi_powersave_off():
    """WiFi の省電力を切る（NetworkManager の wifi.powersave = 2）"""
    c = configparser.ConfigParser()
    c.read_string(_read("wifi_setup/nm-wifi-powersave-off.conf"))
    sec = c["connection-wifi-powersave-off"]
    assert sec["match-device"] == "type:wifi" and sec["wifi.powersave"] == "2"


def test_journal_persistent_with_limit():
    """ログを SD にも保存（前回の起動の記録を見られる）。書き込みを抑えるため上限あり"""
    c = configparser.ConfigParser()
    c.read_string(_read("wifi_setup/journald-persistent.conf"))
    assert c["Journal"]["Storage"] == "persistent" and c["Journal"]["SystemMaxUse"] == "50M"


@pytest.mark.parametrize("script", ["update.sh", "setup.sh"])
@pytest.mark.parametrize("src, dest", [
    ("wifi_setup/nm-wifi-powersave-off.conf", "/etc/NetworkManager/conf.d/98-wifi-powersave-off.conf"),
    ("wifi_setup/journald-persistent.conf", "/etc/systemd/journald.conf.d/99-persistent.conf"),
    ("wifi_setup/nm-wired-lower-priority.conf", "/etc/NetworkManager/conf.d/98-wired-lower-priority.conf"),
])
def test_scripts_install_config(script, src, dest):
    """setup.sh（新しい Pi）と update.sh（既存の Pi）の両方が同じ設定を配置する"""
    s = _read(script)
    assert f'"$REPO_DIR/{src}" {dest}' in s


@pytest.mark.parametrize("script", ["update.sh", "setup.sh"])
def test_scripts_prepare_journal_dir(script):
    s = _read(script)
    assert "mkdir -p /var/log/journal /etc/systemd/journald.conf.d" in s
    assert "systemctl restart systemd-journald" in s
    assert "journalctl --flush" in s          # 設定した起動のログも SD に書き出す（無いと次の再起動で消える）


@pytest.mark.parametrize("script", ["update.sh", "setup.sh"])
def test_scripts_offer_setup_hotspot(script):
    """未登録の Pi では設定用テザリング（setup-hotspot）の登録を聞く。再起動の質問より前に"""
    s = _read(script)
    assert 'grep -Fxq "setup-hotspot"' in s
    assert '"$REPO_DIR/wifi_setup/add_setup_hotspot.sh"' in s
    assert s.index("add_setup_hotspot.sh") < s.index("今すぐ再起動しますか")


def test_add_setup_hotspot_keeps_secret_out_of_args():
    """パスワードはコマンド引数ではなく、画面に出さない入力（read -s）で受け取る"""
    s = _read("wifi_setup/add_setup_hotspot.sh")
    assert "read -r -s -p" in s and "autoconnect-priority -10" in s


# ---------------------------------------------------------------- 起動時の自動更新（家の WiFi のとき）
def test_update_auto_mode_never_asks_or_restarts_display():
    """update.sh --auto は質問をせず（起動中に止まらない）、表示プログラムも再起動しない（start.sh が続けて起動する）"""
    s = _read("update.sh")
    assert '[ "${1:-}" = "--auto" ] && AUTO=1' in s
    for prompt in ("今すぐ再起動しますか", "今ここで登録しますか"):
        i = s.index(prompt)
        guard = s.rfind('[ "$AUTO" = 1 ] && exit 0', 0, i) if "再起動" in prompt else s.rfind('[ "$AUTO" = 0 ]', 0, i)
        assert guard != -1, prompt
    restart = s.index("sudo systemctl restart main01")
    assert s.rfind('if [ "$AUTO" = 1 ]; then', 0, restart) > s.index("[3/5]")
    assert 'runuser -u "$OWNER" -- /usr/bin/git' in s   # root で動いても git はリポジトリの持ち主（Pi Zero は pi）として


def test_start_sh_auto_update_only_on_listed_wifi_once_per_boot():
    """家の WiFi のときだけ起動ごとに 1 回、表示の前に更新する。その間は「更新しています」の画面を出し、
    更新が終わって画面を手放してから表示プログラムを起動する（更新と表示を同時に動かさない）"""
    s = _read("start.sh")
    assert 'AUTO_SSIDS="$REPO/auto_update_ssids.txt"' in s
    assert "/run/raspi-weather-auto-updated" in s          # 再起動で消える目印：起動ごとに 1 回だけ
    assert "systemd-run" not in s                          # 裏では動かさない
    i_splash, i_update = s.index("update_splash.py"), s.index('bash "$REPO/auto_update.sh"')
    i_kill, i_exec = s.index('kill -TERM "$splash"'), s.index("exec /usr/bin/python3")
    assert s.index("SDL_VIDEODRIVER=kmsdrm") < i_splash < i_update < i_kill < i_exec
    a = _read("auto_update.sh")
    assert 'timeout 600 bash "$REPO/update.sh" --auto' in a
    assert 'grep -Fxq -- "$ssid"' in a                     # 書いた SSID と完全一致のときだけ
    assert "systemctl restart main01" not in a
    assert "auto_update_ssids.txt" in _read(".gitignore")  # SSID は公開リポジトリに入れない


def test_update_splash_draws_each_phase(tmp_path, monkeypatch):
    """更新中の画面：WiFi の確認・更新・終わりの文が出る（描くだけ。画面は dummy）"""
    import os as _os
    _os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
    import pygame
    import fb_display
    import update_splash
    pygame.display.init()
    pygame.font.init()
    screen = pygame.display.set_mode((1280, 720))
    monkeypatch.setattr(fb_display, "present", lambda s: None)
    for ph in ("wifi", "update", "done", ""):
        f = tmp_path / "phase"
        f.write_text(ph)
        monkeypatch.setattr(update_splash, "PHASE_FILE", str(f))
        update_splash.draw(screen, started=0, now=42)
    assert update_splash.phase() == "wifi"                 # 空なら WiFi の確認中とみなす


def test_update_moves_old_default_interval_to_one_hour():
    """以前の既定（2 時間）のままの Pi は、update.sh で 1 時間に。ほかの値はそのまま"""
    s = _read("update.sh")
    assert 'if float(c.get("interval_hours", 2.0)) == 2.0:' in s and 'c["interval_hours"] = 1.0' in s
    assert '"interval_hours": 1.0' in _read("setup.sh") and '"interval_hours": 1.0' in _read("config.example.json")


@pytest.mark.parametrize("script", ["update.sh", "setup.sh"])
def test_scripts_turn_off_hdmi_audio(script):
    assert 'wifi_setup/hdmi_noaudio.sh"' in _read(script)


@pytest.mark.parametrize("before, after", [
    ("dtoverlay=vc4-kms-v3d\n", "dtoverlay=vc4-kms-v3d,noaudio\n"),
    ("[all]\ndtoverlay=vc4-kms-v3d,cma-128  # gpu\n", "[all]\ndtoverlay=vc4-kms-v3d,cma-128,noaudio  # gpu\n"),
    ("dtoverlay=vc4-kms-v3d,noaudio\n", "dtoverlay=vc4-kms-v3d,noaudio\n"),          # 2 回目は何もしない
    ("#dtoverlay=vc4-kms-v3d\ndtparam=audio=on\n", "#dtoverlay=vc4-kms-v3d\ndtparam=audio=on\n"),   # コメントの行は触らない
    ("dtoverlay=vc4-fkms-v3d\n", "dtoverlay=vc4-fkms-v3d,noaudio\n"),
])
def test_hdmi_noaudio(tmp_path, before, after):
    import subprocess
    cfg = tmp_path / "config.txt"
    cfg.write_text(before)
    subprocess.run(["bash", os.path.join(REPO, "wifi_setup/hdmi_noaudio.sh"), str(cfg)], check=True, capture_output=True)
    assert cfg.read_text() == after
    subprocess.run(["bash", os.path.join(REPO, "wifi_setup/hdmi_noaudio.sh"), str(cfg)], check=True, capture_output=True)
    assert cfg.read_text() == after


def test_config_json_not_tracked_and_update_leaves_it_alone():
    """config.json（Pi ごとの設定）は git で管理しない。update.sh は管理していないときは消したり戻したりしない
    （表示プログラムを先に起動する自動更新で、その間に既定の中部国際空港を読んでしまった。2026-10-25 の 112）"""
    import subprocess
    tracked = subprocess.run(["git", "-C", REPO, "ls-files", "config.json"], capture_output=True, text=True).stdout
    assert tracked.strip() == ""
    assert "config.json" in _read(".gitignore").splitlines()
    u = _read("update.sh")
    assert 'rm -f "$CFG"' not in u
    assert u.count('[ "$CFG_TRACKED" = 1 ] && [ -f "$CFG_BAK" ] && cp "$CFG_BAK" "$CFG"') == 3


@pytest.mark.parametrize("script", ["update.sh", "setup.sh"])
def test_scripts_make_avahi_ipv4_only(script):
    assert 'wifi_setup/avahi_ipv4.sh"' in _read(script)


@pytest.mark.parametrize("before, must", [
    ("[server]\nuse-ipv4=yes\nuse-ipv6=yes\n\n[publish]\n#publish-aaaa-on-ipv4=yes\npublish-workstation=yes\n",
     ["use-ipv6=no", "publish-aaaa-on-ipv4=no", "use-ipv4=yes", "publish-workstation=yes"]),
    ("[server]\nuse-ipv4=yes\n\n[publish]\npublish-hinfo=no\n", ["use-ipv6=no", "publish-aaaa-on-ipv4=no"]),   # 行が無い
    ("[server]\nuse-ipv6=no\n[publish]\npublish-aaaa-on-ipv4=no\n", ["use-ipv6=no", "publish-aaaa-on-ipv4=no"]),
])
def test_avahi_ipv4(tmp_path, before, must):
    import subprocess
    conf = tmp_path / "avahi-daemon.conf"
    conf.write_text(before)
    run = lambda: subprocess.run(["bash", os.path.join(REPO, "wifi_setup/avahi_ipv4.sh"), str(conf), "--no-restart"],
                                 check=True, capture_output=True, text=True)
    run()
    text = conf.read_text()
    for m in must:
        assert m in text.splitlines(), (m, text)
    assert "use-ipv6=yes" not in text
    assert text.index("use-ipv6=no") < text.index("[publish]") < text.index("publish-aaaa-on-ipv4=no")
    run()
    assert conf.read_text() == text                                     # 2 回目は何も変えない


@pytest.mark.parametrize("script", ["update.sh", "setup.sh"])
def test_scripts_install_tenki_alias(script):
    s = _read(script)
    assert "tenki-alias.service" in s and "avahi-utils" in s


def test_mdns_alias_publishes_current_ipv4(tmp_path):
    """共通の呼び名：今の IPv4 で tenki.local を名乗る（avahi-publish -a -R tenki.local <IP>）"""
    import subprocess
    import time
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    log = tmp_path / "published"
    (bin_ / "ip").write_text("#!/bin/bash\necho '1.1.1.1 via 192.168.29.1 dev wlan0 src 192.168.29.56 uid 0'\n")
    (bin_ / "avahi-publish").write_text(f"#!/bin/bash\necho \"$@\" >> {log}\nsleep 30\n")
    for f in bin_.iterdir():
        f.chmod(0o755)
    env = dict(os.environ, PATH=f"{bin_}:{os.environ['PATH']}", MDNS_CHECK_S="1")
    p = subprocess.Popen(["bash", os.path.join(REPO, "wifi_setup/mdns_alias.sh")], env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    time.sleep(2.5)
    p.terminate()
    out, _ = p.communicate(timeout=5)
    assert "tenki.local を 192.168.29.56 で名乗ります" in out
    assert log.read_text().strip().splitlines()[0] == "-a -R tenki.local 192.168.29.56"
    assert len(log.read_text().strip().splitlines()) == 1             # 名乗り続けている間は名乗り直さない


def test_update_reexecs_itself_when_changed():
    """update.sh が取ってきたコードで新しくなったら、新しい update.sh でやり直す（1 回だけ）"""
    s = _read("update.sh")
    assert 'SELF_SUM=$(md5sum "$REPO_DIR/update.sh"' in s
    assert 'UPDATE_REEXEC=1 exec bash "$REPO_DIR/update.sh" "$@"' in s and '[ -z "$UPDATE_REEXEC" ]' in s
    assert s.index("SELF_SUM=") < s.index("git pull --ff-only") < s.index("UPDATE_REEXEC=1 exec")


def test_scripts_do_not_hardcode_home_pi():
    """置き場所とユーザーを決め打ちにしない（Raspberry Pi 4 の 2 画面機は /home/pi4b など）"""
    for name in ("update.sh", "setup.sh", "start.sh", "auto_update.sh"):
        s = _read(name)
        lines = [l.split("#")[0] for l in s.splitlines() if not l.lstrip().startswith("#")]
        lines = [l for l in lines if "/home/pi" in l and "main01\\.py" not in l]
        assert not lines, (name, lines)
    assert "install_unit main01.service" in _read("update.sh") and "install_unit main01.service" in _read("setup.sh")
    assert 'runuser -u "$OWNER"' in _read("update.sh")


def test_install_lib_detects_repo_and_owner(tmp_path):
    import shutil
    import subprocess
    d = tmp_path / "home" / "pi4b" / "raspi-weather-lite"
    d.mkdir(parents=True)
    shutil.copy(os.path.join(REPO, "install_lib.sh"), d / "install_lib.sh")
    (d / "main01.service").write_text("ExecStart=/home/pi/raspi-weather-lite/start.sh\n")
    out = subprocess.run(["bash", "-c", f". {d}/install_lib.sh; echo $REPO_DIR; echo $DESKTOP"],
                         capture_output=True, text=True, check=True).stdout.split()
    assert out[0] == str(d) and out[1] in ("0", "1")


@pytest.mark.parametrize("script", ["update.sh", "setup.sh"])
def test_desktop_machine_keeps_hdmi_audio_and_startx(script):
    """デスクトップで動く機械（Pi 4 の 2 画面）では HDMI の音声と startx を触らない"""
    s = _read(script)
    assert '[ "$DESKTOP" = 1 ] || sudo bash "$REPO_DIR/wifi_setup/hdmi_noaudio.sh"' in s

def test_main01_service_runs_start_sh_via_bash():
    """起動は bash 経由。start.sh に実行権が無くても失敗しない（更新で実行権が外れ、再起動で status=203/EXEC になった。2026-11-23）"""
    lines = [l for l in _read("main01.service").splitlines() if l.startswith("ExecStart=")]
    assert len(lines) == 1, lines
    assert lines[0].startswith("ExecStart=/bin/bash ") and lines[0].endswith("/start.sh"), lines[0]


def test_start_sh_and_update_sh_are_executable_in_git():
    """git の記録でも start.sh・update.sh に実行権を付けておく（git pull で入れ替わっても外れないように）"""
    import shutil
    import subprocess
    if not shutil.which("git") or not os.path.isdir(os.path.join(REPO, ".git")):
        pytest.skip("git の作業ツリーではない")
    out = subprocess.run(["git", "ls-files", "-s", "start.sh", "update.sh"], cwd=REPO,
                         capture_output=True, text=True, check=True).stdout.split("\n")
    modes = {l.split("\t")[1]: l.split()[0] for l in out if l.strip()}
    assert modes == {"start.sh": "100755", "update.sh": "100755"}, modes


def test_start_sh_uses_dummy_audio_in_every_display_mode():
    """音は使わないので、X11 でも kmsdrm でも SDL の音の出力はダミー（ALSA の underrun 警告でログが膨らむのを防ぐ）"""
    s = _read("start.sh")
    i = s.index("export SDL_AUDIODRIVER=dummy")
    assert i < s.index("systemctl get-default")                    # モードの分岐より前（全モードで効く）
    assert s.count("SDL_AUDIODRIVER") == 1
