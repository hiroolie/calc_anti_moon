import streamlit as st
import ephem
import calendar
import folium
import pandas as pd
import datetime as dt
from datetime import timedelta
from math import degrees as deg
from zoneinfo import ZoneInfo
from streamlit_folium import st_folium
from tzfpy import get_tz
# Streamlit config
st.set_page_config(layout="wide")

### Configuration
# 月が「実質沈んでいる」とみなす高さのしきい値[度]。
# この値以下なら月明かりなし(明るさ0)として扱い、高さの表のグラデーション最小値(vmin)にも使う。
ALT_FLOOR = -10.0

# 明るさに掛ける高さ係数の効きの強さ。
# 1.0=線形。値を大きくするほど低い月をより暗くする(暗さの反映を強める)。
ALT_HEIGHT_GAIN = 1.2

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

def calc_brightness(altitude, phase):
  # 月の高さがALT_FLOOR以下なら月明かりなしとして0
  if altitude <= ALT_FLOOR:
    return 0
  base = ((altitude + 90) * phase) / 2
  # 高さ係数: ALT_FLOORで0.0、天頂(90度)で1.0になる重み。
  # 低い月ほど暗く(0に近く)なるように土台の明るさへ掛ける。
  alt_weight = ((altitude - ALT_FLOOR) / (90 - ALT_FLOOR)) ** ALT_HEIGHT_GAIN
  return round(base * alt_weight, 6)

def mkdataframes(fdate, ldate, lat, lon, tz):
  # 明るさ・輝面率・高さの3つの表をまとめて作る。時刻は観測場所の現地時間(tz)。
  moon = ephem.Moon()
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
      altitude = deg(moon.alt)
      b_row.append(calc_brightness(altitude, moon.moon_phase))
      p_row.append(round(moon.moon_phase, 6))
      a_row.append(round(altitude, 6))
    brightness.append(b_row)
    phase.append(p_row)
    alt.append(a_row)

  index = pd.Index(dates, name='Date')
  columns = [f'{hour}:30' for hour in HOURS]
  return tuple(pd.DataFrame(rows, index=index, columns=columns) for rows in (brightness, phase, alt))

def table_height(df):
  # 縦スクロールなしで全部の行が見える高さ
  return 35 * (len(df) + 1) + 2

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
st.caption('月の輝面率と高さを掛けてみただけなので本当の明るさかどうかは不明。')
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

## Period
tz_name = get_tz(lon, lat) or 'UTC'
tz = ZoneInfo(tz_name)
if st.session_state.month_mode:
  fdate, ldate = get_month_range(st.session_state.year, st.session_state.month)
else:
  today = dt.datetime.now(tz).date()
  fdate, ldate = today - timedelta(days=DAYS_BEFORE), today + timedelta(days=DAYS_AFTER)

st.write(f'観測場所: {label} / Lat[緯度]: {lat:.4f} / Lon[経度]: {lon:.4f}')
st.write(f'期間: {fdate} ～ {ldate} / 時刻: 現地時間({tz_name})')

## Tables
df_brightness, df_phase, df_alt = mkdataframes(fdate, ldate, lat, lon, tz)

with st.expander('夜空の明るさの推測値 @ 0.00:暗 - 99.0:明', expanded=True):
  st.dataframe(df_brightness.style.background_gradient(cmap='Greys_r', axis=None).format('{:.2f}'), height=table_height(df_brightness))

with st.expander('Moon phase. @月の輝面率 0.00：新月 - 1.00:満月'):
  st.dataframe(df_phase.style.background_gradient(cmap='afmhot', axis=None).format('{:.2f}'), height=table_height(df_phase))

with st.expander('Alter the moon. @地平線からの月の高さ -90.0:真下 - 0:地平線 - 90.0:直上'):
  st.dataframe(df_alt.style.background_gradient(cmap='bone', axis=None, vmin=ALT_FLOOR, vmax=90).format('{:.2f}'), height=table_height(df_alt))
