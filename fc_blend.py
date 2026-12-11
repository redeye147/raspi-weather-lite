"""
fc_blend.py
今日の天気の列（Open-Meteo の気象庁モデル）を、より当たりやすい予報で直した「表示用の写し」を作る。

  1. TAF（空港の予報官の予報。taf.py）が出ている時間の列
       風速・風向 → TAF の風（ふだんの風と「ときどき」の風のうち強い方）
       天気       → TAF に雷・雨・雪・霧があれば、その天気に（悪い方にだけ直す。見落とし防止）
  2. 降水短時間予報（fetch_rainfcst.py）が出ている 6 時間先までの列
       降水量     → 降水短時間予報の 1 時間ごとの雨のいちばん多い値（予報の無い時間は今までの値）
       天気       → 雨が出ていれば雨（雪）のアイコンに。3 時間とも雨なしなら、雨・雪のアイコンを曇りに
  3. すべての列：雨・雪のアイコンの強さを、降水量で 3 段階に（strength_icon）
今の時間帯の列は、このあと実況（obs_now.py）でさらに置き換える。
元の予報（hourly）は変えない（予報の精度の記録 verify.py は元の予報で取る）。
"""

import datetime

from fetch_rainfcst import hour_key

KT_TO_MS = 0.514444
RAIN_MM = 1.0              # 降水短時間予報でこれ以上なら「雨あり」としてアイコンを雨に
SNOW_TEMP = 1              # 気温がこれ以下なら雨ではなく雪のアイコン
HEAVY_MM = 30.0            # これ以上なら大雨（大雪）のアイコン

# アイコンの「悪さ」：大きいほど悪い。悪い方にだけ直す
_RANK = {"350": 9, "405": 8, "306": 8, "400": 7, "302": 7, "300": 6, "202": 5, "2020": 5, "2021": 5.5, "2022": 4.5, "1022": 4, "204": 5,
         "102": 4, "104": 4, "209": 3}
_DEFINITE_PRECIP = {"300", "302", "306", "400", "405"}   # 降水短時間予報で雨なしなら曇りに戻すアイコン


def _rank(code):
    return _RANK.get(str(code), 0)


def _worse(code, new):
    return new if _rank(new) > _rank(code) else code


def taf_icon(code, summary):
    """TAF の天気から、列のアイコンを悪い方に直す"""
    wx, tempo = summary["wx"], summary["tempo_wx"]
    has = lambda codes, key: any(key in c for c in codes if not c.startswith("VC"))
    if has(wx + tempo, "TS"):
        return _worse(code, "350")
    if any(has(wx, k) for k in ("RA", "DZ", "SN", "SG", "PL", "GR", "GS", "SH")):
        import obs_now
        return _worse(code, obs_now.icon_code_from_metar({"wx_codes": wx, "clouds": []}))
    snow = any(has(tempo, k) for k in ("SN", "SG", "PL"))
    if snow or any(has(tempo, k) for k in ("RA", "DZ", "GR", "GS", "SH")):
        sunny = str(code) in ("100", "101")
        return _worse(code, ("104" if snow else "102") if sunny else ("204" if snow else "202"))
    if any(c in ("FG", "FZFG") for c in wx):
        return _worse(code, "209")
    return code


def apply_taf(item, summary):
    item = dict(item)
    if summary["wind_kt"] is not None:
        ms = round(summary["wind_kt"] * KT_TO_MS)
        item["wind_val"] = ms
        item["wind"] = f"{ms}m"
        item["wind_dir"] = summary["wind_dir"]
        item["wind_variable"] = summary["wind_dir"] is None and ms > 0   # VRB は矢印の代わりに「---」
    item["code"] = taf_icon(item.get("code"), summary)
    item["taf"] = True
    return item


def _rain_code(mm, temp):
    snow = temp is not None and temp <= SNOW_TEMP
    if mm >= HEAVY_MM:
        return "405" if snow else "306"
    return "400" if snow else "300"


