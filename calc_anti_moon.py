import streamlit as st
import ephem
import calendar
import folium
import matplotlib
import numpy as np
import pandas as pd
import datetime as dt
import gzip
import json
import urllib.request
from datetime import timedelta
from math import acos, cos, exp, log, log10, radians, sin
from math import degrees as deg
from pathlib import Path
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

# 天文薄明: 太陽の高さ[度]がこの範囲の時間。これより高い時間は明るさを出さない
TWILIGHT_BOTTOM = -18.0
TWILIGHT_TOP = -12.0

# 夜空の色の範囲[等級/平方秒角]。場所が違っても比べられるように固定する。
SKY_WHITE = 17.0
SKY_BLACK = 22.0
# 中間の明るさの塗り方。1.0=等級に比例。小さいほど全体を黒寄りにする。
SKY_GAMMA = 0.6

# 光害マップ(David Lorenz, Light Pollution Atlas)の年と、値が取れないときの空の暗さ
ATLAS_YEAR = 2025
ATLAS_URL = 'https://djlorenz.github.io/astronomy/binary_tiles/{}/binary_tile_{}_{}.dat.gz'
DEFAULT_DARK_SKY = 21.5

# 月と地球の平均距離[天文単位]
MOON_MEAN_DISTANCE = 384400 / 149597870.7

# 位置情報が取れないときの観測場所(東京都世田谷区付近)
DEFAULT_LOCATION = (35.6464, 139.6533)

# 車で行ける範囲(到達圏)。渋滞と休憩を含まない時間[分]ごとの色と、道の選び方ごとの名前
REACH_FILE = Path(__file__).with_name('reach.geojson')
REACH_COLORS = {120: '#2e9e3f', 180: '#f2b200', 240: '#e88a8a'}
REACH_MODES = {'highway': '高速あり', 'tollfree': '高速なし'}

# 観測場所の標高[m]。月の高さへの影響は0.001度未満なので固定値にしている。
ELEVATION = 500

# 既定の表示範囲: 本日の何日前から何日後まで
DAYS_BEFORE = 14
DAYS_AFTER = 21

# 表の列: その日の12:00から翌日の11:30まで30分ごと
TIMES = [(hour, minute) for hour in [*range(12, 24), *range(0, 12)] for minute in (0, 30)]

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

@st.cache_data(ttl='30d', max_entries=50, show_spinner='光害マップを読み込み中...')
def load_atlas_tile(tile_x, tile_y):
  # 5度四方のタイル(600x600点)を読む。送るのはタイル番号だけで、観測場所の座標は送らない。
  with urllib.request.urlopen(ATLAS_URL.format(ATLAS_YEAR, tile_x, tile_y), timeout=5) as res:
    return np.frombuffer(gzip.decompress(res.read()), dtype=np.int8).astype(int)

