#!/bin/bash
# 家（開発環境）の WiFi につながっていたら、表示の前に自動で最新にする（start.sh が起動のたびに 1 回だけ呼ぶ）。
#   対象の SSID は auto_update_ssids.txt（1 行に 1 つ。公開リポジトリには入れない）に書いた Pi だけ。
#   有線 LAN の家は、ルーター（既定の経路の相手）の MAC アドレスを「gw:aa:bb:cc:dd:ee:ff」の形で同じファイルに書く
#   （WiFi の名前が無いため。自宅で `bash auto_update.sh --add-here` を 1 回実行すると、今の WiFi の名前とルーターの MAC を書き足す）
#   更新が終わってから表示プログラムを起動する（表示中にファイルを書き換えない）。その間は update_splash.py が
#   「WiFi の接続を確認しています」「最新の版に更新しています」の画面を出す（今していることを PHASE に書く）。
#   （2026-10-25 に一度「裏で更新して表示を先に出す」にしたが、表示プログラムと同時に動いて空港の設定が
#    既定に戻って見えるなど危ういので、この形に戻した）
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"     # この場所（Pi 4 の 2 画面機は /home/pi4b/... など）
OWNER="$(stat -c %U "$REPO" 2>/dev/null || echo pi)"
AUTO_SSIDS="$REPO/auto_update_ssids.txt"
PHASE="${AUTO_UPDATE_PHASE:-/run/raspi-weather/update_phase}"
WAIT_LOOPS="${AUTO_UPDATE_WAIT_LOOPS:-30}"           # つながるまで 2 秒おきに最大この回数（既定 60 秒）

# 今の WiFi の名前（無ければ空）
get_ssid() {
    LC_ALL=C nmcli -t -f ACTIVE,SSID dev wifi 2>/dev/null | sed -n 's/^yes://p' | head -1 | sed 's/\\:/:/g'
}
# 今のルーター（既定の経路の相手）の MAC アドレス。小文字（無ければ空。有線 LAN でも WiFi でも取れる）
get_gwmac() {
    local gw
    gw=$(ip -4 route show default 2>/dev/null | awk '{print $3; exit}')
    [ -n "$gw" ] || return 0
    ping -c 1 -W 1 "$gw" > /dev/null 2>&1 || true    # 近隣の表（ARP）に載せる
    ip neigh show "$gw" 2>/dev/null | awk '{for (i = 1; i < NF; i++) if ($i == "lladdr") { print tolower($(i + 1)); exit }}'
}
# 登録ファイルの中身（改行・前後の空白を除く）
entries() { tr -d '\r' < "$AUTO_SSIDS" 2>/dev/null | sed 's/^[[:space:]]*//;s/[[:space:]]*$//'; }

# 自宅で 1 回：今の WiFi の名前と、ルーターの MAC を登録ファイルに書き足す
if [ "${1:-}" = "--add-here" ]; then
    ssid=$(get_ssid); gw=$(get_gwmac)
    [ -z "$ssid" ] && [ -z "$gw" ] && { echo "ネットワークにつながっていません（何も追加していません）" >&2; exit 1; }
    touch "$AUTO_SSIDS"
    added=0
    if [ -n "$ssid" ] && ! entries | grep -Fxq -- "$ssid"; then
        echo "$ssid" >> "$AUTO_SSIDS"; echo "追加: WiFi「$ssid」"; added=1
    fi
    if [ -n "$gw" ] && ! entries | grep -Fixq -- "gw:$gw"; then
        echo "gw:$gw" >> "$AUTO_SSIDS"; echo "追加: ルーター gw:$gw"; added=1
    fi
    [ "$added" = 0 ] && echo "すでに登録済みです"
    exit 0
fi

mkdir -p "$(dirname "$PHASE")"
echo wifi > "$PHASE"
# 登録に WiFi の名前（gw: 以外）が 1 つでもあるか
has_ssid_entries() { entries | grep -vi '^gw:' | grep -q .; }
ssid=""; gw=""; home=0
for _ in $(seq 1 "$WAIT_LOOPS"); do         # WiFi か有線 LAN がつながるまで待つ
    ssid=$(get_ssid); gw=$(get_gwmac)
    home=0
    [ -n "$ssid" ] && entries | grep -Fxq -- "$ssid" && home=1        # 書いた SSID と完全一致のときだけ
    [ -n "$gw" ] && entries | grep -Fixq -- "gw:$gw" && home=1        # 書いたルーターの MAC と一致のときだけ
    [ "$home" = 1 ] && break
    [ -n "$ssid" ] && break                                          # WiFi につながっていて、家ではない
    # 有線 LAN につながっていて、登録が gw: だけなら、家ではない（WiFi の名前の登録があるときは、WiFi がつながるまで待つ）
    [ -n "$gw" ] && ! has_ssid_entries && break
    sleep 2
done
[ "$home" = 1 ] || exit 0
echo update > "$PHASE"
mkdir -p "$REPO/cache"
log="$REPO/cache/auto_update.log"
echo "[auto-update] $(date '+%F %T') 家のネットワーク（WiFi「${ssid:--}」/ ルーター ${gw:--}）→ 最新に更新してから表示" | tee -a "$log"
if timeout 600 bash "$REPO/update.sh" --auto >> "$log" 2>&1; then
    echo "[auto-update] 完了 $(runuser -u "$OWNER" -- git -C "$REPO" log -1 --format='%h %s' 2>/dev/null)" | tee -a "$log"
else
    echo "[auto-update] 失敗（今の版で表示を続ける）。詳細: $log" | tee -a "$log"
fi
echo done > "$PHASE"
tail -n 1000 "$log" > "$log.tmp" && mv "$log.tmp" "$log"
