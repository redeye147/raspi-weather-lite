"""
anim_icons.py
今の時間帯（今日の天気の青い枠の列）の天気アイコンだけを動かす。

  晴れ（100）        太陽の光がなめらかに回る（光 1 本分を 2 秒で回るとつなぎ目なく元に戻る）
  晴れ時々曇り（101）・晴れ一時雨（102）・晴れ一時雪（104）
                     左の太陽だけ回り、右の雲・傘・雪の結晶は動かさない（雲などは太陽の上に重ねる）
  夜の晴れ（700・701） 月は動かさず、まわりの小さな星が 1 つずつ、ふわっと明るくなって消える
  雨（202・300・302） 雨粒が落ちる       大雨（306） 雨粒が多く・速く・太く・斜め
  雪（400）          雪がゆらゆら舞う   大雪（405） 雪が多く・速く・風で横に流れる
  それ以外（曇り・晴れ時々曇り・雷・高温の晴れなど）は動かさない

絵はアイコン 1 マスぶんを最初にまとめて作って使い回し、1 秒に FPS 回、そのマスだけを書き換える
（画面全体の描き直しは今までどおり 1 分に 1 回。Pi Zero でも負担は小さい）。
"""

import math
import os
import random

import pygame

from config import ICON_DIR

FPS = 6

KINDS = {
    "100": "sun",
    "101": "sunpart", "102": "sunpart", "104": "sunpart",
    "700": "stars", "701": "stars",
    "202": "rain", "300": "rain", "302": "rain",
    "306": "heavyrain",
    "2020": "drops", "2021": "drops",
    "400": "snow",
    "405": "heavysnow",
}

# 100.png の光は 14 本（約 25.7 度ごとに同じ形）。光 1 本分回ると元の形に戻るので、くり返しにつなぎ目が出ない
SUN_SYMMETRY = 14
SUN_PERIOD_S = 2.0            # 光 1 本分を回る時間
WEATHER_PERIOD_S = 2.0        # 雨・雪のくり返し
STAR_EACH_S = 2.0             # 星 1 つが明るくなって消えるまで
# 月のアイコンの空いた所（左上を 0,0・幅と高さを 1 とした位置、星の大きさ＝高さに対する割合）。
# 絵から遠い所を自動で選んで決めた値（星が月や雲に重ならない）
STAR_SPOTS = {
    "700": [(0.061, 0.577, 0.099), (0.932, 0.859, 0.099), (0.932, 0.127, 0.099)],
    "701": [(0.061, 0.592, 0.099), (0.286, 0.155, 0.086)],
}

RAIN_COLOR = (20, 100, 225)
SNOW_FILL, SNOW_EDGE = (255, 255, 255), (140, 160, 195)
STAR_FILL, STAR_EDGE = (255, 200, 0), (200, 135, 0)


def kind_for(icon_code):
    return KINDS.get(str(icon_code))


def _raw(code):
    return pygame.image.load(os.path.join(ICON_DIR, f"{code}.png")).convert_alpha()


def _scaled(code, w, h):
    return pygame.transform.smoothscale(_raw(code), (w, h))


def _is_sun_color(c):
    """太陽の光・円の色（赤〜だいだい〜黄）"""
    return c.a > 0 and c.r > 180 and c.g < 200 and c.b < 110


def _foreground(code, src, dx):
    """code の絵のうち、太陽（100.png を dx ずらしたもの）と違う所＝右の雲・傘・雪の結晶だけを抜き出す"""
    img = _raw(code)
    w, h = img.get_size()
    fg = pygame.Surface((w, h), pygame.SRCALPHA)
    fg.fill((0, 0, 0, 0))
    for y in range(h):
        for x in range(w):
            p = img.get_at((x, y))
            if p.a == 0 or _is_sun_color(p):
                continue
            q = src.get_at((x - dx, y)) if 0 <= x - dx < src.get_width() else pygame.Color(0, 0, 0, 0)
            if abs(p.r - q.r) + abs(p.g - q.g) + abs(p.b - q.b) + abs(p.a - q.a) > 40:
                fg.set_at((x, y), p)
    return fg


