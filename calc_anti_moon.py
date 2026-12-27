import streamlit as st
import ephem
import calendar
import folium
import pandas as pd
import datetime as dt
from datetime import timedelta
from math import acos, cos, exp, log, radians, sin
from math import degrees as deg
from zoneinfo import ZoneInfo
from streamlit_folium import st_folium
from tzfpy import get_tz
# Streamlit config
st.set_page_config(layout="wide")

### Configuration
# 高さの表のグラデーション最小値[度]
ALT_FLOOR = -10.0

# 大気で光が弱まる度合い(消散係数)[等級/大気量]。澄んだ高地で0.15前後、霞むほど大きい。
EXTINCTION = 0.25

# 月からこの角度[度]以上離れた空のうち、いちばん高いところの明るさを求める。
# 月のすぐ近くは特に明るく、撮影では避けるため。
MOON_SEPARATION = 60

# 太陽の高さがこの値[度]より上の時間は、薄明か昼なので明るさを出さない(-18度=天文薄明)
TWILIGHT_ALT = -18.0

# 月と地球の平均距離[天文単位]
MOON_MEAN_DISTANCE = 384400 / 149597870.7

# 位置情報が取れないときの観測場所(東京都世田谷区付近)
DEFAULT_LOCATION = (35.6464, 139.6533)

# 観測場所の標高[m]。月の高さへの影響は0.001度未満なので固定値にしている。
ELEVATION = 500

# 既定の表示範囲: 本日の何日前から何日後まで
DAYS_BEFORE = 14
DAYS_AFTER = 21

# 表の列: その日の12:30から翌日の11:30まで1時間ごと
HOURS = list(range(12, 24)) + list(range(0, 12))

### Definition of functions
def get_month_range(year, month):
  return dt.date(year, month, 1), dt.date(year, month, calendar.monthrange(year, month)[1])

def date_range(start_date, end_date):
  diff = (end_date - start_date).days + 1
  return (start_date + timedelta(i) for i in range(diff))

def mag_to_nl(mag):
  # 空の明るさ: 等級/平方秒角 → ナノランベルト
  return 34.08 * exp(20.7233 - 0.92104 * mag)

def nl_to_mag(nl):
  return (20.7233 - log(nl / 34.08)) / 0.92104

def airmass(zenith):
  # 光が通る大気の厚み(天頂=1)。zenithは天頂からの角度[度]
  return (1 - 0.96 * sin(radians(zenith)) ** 2) ** -0.5

def moonlight(altitude, phase, distance):
  # 月明かりによる空の明るさ[ナノランベルト]
  # Krisciunas & Schaefer (1991) PASP 103, 1033 の式
  if altitude <= 0:
    return 0
  moon_zenith = 90 - altitude
  # 見る方向: 月が低ければ天頂、高ければ月と反対側へ傾けて離す
  separation = max(MOON_SEPARATION, moon_zenith)
  view_zenith = separation - moon_zenith
  # 位相角[度]: 満月で0、新月で180
  alpha = deg(acos(max(-1, min(1, 2 * phase - 1))))
  # 大気に入る前の月の光の強さ。月までの距離の変化も入れる
  moon = 10 ** (-0.4 * (3.84 + 0.026 * alpha + 4e-9 * alpha ** 4)) * (MOON_MEAN_DISTANCE / distance) ** 2
  # 月の光が見る方向へ散乱する割合
  scatter = 10 ** 5.36 * (1.06 + cos(radians(separation)) ** 2) + 10 ** (6.15 - separation / 40)
  return (scatter * moon * 10 ** (-0.4 * EXTINCTION * airmass(moon_zenith))
          * (1 - 10 ** (-0.4 * EXTINCTION * airmass(view_zenith))))

def mkdataframes(fdate, ldate, lat, lon, tz, dark_sky):
  # 明るさ・輝面率・高さの3つの表をまとめて作る。時刻は観測場所の現地時間(tz)。
  # dark_skyは月がない夜の空の明るさ[等級/平方秒角]。
  moon = ephem.Moon()
  sun = ephem.Sun()
  dark_nl = mag_to_nl(dark_sky)
  vp = ephem.Observer()
  vp.lat = str(round(lat, 6))
  vp.lon = str(round(lon, 6))
  vp.elevation = ELEVATION

  dates = list(date_range(fdate, ldate))
  brightness, phase, alt = [], [], []
  for date in dates:
    b_row, p_row, a_row = [], [], []
    for hour in HOURS:
      day = date if hour >= 12 else date + timedelta(days=1)
      local = dt.datetime(day.year, day.month, day.day, hour, 30, tzinfo=tz)
      vp.date = local.astimezone(dt.timezone.utc).replace(tzinfo=None)
      moon.compute(vp)
      sun.compute(vp)
      altitude = deg(moon.alt)
      if deg(sun.alt) > TWILIGHT_ALT:
        b_row.append(None)
      else:
        b_row.append(nl_to_mag(dark_nl + moonlight(altitude, moon.moon_phase, moon.earth_distance)))
      p_row.append(round(moon.moon_phase, 6))
      a_row.append(round(altitude, 6))
    brightness.append(b_row)
    phase.append(p_row)
    alt.append(a_row)

  index = pd.Index(dates, name='Date')
  columns = [f'{hour}:30' for hour in HOURS]
  return tuple(pd.DataFrame(rows, index=index, columns=columns, dtype=float) for rows in (brightness, phase, alt))

def table_height(df):
  # 縦スクロールなしで全部の行が見える高さ
  return 35 * (len(df) + 1) + 2

