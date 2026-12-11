"""列を TAF・降水短時間予報で直す（fc_blend.py）"""
import datetime

import fc_blend
import taf
from utils import JST

UTC = datetime.timezone.utc


def slot(h, code="100", pop="0.0mm", wind=5, temp=20, precs=(0, 0, 0)):
    dt = datetime.datetime(2026, 10, 24, h, tzinfo=JST)
    return {"datetime": dt, "hour": f"{h:02d}", "code": code, "pop": pop, "temp_val": temp,
            "wind_val": wind, "wind": f"{wind}m", "wind_dir": 90,
            "hours": [{"t": (dt + datetime.timedelta(hours=i)).strftime("%Y-%m-%dT%H:00"), "prec": p}
                      for i, p in enumerate(precs)]}


def key(h):
    return f"2026-10-24T{h:02d}:00"


def test_taf_wind_and_weather():
    # 2406/2512 UTC = 24 日 15 時〜26 日 21 時 JST
    t = taf.parse_taf("TAF RJGG 240505Z 2406/2512 33016KT 9999 FEW030 TEMPO 2409/2412 -SHRA", datetime.datetime(2026, 10, 24, 6, tzinfo=UTC))
    out = fc_blend.blend([slot(12), slot(15, code="101"), slot(18, code="306", pop="12.0mm")], taf=t)
    assert out[0]["wind_val"] == 5 and "taf" not in out[0]                 # 予報の期間の前の列はそのまま
    assert out[1]["wind_val"] == 8 and out[1]["wind_dir"] == 330          # 16kt → 8m/s
    assert out[1]["code"] == "101"                                         # 天気の指定なし → そのまま
    assert out[2]["code"] == "306"                                         # 「ときどき弱いにわか雨」で大雨を下げない


def test_taf_icons():
    s = lambda wx=(), tempo=(): {"wind_kt": None, "wind_dir": None, "wx": list(wx), "tempo_wx": list(tempo)}
    assert fc_blend.taf_icon("100", s(tempo=["-SHRA"])) == "102"           # 晴一時雨
    assert fc_blend.taf_icon("200", s(tempo=["-SN"])) == "204"             # 曇一時雪
    assert fc_blend.taf_icon("200", s(wx=["RA"])) == "302"
    assert fc_blend.taf_icon("101", s(tempo=["TSRA"])) == "350"
    assert fc_blend.taf_icon("101", s(wx=["BR"])) == "101"                 # もやは天気を変えない
    assert fc_blend.taf_icon("100", s(wx=["FG"])) == "209"
    assert fc_blend.taf_icon("306", s(wx=["-RA"])) == "306"                # 悪い方にだけ直す


def test_rain_forecast():
    hours = {key(13): 0, key(14): 3.0, key(15): 0, key(16): 0, key(17): 0, key(18): 0, key(19): 0}
    out = fc_blend.blend([slot(12, precs=(0.2, 0, 0)), slot(15, code="302", pop="2.0mm"), slot(18, pop="1.0mm", precs=(0, 0.4, 0))],
                         rain_hours=hours)
    assert out[0]["pop"] == "3.0mm" and out[0]["code"] == "300"            # 予報に雨 → 雨のアイコン
    assert out[1]["pop"] == "0.0mm" and out[1]["code"] == "200"            # 3 時間とも雨なし → 曇り
    assert out[2]["pop"] == "0.4mm" and out[2]["code"] == "100"            # 20・21 時までは予報なし → 今までの値と合わせる
    cold = fc_blend.blend([slot(12, temp=0)], rain_hours={key(13): 40.0})
    assert cold[0]["code"] == "405"
    assert fc_blend.blend([slot(21)], rain_hours=hours)[0]["pop"] == "0.0mm"   # 予報の範囲外の列はそのまま
    assert "rainfc" not in fc_blend.blend([slot(21)], rain_hours=hours)[0]


def test_thunder_kept_when_no_rain():
    hours = {key(16): 0, key(17): 0, key(18): 0}
    assert fc_blend.blend([slot(15, code="350")], rain_hours=hours)[0]["code"] == "350"
    assert fc_blend.blend([slot(15, code="202")], rain_hours=hours)[0]["code"] == "2020"  # 「一時雨」は小雨として残す


def test_strength_icon_by_amount():
    """雨・雪の強さは量で 3 段階（2026-12-06）"""
    si = fc_blend.strength_icon
    assert [si("300", mm) for mm in (0.0, 0.1, 0.9, 1.0, 9.9, 10.0)] == ["2020", "2020", "2020", "300", "300", "306"]
    assert si("306", 8.0) == "300"                       # 予報の「強い雨」でも 10 mm 未満は普通の傘
    assert si("302", 3.0) == "300"                       # 傘＋雲（軽く見える）は使わない
    assert si("202", 1.2) == "300"                       # 霧雨でも 1 mm 以上は雨
    assert [si("400", mm) for mm in (0.3, 1.0, 2.9, 3.0)] == ["204", "400", "400", "405"]
    assert si("350", 0.1) == "350" and si("200", 5.0) == "200"   # 雷・曇りはそのまま
    assert si("102", 0.2) == "1022" and si("102", 2.0) == "300"  # 晴れ時々雨は量が少なければ太陽＋小さい薄い傘
    assert si("300", None) == "300"                      # 量が分からなければそのまま