def get_dark_sky(lat, lon):
  # 観測場所の、月がない夜の天頂の暗さ[等級/平方秒角]。範囲外や通信エラーのときはNone
  x, y = (lon + 180) % 360, lat + 65
  tile_x, tile_y = int(x // 5), int(y // 5)
  if not 0 <= tile_y < 28:
    return None
  try:
    tile = load_atlas_tile(tile_x + 1, tile_y + 1)
    ix = min(599, int((x - 5 * tile_x) * 120))
    iy = min(599, int((y - 5 * tile_y) * 120))
    # 先頭の2バイトが左下の値。残りは隣の点との差で、緯度方向、経度方向の順に足す。
    value = 128 * tile[0] + tile[1] + tile[600 * np.arange(1, iy + 1) + 1].sum()
    value += tile[600 * iy + 1 + np.arange(1, ix + 1)].sum()
  except (OSError, EOFError, IndexError):
    return None
  # 自然の夜空(22.0等級)に対する人工光の比に直してから、等級にする
  ratio = 5 / 195 * (exp(0.0195 * value) - 1)
  return 22 - 2.5 * log10(1 + ratio)

def twilight(sun_altitude):
  # 薄明による天頂の空の明るさ[ナノランベルト]
  # Patat et al. (2006) A&A 455, 385 のV等級の式(パラナル天文台の実測)から、夜空の分(21.6等級)を引いたもの
  x = min(-sun_altitude - 5, 13)
  return max(0, mag_to_nl(11.84 + 1.518 * x - 0.057 * x ** 2) - mag_to_nl(21.6))

def mkdataframes(fdate, ldate, lat, lon, tz, dark_sky):
  # 明るさ・薄明・輝面率・高さの表をまとめて作る。時刻は観測場所の現地時間(tz)。
  # 明るさは30分ごとで、一日も夜にならない時刻の列は省く。輝面率と高さは1時間ごと。
  # twilight_maskは天文薄明のところがTrueの表。
  # dark_skyは月がない夜の空の明るさ[等級/平方秒角]。
  moon = ephem.Moon()
  sun = ephem.Sun()
  dark_nl = mag_to_nl(dark_sky)
  vp = ephem.Observer()
  vp.lat = str(round(lat, 6))
  vp.lon = str(round(lon, 6))
  vp.elevation = ELEVATION

  dates = list(date_range(fdate, ldate))
  brightness, twilight_mask, phase, alt = [], [], [], []
  for date in dates:
    b_row, t_row, p_row, a_row = [], [], [], []
    for hour, minute in TIMES:
      day = date if hour >= 12 else date + timedelta(days=1)
      local = dt.datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz)
      vp.date = local.astimezone(dt.timezone.utc).replace(tzinfo=None)
      moon.compute(vp)
      sun.compute(vp)
      altitude = deg(moon.alt)
      sun_altitude = deg(sun.alt)
      t_row.append(TWILIGHT_BOTTOM < sun_altitude <= TWILIGHT_TOP)
      if sun_altitude > TWILIGHT_TOP:
        b_row.append(None)
      else:
        b_row.append(nl_to_mag(dark_nl + twilight(sun_altitude) + moonlight(altitude, moon.moon_phase, moon.earth_distance)))
      p_row.append(round(moon.moon_phase, 6))
      a_row.append(round(altitude, 6))
    brightness.append(b_row)
    twilight_mask.append(t_row)
    phase.append(p_row)
    alt.append(a_row)

  index = pd.Index(dates, name='Date')
  columns = [f'{hour}:{minute:02}' for hour, minute in TIMES]
  df_brightness, df_twilight, df_phase, df_alt = (
    pd.DataFrame(rows, index=index, columns=columns) for rows in (brightness, twilight_mask, phase, alt))
  df_brightness = df_brightness.astype(float).dropna(axis=1, how='all')
  hourly = [c for c in columns if c.endswith(':30')]
  return df_brightness, df_twilight[df_brightness.columns], df_phase[hourly], df_alt[hourly]

def table_height(df):
  # 縦スクロールなしで全部の行が見える高さ
  return 35 * (len(df) + 1) + 2

def sky_shade(mag):
  # 空の暗さを、色の濃さ(0=白、1=黒)に直す
  return ((mag - SKY_WHITE) / (SKY_BLACK - SKY_WHITE)).clip(0, 1) ** SKY_GAMMA

def twilight_style(x):
  # 天文薄明のマス: 夜空と同じ濃さ(x)で、黒の代わりに青で塗る
  color = matplotlib.colors.to_hex(matplotlib.colormaps['Blues'](x))
  return f'background-color: {color}; color: {"white" if x > 0.55 else "black"}'

def show_table(df, today, twilight_mask=None, **gradient):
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
  if twilight_mask is not None:
    mask = twilight_mask.reset_index(drop=True)
    style = style.apply(lambda col: [twilight_style(x) if m else '' for x, m in zip(sky_shade(col), mask[col.name])], subset=hours)
  st.dataframe(style, height=table_height(df), hide_index=True, placeholder='', column_config={'Date': st.column_config.TextColumn(pinned=True, width=145)})

### Reach map
@st.cache_data
def load_reach():
  return json.loads(REACH_FILE.read_text(encoding='utf-8'))['features']