def _sun_left(img):
    xs = [x for x in range(img.get_width()) for y in range(0, img.get_height(), 2) if _is_sun_color(img.get_at((x, y)))]
    return min(xs) if xs else 0


def _sunpart_frames(code, w, h):
    """晴れ時々曇りなど：左の太陽（100.png と同じ大きさ）だけを回し、右の雲などは止めたまま上に重ねる"""
    src = _raw("100")
    dx = _sun_left(_raw(code)) - _sun_left(src)              # 太陽の位置のずれ（101 は 100 より 30 左）
    return _sun_frames("100", w, h, dx=dx, overlay=_foreground(code, src, dx))


def _sun_frames(code, w, h, dx=0, overlay=None):
    """元の絵（150×90）の中で太陽だけを回してから縮める（縮めたあとに回すと形がゆがんでガタつく）"""
    src = _raw(code)
    r = src.get_bounding_rect(min_alpha=40)
    side = max(r.w, r.h)
    sq = pygame.Rect(0, 0, side, side)
    sq.center = r.center
    part = pygame.Surface((side, side), pygame.SRCALPHA)
    part.blit(src, (0, 0), sq)
    n = max(1, round(SUN_PERIOD_S * FPS))
    frames = []
    for k in range(n):
        # 半コマずらして回す：0 度の絵だけ回転のなめらか処理を通らず形がくっきりして、くり返しの切れ目が目立つのを防ぐ
        rot = pygame.transform.rotozoom(part, -(k + 0.5) * (360 / SUN_SYMMETRY) / n, 1.0)
        out = pygame.Surface(src.get_size(), pygame.SRCALPHA)
        out.blit(rot, (sq.centerx + dx - rot.get_width() // 2, sq.centery - rot.get_height() // 2))
        if overlay is not None:
            out.blit(overlay, (0, 0))
        frames.append(pygame.transform.smoothscale(out, (w, h)))
    return frames


def _rain_frames(code, w, h, heavy):
    base = _scaled(code, w, h)
    n = max(1, round(WEATHER_PERIOD_S * FPS))
    count, speed, width, length, slant = (19, 2, 3, 13, 0.3) if heavy else (7, 1, 2, 9, 0.15)   # 雨粒の数は 2026-10 に 8 割に（24→19・9→7）
    rnd = random.Random(1)
    drops = [(rnd.uniform(0.05, 1.0) * w, rnd.uniform(0, 1)) for _ in range(count)]
    frames = []
    for k in range(n):
        f = base.copy()
        for x0, p in drops:
            y = ((p + speed * k / n) % 1.0) * (h + length) - length
            x = x0 - (y + length) * slant
            pygame.draw.line(f, RAIN_COLOR, (x, y), (x - length * slant, y + length), width)
        frames.append(f)
    return frames


# 小雨（2020：閉じた傘＋しずく）：しずくのない下絵（2020N）に、3 つのしずくをゆっくり落とす（2026-12-06）
# （ほかの雨と同じ線を落とすと、絵のしずくと二重になるため）。位置は 150×90 の絵の中の割合
DROP_COLOR = (15, 123, 219)
DROPS = {   # x・落ち始めのずれ・大きさ（2021 は開きかけの傘＋しずく。しずくは傘の右）
    "2020": [(136 / 150, 0.0, 1.4), (143 / 150, 0.35, 1.2), (133 / 150, 0.7, 1.05)],
    "2021": [(115 / 150, 0.0, 1.4), (129 / 150, 0.35, 1.25), (113 / 150, 0.7, 1.1)],
}


def _teardrop(surf, x, y, r):
    """しずく（下が丸く、上がとがる）。r は丸の半径"""
    pygame.draw.circle(surf, DROP_COLOR, (round(x), round(y)), max(1, round(r)))
    pygame.draw.polygon(surf, DROP_COLOR, [(x - r * 0.95, y - r * 0.3), (x + r * 0.95, y - r * 0.3), (x, y - r * 2.4)])


def _drop_frames(code, w, h):
    base = _scaled(f"{code}N", w, h)
    n = max(1, round(WEATHER_PERIOD_S * FPS))
    unit = h / 90
    frames = []
    for k in range(n):
        f = base.copy()
        for fx, ph, sc in DROPS[str(code)]:
            q = (ph + k / n) % 1.0
            _teardrop(f, fx * w, (0.12 + q * 0.8) * h, 4 * sc * unit)
        frames.append(f)
    return frames


def _snow_frames(code, w, h, heavy):
    base = _scaled(code, w, h)
    n = max(1, round(WEATHER_PERIOD_S * FPS))
    count, speed, wind = (22, 2, 0.45) if heavy else (8, 1, 0.0)   # 雪の数は 2026-10 に 8 割に（28→22・10→8）
    rad = max(2, round(h * 0.055))
    rnd = random.Random(2)
    flakes = [(rnd.uniform(0, 1) * w, rnd.uniform(0, 1), rnd.uniform(0, 6.28)) for _ in range(count)]
    frames = []
    for k in range(n):
        f = base.copy()
        for x0, p, ph in flakes:
            q = (p + speed * k / n) % 1.0
            x = (x0 - q * wind * w) % w + 4 * math.sin(ph + k * 2 * math.pi / n)   # 大雪は風で横に流れる
            y = q * h
            pygame.draw.circle(f, SNOW_FILL, (int(x), int(y)), rad)
            pygame.draw.circle(f, SNOW_EDGE, (int(x), int(y)), rad, 1)
        frames.append(f)
    return frames


def _sparkle(surf, cx, cy, r, a):
    """4 方向に光る小さな星（a：明るさ 0〜1）"""
    if r < 1 or a <= 0.03:
        return
    size = int(r * 4) + 4
    s = pygame.Surface((size, size), pygame.SRCALPHA)
    c = size / 2
    pts = [(c, c - 2 * r), (c + r * 0.35, c - r * 0.35), (c + 2 * r, c), (c + r * 0.35, c + r * 0.35),
           (c, c + 2 * r), (c - r * 0.35, c + r * 0.35), (c - 2 * r, c), (c - r * 0.35, c - r * 0.35)]
    alpha = int(255 * a)
    pygame.draw.polygon(s, (*STAR_FILL, alpha), pts)
    pygame.draw.polygon(s, (*STAR_EDGE, alpha), pts, 1)
    pygame.draw.circle(s, (255, 255, 220, alpha), (int(c), int(c)), max(1, int(r * 0.45)))
    surf.blit(s, (cx - c, cy - c))


def _star_frames(code, w, h):
    """月は動かさず、星が 1 つずつ順番に、ふわっと明るくなってふわっと消える"""
    base = _scaled(code, w, h)
    spots = STAR_SPOTS.get(code, [])
    each = max(1, round(STAR_EACH_S * FPS))
    frames = []
    for k in range(each * max(1, len(spots))):
        f = base.copy()
        if spots:
            n, local = divmod(k, each)
            fx, fy, fs = spots[n]
            a = math.sin(math.pi * local / each) ** 2            # 0 → 1 → 0 をなめらかに
            r = fs * h
            _sparkle(f, fx * w, fy * h, r * (0.85 + 0.15 * a), a)
        frames.append(f)
    return frames


_cache = {}


def frames_for(icon_code, w, h):
    """アニメーションの絵の並び（無ければ None）。同じアイコン・大きさは作り直さない"""
    kind = kind_for(icon_code)
    if kind is None or w <= 0 or h <= 0:
        return None
    key = (str(icon_code), w, h)
    if key not in _cache:
        try:
            if kind == "sun":
                frames = _sun_frames(icon_code, w, h)
            elif kind == "sunpart":
                frames = _sunpart_frames(str(icon_code), w, h)
            elif kind == "stars":
                frames = _star_frames(icon_code, w, h)
            elif kind == "drops":
                frames = _drop_frames(icon_code, w, h)
            elif kind in ("rain", "heavyrain"):
                frames = _rain_frames(icon_code, w, h, kind == "heavyrain")
            else:
                frames = _snow_frames(icon_code, w, h, kind == "heavysnow")
        except Exception:
            frames = None
        _cache.clear()                         # 今の時間帯の 1 つだけ覚えておく（メモリを使いすぎない）
        _cache[key] = frames
    return _cache[key]