def test_strength_icon_taf_floor():
    """TAF・実況が並の雨・強い雨なら、量が少なくてもそれより弱くしない（「一時」も含む）"""
    si = fc_blend.strength_icon
    assert si("300", 0.1, ["-SHRA"]) == "2020"
    assert si("300", 0.1, ["-SHRA", "SHRA"]) == "300"            # ふだんが並の雨 → 傘
    assert si("300", 0.1, ["-SHRA"], ["SHRA"]) == "2021"         # 「一時」だけ並の雨 → 小さい傘
    assert si("300", 2.0, ["-SHRA"], ["SHRA"]) == "300"          # 1 mm 以上なら量のとおり
    assert si("300", 0.1, [], ["+SHRA"]) == "306"                # 「一時」の強い雨は強い雨のまま
    assert si("400", 0.2, [], ["SN"]) == "400"                   # 雪に小さい傘は無い
    assert si("2021", 0.1) == "2021"                             # 今の列でレーダーだけで直しても残す
    assert si("2021", 1.5) == "300"
    assert si("300", 0.0, ["+RA"]) == "306"
    assert si("400", 0.2, ["SN"]) == "400"
    assert si("300", 0.1, ["VCSH", "BR", "DZ"]) == "2020"


def test_blend_tempo_shra_keeps_umbrella():
    """2026-12-06 の RJGG：ふだん弱いにわか雨・19〜24 時に一時並のにわか雨。21 時の列（0.1 mm）は小さい傘、0 時（0.3 mm）は小雨"""
    t = taf.parse_taf("TAF RJGG 060505Z 0606/0712 35006KT 4000 BR FEW005 BKN015 BECMG 0607/0609 8000 -SHRA "
                      "TEMPO 0610/0615 4000 SHRA BR FEW002 BKN005 TEMPO 0615/0618 4000 -SHRA BR FEW004 BKN008 "
                      "BECMG 0700/0703 12010KT", datetime.datetime(2026, 12, 6, 6, tzinfo=UTC))
    def s(day, h, pop):
        d = slot(h, code="300", pop=pop)
        d["datetime"] = datetime.datetime(2026, 12, day, h, tzinfo=JST)
        return d
    out = fc_blend.blend([s(6, 18, "3.0mm"), s(6, 21, "0.1mm"), s(7, 0, "0.3mm"), s(7, 3, "0.1mm"), s(7, 6, "0.0mm")], taf=t)
    assert [o["code"] for o in out] == ["300", "2021", "2020", "2020", "2020"]


def test_rain_level():
    rl = fc_blend.rain_level
    assert [rl(mm) for mm in (0.0, 0.9, 1.0, 4.9, 5.0, 9.9, 10.0)] == [0, 0, 1, 1, 2, 2, 3]
    assert [rl(mm, "400") for mm in (0.5, 1.0, 2.9, 3.0)] == [0, 1, 1, 3]
    assert rl(None) == 0


def test_taf_only_light_rain_with_dry_model_is_2022():
    """2026-12-06 の 7 日朝：予報サービスは晴れ・0.0 mm、TAF の本文だけが弱いにわか雨 → 雲＋小さい閉じた傘（2022）"""
    t = taf.parse_taf("TAF RJGG 060505Z 0606/0712 35006KT 4000 BR FEW005 BKN015 BECMG 0607/0609 8000 -SHRA "
                      "TEMPO 0610/0615 4000 SHRA BR FEW002 BKN005 TEMPO 0615/0618 4000 -SHRA BR FEW004 BKN008 "
                      "BECMG 0700/0703 12010KT", datetime.datetime(2026, 12, 6, 6, tzinfo=UTC))
    def s(h, code, pop):
        d = slot(h, code=code, pop=pop)
        d["datetime"] = datetime.datetime(2026, 12, 7, h, tzinfo=JST)
        return d
    out = fc_blend.blend([s(3, "202", "0.2mm"), s(6, "100", "0.0mm"), s(9, "200", "0.0mm"), s(12, "200", "0.5mm"),
                          s(15, "202", "0.0mm")], taf=t)
    assert [o["code"] for o in out] == ["2020", "2022", "2022", "2020", "2020"]
    # 量が 0.1 mm 以上なら小雨、予報サービスに雨（霧雨）があれば 0.0 mm でも小雨のまま


def test_2022_kept_or_upgraded_in_current_column():
    si = fc_blend.strength_icon
    assert si("2022", 0.0) == "2022"
    assert si("2022", 0.3) == "2020" and si("2022", 3.0) == "300"


def test_sunny_tempo_light_rain_is_1022_and_moon_at_night():
    """晴れの予報に TAF の「一時、弱い雨」→ 今日の表は太陽＋小さい薄い傘（1022）、夜は月（7022）（2026-12-11）"""
    import weather_draw
    t = taf.parse_taf("TAF RJGG 060505Z 0606/0712 35006KT 9999 FEW030 TEMPO 0608/0614 -SHRA",
                      datetime.datetime(2026, 12, 6, 6, tzinfo=UTC))
    d = slot(18, code="100", pop="0.0mm")
    d["datetime"] = datetime.datetime(2026, 12, 6, 18, tzinfo=JST)
    assert fc_blend.blend([d], taf=t)[0]["code"] == "1022"
    assert fc_blend.strength_icon("1022", 0.0) == "1022" and fc_blend.strength_icon("1022", 1.5) == "300"
    assert weather_draw.night_icon("1022") == "7022" and weather_draw.night_icon("102") == "702"
    assert weather_draw.night_icon("1000") is None and weather_draw.night_icon("2022") is None