def reach_layers():
  # 道の選び方ごとの到達圏。最初は高速ありだけを表示する
  layers = []
  for mode, name in REACH_MODES.items():
    layer = folium.FeatureGroup(name=f'<span style="font-size:11px">{name}</span>', show=mode == 'highway')
    # 範囲は時間帯ごとに分かれていて重ならない。境目の線は、近いほうの色を上に描く。interactive=Falseで、クリックを地図に通す
    for feature in sorted((f for f in load_reach() if f['properties']['mode'] == mode), key=lambda f: -f['properties']['minutes']):
      color = REACH_COLORS[feature['properties']['minutes']]
      folium.GeoJson(
        feature, interactive=False,
        style_function=lambda _, color=color: {'color': color, 'weight': 1.5, 'fillColor': color, 'fillOpacity': 0.2},
      ).add_to(layer)
    layers.append(layer)
  return layers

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
  # 空の暗さを光害マップの値に戻す
  st.session_state.sky_place = None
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
base_map = folium.Map(location=DEFAULT_LOCATION, zoom_start=8, tiles=None)
folium.TileLayer('OpenStreetMap', control=False).add_to(base_map)
for layer in reach_layers():
  layer.add_to(base_map)
# 地図の幅は固定なので、狭い画面でも切れない左上に置く
folium.LayerControl(position='topleft', collapsed=False).add_to(base_map)
st_folium(
  base_map,
  key=map_key, width=1280, height=500, center=home,
  feature_group_to_add=marker, returned_objects=['last_clicked'], wrap_longitude=True,
)
st.caption('車の到達圏(東京西部から): 緑 2時間以内 / 黄 3時間以内 / 薄い赤 4時間以内。渋滞・休憩・冬の通行止めは入っていません。左上のチェックで切り替えられます(高速なしは参考値)。到達圏: © OpenStreetMap contributors、Valhallaで計算')

## Dark sky
# 観測場所が変わったら、スライダーを光害マップの値に合わせる
if st.session_state.get('sky_place') != (lat, lon):
  st.session_state.sky_place = (lat, lon)
  st.session_state.atlas_sky = get_dark_sky(lat, lon)
  st.session_state.dark_sky = min(22.0, max(16.0, round(st.session_state.atlas_sky or DEFAULT_DARK_SKY, 1)))
dark_sky = st.slider('月がない夜の空の暗さ [等級/平方秒角] ← 街明かりで明るい / 暗い → (目安: 都心 17、郊外 19、暗い山 21.5)', min_value=16.0, max_value=22.0, step=0.1, key='dark_sky')
if st.session_state.atlas_sky is None:
  st.caption(f'光害マップの値を取得できなかったので、{DEFAULT_DARK_SKY}から始めています。')
else:
  st.caption(f'この場所の光害マップの値: {st.session_state.atlas_sky:.2f} ([Light Pollution Atlas {ATLAS_YEAR}, David Lorenz](https://djlorenz.github.io/astronomy/lp/)。天頂の推定値)。SQMの実測値があれば、スライダーで合わせてください。')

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
df_brightness, df_twilight, df_phase, df_alt = mkdataframes(fdate, ldate, lat, lon, tz, dark_sky)

with st.expander('夜空の暗さの推測値 [等級/平方秒角] @ 大きいほど暗い(1小さいと約2.5倍明るい) / 青: 天文薄明 / 水色: それより明るい薄明・昼', expanded=True):
  if df_brightness.empty:
    st.info('この期間は、暗い夜になる時間がありません。')
  else:
    show_table(df_brightness, today, df_twilight, cmap='Greys', vmin=0, vmax=1, gmap=sky_shade(df_brightness).reset_index(drop=True))

with st.expander('Moon phase. @月の輝面率 0.00：新月 - 1.00:満月'):
  show_table(df_phase, today, cmap='afmhot')

with st.expander('Alter the moon. @地平線からの月の高さ -90.0:真下 - 0:地平線 - 90.0:直上'):
  show_table(df_alt, today, cmap='bone', vmin=ALT_FLOOR, vmax=90)