def apply_rainfc(item, hours):
    """hours = {"2026-10-24T13:00": その時刻までの 1 時間の雨(mm/h)}。列の 3 時間に 1 つも予報が無ければ None"""
    dt = item.get("datetime")
    if not isinstance(dt, datetime.datetime):
        return None
    fc, om = [], []
    for h in (1, 2, 3):                                   # 列 09 時 → 10:00・11:00・12:00 までの 1 時間
        key = hour_key(dt + datetime.timedelta(hours=h))
        if key in hours:
            fc.append(hours[key])
        else:
            t = hour_key(dt + datetime.timedelta(hours=h - 1))
            src = next((x for x in item.get("hours") or [] if x.get("t") == t), None)
            if src and src.get("prec") is not None:
                om.append(src["prec"])
    if not fc:
        return None
    item = dict(item)
    mm = max(fc + om)
    item["pop"] = f"{mm:.1f}mm"
    code = str(item.get("code"))
    if max(fc) >= RAIN_MM:
        item["code"] = _worse(code, _rain_code(max(fc), item.get("temp_val")))
    elif len(fc) == 3 and max(fc) == 0 and code in _DEFINITE_PRECIP:
        item["code"] = "200"                              # 3 時間とも雨雲なし → 雨・雪のアイコンは曇りに
    item["rainfc"] = True
    return item


# ------------------------------------------------------------------ 雨・雪の強さ（2026-12-06）
# 雨か雪か（曇り・雷か）は天気の種類（予報・TAF・実況）で決め、強さは 1 時間の量（列の「降水量」）で 3 段階に分ける。
# 以前は天気の種類だけで決めていたので、0.1 mm と 3 mm が同じ傘になったり、10 mm 未満で大雨のアイコンが出たりした。
#   雨: 0.1〜0.9 小雨（2020：閉じた傘＋しずく。今日の天気の表だけ。1 週間の天気の 202 曇一時雨はそのまま）/ 1〜9.9 雨（300）/ 10〜 強い雨（306）
#   雪: 0.1〜0.9 小雪（204）/ 1〜2.9 雪（400）/ 3〜 大雪（405）（量はとけた水の量。1 mm でおよそ 1 cm の雪）
# 空港の予報官（TAF）や実況（METAR）が並の雨（RA）・強い雨（+RA）なら、その強さより弱くはしない。
# ただし量が 1 mm 未満で、TAF の「一時」だけが並の雨なら、開きかけの傘（2021）にする（ふだんの傘と見分ける）。
# 予報サービスは雨なしで 0.0 mm、TAF だけが弱い雨なら、雲＋小さい閉じた傘（2022。雨の可能性だけ）。
# 雷（350）・霧などはそのまま。
RAIN_STEPS = (1.0, 10.0)
SNOW_STEPS = (1.0, 3.0)
_RAIN_CODES = {"102", "1022", "202", "2020", "2021", "2022", "300", "302", "306"}
TEMPO_RAIN = "2021"         # 開きかけの傘：1 mm 未満だが、TAF の「一時」が並の雨（2026-12-06）
TAF_ONLY_RAIN = "2022"      # 雲＋小さい閉じた傘：予報サービスは雨なしで 0.0 mm、TAF だけが弱い雨（2026-12-06）
SUNNY_RAIN = "1022"         # 晴れ一時雨（今日の天気の表だけ）：太陽＋小さい薄い色の閉じた傘（夜は 7022。2026-12-11）
DRY_MM = 0.05               # これ未満は「0.0 mm」
_SNOW_CODES = {"104", "204", "400", "405"}
_LEVEL_CODES = {False: ("2020", "300", "306"), True: ("204", "400", "405")}
_PRECIP_KEYS = ("RA", "SN", "SG", "PL", "GR", "GS")


def precip_mm(item):
    """列の降水量（"3.0mm" → 3.0）。無ければ None"""
    try:
        return float(str(item.get("pop")).replace("mm", ""))
    except (TypeError, ValueError):
        return None


def is_snow(code):
    return str(code) in _SNOW_CODES


def mm_level(mm, snow=False):
    """量の段階 0（小雨・小雪）/ 1（雨・雪）/ 2（強い雨・大雪）"""
    lo, hi = SNOW_STEPS if snow else RAIN_STEPS
    return 0 if mm < lo else 1 if mm < hi else 2