def show_table(df, today, **gradient):
  # 日付を左端に固定した列にして、今日の行に色を付ける
  dates = [f'▶ {d} 今日' if d == today else str(d) for d in df.index]
  table = df.reset_index(drop=True)
  table.insert(0, 'Date', dates)
  hours = list(df.columns)
  style = (
    table.style
    .background_gradient(axis=None, subset=hours, **gradient)
    .highlight_null(color='#cfe3f5', subset=hours)
    .format('{:.2f}', subset=hours)
    .map(lambda v: 'background-color: #ffd54f; color: black' if '今日' in v else '', subset=['Date'])
  )
  st.dataframe(style, height=table_height(df), hide_index=True, placeholder='', column_config={'Date': st.column_config.TextColumn(pinned=True, width=145)})

### Browser geolocation
# ブラウザに位置情報を1回だけ問い合わせる部品。返事が来るとアプリが再実行される。
# 位置情報が使えるのはHTTPSかlocalhostで開いたときだけ。
GEOLOCATION_JS = """
export default function(component) {
  const { parentElement, setStateValue } = component;
  if (parentElement.geolocationAsked) return;
  parentElement.geolocationAsked = true;
  if (!navigator.geolocation) {
    setStateValue('position', { error: 'unsupported' });
    return;
  }
  navigator.geolocation.getCurrentPosition(
    (p) => setStateValue('position', { lat: p.coords.latitude, lon: p.coords.longitude }),
    (e) => setStateValue('position', { error: e.message }),
    { timeout: 10000, maximumAge: 600000 }
  );
}
"""
geolocation = st.components.v2.component('browser_geolocation', js=GEOLOCATION_JS)

### Session state
def set_default_view():
  # 今日の前後・現在地の表示にする
  now = dt.datetime.now(ZoneInfo('Asia/Tokyo'))
  st.session_state.year = now.year
  st.session_state.month = now.month
  st.session_state.month_mode = False
  # 地図のkeyを変えて、クリックした場所を忘れさせる
  st.session_state.map_no = st.session_state.get('map_no', 0) + 1

def use_month():
  st.session_state.month_mode = True

if 'month_mode' not in st.session_state:
  set_default_view()

### Web page main
st.slider(label='Year', min_value=2020, max_value=2040, key='year', on_change=use_month)
st.slider(label='Month', min_value=1, max_value=12, key='month', on_change=use_month)

st.title('Calcurate for the Anti Moon')
st.header('夜の暗さをなんとなく可視化')
st.subheader('現在地の、今日の前後の月明かりを表示します。')
st.caption('スライダーを動かすと選んだ月の1か月分、地図をクリックするとその場所の表示に変わります。')
st.caption('月明かりはKrisciunas & Schaefer (1991)の式による、快晴時に月から60度以上離れた空の推定値です。雲や霞は考えていません。')
st.button('現在地・今日の前後に戻す', on_click=set_default_view)

## Location
position = geolocation(key='geolocation', on_position_change=lambda: None).position
if position and 'lat' in position:
  home = (position['lat'], position['lon'])
  home_label = '現在地'
else:
  home = DEFAULT_LOCATION
  home_label = '世田谷区付近(位置情報を確認中、または取得できません)'

map_key = f'map{st.session_state.map_no}'
clicked = (st.session_state.get(map_key) or {}).get('last_clicked')
if clicked:
  lat, lon = clicked['lat'], clicked['lng']
  label = '地図で選んだ場所'
else:
  lat, lon = home
  label = home_label

## Map
marker = folium.FeatureGroup(name='observer')
# 画像のピンはst_foliumのfeature_group_to_addだと表示されないので、丸印で描く
marker.add_child(folium.CircleMarker([lat, lon], radius=9, color='white', weight=3, fill=True, fill_color='#d32f2f', fill_opacity=1, tooltip='観測場所'))
st_folium(
  folium.Map(location=DEFAULT_LOCATION, zoom_start=8),
  key=map_key, width=1280, height=500, center=home,
  feature_group_to_add=marker, returned_objects=['last_clicked'], wrap_longitude=True,
)

## Dark sky
dark_sky = st.slider('月がない夜の空の暗さ [等級/平方秒角](目安: 都心 18、郊外 20、暗い山 21.5)', min_value=17.0, max_value=22.0, value=21.5, step=0.1)

## Period
tz_name = get_tz(lon, lat) or 'UTC'
tz = ZoneInfo(tz_name)
today = dt.datetime.now(tz).date()
if st.session_state.month_mode:
  fdate, ldate = get_month_range(st.session_state.year, st.session_state.month)
else:
  fdate, ldate = today - timedelta(days=DAYS_BEFORE), today + timedelta(days=DAYS_AFTER)

st.write(f'観測場所: {label} / Lat[緯度]: {lat:.4f} / Lon[経度]: {lon:.4f}')
st.write(f'期間: {fdate} ～ {ldate} / 時刻: 現地時間({tz_name})')

## Tables
df_brightness, df_phase, df_alt = mkdataframes(fdate, ldate, lat, lon, tz, dark_sky)

with st.expander('夜空の暗さの推測値 [等級/平方秒角] @ 大きいほど暗い(1小さいと約2.5倍明るい) / 水色: 薄明・昼', expanded=True):
  # 色は「月がない夜」を黒、それより4等級明るい空を白にする
  show_table(df_brightness, today, cmap='Greys', vmin=dark_sky - 4, vmax=dark_sky)

with st.expander('Moon phase. @月の輝面率 0.00：新月 - 1.00:満月'):
  show_table(df_phase, today, cmap='afmhot')

with st.expander('Alter the moon. @地平線からの月の高さ -90.0:真下 - 0:地平線 - 90.0:直上'):
  show_table(df_alt, today, cmap='bone', vmin=ALT_FLOOR, vmax=90)
