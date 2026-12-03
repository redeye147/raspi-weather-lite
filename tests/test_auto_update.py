"""自動更新（auto_update.sh）：家かどうかを、WiFi の名前（SSID）と、ルーターの MAC（gw:…）で見分ける。
ネットワークの状態は、偽の nmcli・ip・ping を PATH の先頭に置いて作る（実機は要らない）"""
import os
import shutil
import stat
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

STUBS = {
    "nmcli": '#!/bin/bash\n[ -n "$STUB_SSID" ] && { echo "yes:$STUB_SSID"; echo "no:other"; }\nexit 0\n',
    "ip": '#!/bin/bash\n'
          'if [ "$1 $2 $3 $4" = "-4 route show default" ]; then [ -n "$STUB_GW" ] && echo "default via 192.168.1.1 dev eth0"; exit 0; fi\n'
          'if [ "$1 $2" = "neigh show" ]; then [ -n "$STUB_GWMAC" ] && echo "192.168.1.1 dev eth0 lladdr $STUB_GWMAC REACHABLE"; exit 0; fi\n'
          'exit 0\n',
    "ping": "#!/bin/bash\nexit 0\n",
    "sleep": "#!/bin/bash\nexit 0\n",
    "runuser": "#!/bin/bash\nexit 0\n",
}


@pytest.fixture
def env(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    shutil.copy(os.path.join(ROOT, "auto_update.sh"), repo / "auto_update.sh")
    (repo / "update.sh").write_text('#!/bin/bash\necho "$@" >> "%s/update_called"\n' % tmp_path)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, body in STUBS.items():
        f = bindir / name
        f.write_text(body)
        f.chmod(f.stat().st_mode | stat.S_IEXEC)
    e = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", AUTO_UPDATE_PHASE=str(tmp_path / "phase"),
             AUTO_UPDATE_WAIT_LOOPS="2", STUB_SSID="", STUB_GW="", STUB_GWMAC="")
    return tmp_path, repo, e


def run(repo, e, *args, **extra):
    e = dict(e, **extra)
    return subprocess.run(["bash", str(repo / "auto_update.sh"), *args], env=e, capture_output=True, text=True)


def updated(tmp):
    f = tmp / "update_called"
    return f.read_text().split() if f.exists() else None


def test_wired_home_lan_is_recognised_by_router_mac(env):
    tmp, repo, e = env
    (repo / "auto_update_ssids.txt").write_text("HomeWifi\r\ngw:AA:BB:CC:DD:EE:FF\r\n")     # 大文字・CRLF でも一致
    p = run(repo, e, STUB_GW="1", STUB_GWMAC="aa:bb:cc:dd:ee:ff")
    assert p.returncode == 0 and updated(tmp) == ["--auto"], p.stderr
    assert "ルーター aa:bb:cc:dd:ee:ff" in p.stdout


def test_wired_other_network_is_not_updated_and_does_not_wait(env):
    tmp, repo, e = env
    (repo / "auto_update_ssids.txt").write_text("gw:aa:bb:cc:dd:ee:ff\n")
    run(repo, e, STUB_GW="1", STUB_GWMAC="11:22:33:44:55:66")
    assert updated(tmp) is None


def test_wifi_ssid_still_works_exactly_as_before(env):
    tmp, repo, e = env
    (repo / "auto_update_ssids.txt").write_text("HomeWifi\n")
    run(repo, e, STUB_SSID="HomeWifi", STUB_GW="1", STUB_GWMAC="11:22:33:44:55:66")
    assert updated(tmp) == ["--auto"]


def test_other_wifi_is_not_updated(env):
    tmp, repo, e = env
    (repo / "auto_update_ssids.txt").write_text("HomeWifi\ngw:aa:bb:cc:dd:ee:ff\n")
    run(repo, e, STUB_SSID="SiteWifi", STUB_GW="1", STUB_GWMAC="11:22:33:44:55:66")
    assert updated(tmp) is None


def test_ssid_only_registry_does_not_match_a_wired_lan(env):
    """SSID だけを登録している Pi は、有線 LAN では更新しない（今までどおり）"""
    tmp, repo, e = env
    (repo / "auto_update_ssids.txt").write_text("HomeWifi\n")
    run(repo, e, STUB_GW="1", STUB_GWMAC="aa:bb:cc:dd:ee:ff")
    assert updated(tmp) is None


def test_no_network_means_no_update(env):
    tmp, repo, e = env
    (repo / "auto_update_ssids.txt").write_text("HomeWifi\ngw:aa:bb:cc:dd:ee:ff\n")
    assert run(repo, e).returncode == 0 and updated(tmp) is None


def test_add_here_registers_ssid_and_router_once(env):
    tmp, repo, e = env
    p = run(repo, e, "--add-here", STUB_SSID="HomeWifi", STUB_GW="1", STUB_GWMAC="AA:BB:CC:DD:EE:FF")
    assert p.returncode == 0 and "追加: WiFi「HomeWifi」" in p.stdout and "gw:aa:bb:cc:dd:ee:ff" in p.stdout
    assert (repo / "auto_update_ssids.txt").read_text().split() == ["HomeWifi", "gw:aa:bb:cc:dd:ee:ff"]
    p2 = run(repo, e, "--add-here", STUB_SSID="HomeWifi", STUB_GW="1", STUB_GWMAC="aa:bb:cc:dd:ee:ff")
    assert "すでに登録済み" in p2.stdout
    assert len((repo / "auto_update_ssids.txt").read_text().split()) == 2        # 重ねて書かない
    assert updated(tmp) is None                                                  # 登録だけで、更新はしない


def test_add_here_without_network_writes_nothing(env):
    tmp, repo, e = env
    p = run(repo, e, "--add-here")
    assert p.returncode == 1 and not (repo / "auto_update_ssids.txt").exists()


def test_wired_only_registration_is_enough_for_start_sh(env):
    """start.sh は auto_update_ssids.txt が空でないときだけ動く。登録が gw: だけでも空ではない"""
    tmp, repo, e = env
    run(repo, e, "--add-here", STUB_GW="1", STUB_GWMAC="aa:bb:cc:dd:ee:ff")
    assert os.path.getsize(repo / "auto_update_ssids.txt") > 0