def wx_level(wx):
    """TAF・METAR の天気（"-SHRA" など）のいちばん強い段階。弱い（-）・霧雨だけ・降水なしは 0"""
    level = 0
    for c in wx or []:
        if c.startswith("VC") or not any(k in c for k in _PRECIP_KEYS):
            continue
        level = max(level, 2 if c.startswith("+") else 0 if c.startswith("-") else 1)
    return level


def strength_icon(code, mm, wx=None, tempo=None):
    """雨・雪のアイコンを、量（mm/h）と TAF・実況の強さで 3 段階に。雨・雪でなければそのまま。
    wx はふだんの天気（TAF の本文・実況）、tempo は TAF の「一時」の天気。
    雨で、量もふだんの天気も小雨の段階なのに「一時」が並の雨なら、開きかけの傘（2021）。「一時」の強い雨（+RA）は強い雨のまま"""
    code = str(code)
    if code not in _RAIN_CODES and code not in _SNOW_CODES:
        return code
    snow = code in _SNOW_CODES
    if mm is None:
        return code
    base = max(mm_level(mm, snow), wx_level(wx))
    t = wx_level(tempo)
    if code == TAF_ONLY_RAIN and mm < DRY_MM and base == 0 and t == 0:
        return code                                       # （今の列のレーダーだけの直しでも、雨が無ければ残す）
    if not snow and base == 0 and (t == 1 or (t == 0 and code == TEMPO_RAIN)):
        return TEMPO_RAIN                                 # （TEMPO_RAIN を作り直すとき＝今の列のレーダーだけの直しでも残す）
    level = max(base, t)
    if level == 0 and code in ("102", SUNNY_RAIN):
        return SUNNY_RAIN                                 # 晴れ一時雨は、量が少なければ太陽＋小さい薄い傘（1 週間の天気の 102 は通らない）
    if level == 0 and code == "104":
        return code                                       # 晴れ一時雪は、量が少なければそのまま
    return _LEVEL_CODES[snow][level]


def rain_level(mm, code=None):
    """降水量の数字の強調（サイネージ・子機の表で同じ）。0 ふつう / 1 青 / 2 青の太字 / 3 青の太字＋薄い青の背景
       雨: 〜0.9 / 1〜4.9 / 5〜9.9 / 10〜   雪: 〜0.9 / 1〜2.9 / – / 3〜"""
    if mm is None or mm < 1.0:
        return 0
    if is_snow(code):
        return 3 if mm >= SNOW_STEPS[1] else 1
    return 3 if mm >= RAIN_STEPS[1] else 2 if mm >= 5.0 else 1


def apply_strength(item, wx=None, tempo=None):
    code = strength_icon(item.get("code"), precip_mm(item), wx, tempo)
    if code == str(item.get("code")):
        return item
    return dict(item, code=code)


def blend(hourly, taf=None, rain_hours=None):
    """TAF（taf.parse_taf の結果）と降水短時間予報（{時刻: mm/h}）で直した写し"""
    import taf as taf_mod
    out = []
    for item in hourly:
        dt = item.get("datetime")
        model_code = str(item.get("code"))
        wx, tempo = [], []
        if taf is not None and isinstance(dt, datetime.datetime):
            s = taf_mod.slot_summary(taf, dt)
            if s is not None:
                item = apply_taf(item, s)
                wx, tempo = s["wx"], s["tempo_wx"]
        if rain_hours:
            item = apply_rainfc(item, rain_hours) or item
        item = apply_strength(item, wx, tempo)
        # 予報サービスは雨なし（晴れ・曇り）で 0.0 mm なのに、TAF の弱い雨（ふだん・一時）だけで小雨になった列は、
        # 雲＋小さい閉じた傘に（2026-12-06 の 7 日朝：TAF の「弱いにわか雨」に「雨がやむ」が無く、晴れの予報でも小雨が続いた）
        mm = precip_mm(item)
        if (item.get("code") == _LEVEL_CODES[False][0] and mm is not None and mm < DRY_MM
                and model_code not in _RAIN_CODES and model_code not in _SNOW_CODES and model_code != "350"):
            item = dict(item, code=TAF_ONLY_RAIN)
        out.append(item)
    return out
