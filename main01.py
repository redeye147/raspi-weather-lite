#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
main01.py
- flip/update は main 側で 1回だけ
- KEN画像は main 側で常時表示（12時は ken6）
- KENロードは display確立（set_mode）後に実行（surface invalid 対策）
- 天気取得はバックグラウンドスレッドで実行（メインループのハング防止）
- 起動時スプラッシュ画面（フェードイン/アウト・ローディングステップ・バージョン表示）
"""

import autocorrect
import bootcheck
import mirror
import quake as quake_mod
import sys
import os
import signal
# SDL が SIGTERM/SIGINT を横取りして「QUIT イベント」に変えると、run_forever が main() を
# やり直してしまい systemd の停止（再起動・シャットダウン時）が 90 秒のタイムアウトまで待たされる。
# pygame を import する前に SDL のシグナル処理を無効にし、Python 側で即終了させる。
os.environ["SDL_NO_SIGNAL_HANDLERS"] = "1"
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

import pygame
import argparse
import datetime
import json
import time
import shutil
import logging
import logging.handlers
import traceback
import socket
import requests
import psutil
import subprocess
import threading

import fb_display
from netretry import get_with_retry
from fb_display import init_display, present, present_rect
import anim_icons
import fetch_rainnow
import fetch_rainfcst
import fc_blend
import table_cols
import now_page
import taf as taf_mod
import obs_now
import verify
import weather_draw
from header import draw_header
from weather_draw import draw_weather
from fetch_wbgt import level_for, start_fetch_in_background as start_wbgt_fetch
from fetch_thunder import (ThunderState, start_fetch_in_background as start_thunder_fetch,
                           FETCH_INTERVAL_MIN as THUNDER_INTERVAL_MIN)
from startup import boot_log, wait_time_sync, save_snapshot, load_snapshot
from splash import run_splash
import aviation
from decisions import (decide_snapshot, should_fetch_2350, should_fetch_0600,
                       periodic_fetch_action, retry_base_after_failure, retry_delay_min, show_fetch_error,
                       STARTUP_REFRESH_DELAY_S, startup_refresh_action,
                       aviation_fetch_due, aviation_band_visible,
                       wbgt_fetch_due, wbgt_off_season, wbgt_badge_visible)
from screens import show_ap_screen, show_hotspot_announce, draw_conn_label, show_no_dongle_screen
from netstate import (
    get_connection_kind,
    is_network_connected,
    wired_cable_status,
    stop_ap_mode,
    is_ap_mode_active,
    has_wlan1,
    trigger_ap_mode,
    get_setup_hotspot_ssid,
    network_snapshot,
    try_reconnect_wifi,
)
from utils import get_sunrise_sunset_str, build_work_summary, JST, get_local_ip, make_qr_surface, get_target_datetimes, select_table
from utils import wait_ms as _wait_ms
from utils import get_cpu_temp, format_cpu_status, clear_font_cache
from header import _plane_cache
from jma_alerts import get_overview_and_warning, fetch_warnings_r8

from config import AIRPORT_CONFIG, LOG_FILE, ICON_DIR, BASE_FONT, SCREENSHOT_REQUEST, STATUS_FILE

from fetch_weather import (
    load_cached_weather,
    WeatherFetcher,
)


# 起動高速化：古い警報・WBGT を起動何秒後に取得するか（画面表示を優先）
DEFER_INITIAL_FETCH_S = 20


socket.setdefaulttimeout(15)


# ==========================================================
# gitバージョン情報取得（起動敢1回）
# ==========================================================
def get_git_version_str():
    try:
        cwd = os.path.dirname(os.path.abspath(__file__))
        env = os.environ.copy()
        env["GIT_CONFIG_COUNT"] = "1"
        env["GIT_CONFIG_KEY_0"] = "safe.directory"
        env["GIT_CONFIG_VALUE_0"] = cwd
        hash_ = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=cwd, stderr=subprocess.DEVNULL, env=env
        ).decode().strip()
        ts = subprocess.check_output(
            ["git", "log", "-1", "--format=%ct"],
            cwd=cwd, stderr=subprocess.DEVNULL, env=env
        ).decode().strip()
        date_ = datetime.datetime.fromtimestamp(int(ts), JST).strftime("%Y-%m-%d %H:%M")
        return f"{hash_}  {date_}"
    except Exception:
        return ""


# ==========================================================
# ログローテーション
# ==========================================================
def setup_logging():
    log_path = LOG_FILE
    handler = logging.handlers.TimedRotatingFileHandler(
        log_path, when="midnight", backupCount=7, encoding="utf-8"
    )
    formatter = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")
    handler.setFormatter(formatter)
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    if root_logger.handlers:
        root_logger.handlers.clear()
    root_logger.addHandler(handler)


# ==========================================================
# 待機時間（時計の分替わりに合わせる）
# ==========================================================
def _ms_until_next_check(max_ms: int = 10000) -> int:
    """最大 max_ms 待つが、分替わりをまたぐ場合は次の :00 直後に起きる（時計表示の遅れ防止）"""
    now = datetime.datetime.now(JST)
    to_next_min = (60 - now.second) * 1000 - now.microsecond // 1000 + 50
    return max(50, min(max_ms, to_next_min))


def load_ken_image(path: str, scale_h: int = 100) -> pygame.Surface:
    img = pygame.image.load(path).convert_alpha()
    w, h = img.get_size()
    if h <= 0:
        raise ValueError(f"Invalid image size: {img.get_size()} for {path}")
    scale_w = int(w * (scale_h / h))
    return pygame.transform.smoothscale(img, (scale_w, scale_h))


# ==========================================================
# メイン
# ==========================================================
def main():
    print("=== MAIN START ===", flush=True)
    boot_log("main01 開始")
    setup_logging()
    bootcheck.start_in_background()     # 前回は突然電源が切れたか（起動ごとに 1 回。2 分後に裏で調べる）
    # run_forever は失敗後に pygame.quit() してから main() をやり直す。前回のフォント・描画の
    # キャッシュを使うと Segmentation fault で落ちるので、毎回捨ててから始める
    clear_font_cache()
    _plane_cache.clear()

    import json as _json
    _cfg_path = os.path.join(os.path.dirname(__file__), "config.json")
    _default_airport = "centrair"
    _default_interval = 1.0
    _show_aviation_band = SHOW_AVIATION_BAND
    _show_runway = True             # 風の矢印の下に滑走路を描く（config.json に "show_runway": false で止める）
    _table_layout = "fixed"         # 今日の天気の表の形（config.json の "table_layout"。table_cols.LAYOUTS）
    _day_start = 5                  # 表を今日の 06 時始まりにする時刻（config.json の "day_start_hour"。標準 5・6 も可）
    try:
        _cfg = _json.load(open(_cfg_path))
        _default_airport = _cfg.get("airport", "centrair")
        _default_interval = float(_cfg.get("interval_hours", 1.0))
        _show_aviation_band = bool(_cfg.get("show_aviation_band", SHOW_AVIATION_BAND))
        _show_runway = bool(_cfg.get("show_runway", True))
        _table_layout = _cfg.get("table_layout", "fixed")
        _day_start = int(_cfg.get("day_start_hour", 5))
    except Exception:
        pass

    parser = argparse.ArgumentParser()
    parser.add_argument("--airport",
        choices=["narita", "haneda", "centrair", "kanku", "chitose", "fukuoka", "naha"],
        default=_default_airport)
    parser.add_argument("--jma", action="store_true", default=True)
    parser.add_argument("--interval-hours", type=float, default=_default_interval)
    parser.add_argument("--no-hdmi-refresh", action="store_true")
    parser.add_argument("--test-case", type=int, choices=[3, 4], default=None,
                        help="テスト用: 3=QR設定画面, 4=ドングル未接続画面 を強制表示（ESCで終了）")
    parser.add_argument("--wbgt-test", type=float, default=None, metavar="WBGT",
                        help="WBGT値(℃)を指定してバッジをテスト（例: --wbgt-test 35）")
    parser.add_argument("--wbgt-alert", action="store_true",
                        help="熱中症警戒アラートバナーを強制表示")
    parser.add_argument("--no-anim", action="store_true",
                        help="今の時間帯の天気アイコンを動かさない（静止画のまま）")
    parser.add_argument("--thunder-test", choices=["near", "watch"], default=None,
                        help="雷の帯をテスト表示（near=雷接近 10km 以内 / watch=雷注意 20km 以内）")
    parser.add_argument("--quake-test", nargs="?", const="5+", default=None,
                        choices=["1", "2", "3", "4", "5-", "5+", "6-", "6+", "7"],
                        help="地震の帯をテスト表示（震度。省略すると 5+＝5 強。例 --quake-test 3）")
    parser.add_argument("--render",
                        choices=["auto", "kmsdrm", "fb0", "x11"], default="auto",
                        help="描画モード（既定: auto = kmsdrm を試し失敗時に fb0 へフォールバック）")
    args, unknown = parser.parse_known_args()

    airport = args.airport
    cfg = AIRPORT_CONFIG.get(airport)
    if not cfg:
        raise ValueError("未対応 airport")

    AIRPORT_LABELS = {
        "narita":   "成田空港",
        "haneda":   "羽田空港",
        "centrair": "中部空港",
        "kanku":    "関西空港",
        "chitose":  "新千歳空港",
        "fukuoka":  "福岡空港",
        "naha":     "那覇空港",
    }
    airport_label = AIRPORT_LABELS.get(airport, airport)
    logging.info(f"起動: airport={airport} interval={args.interval_hours}h")

    os.environ["SDL_VIDEO_WINDOW_POS"] = "0,0"
    os.environ["SDL_VIDEO_CENTERED"] = "0"
    os.environ["SDL_VIDEO_MINIMIZE_ON_FOCUS_LOSS"] = "0"

    # 描画モードを自動判定（auto: kmsdrm を検証 → 失敗時 offscreen+fb0）
    global ANIMATE
    ANIMATE = ANIMATE and not args.no_anim
    screen = init_display(args.render, allow_headless=True)
    boot_log(f"描画初期化完了 mode={fb_display.RENDER_MODE}")
    if fb_display.RENDER_MODE == "headless":
        # HDMI が無くても天気・警報・WBGT・雷・METAR の取得と保存は続ける（つないだ瞬間から最新で表示できるように）
        logging.warning("画面出力なし（HDMI 未接続）→ 画面なしで天気などの取得を続ける。HDMI をつなぐと自動で表示を始める")
    last_display_check = time.time()

    if not pygame.display.get_init():
        driver = os.environ.get("SDL_VIDEODRIVER", "(unset)")
        raise RuntimeError(
            f"pygame display init failed (SDL_VIDEODRIVER={driver}). "
            "DRM デバイスが使用中か、ドライバが見つかりません。"
        )

    pygame.display.set_caption("Weather Signage")
    width, height = screen.get_size()

    if args.test_case is not None:
        if args.test_case == 3:
            show_ap_screen(screen)
        else:
            show_no_dongle_screen(screen, get_setup_hotspot_ssid())
        while True:
            _wait_ms(200)
            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    pygame.quit(); return
                if event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
                    pygame.quit(); return

    if not is_network_connected() or is_ap_mode_active():
        hotspot_ssid = get_setup_hotspot_ssid()
        last_screen = None
        connected_streak = 0
        wait_start = time.time()
        last_state = None
        logging.warning("起動時にネットワーク未接続 → 接続を待機（画面は「ネットワークに接続できません」）")
        log_network_snapshot("待機開始")
        next_snapshot = time.time() + NETWAIT_SNAPSHOT_EVERY_S
        next_reconnect = time.time() + NETWAIT_RECONNECT_AFTER_S
        while True:
            connected = is_network_connected()
            ap = is_ap_mode_active()
            waited = time.time() - wait_start
            if not connected and time.time() >= next_snapshot:
                log_network_snapshot(f"待機 {waited / 60:.0f}分")
                # 最初の 10 分は 1 分ごと、その後は 5 分ごと（ログが膨らみすぎないように）
                next_snapshot = time.time() + (NETWAIT_SNAPSHOT_EVERY_S if waited < 600 else 300)
            if not connected and not ap and not has_wlan1() and time.time() >= next_reconnect:
                # NetworkManager が接続の失敗で再試行を止めていることがあるので、探し直して接続し直させる
                logging.warning(f"[netwait] {waited / 60:.0f}分つながらない → WiFi を探し直して再接続: {try_reconnect_wifi()}")
                next_reconnect = time.time() + NETWAIT_RECONNECT_EVERY_S
            # 待機中の状態が変わったときだけ記録（画面を見ていなくても後でログで確認できるように）
            state = (f"接続={'あり' if connected else 'なし'} LANケーブル={'あり' if wired_cable_status() else 'なし'} "
                     f"設定モード={'中' if ap else '-'} ドングル={'あり' if has_wlan1() else 'なし'}")
            if state != last_state:
                boot_log(f"ネットワーク待機 {state}")
                last_state = state
            if connected and not ap:
                boot_log(f"ネットワーク待機終了（{time.time() - wait_start:.0f}秒待機）")
                if time.time() - wait_start >= 60:      # 長く待ったときは診断ページの「直近の警告」に出す
                    logging.warning(f"起動時のネットワーク待機が {(time.time() - wait_start) / 60:.0f}分 続いた後に接続")
                log_network_snapshot("待機終了（つながった状態）")
                break
            if is_ap_mode_active():
                # 設定モード中でも有線/WiFi で IP が取れたら（2回連続＝約10秒）自動で設定モードを終える
                connected_streak = connected_streak + 1 if connected else 0
                if connected_streak == 2:
                    boot_log("設定モード中に接続を検出 → 設定モードを終了")
                    stop_ap_mode()
                show_ap_screen(screen)
                last_screen = "ap"
            elif has_wlan1():
                trigger_ap_mode()
                show_ap_screen(screen)
                last_screen = "ap"
            else:
                # 画面が変わるときだけ描き直す（fb0 では全面描画が重いため）
                cur = ("nodongle", wired_cable_status())
                if cur != last_screen:
                    show_no_dongle_screen(screen, hotspot_ssid, cur[1])
                    last_screen = cur
            _wait_ms(5000)
            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    pygame.quit(); return

    cpu_text = "--"
    cpu_samples = []
    last_cpu_update = 0
    psutil.cpu_percent(interval=None)
    icon_cache = {}

    git_version_str = get_git_version_str()
    git_surf = None
    if git_version_str:
        git_font = pygame.font.Font(BASE_FONT, 16)
        git_surf = git_font.render(git_version_str, True, (150, 150, 150))

    _local_ip = get_local_ip()
    qr_surf = make_qr_surface(f"http://{_local_ip}:8080/now", max_size=54)   # 子機用のページへ（設定は右上の ⚙ から） if _local_ip else None

    # 設定用テザリングで仮接続している場合は、手順を 30 秒案内してから天気画面へ
    conn_kind = get_connection_kind()
    boot_log(f"接続 {conn_kind or '未接続'}")
    on_hotspot = conn_kind == "hotspot"
    if on_hotspot:
        logging.info("設定用テザリングで仮接続中")
        if not show_hotspot_announce(screen, _local_ip, get_setup_hotspot_ssid()):
            pygame.quit(); return

    KEN1_PATH = os.path.join(ICON_DIR, "ken1.png")
    KEN6_PATH = os.path.join(ICON_DIR, "ken6.png")
    ken_img = None
    ken_key_last = "ken1"
    try:
        ken_img = load_ken_image(KEN1_PATH, scale_h=100)
    except Exception as e:
        print("KEN load error:", KEN1_PATH, repr(e), flush=True)
        ken_key_last = None

    HEADERS = {"User-Agent": "Mozilla/5.0"}
    AIRPORT_WARNING = {
        "narita":   {"pref": "120000", "city": "1221100"},
        "haneda":   {"pref": "130000", "city": "1311100"},
        "centrair": {"pref": "230000", "city": "2321600"},
        "kanku":    {"pref": "270000", "city": "2721300"},
        "chitose":  {"pref": "016000", "city": "0122400"},
        "fukuoka":  {"pref": "400000", "city": "4013000"},
        "naha":     {"pref": "471000", "city": "4720100"},
    }
    def fetch_warning_data(airport_key: str):
        # 2026 年の新しい防災気象情報の置き場所（r8）。今までの場所は 2026-05-28 のまま止まっていた
        info = AIRPORT_WARNING[airport_key]
        try:
            warning_list, headline = fetch_warnings_r8(info["pref"], (info["city"],), get_json=_warning_json)
        except Exception as e:
            logging.warning(f"警報取得失敗: {e}")
            return "警報取得失敗", ""
        if not warning_list:
            return "警報・注意報なし", headline
        return " / ".join(warning_list), headline

    def _warning_json(url):
        r = get_with_retry(url, headers=HEADERS, timeout=5)      # 一瞬の DNS エラーなどは 3 秒後に 1 回取り直す
        r.raise_for_status()
        return r.json()

    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    jma_cache_path = os.path.join(BASE_DIR, f"jma_{airport}.json")

    # ── 起動高速化：前回スナップショットの利用判定 ─────────────
    # 時刻同期は最大3秒だけ確認（再起動直後は同期に十数秒かかることがあり、待つと起動が遅くなる）
    synced = wait_time_sync(3)
    now_ts = time.time()
    import utils as _utils
    _utils.TABLE_LAYOUT = _table_layout if _table_layout in table_cols.LAYOUTS else "fixed"
    _utils.DAY_START_HOUR = _day_start if _day_start in _utils.DAY_START_HOURS else 5
    table_start = get_target_datetimes()[0].strftime("%Y-%m-%dT%H")
    _snap0 = load_snapshot()
    if _snap0 and _snap0.get("table_layout", "fixed") != _utils.TABLE_LAYOUT:
        _snap0 = dict(_snap0, table_start="")      # 表の形を変えたら前回の表は使わない（すぐ取り直す）
    snap_decision = decide_snapshot(_snap0, airport, synced, now_ts, args.interval_hours, table_start)
    snap = snap_decision["snap"]
    weather_fresh, kick_fetch = snap_decision["weather_fresh"], snap_decision["kick_fetch"]
    jma_fresh, wbgt_fresh = snap_decision["jma_fresh"], snap_decision["wbgt_fresh"]
    boot_log(f"時刻同期{'済' if synced else '未'} スナップショット 天気={'利用' if weather_fresh else '不可'}"
             f"{'（裏で即取得）' if kick_fetch else ''} 警報={'利用' if jma_fresh else '後で取得'} "
             f"WBGT={'利用' if wbgt_fresh else '後で取得'}")

    # 警報・天気概況：新しければ前回値。古い/無ければ前回値（あれば）を仮表示し、起動 20 秒後に取得
    snap_or = lambda k, d: (snap.get(k, d) if snap else d)
    warning_text  = snap_or("warning_text", "取得中…")
    headline_text = snap_or("headline_text", "")
    updated_text  = snap_or("updated_text", "")
    overview_text = snap_or("overview_text", "")
    jma_at = snap_or("jma_at", 0.0)
    # 前回値が新しくても、起動 5 分後には取り直す（次の定期取得まで最大 1 時間待たない）
    last_jma_update = (now_ts - 3600 + STARTUP_REFRESH_DELAY_S) if jma_fresh else now_ts - 3600 + DEFER_INITIAL_FETCH_S
    # 警報・注意報だけは 10 分ごとに取り直す（天気概況は 1 時間ごとのまま）。発表から画面に出るまでを短く
    last_warn_update = last_jma_update
    last_warn_ok = jma_at

    fetcher = WeatherFetcher(cfg, args)
    if weather_fresh:
        # 前回データで即表示（スプラッシュ省略）。次回の定期取得は前回取得から interval 後
        hourly, daily = snap["hourly"], snap["daily"]
        weather_at = snap["weather_at"]
        last_weather_update = datetime.datetime.fromtimestamp(weather_at, JST)
        weather_updated_text = snap_or("weather_updated_text", last_weather_update.strftime("天気更新 %H:%M"))
        fetch_ok = True
        weather_ok_at = weather_at
        logging.info("前回スナップショットで即表示")
    else:
        # ── スプラッシュ表示 + 初回天気取得 ──────────────────
        boot_log("スプラッシュ開始（天気取得）")
        splash_hourly, splash_daily, fetch_ok = run_splash(
            screen, width, height, BASE_FONT,
            airport_label, git_version_str, fetcher
        )
        weather_at = time.time()
        weather_ok_at = weather_at
        last_weather_update = datetime.datetime.now(JST)
        weather_updated_text = last_weather_update.strftime("天気更新 %H:%M")
        if splash_hourly is not None:
            hourly, daily = splash_hourly, splash_daily
            logging.info("初回天気取得成功")
        else:
            hourly, daily = (snap["hourly"], snap["daily"]) if snap and snap.get("hourly") else load_cached_weather()
            fetch_ok = False
            # 表示している予報を取った時刻（通信エラーの帯を出すかに使う。分からなければ帯を出す）
            weather_ok_at = (snap.get("weather_at") if snap and snap.get("hourly") else _cache_mtime()) or None
            if weather_ok_at:
                weather_at = weather_ok_at
            logging.warning("スプラッシュ中断またはフェッチ失敗: キャッシュ使用")
        boot_log(f"スプラッシュ終了（取得{'成功' if fetch_ok else '失敗'}）")

    weather_fail_count = 0                          # 天気の取得に続けて失敗した回数（取り直しを 5 分・10 分・30 分後に）
    if not fetch_ok:
        # 起動時（スプラッシュ）に取れなかったときも、5 分後から取り直す（今までは 1 時間後だった。2026-11-13 の 118）
        weather_fail_count = 1
        last_weather_update = retry_base_after_failure(datetime.datetime.now(JST), args.interval_hours, 1)
        logging.info(f"起動時に天気を取れなかった。{retry_delay_min(1)}分後に再試行")
    last_time_update_minute = -1
    xdotool = shutil.which("xdotool")
    needs_redraw = False
    last_drawn_minute = -1
    last_wifi_check = time.time()
    _sunrise_date = None
    sunrise_str, sunset_str = "", ""

    # WBGT 初期化。時刻が正しければ前回の値・取得状況を引き継ぐ（その日の値ならバッジを出す）
    def _ts_to_dt(ts):
        return datetime.datetime.fromtimestamp(ts, JST) if ts else None
    _wbgt_snap = snap if (synced and snap) else {}
    wbgt_alert = bool(_wbgt_snap.get("wbgt_alert", False))
    wbgt_level_info = _wbgt_snap.get("wbgt_level_info")
    wbgt_at = _wbgt_snap.get("wbgt_at", 0.0)                 # 最後に取得を試みた時刻
    wbgt_status = _wbgt_snap.get("wbgt_status")              # "ok" / "nodata" / "error"
    wbgt_data_at = _wbgt_snap.get("wbgt_data_at", 0.0)       # 最後に値が取れた時刻
    if wbgt_status is None and wbgt_level_info:              # 旧版のスナップショット
        wbgt_status, wbgt_data_at = "ok", wbgt_at
    # 起動のたびに 1 回は取り直す（20 秒後。夜間は 6 時まで待つ）。以降は 1 時間ごと／期間外は 1 日 1 回（朝 6 時）
    last_wbgt_attempt = None
    wbgt_not_before = time.time() + DEFER_INITIAL_FETCH_S
    wbgt_holder = {}
    if args.wbgt_test is not None:
        v = args.wbgt_test
        wbgt_level_info = level_for(v)
        wbgt_alert = v >= 33
        wbgt_data_at = time.time()
        logging.info(f"WBGT テストモード: value={v} level={wbgt_level_info and wbgt_level_info['label']}")
    wbgt_alert = wbgt_alert or args.wbgt_alert

    # 航空気象（METAR）：前回の生電文があれば起動直後から帯を出す（古すぎれば is_stale で出さない）
    aviation_state = {}
    # 時刻合わせの前でも戻す（以前は時刻合わせ済みのときだけで、毎朝の再起動のあと観測が空になり、
    # 古い観測で埋まることがあった。古すぎる観測は is_stale・診断ページで判断する）
    if snap and snap.get("metar_raw"):
        _m = aviation.parse_metar(snap["metar_raw"], datetime.datetime.now(datetime.timezone.utc))
        if _m:
            aviation_state.update({"metar": _m, "raw": snap["metar_raw"]})

    def _save_state():
        save_snapshot({
            "airport": airport, "saved_at": time.time(),
            "weather_at": weather_at, "jma_at": jma_at, "wbgt_at": wbgt_at,
            "table_layout": _utils.TABLE_LAYOUT,
            "table_start": (hourly[0]["datetime"].strftime("%Y-%m-%dT%H")
                            if hourly and isinstance(hourly[0].get("datetime"), datetime.datetime) else ""),
            "hourly": hourly, "daily": daily, "weather_updated_text": weather_updated_text,
            "warning_text": warning_text, "headline_text": headline_text,
            "updated_text": updated_text, "overview_text": overview_text,
            "wbgt_alert": wbgt_alert, "wbgt_level_info": wbgt_level_info,
            "wbgt_status": wbgt_status, "wbgt_data_at": wbgt_data_at,
            "metar_raw": aviation_state.get("raw"),
            "thunder_status": thunder_status, "thunder_ok_at": thunder_ok_at,
            "thunder_error": thunder_error, "thunder_data_at": thunder_data_at,
            "thunder_shown": ({**thunder_info, "at": thunder_info["at"].timestamp()} if thunder_info else None),
            "rain_status": rain_status, "rain_error": rain_error, "rain_ok_at": rain_ok_at,
            "rain_data_at": rain_result["at"].timestamp() if rain_result else 0.0,
            "rain_now_mmh": rain_result["now_mmh"] if rain_result else None,
            "rain_max_mmh": rain_result["max_mmh"] if rain_result else None,
            "rainfc_status": rainfc_status, "rainfc_error": rainfc_error, "rainfc_ok_at": rainfc_ok_at,
            "rainfc_data_at": rainfc_result["at"].timestamp() if rainfc_result else 0.0,
            "rainfc_hours": rainfc_result["hours"] if rainfc_result else None,
            "taf_raw": taf_state.get("raw"), "taf_status": taf_state.get("status"),
            "taf_error": taf_state.get("error"), "taf_ok_at": taf_state.get("ok_at", 0.0),
        })

    # 雷ナウキャスト：5 分ごとに裏で取得。空港から 20km 以内の雷を帯で出す（範囲外になっても 20 分は保持）
    thunder_state = ThunderState()
    thunder_holder = {}
    thunder_status = thunder_error = None
    thunder_ok_at = thunder_data_at = 0.0           # 最後に取得できた時刻・その解析時刻（診断ページ用）
    last_thunder_attempt = 0.0
    thunder_not_before = time.time() + DEFER_INITIAL_FETCH_S
    shown_thunder_kind = None
    thunder_info = None
    # 地震：1 分ごとに気象庁の地震情報の一覧を確かめ、空港のある市区町村で震度 3 以上なら帯を出す（3〜4 は 1 時間・5 弱以上は 3 時間）
    _qc = cfg.get("quake_city") or (None, "")
    quake_state = quake_mod.QuakeState(_qc[0])
    quake_holder = {}
    last_quake_attempt = 0.0
    quake_info = None                               # 帯に出す {"title", "body"}（無ければ None）
    # 予報の自動補正（試験期間：計算して確かめるだけ。画面には使わない）：6 時以降に 1 日 1 回、裏で計算
    _ac = autocorrect.load()
    last_ac_date = str((_ac or {}).get("computed_at", ""))[:10]
    # 降水ナウキャスト：10 分ごとに裏で取得。今の時間帯の降水量を、雨雲レーダーの実測と 1 時間先までの予測に
    rain_holder = {}
    rain_result = None                              # 最後に取れた結果（status ok）
    rain_status = rain_error = None
    rain_ok_at = 0.0
    last_rain_attempt = 0.0
    # 降水短時間予報：30 分ごとに裏で取得。6 時間先までの列の降水量（と雨のアイコン）に
    rainfc_holder = {}
    rainfc_result = None
    rainfc_status = rainfc_error = None
    rainfc_ok_at = 0.0
    last_rainfc_attempt = 0.0
    # TAF（空港の予報官の予報）：30 分ごとに裏で取得。予報の出ている時間の列の風と天気に
    taf_state = {}
    if synced and snap and snap.get("taf_raw"):
        _t = taf_mod.parse_taf(snap["taf_raw"], datetime.datetime.now(datetime.timezone.utc))
        if _t:
            taf_state.update({"taf": _t, "raw": snap["taf_raw"], "status": snap.get("taf_status"),
                              "ok_at": snap.get("taf_ok_at", 0.0)})
    taf_holder = {}
    last_taf_attempt = 0.0

    if fetch_ok and not weather_fresh:
        _save_state()
    _first_draw_logged = False
    last_aviation_attempt = None   # 直近に航空気象を取得した区切り（decisions.aviation_fetch_due）
    shown_metar_raw = aviation_state.get("raw")
    _fetch_pending = False
    if kick_fetch:
        fetcher.start()
        _fetch_pending = True
        logging.info("時刻未同期のため前回データを表示しつつ天気を即取得")
    # 前回データ（2 時間以内）で即表示したときは、起動が落ち着いた 5 分後に最新を取り直す（次の定期取得まで最大 2 時間待たない）
    boot_ts = time.time()
    startup_refresh_at = boot_ts + STARTUP_REFRESH_DELAY_S if (weather_fresh and not kick_fetch) else None

    work_summary = build_work_summary(select_table(hourly))

    # ==========================================================
    # メインループ
    # ==========================================================
    while True:
        now = datetime.datetime.now(JST)
        needs_redraw = False
        # 画面なしで動いている間は 1 分ごとに、HDMI がつながったか確かめる。変わったら作り直して表示を始める
        if fb_display.RENDER_MODE == "headless" and time.time() - last_display_check >= DISPLAY_CHECK_S:
            last_display_check = time.time()
            if fb_display.display_attached():
                raise DisplayAttached("画面出力の状態が変わった（HDMI 接続？）→ 表示を始めるため作り直し")
        if _first_draw_logged:                 # 天気画面を 1 回描いてから（起動画面を撮らないように）
            save_requested_screenshot(screen)
            try:                               # 子機用のページの「サイネージと同じ画面」（見られているときだけ・1 分に 1 回）
                mirror.maybe_save(screen)
            except Exception as e:
                logging.info(f"子機用の画面の画像を作れなかった: {e}")

        if is_ap_mode_active():
            logging.warning("APモード検出: 設定画面を表示")
            show_ap_screen(screen)
            connected_streak = 0
            while is_ap_mode_active():
                _wait_ms(5000)
                for event in pygame.event.get():
                    if event.type == pygame.QUIT:
                        pygame.quit(); return
                # 設定モード中でも有線/WiFi で IP が取れたら（2回連続）自動で設定モードを終える
                connected_streak = connected_streak + 1 if is_network_connected() else 0
                if connected_streak == 2:
                    logging.info("設定モード中に接続を検出 → 設定モードを終了")
                    stop_ap_mode()
                show_ap_screen(screen)
            logging.info("APモード終了: 通常画面に復帰")
            needs_redraw = True
            continue

        if time.time() - last_wifi_check >= 30:
            last_wifi_check = time.time()
            _kind = get_connection_kind()
            if not _kind and has_wlan1() and not is_ap_mode_active():
                logging.warning("ネットワーク切断検出 → AP モード自動起動")
                trigger_ap_mode()
            if _kind != conn_kind:
                boot_log(f"接続の種類が変化: {conn_kind or '未接続'} → {_kind or '未接続'}"
                         f"{'（有線ケーブルあり・IP なし）' if not _kind and wired_cable_status() else ''}")
                if not _kind:                                # 表示中に切れた：原因を調べられるよう状態を残す
                    logging.warning("天気画面の表示中にネットワークが切れた")
                    log_network_snapshot("切断")
                conn_kind = _kind
                needs_redraw = True
            _hs = _kind == "hotspot"
            if _hs != on_hotspot:
                logging.info("設定用テザリングで仮接続" if _hs else "設定用テザリングから通常の WiFi に切替")
                if _hs and not show_hotspot_announce(screen, get_local_ip(), get_setup_hotspot_ssid()):
                    pygame.quit(); return
                on_hotspot = _hs
                needs_redraw = True

        if time.time() - last_cpu_update >= 10:
            cpu = psutil.cpu_percent(interval=None)
            cpu_text = format_cpu_status(cpu, get_cpu_temp())   # CPU 使用率と本体温度
            last_cpu_update = time.time()
            cpu_samples = (cpu_samples + [cpu])[-6:]             # 10 秒ごと × 6 = 直近 1 分
            write_status(cpu_samples, airport=airport)
            # CPU 表示のためだけに再描画しない（全面再描画は Pi Zero W で重い）。次の分替わりで反映

        if now.minute != last_drawn_minute:
            needs_redraw = True
            last_time_update_minute = now.minute
            if xdotool:
                subprocess.run([xdotool, "key", "Shift_L"], capture_output=True)

        ken_key = "ken6" if now.hour == 12 else "ken1"
        if ken_key != ken_key_last:
            try:
                path = KEN6_PATH if ken_key == "ken6" else KEN1_PATH
                ken_img = load_ken_image(path, scale_h=100)
                ken_key_last = ken_key
                needs_redraw = True
            except Exception:
                ken_img = None
                ken_key_last = None

        if should_fetch_2350(now, getattr(main, "_updated_2350_date", ""), _fetch_pending):
            fetcher.start()
            _fetch_pending = True
            main._updated_2350_date = now.strftime("%Y-%m-%d")
            logging.info("23:50定時取得開始")

        # 6:00 定時取得（理由は decisions.should_fetch_0600 を参照）
        if should_fetch_0600(now, last_weather_update, getattr(main, "_updated_0600_date", ""), _fetch_pending):
            fetcher.start()
            _fetch_pending = True
            main._updated_0600_date = now.strftime("%Y-%m-%d")
            logging.info("朝の定時取得開始（5:45。6 時に最新の表に）")

        # 航空気象（METAR）：00 分の観測は 7 分後・30 分の観測は 10 分後に取得し、新しい観測がまだ届いていなければ 2 分おきに最大6回取り直す
        # （6:07〜23:50）。裏で取得し、生電文と観測時刻はログにも出る。更新されたら再描画
        if cfg.get("icao"):
            _latest = aviation_state["metar"]["obs_utc"] if aviation_state.get("metar") else None
            _attempt = aviation_fetch_due(now, _latest, last_aviation_attempt)
            if _attempt:
                last_aviation_attempt = _attempt
                aviation.start_fetch_in_background(cfg["icao"], aviation_state, expected_obs=_attempt[0])
        if aviation_state.get("raw") != shown_metar_raw:
            shown_metar_raw = aviation_state.get("raw")
            needs_redraw = True
            _save_state()
            # 予報の精度の記録：毎時 00 分の観測と、その時刻について出していた予報を並べる（verify.py）
            try:
                _radar = rain_result["now_mmh"] if fetch_rainnow.is_fresh(rain_result, now) else None
                verify.record_observation(aviation_state.get("metar"), _radar)
            except Exception as e:
                logging.info(f"予報の精度の記録に失敗: {e}")

        # WBGT 更新（6〜23 時台に 1 時間ごと。提供期間外は 1 日 1 回（朝 6 時）。裏で取得。テスト時はスキップ）
        if (args.wbgt_test is None and "pending" not in wbgt_holder and time.time() >= wbgt_not_before
                and wbgt_fetch_due(now, last_wbgt_attempt, wbgt_status, _ts_to_dt(wbgt_data_at))):
            last_wbgt_attempt = now
            wbgt_holder["pending"] = True
            start_wbgt_fetch(airport, wbgt_holder)
        if "result" in wbgt_holder:
            _, _alert, _level, _status = wbgt_holder.pop("result")
            wbgt_holder.pop("pending", None)
            wbgt_at = time.time()
            _was_off = wbgt_off_season(now, wbgt_status, _ts_to_dt(wbgt_data_at))
            if _status == "ok":
                wbgt_level_info, wbgt_alert, wbgt_data_at = _level, _alert or args.wbgt_alert, wbgt_at
            wbgt_status = _status
            _is_off = wbgt_off_season(now, wbgt_status, _ts_to_dt(wbgt_data_at))
            if _is_off != _was_off:
                logging.info("WBGT 提供期間外（データなし）→ 1日1回（朝6時）の確認に切替" if _is_off
                             else "WBGT データあり → 1 時間ごとの取得に戻す")
            needs_redraw = True
            _save_state()

        # 降水ナウキャスト（10 分ごと。裏で取得）
        if ("pending" not in rain_holder and time.time() >= thunder_not_before
                and time.time() - last_rain_attempt >= fetch_rainnow.FETCH_INTERVAL_MIN * 60):
            last_rain_attempt = time.time()
            rain_holder["pending"] = True
            fetch_rainnow.start_fetch_in_background(cfg["latitude"], cfg["longitude"], rain_holder)
        if "result" in rain_holder:
            _res = rain_holder.pop("result")
            rain_holder.pop("pending", None)
            rain_status, rain_error = _res.get("status"), _res.get("error")
            if rain_status == "ok":
                if rain_result is None or (_res["now_mmh"], _res["max_mmh"]) != (rain_result["now_mmh"], rain_result["max_mmh"]):
                    needs_redraw = True
                rain_result, rain_ok_at = _res, time.time()
            _save_state()

        # 降水短時間予報（30 分ごと。裏で取得）
        if ("pending" not in rainfc_holder and time.time() >= thunder_not_before
                and time.time() - last_rainfc_attempt >= fetch_rainfcst.FETCH_INTERVAL_MIN * 60):
            last_rainfc_attempt = time.time()
            rainfc_holder["pending"] = True
            fetch_rainfcst.start_fetch_in_background(cfg["latitude"], cfg["longitude"], rainfc_holder)
        if "result" in rainfc_holder:
            _res = rainfc_holder.pop("result")
            rainfc_holder.pop("pending", None)
            rainfc_status, rainfc_error = _res.get("status"), _res.get("error")
            if rainfc_status == "ok":
                if rainfc_result is None or _res["hours"] != rainfc_result["hours"]:
                    needs_redraw = True
                rainfc_result, rainfc_ok_at = _res, time.time()
                _record_blended(taf_state.get("taf"), rainfc_result, cfg.get("icao"))
            _save_state()

        # TAF（30 分ごと。裏で取得）
        if (cfg.get("icao") and "pending" not in taf_holder and time.time() >= thunder_not_before
                and time.time() - last_taf_attempt >= taf_mod.FETCH_INTERVAL_MIN * 60):
            last_taf_attempt = time.time()
            taf_holder["pending"] = True
            taf_mod.start_fetch_in_background(cfg["icao"], taf_holder)
        if "result" in taf_holder:
            _res = taf_holder.pop("result")
            taf_holder.pop("pending", None)
            taf_state.update(status=_res.get("status"), error=_res.get("error"))
            if _res.get("status") == "ok":
                if _res["raw"] != taf_state.get("raw"):
                    needs_redraw = True
                taf_state.update(taf=_res["taf"], raw=_res["raw"], ok_at=time.time())
                _record_blended(taf_state.get("taf"),
                                rainfc_result if fetch_rainfcst.is_fresh(rainfc_result, now) else None, cfg.get("icao"))
            _save_state()

        # 雷ナウキャスト（5 分ごと。裏で取得）
        if (args.thunder_test is None and "pending" not in thunder_holder and time.time() >= thunder_not_before
                and time.time() - last_thunder_attempt >= THUNDER_INTERVAL_MIN * 60):
            last_thunder_attempt = time.time()
            thunder_holder["pending"] = True
            start_thunder_fetch(cfg["latitude"], cfg["longitude"], thunder_holder)
        if "result" in thunder_holder:
            _res = thunder_holder.pop("result")
            thunder_holder.pop("pending", None)
            thunder_state.update(_res)
            if _res.get("status") != thunder_status:
                logging.info(f"雷ナウキャスト: {_res.get('status')} {_res.get('error', '')}".rstrip())
            thunder_status, thunder_error = _res.get("status"), _res.get("error")
            if thunder_status == "ok":
                thunder_ok_at, thunder_data_at = time.time(), _res["at"].timestamp()
            _save_state()
        if args.thunder_test:
            _new = {"kind": args.thunder_test, "km": 6 if args.thunder_test == "near" else 18,
                    "dir": "南西", "at": now.replace(second=0, microsecond=0)}
        else:
            _new = thunder_state.current(now)
        if _new != thunder_info:
            _kind = _new and _new["kind"]
            if _kind != shown_thunder_kind:
                # テスト表示（--thunder-test）は診断ページの「直近の警告」に残さない
                (logging.info if args.thunder_test else logging.warning)(
                    f"雷: {_kind} {_new['dir']} {_new['km']:.1f}km（{_new['at']:%H:%M} 解析"
                    + (f"・活動度 {_new['level']} RGBA{tuple(_new['rgba'])}" if _new.get("rgba") else "") + "）"
                    if _new else "雷: 解除")
                shown_thunder_kind = _kind
            thunder_info = _new
            needs_redraw = True

        # 予報の自動補正（試験）：1 日 1 回（6 時以降）。記録を読んで計算するだけ（数秒・表示には関係しない）
        if cfg.get("icao") and now.hour >= 6 and last_ac_date != now.strftime("%Y-%m-%d"):
            last_ac_date = now.strftime("%Y-%m-%d")
            threading.Thread(target=autocorrect.run_daily, args=(cfg["icao"],), daemon=True).start()

        # 地震（1 分ごと。裏で取得）
        if (not args.quake_test and quake_state.city_code and "pending" not in quake_holder
                and time.time() - last_quake_attempt >= quake_mod.FETCH_INTERVAL_S):
            last_quake_attempt = time.time()
            quake_holder["pending"] = True
            quake_mod.start_fetch_in_background(quake_holder, etag=quake_state.etag)
        if "result" in quake_holder:
            _st, _entries, _etag = quake_holder.pop("result")
            quake_holder.pop("pending", None)
            if (_st == "ok" or _st == "same") != (quake_state.status in ("ok", "same", None)):
                logging.info(f"地震の一覧: {_st}")
            quake_state.update(_st, _entries, _etag, time.time())
        if args.quake_test:
            _q = {"eid": "test", "at": now.replace(second=0, microsecond=0) - datetime.timedelta(minutes=5),
                  "intensity": args.quake_test, "level": quake_mod.level_of(args.quake_test),
                  "epicenter": "愛知県西部", "depth_km": 10, "mag": "5.8"}
        else:
            _q = quake_state.current(now)
        _qnew = (dict(zip(("title", "body"), quake_mod.banner_text(_q, _qc[1])), level=_q["level"])
                 if _q else None)
        if _qnew != quake_info:
            if _qnew and not (quake_info and quake_info["body"] == _qnew["body"]):
                # 震度 4 以上は診断ページの「直近の警告」に残す（3 はログだけ）
                (logging.warning if _qnew["level"] != "low" and not args.quake_test else logging.info)(
                    f"地震: {_qnew['title']} {_qnew['body']}")
            elif not _qnew:
                logging.info("地震: 帯を消した（表示時間が過ぎた）")
            quake_info = _qnew
            needs_redraw = True

        if time.time() - last_jma_update > 3600:
            try:
                new_warn, _ = fetch_warning_data(airport)
                warning_text = new_warn
                jma_data = get_overview_and_warning(
                    office_code=cfg["office_code"],
                    area_codes=cfg["area_codes"],
                    cache_json_path=jma_cache_path,
                )
                headline_text = jma_data.get("headline", "")
                updated_text  = jma_data.get("updated", "")
                overview_text = jma_data.get("overview", "")
                last_jma_update = jma_at = time.time()
                if new_warn != "警報取得失敗":
                    last_warn_ok = time.time()
                needs_redraw = True
                _save_state()
                logging.info(f"JMA更新完了: {warning_text}")
            except Exception as e:
                logging.error(f"JMA更新失敗: {e}")
            last_warn_update = time.time()
        elif time.time() - last_warn_update >= WARNING_INTERVAL_S:
            last_warn_update = time.time()
            new_warn, _ = fetch_warning_data(airport)
            if new_warn == "警報取得失敗" and time.time() - last_warn_ok < 3600:
                pass                           # 一時的に取れないだけなら、1 時間までは前の表示のまま
            else:
                if new_warn != "警報取得失敗":
                    last_warn_ok = time.time()
                if new_warn != warning_text:
                    logging.info(f"警報・注意報が変わった: {warning_text} → {new_warn}")
                    warning_text = new_warn
                    needs_redraw = True
                    _save_state()

        _r = startup_refresh_action(now, time.time(), startup_refresh_at, _fetch_pending, weather_at > boot_ts)
        if _r == "fetch":
            fetcher.start()
            _fetch_pending = True
            logging.info("起動5分後の天気取得開始（前回データで表示中）")
        if _r:
            startup_refresh_at = None

        _action = periodic_fetch_action(now, last_weather_update, _fetch_pending, args.interval_hours)
        if _action == "fetch":
            fetcher.start()
            _fetch_pending = True
            logging.info("定期天気取得開始")
        elif _action == "postpone":
            last_weather_update = now

        if _fetch_pending:
            done, new_hourly, new_daily, ok = fetcher.poll()
            if done:
                _fetch_pending = False
                if ok and new_hourly is not None:
                    hourly = new_hourly
                    daily = new_daily
                    last_weather_update = now
                    weather_updated_text = now.strftime("天気更新 %H:%M")
                    work_summary = build_work_summary(select_table(hourly))
                    fetch_ok = True
                    weather_at = time.time()
                    weather_ok_at = weather_at
                    weather_fail_count = 0
                    _save_state()
                    logging.info("天気取得完了")
                    try:
                        verify.record_forecast(hourly, now, icao=cfg.get("icao"))          # 予報の精度の記録（1 時間ごとの予報）
                    except Exception as e:
                        logging.info(f"予報の記録に失敗: {e}")
                else:
                    weather_fail_count += 1
                    last_weather_update = retry_base_after_failure(now, args.interval_hours, weather_fail_count)
                    fetch_ok = False
                    logging.error(f"天気取得失敗またはタイムアウト。{retry_delay_min(weather_fail_count)}分後に再試行"
                                  f"（{weather_fail_count}回続けて失敗）")
                needs_redraw = True

        if now.date() != _sunrise_date:
            sunrise_str, sunset_str = get_sunrise_sunset_str(cfg["latitude"], cfg["longitude"])
            _sunrise_date = now.date()
            needs_redraw = True

        # WiFi が切り替わって IP が変わったら QR（設定画面 URL）を作り直す
        _cur_ip = get_local_ip()
        if _cur_ip and _cur_ip != _local_ip:
            qr_surf = make_qr_surface(f"http://{_cur_ip}:8080/now", max_size=54)
            logging.info(f"IP 変更 {_local_ip or '-'} → {_cur_ip}: QR を更新")
            _local_ip = _cur_ip
            needs_redraw = True

        if not needs_redraw:
            for event in pygame.event.get():
                if event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
                    pygame.quit(); return
            _wait_animating(screen, _ms_until_next_check())
            continue

        # WBGT は「その日の最高予測」なので、取得した日のうちだけ出す（0:00 に消え、6 時台の取得で再表示）
        _wbgt_today = args.wbgt_test is not None or wbgt_badge_visible(now, _ts_to_dt(wbgt_data_at))
        _blended = _with_forecasts(hourly, now, taf_state.get("taf"),
                                   rainfc_result if fetch_rainfcst.is_fresh(rainfc_result, now) else None)
        _rain_now = rain_result if fetch_rainnow.is_fresh(rain_result, now) else None
        _write_now_page(_blended, now, aviation_state.get("metar"), _rain_now, cfg, airport_label,
                        warning_text, headline_text, thunder_info,
                        wbgt_level_info if _wbgt_today else None, sunrise_str, sunset_str, weather_updated_text,
                        daily=daily, taf=taf_state.get("taf"),
                        rain_hours=rainfc_result["hours"] if fetch_rainfcst.is_fresh(rainfc_result, now) else None)
        draw_weather(
            screen, width, height,
            _table_columns(_blended, now, aviation_state.get("metar"), _rain_now, icao=cfg.get("icao")),
            daily, icon_cache, BASE_FONT,
            warning_text, headline_text, updated_text,
            weather_updated_text, airport_label,
            sunrise_str, sunset_str, work_summary, cpu_text,
            fetch_ok=fetch_ok, qr_surf=qr_surf,
            wbgt_level_info=(wbgt_level_info if _wbgt_today else None),
            wbgt_alert=(wbgt_alert if _wbgt_today else False),
            latitude=cfg["latitude"], longitude=cfg["longitude"],
            overview_text=overview_text,
            thunder=thunder_info,
            runway=cfg.get("runway") if _show_runway else None,
            quake=quake_info,
        )

        _metar = aviation_state.get("metar")
        draw_header(
            screen, width, height, BASE_FONT,
            header_label(airport_label, cfg.get("icao")), sunrise_str, sunset_str, "", "",
            wbgt_level_info=(wbgt_level_info if _wbgt_today else None),
            aviation_metar=(_metar if _show_aviation_band and aviation_band_visible(now)
                            and not aviation.is_stale(_metar, datetime.datetime.now(datetime.timezone.utc)) else None),
            fetch_error=show_fetch_error(fetch_ok, weather_ok_at, time.time()),
        )

        draw_conn_label(screen, height, conn_kind)

        if ken_img is not None:
            margin = 30
            screen.blit(ken_img,
                (width - ken_img.get_width() - margin,
                 height - ken_img.get_height() - margin))

        if git_surf is not None:
            screen.blit(git_surf,
                (width - git_surf.get_width() - 8,
                 height - git_surf.get_height() - 4))

        present(screen)
        last_drawn_minute = now.minute
        if not _first_draw_logged:
            boot_log("天気画面を表示")
            _first_draw_logged = True

        for event in pygame.event.get():
            if event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
                pygame.quit(); return

        _wait_animating(screen, _ms_until_next_check())


NETWAIT_SNAPSHOT_EVERY_S = 60     # 起動時のネットワーク待機中、状態をログに残す間隔（10 分以降は 5 分）
NETWAIT_RECONNECT_AFTER_S = 120   # 待機がこれだけ続いたら WiFi の再接続を試す
NETWAIT_RECONNECT_EVERY_S = 120   # その後も 2 分ごとに試す


def log_network_snapshot(when: str) -> None:
    """ネットワークの詳しい状態（WiFi 部品・見えている WiFi・IP・NetworkManager の直近ログ）をログに残す"""
    try:
        for line in network_snapshot():
            logging.info(f"[netwait] {when}: {line}")
    except Exception as e:
        logging.warning(f"[netwait] {when}: 状態の取得に失敗 {e}")


def save_requested_screenshot(screen, request_path=None) -> None:
    """tools/screenshot.py からの依頼があれば、今の画面（最後に描いたもの）を PNG で保存する。
    依頼ファイルの中身が保存先のパス。保存したら依頼ファイルを消す（失敗してもメインループは止めない）"""
    request_path = request_path or SCREENSHOT_REQUEST
    if not os.path.exists(request_path):
        return
    try:
        with open(request_path, encoding="utf-8") as f:
            dest = f.read().strip()
        os.remove(request_path)
        if dest:
            os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
            pygame.image.save(screen, dest)
            logging.info(f"スクリーンショットを保存: {dest}")
    except Exception as e:
        logging.warning(f"スクリーンショット保存失敗: {e}")


DISPLAY_CHECK_S = 60
# 航空気象（METAR）の帯を画面に出すか（2026-10 から出さない）。取得は続ける（今の時間帯の実況・予報の精度の記録に使う）。
# 出すときは config.json に "show_aviation_band": true
SHOW_AVIATION_BAND = False


def write_status(cpu_samples, path=None, airport=None):
    """診断ページ用に、直近 1 分の CPU 使用率の平均を書く（メモリ上の /run。SD には書かない）。
    診断ページがその場で測ると、診断を作る処理（git・nmcli など）自体の負荷で Pi Zero では 100% 近くに出ていた。
    airport：今表示している空港（自動更新のあと、設定と食い違っていないかを auto_update.sh が確かめる）"""
    path = path or STATUS_FILE
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump({"cpu_1min": round(sum(cpu_samples) / len(cpu_samples), 1), "at": time.time(),
                       "airport": airport}, f)
    except (OSError, ZeroDivisionError):
        pass


def _with_forecasts(hourly, now, taf, rainfc=None):
    """列を、TAF（風・天気）と降水短時間予報（降水量）で直した表示用の写し（無い・古いときは今までの予報のまま）"""
    try:
        now_utc = now.astimezone(datetime.timezone.utc)
        return fc_blend.blend(hourly, taf if taf_mod.is_valid(taf, now_utc) else None,
                              rainfc["hours"] if rainfc else None)
    except Exception as e:                       # 直せなくても、今までの予報のまま表示を続ける
        logging.warning(f"TAF・降水短時間予報での直し失敗: {e}")
        return hourly


def _write_now_page(blended, now, metar, rain, cfg, airport_label, warning_text, headline_text, thunder,
                    wbgt, sunrise, sunset, weather_updated, daily=None, taf=None, rain_hours=None):
    """子機用のページ（/now）のデータを書き出す（now_page.py）。「今」から並べた列（案 C と同じ並び）を使う"""
    try:
        cols = table_cols.build(blended, now,
                                observe=lambda h, cur: obs_now.apply_observation(h, cur, metar, rain=rain))
        now_page.write(now_page.build_payload(
            cols, now, airport_label, cfg.get("icao"), warning_text, headline_text, thunder, wbgt,
            sunrise, sunset, weather_updated, daily=daily, card=_card_for_page(now, daily, taf, rain_hours)))
    except Exception as e:
        logging.info(f"子機用のページのデータを書けなかった: {e}")


def _card_for_page(now, daily, taf, rain_hours):
    """子機用ページのカード表示のデータ（失敗しても今の表示のページは出す）"""
    try:
        import fetch_weather as _fw
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        return now_page.build_card(now, _fw.card_data(), daily,
                                   taf if taf_mod.is_valid(taf, now_utc) else None, rain_hours)
    except Exception as e:
        logging.info(f"カード表示のデータを作れなかった: {e}")
        return None


def _cache_mtime():
    """天気のキャッシュ（weather_cache.json）を書いた時刻（無ければ None）"""
    try:
        from config import CACHE_FILE as _cf
        return os.path.getmtime(_cf)
    except OSError:
        return None


def header_label(name, icao):
    """ヘッダーの空港名のあとに、空港の 4 文字の記号（ICAO）を付ける（例「成田空港（RJAA）」）"""
    return f"{name}（{icao}）" if icao else name


def _record_blended(taf, rainfc, icao=None):
    """予報の精度の記録：TAF・降水短時間予報で直した「表示した予報」も記録する（verify.py）"""
    try:
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        verify.record_blended(taf if taf_mod.is_valid(taf, now_utc) else None, rainfc["hours"] if rainfc else None,
                              icao=icao)
    except Exception as e:
        logging.info(f"表示した予報の記録に失敗: {e}")


def _table_columns(hourly, now, metar, rain=None, icao=None):
    """表に出す列（table_cols.py）。表の形ごとに
    fixed：今の時間帯の列を観測で置き換え／insert：今の時間帯の右に「今」／now：今・〜21・次の時間帯から"""
    import utils as _utils
    observe = lambda h, cur: obs_now.apply_observation(h, cur, metar, rain=rain)
    hourly = _utils.select_table(hourly, now)    # 今の時刻の表の列（6 時・0 時に表の始まりが変わる）
    try:
        if _utils.TABLE_LAYOUT == "insert":
            try:
                observed = verify.observed_hours(icao)
            except Exception:
                observed = None
            return table_cols.build_insert(hourly, now, observe=observe, observed=observed)
        if _utils.TABLE_LAYOUT == "now":
            return table_cols.build(hourly, now, observe=observe)
        return table_cols.mark_now(_with_observation(hourly, now, metar, rain), now)
    except Exception as e:                       # 並べ替えに失敗しても、予報のまま表示を続ける
        logging.warning(f"表の列の並べ替え失敗: {e}")
        return _with_observation(hourly, now, metar, rain)


def _with_observation(hourly, now, metar, rain=None):
    """今の時間帯の列を、空港の実況（METAR）と降水ナウキャスト（rain）で置き換えた表示用の写し
    （観測が古い・無いときは予報のまま）"""
    try:
        return obs_now.apply_observation(hourly, weather_draw.current_slot_index(hourly, now), metar,
                                         rain=rain)
    except Exception as e:                       # 置き換えに失敗しても、予報のまま表示を続ける
        logging.warning(f"実況の置き換え失敗: {e}")
        return hourly
WARNING_INTERVAL_S = 600   # 警報・注意報を取り直す間隔（2026-10-25 に 1 時間 → 10 分）
ANIMATE = True           # 今の時間帯の天気アイコンを動かす（--no-anim で止める）


def _wait_animating(screen, ms):
    """ms ミリ秒待つ。その間、今の時間帯の天気アイコン（晴れ・夜の晴れ・雨・雪）だけを 1 秒に数回描き直す。
    動かすアイコンが無い・部分だけ書けないときは、ただ待つ"""
    anim = weather_draw.current_anim if ANIMATE else None
    frames = None
    if anim:
        x, y, w, h = anim["rect"]
        frames = anim_icons.frames_for(anim["icon_code"], w, h)
    if not frames:
        _wait_ms(ms)
        return
    end = time.monotonic() + ms / 1000
    step = 1.0 / anim_icons.FPS
    while True:
        remaining = end - time.monotonic()
        if remaining <= 0:
            return
        frame = frames[int(time.monotonic() * anim_icons.FPS) % len(frames)]
        screen.fill((255, 255, 255), anim["rect"])
        screen.blit(frame, anim["rect"][:2])
        if not present_rect(screen, anim["rect"]):
            weather_draw.current_anim = None          # 部分だけ書けない環境：以後は動かさない
            _wait_ms(remaining * 1000)
            return
        _wait_ms(min(step, remaining) * 1000)


class DisplayAttached(Exception):
    """画面なしで動いている間に HDMI がつながった。run_forever が失敗とは数えずにすぐ作り直す"""


def run_forever():
    """main() が例外で止まったら作り直す。続けて失敗するときは間隔を 5→10→20→40→60 秒と延ばし、
    ログファイルにも残す（診断ページの「直近の警告・エラー」に出るように。journal だけだと見えない）"""
    fails, last_err = 0, None
    while True:
        started = time.monotonic()
        err = None
        try:
            main()
            print("main() exited unexpectedly. restarting...", flush=True)
            err = "main() が終了"
        except KeyboardInterrupt:
            print("KeyboardInterrupt: exiting.", flush=True)
            raise
        except DisplayAttached as e:
            logging.info(str(e))
            try:
                pygame.quit()
            except Exception:
                pass
            time.sleep(2)
            continue
        except Exception as e:
            print("FATAL ERROR", flush=True)
            traceback.print_exc()
            err = f"{type(e).__name__}: {e}"
        try:
            pygame.quit()
        except Exception:
            pass
        fails = 0 if time.monotonic() - started > 600 else fails + 1   # 10 分以上動いていたら数え直す
        backoff = min(5 * 2 ** max(fails - 1, 0), 60)
        if err != last_err or fails % 10 == 1:                         # 同じエラーは 10 回に 1 回だけ記録
            logging.error(f"表示プログラムが停止（{fails}回目）→ {backoff}秒後に再起動: {err}")
        last_err = err
        time.sleep(backoff)


def _on_sigterm(signum, frame):
    """停止の合図で終了する。print は使わない：合図が続けて届くと（sudo 経由など）表示の途中で
    もう一度呼ばれて RuntimeError（reentrant call）になり、run_forever がそれを失敗として捕まえて
    止まらずにやり直していた（2026-10-19 raspi2w）"""
    try:
        os.write(2, f"signal {signum} 受信: 終了します\n".encode())
    except OSError:
        pass
    raise SystemExit(0)   # run_forever は Exception しか捕まえないので、そのまま終了する


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, _on_sigterm)
    run_forever()
