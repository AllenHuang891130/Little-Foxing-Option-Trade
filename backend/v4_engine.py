import os
"""V4 calculation code extracted from the frozen Jupyter notebook (unmodified formulas)."""
import io, re, warnings, calendar
from pathlib import Path
from datetime import date, timedelta
import numpy as np, pandas as pd, requests
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from bs4 import BeautifulSoup
from scipy.optimize import brentq
from scipy.stats import norm
plt.rcParams.update({'font.family':'DejaVu Sans','axes.unicode_minus':False,'figure.dpi':110})
ROOT=Path(os.environ.get('TAIFEX_DATA_DIR',str(Path(__file__).resolve().parent/'taifex_data'))); ROOT.mkdir(parents=True,exist_ok=True)

# ============================================================
# Supabase persistent cache - V4
# ============================================================
import logging

try:
    from cloud_cache import download_cache, upload_cache
    CLOUD_CACHE_AVAILABLE = True
except ImportError as exc:
    CLOUD_CACHE_AVAILABLE = False
    logging.warning("Cloud cache module unavailable: %s", exc)


def restore_cloud_cache(path, force=False):
    """Restore a CSV from Supabase when local cache is absent."""
    path = Path(path)

    if force or path.exists() or not CLOUD_CACHE_AVAILABLE:
        return False

    try:
        return download_cache(path)
    except Exception:
        logging.exception("Supabase cache download failed: %s", path.name)
        return False


def save_cloud_cache(path):
    """Upload a completed local CSV to Supabase."""
    path = Path(path)

    if not CLOUD_CACHE_AVAILABLE:
        logging.warning("Cloud cache unavailable: %s", path.name)
        return False

    if not path.is_file():
        logging.warning("Cache file does not exist: %s", path)
        return False

    try:
        upload_cache(path)
        return True
    except Exception:
        logging.exception("Supabase cache upload failed: %s", path.name)
        return False

RF=0.015
API='https://openapi.taifex.com.tw/v1/'
HIST='https://www.taifex.com.tw/cht/3/'
SESSION=requests.Session(); SESSION.headers.update({'User-Agent':'Mozilla/5.0','Accept':'*/*'})
def display(*args,**kwargs):
    pass


# From V4 notebook cell 3
def read_csv_bytes(content):
    """Parse TAIFEX CSV without silently shifting a surplus field into the index."""
    errors=[]
    for enc in ['utf-8-sig','cp950','big5','utf-8']:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('ignore', pd.errors.ParserWarning)
                d=pd.read_csv(io.BytesIO(content),encoding=enc,dtype=str,index_col=False)
            if len(d.columns)>1:
                d.columns=d.columns.astype(str).str.strip()
                return d
        except Exception as e:errors.append(str(e)[:100])
    raise ValueError('Unrecognized CSV: '+str(errors[:2]))

def clean_num(s):
    x=s.astype('string').str.replace(',','',regex=False).str.strip()
    x=x.mask(x.isin(['--','-','','nan','None','null']))
    return pd.to_numeric(x,errors='coerce')

def repair_shifted_futures(raw):
    """Repair already parsed historical MTX CSV with trade date incorrectly in index."""
    d=raw.copy()
    if ('交易日期' in d and '契約' in d and
        d['交易日期'].astype(str).str.strip().eq('MTX').any() and
        not isinstance(d.index,pd.RangeIndex)):
        names=list(d.columns)
        d=d.reset_index().iloc[:,:len(names)].copy()
        d.columns=names
    return d

def pick(df,*names):
    norm=lambda s: re.sub(r'\s+','',str(s)).lower()
    cols={norm(c):c for c in df.columns}
    for name in names:
        if norm(name) in cols: return df[cols[norm(name)]]
    return pd.Series(np.nan,index=df.index)

def openapi_csv(name):
    r=SESSION.get(API+name,timeout=35);r.raise_for_status()
    try:
        j=r.json()
        return pd.DataFrame(j if isinstance(j,list) else next(v for v in j.values() if isinstance(v,list)))
    except Exception: return read_csv_bytes(r.content)

def expiry_date(code):
    code=str(code).strip().upper()
    m=re.fullmatch(r'(\d{4})(\d{2})(?:([WF])(\d))?',code)
    if not m: return pd.NaT
    yr,mo=int(m.group(1)),int(m.group(2))
    if not 1<=mo<=12: return pd.NaT
    weekday=2 if m.group(3)!='F' else 4
    nth=int(m.group(4)) if m.group(4) else 3
    first=date(yr,mo,1); delta=(weekday-first.weekday())%7
    day=1+delta+7*(nth-1)
    if day>calendar.monthrange(yr,mo)[1]: return pd.NaT
    return pd.Timestamp(date(yr,mo,day))

def normalize_opt(raw,ds):
    d=raw.copy();d.columns=d.columns.astype(str).str.strip();o=pd.DataFrame(index=d.index)
    o['date']=pd.to_datetime(pick(d,'交易日期','日期','Date').astype(str).str.replace('/','',regex=False).str.replace('-','',regex=False),format='%Y%m%d',errors='coerce')
    o['product']=pick(d,'契約','Contract').astype(str).str.strip()
    o['expiry']=pick(d,'到期月份(週別)','ContractMonth(Week)').astype(str).str.strip()
    o['strike']=clean_num(pick(d,'履約價','StrikePrice'))
    cp=pick(d,'買賣權','CallPut').astype(str).str.strip().str.upper()
    o['cp']=cp.replace({'買權':'Call','賣權':'Put','CALL':'Call','PUT':'Put','C':'Call','P':'Put'})
    fields={'last':['收盤價','最後成交價','Last'], 'settle':['結算價','SettlementPrice'],
            'volume':['成交量','Volume'], 'oi':['未沖銷契約數','未沖銷契約量','OpenInterest'],
            'bid':['最後最佳買價','BestBid'], 'ask':['最後最佳賣價','BestAsk']}
    for dst,names in fields.items():o[dst]=clean_num(pick(d,*names))
    o['session']=pick(d,'交易時段','TradingSession').astype(str).str.strip()
    official=pick(d,'契約到期日','official_expiry_date')
    o['official_expiry_date']=pd.to_datetime(official.astype(str).str.replace('/','',regex=False).str.replace('-','',regex=False),format='%Y%m%d',errors='coerce')
    o=o[(o['product'].str.upper().isin(['TXO','臺指選擇權','台指選擇權'])) & (o['cp'].isin(['Call','Put'])) & (o['strike']>0)].copy()
    o=o[o['session'].isin(['一般','一般交易時段','Regular','0','nan'])]
    o=o[o['date'].dt.strftime('%Y%m%d').eq(ds)]
    if o.empty:raise ValueError('No matching TXO regular-session rows for '+ds)
    return o.reset_index(drop=True)

def normalize_fut(raw,ds):
    d=repair_shifted_futures(raw);d.columns=d.columns.astype(str).str.strip();f=pd.DataFrame(index=d.index)
    f['date']=pd.to_datetime(pick(d,'交易日期','日期','Date').astype(str).str.replace('/','',regex=False).str.replace('-','',regex=False),format='%Y%m%d',errors='coerce')
    f['product']=pick(d,'契約','Contract').astype(str).str.strip()
    f['expiry']=pick(d,'到期月份(週別)','ContractMonth(Week)').astype(str).str.strip()
    f['settle']=clean_num(pick(d,'結算價','SettlementPrice'))
    f['last']=clean_num(pick(d,'收盤價','最後成交價','Last'))
    f['session']=pick(d,'交易時段','TradingSession').astype(str).str.strip()
    f=f[f['product'].str.upper().isin(['MTX','小型臺指','小型台指']) & f['date'].dt.strftime('%Y%m%d').eq(ds)]
    f=f[f['session'].isin(['一般','一般交易時段','Regular','0','nan'])]
    f['F']=f['settle'].where(f['settle']>0,f['last'])
    f=f[f.F>0].drop_duplicates('expiry')
    if f.empty:raise ValueError('No matching MTX regular-session rows for '+ds)
    return f[['expiry','F']].reset_index(drop=True)


def historical_csv(kind, ds):
    import logging
    import time
    from requests.exceptions import RequestException

    if kind not in ("opt", "fut"):
        raise ValueError(f"Unsupported data kind: {kind}")

    ds = pd.Timestamp(ds).strftime("%Y%m%d")
    endpoint = "optDataDown" if kind == "opt" else "futDataDown"
    url = HIST + endpoint
    dt = pd.Timestamp(ds).strftime("%Y/%m/%d")

    payload = {
        "down_type": "1",
        "commodity_id": "TXO" if kind == "opt" else "MTX",
        "queryStartDate": dt,
        "queryEndDate": dt,
        "MarketCode": "0",
    }

    last_error = None

    for attempt in range(1, 4):
        try:
            with requests.Session() as s:
                s.headers.update({
                    "User-Agent": "Mozilla/5.0",
                    "Accept": "text/csv,text/html,*/*",
                })

                logging.info(
                    "TAIFEX %s %s attempt %d/3: GET form",
                    kind, ds, attempt
                )

                # Preserve the original GET -> POST session flow.
                form = s.get(url, timeout=(10, 45))
                form.raise_for_status()

                logging.info(
                    "TAIFEX %s %s attempt %d/3: POST CSV",
                    kind, ds, attempt
                )

                response = s.post(
                    url,
                    data=payload,
                    headers={"Referer": url},
                    timeout=(10, 90),
                )
                response.raise_for_status()

                raw = read_csv_bytes(response.content)

                if raw.empty:
                    raise ValueError("TAIFEX returned an empty CSV")

                columns = {
                    str(c).strip().replace(" ", "")
                    for c in raw.columns
                }

                expected = {"交易日期", "契約"}

                if not expected.issubset(columns):
                    raise ValueError(
                        "Unexpected TAIFEX response columns: "
                        + str(list(raw.columns)[:12])
                    )

                logging.info(
                    "TAIFEX %s %s downloaded: %d rows",
                    kind, ds, len(raw)
                )

                return raw

        except (RequestException, ValueError) as exc:
            last_error = exc
            logging.warning(
                "TAIFEX download failed: kind=%s date=%s "
                "attempt=%d/3 error=%s",
                kind, ds, attempt, exc
            )

            if attempt < 3:
                time.sleep(attempt * 2)

    raise RuntimeError(
        f"TAIFEX historical {kind} download failed "
        f"for {ds} after 3 attempts. "
        f"Last error: {last_error}"
    )


def b76(F,K,T,v,cp):
    if min(F,K,T,v)<=0:return np.nan
    z=(np.log(F/K)+0.5*v*v*T)/(v*np.sqrt(T));disc=np.exp(-RF*T)
    return disc*(F*norm.cdf(z)-K*norm.cdf(z-v*np.sqrt(T))) if cp=='Call' else disc*(K*norm.cdf(-z+v*np.sqrt(T))-F*norm.cdf(-z))

def implied_iv(px,F,K,T,cp):
    if not all(np.isfinite([px,F,K,T])) or min(px,F,K,T)<=0:return np.nan
    intrinsic=np.exp(-RF*T)*max((F-K) if cp=='Call' else (K-F),0)
    if px<=intrinsic+1e-5:return np.nan
    try:
        lo=b76(F,K,T,.005,cp)-px;hi=b76(F,K,T,4.,cp)-px
        if lo*hi>=0:return np.nan
        return 100*brentq(lambda v:b76(F,K,T,v,cp)-px,.005,4.,xtol=1e-7)
    except Exception:return np.nan

def recalculate_iv(d):
    """Always recompute IV from validated numeric values; IV stored as percent."""
    d=d.copy()
    d['date']=pd.to_datetime(d['date'],errors='coerce')
    derived=d['expiry'].map(expiry_date)
    official=pd.to_datetime(d['official_expiry_date'],errors='coerce') if 'official_expiry_date' in d else pd.Series(pd.NaT,index=d.index)
    d['expiry_date']=official.combine_first(pd.to_datetime(derived,errors='coerce'))
    d['expiry_source']=np.where(official.notna(),'TAIFEX official','Code estimate')
    d['DTE']=(d['expiry_date']-d['date']).dt.days
    d['T']=d['DTE']/365.0
    for col in ['price','F','strike','T']:
        d[col]=pd.to_numeric(d[col],errors='coerce')
    d['cp']=d['cp'].astype(str).str.strip().replace({'CALL':'Call','PUT':'Put','買權':'Call','賣權':'Put'})
    d['IV']=[implied_iv(float(px),float(f),float(k),float(t),str(cp)) if
             all(pd.notna(v) for v in [px,f,k,t]) and 1<=dte<=180 and cp in ('Call','Put')
             else np.nan for px,f,k,t,cp,dte in zip(d['price'],d['F'],d['strike'],d['T'],d['cp'],d['DTE'])]
    return d



def assign_mtx_forward(options, futures, ds):
    """Match exact MTX, then live same-month MTX, then live front-month MTX.

    Never changes TXO expiry or DTE. Labels the actual MTX contract used.
    """
    o = options.copy()
    trade_date = pd.Timestamp(ds).normalize()
    f = futures.copy()
    f['expiry'] = f['expiry'].astype(str).str.strip().str.upper()
    f['F'] = pd.to_numeric(f['F'], errors='coerce')
    f = f.loc[f['F'].gt(0) & np.isfinite(f['F'])].drop_duplicates('expiry')
    if f.empty:
        raise ValueError('No valid MTX futures price')

    fm = f.set_index('expiry')['F'].to_dict()
    o['expiry'] = o['expiry'].astype(str).str.strip().str.upper()
    o['F'] = o['expiry'].map(fm)
    o['forward_source'] = np.where(o['F'].notna(), 'Exact MTX', '')
    o['forward_contract'] = o['expiry'].where(o['F'].notna(), '')

    # Monthly contracts only: the third Wednesday must still be in the future.
    monthly = {}
    for code, value in fm.items():
        if not re.fullmatch(r'\d{6}', code):
            continue
        expiry_dt = expiry_date(code)
        if pd.notna(expiry_dt) and expiry_dt >= trade_date:
            monthly[code] = value

    month_code = o['expiry'].str[:6]
    same_month = month_code.map(monthly)
    same_mask = o['F'].isna() & same_month.notna()
    o.loc[same_mask, 'F'] = same_month[same_mask]
    o.loc[same_mask, 'forward_source'] = 'Same-Month MTX Proxy'
    o.loc[same_mask, 'forward_contract'] = month_code[same_mask]

    if monthly:
        front_code = min(monthly, key=lambda code: expiry_date(code))
        front_mask = o['F'].isna()
        o.loc[front_mask, 'F'] = monthly[front_code]
        o.loc[front_mask, 'forward_source'] = 'Front-Month MTX Proxy'
        o.loc[front_mask, 'forward_contract'] = front_code

    missing = o['F'].isna()
    if missing.any():
        o.loc[missing, 'forward_source'] = 'Unavailable'
        o.loc[missing, 'forward_contract'] = ''
        logging.warning('Missing MTX forward for %d TXO rows on %s', int(missing.sum()), ds)
    return o


def build_day(ds):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    ds = pd.Timestamp(ds).strftime('%Y%m%d')
    taiwan_today = datetime.now(
        ZoneInfo('Asia/Taipei')
    ).strftime('%Y%m%d')

    if ds == taiwan_today:
        logging.warning(
            "[DATA] %s is Taiwan today; trying OpenAPI",
            ds
        )

        ro = openapi_csv('DailyMarketReportOpt')
        rf = openapi_csv('DailyMarketReportFut')

        try:
            o = normalize_opt(ro, ds)
            f = normalize_fut(rf, ds)
        except ValueError as exc:
            logging.warning(
                "[DATA] OpenAPI unusable for %s: %s; "
                "trying historical CSV",
                ds, exc
            )

            ro = historical_csv('opt', ds)
            rf = historical_csv('fut', ds)

            o = normalize_opt(ro, ds)
            f = normalize_fut(rf, ds)

    else:
        logging.warning(
            "[DATA] %s is historical; using historical CSV",
            ds
        )

        ro = historical_csv('opt', ds)
        rf = historical_csv('fut', ds)

        o = normalize_opt(ro, ds)
        f = normalize_fut(rf, ds)

    o = assign_mtx_forward(o, f, ds)

    o['moneyness'] = o['strike'] / o['F'] - 1

    o['price'] = o['settle'].where(
        o['settle'] > 0,
        o['last']
    )

    o = recalculate_iv(o)

    o['OTM'] = np.where(
        o.cp.eq('Call'),
        o.strike >= o.F,
        o.strike <= o.F
    )

    if o['F'].notna().sum() == 0:
        raise ValueError(
            'No valid futures forward; IV cannot be computed'
        )

    return o




def load_day(ds, force=False):
    """Canonical day loader shared by Single Day, Two Days and Cross Expiry.

    Uses the same validated DAY data/cache as Day vs Night.
    """
    return load_market_session(ds, session='day', force=force)


print('Market data functions loaded.')

# From V4 notebook cell 5
INST_FIELDS=['Date','ContractCode','CallPut','Item','TradingVolume(Long)','TradingValue(Long)(Thousands)','TradingVolume(Short)','TradingValue(Short)(Thousands)','TradingVolume(Net)','TradingValue(Net)(Thousands)','OpenInterest(Long)','ContractValueofOpenInterest(Long)(Thousands)','OpenInterest(Short)','ContractValueofOpenInterest(Short)(Thousands)','OpenInterest(Net)','ContractValueofOpenInterest(Net)(Thousands)']
INST_NUM=INST_FIELDS[4:]
PLAYERS=['Foreign Investors','Investment Trusts','Dealers','Other Participants (Est.)']
ITEM_EN={'外資及陸資':'Foreign Investors','外資':'Foreign Investors','投信':'Investment Trusts','自營商':'Dealers'}

def _validate_institutional_rows(d, ds):
    """Validate six TXO rows and the original V4 long-short accounting."""
    required = {'Date', 'ContractCode', 'CallPut', 'Item', *INST_NUM}
    if not required.issubset(d.columns):
        raise ValueError(f'Institutional columns missing for {ds}: {sorted(required-set(d.columns))}')
    d = d.copy()
    d['Date'] = d['Date'].astype(str).str.strip()
    if not d['Date'].eq(ds).all():
        raise ValueError(f'Institutional cache date mismatch for {ds}')
    for col in INST_NUM:
        d[col] = pd.to_numeric(d[col], errors='coerce')
    expected = {(cp, item) for cp in ('CALL', 'PUT')
                for item in ('外資及陸資', '投信', '自營商')}
    actual = list(zip(d['CallPut'], d['Item']))
    if len(d) != 6 or set(actual) != expected or len(set(actual)) != 6:
        raise ValueError(f'Institutional TXO six-row validation failed for {ds}')
    if d[INST_NUM].isna().any().any():
        raise ValueError(f'Institutional TXO contains nonnumeric cells for {ds}')
    for field in ('TradingVolume', 'OpenInterest'):
        if not (d[f'{field}(Long)'] - d[f'{field}(Short)']
                == d[f'{field}(Net)']).all():
            raise ValueError(f'Institutional TXO net validation failed for {ds}: {field}')
    return d


def _parse_institutional_html(content, ds):
    """Extract the TXO contract from the multi-product TAIFEX table."""
    soup = BeautifulSoup(content, 'html.parser')
    dt = pd.Timestamp(ds).strftime('%Y/%m/%d')
    page_text = soup.get_text(' ', strip=True)
    reported_dates = re.findall(r'日期\s*[:：]?\s*(\d{4}/\d{1,2}/\d{1,2})', page_text)
    if reported_dates:
        if dt not in reported_dates:
            raise ValueError(f'Institutional result date mismatch for {ds}: {reported_dates[:2]}')
    else:
        field = soup.find('input', {'name': 'queryDate'})
        if field is None or field.get('value', '').strip() != dt:
            raise ValueError(f'Institutional result date could not be verified for {ds}')

    try:
        tables = pd.read_html(io.StringIO(str(soup)))
    except ValueError as exc:
        raise ValueError(f'No HTML tables in institutional response for {ds}') from exc

    for table in tables:
        if table.shape[1] != 16:
            continue
        values = table.astype(str).to_string()
        if '自營商' not in values or not any(name in values for name in ('臺指選擇權', '台指選擇權')):
            continue

        rows = table.copy()
        rows.columns = INST_FIELDS
        for col in ('ContractCode', 'CallPut'):
            cleaned = rows[col].astype('string').str.strip()
            cleaned = cleaned.mask(cleaned.isin(['', 'nan', 'None', '^']))
            rows[col] = cleaned.ffill()
        rows['ContractCode'] = rows['ContractCode'].astype(str).str.replace('台', '臺', regex=False).str.strip()
        rows = rows.loc[rows['ContractCode'].eq('臺指選擇權')].copy()
        rows['CallPut'] = rows['CallPut'].astype(str).str.strip().str.upper().replace(
            {'買權': 'CALL', '賣權': 'PUT'})
        rows['Item'] = rows['Item'].astype(str).str.strip().replace({'外資': '外資及陸資'})
        rows = rows.loc[rows['CallPut'].isin(['CALL', 'PUT'])
                        & rows['Item'].isin(['外資及陸資', '投信', '自營商'])].copy()
        if rows.empty:
            continue

        rows['Date'] = ds
        rows['ContractCode'] = '臺指選擇權'
        for col in INST_NUM:
            rows[col] = clean_num(rows[col])
        return _validate_institutional_rows(rows, ds).reset_index(drop=True)

    raise ValueError(f'Institutional TXO table unavailable for {ds}')


def _institutional_records(frame, ds):
    """Normalize official API records or the 16-column Chinese download."""
    frame = frame.copy()
    frame.columns = [str(c).strip().lstrip('\ufeff') for c in frame.columns]
    if not set(INST_FIELDS).issubset(frame.columns):
        if len(frame.columns) != 16 or not all(any(k in c for c in frame.columns) for k in ('日期','契約','買賣權','身份')):
            # Some releases use 身分 rather than 身份.
            if len(frame.columns) != 16 or not all(any(k in c for c in frame.columns) for k in ('日期','契約','買賣權','身分')):
                raise ValueError(f'Unrecognized institutional schema: {list(frame.columns)}')
        frame.columns = INST_FIELDS
    frame = frame[INST_FIELDS].copy()
    frame['Date'] = frame['Date'].astype(str).str.strip().str.replace(r'[-/]', '', regex=True)
    frame['ContractCode'] = frame['ContractCode'].astype(str).str.strip().str.replace('台','臺',regex=False)
    frame = frame.loc[frame.Date.eq(ds) & frame.ContractCode.isin(['TXO','臺指選擇權','TAIEX Options'])].copy()
    frame['ContractCode'] = '臺指選擇權'
    frame['CallPut'] = frame.CallPut.astype(str).str.strip().str.upper().replace({'買權':'CALL','賣權':'PUT','C':'CALL','P':'PUT'})
    frame['Item'] = frame.Item.astype(str).str.strip().replace({'外資':'外資及陸資','Foreign Investors':'外資及陸資','FINI':'外資及陸資','Investment Trusts':'投信','Investment Trust Companies':'投信','Dealers':'自營商'})
    for c in INST_NUM: frame[c] = clean_num(frame[c])
    return _validate_institutional_rows(frame, ds).reset_index(drop=True)


def _institutional_download(ds):
    dt = pd.Timestamp(ds).strftime('%Y/%m/%d')
    errors = []
    api = API + 'MarketDataOfMajorInstitutionalTradersDetailsOfCallsAndPutsBytheDate'
    with requests.Session() as session:
        session.headers.update({'User-Agent':'Mozilla/5.0'})
        for source in ('openapi','csv','html'):
            try:
                if source == 'openapi':
                    r = session.get(api, timeout=(5,15))
                    logging.warning('Institutional source=%s date=%s status=%s',source,ds,r.status_code)
                    r.raise_for_status()
                    return _institutional_records(pd.DataFrame(r.json()),ds)
                if source == 'csv':
                    url = HIST + 'callsAndPutsDateDown'
                    r = session.post(url,data={'queryStartDate':dt,'queryEndDate':dt,'commodityId':'TXO'},headers={'Referer':HIST+'callsAndPutsDateView'},timeout=(5,20))
                    logging.warning('Institutional source=%s date=%s status=%s type=%s',source,ds,r.status_code,r.headers.get('Content-Type'))
                    r.raise_for_status()
                    return _institutional_records(read_csv_bytes(r.content),ds)
                url = HIST + 'callsAndPutsDate'
                form = session.get(url,timeout=(5,15)); form.raise_for_status()
                r = session.post(url,data={'queryType':'','goDay':'','doQuery':'','dateaddcnt':'','queryDate':dt,'commodityId':'TXO','button':'送出查詢'},headers={'Referer':url},timeout=(5,20))
                r.raise_for_status()
                return _parse_institutional_html(r.content,ds)
            except Exception as exc:
                errors.append(f'{source}: {exc}')
                logging.warning('Institutional source failed source=%s date=%s reason=%s',source,ds,exc)
    raise ValueError(' | '.join(errors))


def get_institutional_history(day, force=False):
    ds = pd.Timestamp(day).strftime('%Y%m%d')
    path = ROOT / f'TXO_INSTITUTIONAL_{ds}.csv'

    if not force:
        if not path.exists() and os.environ.get('SUPABASE_URL') and os.environ.get('SUPABASE_SECRET_KEY'):
            restore_cloud_cache(path)
        if path.exists():
            try:
                cached = pd.read_csv(path, dtype={'Date': str})
                cached = _validate_institutional_rows(cached, ds)
                logging.info('Institutional cache HIT date=%s rows=%d', ds, len(cached))
                return cached
            except (ValueError, KeyError, pd.errors.ParserError, OSError) as exc:
                logging.warning('Institutional cache invalid date=%s reason=%s; refreshing', ds, exc)

    d = _institutional_download(ds)

    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(path.name + f'.{os.getpid()}.tmp')
    try:
        d.to_csv(temp_path, index=False, encoding='utf-8-sig')
        temp_path.replace(path)
    finally:
        temp_path.unlink(missing_ok=True)
    if os.environ.get('SUPABASE_URL') and os.environ.get('SUPABASE_SECRET_KEY'):
        save_cloud_cache(path)
    logging.info('Institutional history saved date=%s rows=%d', ds, len(d))
    return d


def _finmind_history(start, end):
    """Fetch only the requested date range; never relabel a returned date."""
    token = os.environ.get('FINMIND_TOKEN', '').strip()
    headers = {'Authorization': 'Bearer ' + token} if token else {}
    r = requests.get('https://api.finmindtrade.com/api/v4/data',
        params={'dataset':'TaiwanOptionInstitutionalInvestors','data_id':'TXO',
                'start_date':start.strftime('%Y-%m-%d'),'end_date':end.strftime('%Y-%m-%d')},
        headers=headers, timeout=(5,30))
    r.raise_for_status()
    payload = r.json()
    if str(payload.get('status')) != '200':
        raise ValueError('FinMind API rejected request: ' + str(payload.get('msg','unknown'))[:150])
    raw = pd.DataFrame(payload.get('data', []))
    if raw.empty: raise ValueError('FinMind returned no records')
    mapping = {'name':'ContractCode','date':'Date','call_put':'CallPut','institutional_investors':'Item',
        'long_deal_volume':'TradingVolume(Long)','short_deal_volume':'TradingVolume(Short)',
        'long_deal_amount':'TradingValue(Long)(Thousands)','short_deal_amount':'TradingValue(Short)(Thousands)',
        'long_open_interest_balance_volume':'OpenInterest(Long)','short_open_interest_balance_volume':'OpenInterest(Short)',
        'long_open_interest_balance_amount':'ContractValueofOpenInterest(Long)(Thousands)',
        'short_open_interest_balance_amount':'ContractValueofOpenInterest(Short)(Thousands)'}
    if not set(mapping).issubset(raw.columns): raise ValueError('FinMind schema mismatch')
    raw = raw[list(mapping)].rename(columns=mapping)
    raw = raw.loc[raw.ContractCode.eq('TXO')].copy()
    for stem, suffix in [('TradingVolume',''),('TradingValue','(Thousands)'),('OpenInterest',''),('ContractValueofOpenInterest','(Thousands)')]:
        l, sh = stem+'(Long)'+suffix, stem+'(Short)'+suffix
        raw[l] = pd.to_numeric(raw[l],errors='coerce'); raw[sh] = pd.to_numeric(raw[sh],errors='coerce')
        raw[stem+'(Net)'+suffix] = raw[l]-raw[sh]
    result = {}
    for day, group in raw.groupby('Date'):
        dt = pd.Timestamp(day).normalize()
        if start <= dt <= end:
            ds = dt.strftime('%Y%m%d')
            try: result[ds] = _institutional_records(group,ds)
            except ValueError as exc: logging.warning('FinMind invalid date=%s: %s',ds,exc)
    if not result: raise ValueError('FinMind returned no validated TXO dates')
    logging.warning('FinMind validated dates=%d first=%s last=%s',len(result),min(result),max(result))
    return result


def institution_series(end_date,calendar_days=14,force=False):
    end=pd.Timestamp(end_date).normalize();start=end-pd.Timedelta(days=calendar_days)
    dates=[dt for dt in pd.date_range(start-pd.Timedelta(days=10),end) if dt.weekday()<5]
    frames=[];errors=[]; missing=[]; found={}
    for dt in dates:
        ds=dt.strftime('%Y%m%d'); path=ROOT/f'TXO_INSTITUTIONAL_{ds}.csv'
        if not force:
            if not path.exists(): restore_cloud_cache(path)
            if path.exists():
                try:
                    found[ds]=_validate_institutional_rows(pd.read_csv(path,dtype={'Date':str}),ds)
                    continue
                except Exception as exc: logging.warning('Institutional cache invalid %s: %s',ds,exc)
        missing.append(dt)
    if missing:
        try:
            batch=_finmind_history(min(missing),max(missing))
        except Exception as exc:
            logging.warning('FinMind range failed: %s',exc); batch={}
        # Official OpenAPI is a snapshot: request once, and only accept its own date.
        unresolved=[dt for dt in missing if dt.strftime('%Y%m%d') not in batch]
        if unresolved:
            try:
                r=requests.get(API+'MarketDataOfMajorInstitutionalTradersDetailsOfCallsAndPutsBytheDate',timeout=(5,15));r.raise_for_status()
                raw=pd.DataFrame(r.json())
                for dt in unresolved:
                    ds=dt.strftime('%Y%m%d')
                    try: batch[ds]=_institutional_records(raw,ds)
                    except ValueError: pass
            except Exception as exc: logging.warning('Institutional snapshot failed: %s',exc)
        for dt in missing:
            ds=dt.strftime('%Y%m%d')
            if ds not in batch:
                errors.append((dt.strftime('%Y-%m-%d'),'No validated data (holiday or unavailable source)')); continue
            d=batch[ds]; found[ds]=d
            path=ROOT/f'TXO_INSTITUTIONAL_{ds}.csv'
            import tempfile
            with tempfile.NamedTemporaryFile(dir=ROOT,delete=False,suffix='.tmp') as tmp: temp=Path(tmp.name)
            try:
                d.to_csv(temp,index=False,encoding='utf-8-sig');temp.replace(path)
            finally: temp.unlink(missing_ok=True)
            save_cloud_cache(path)
    for dt in dates:
        ds=dt.strftime('%Y%m%d')
        if ds in found:
            d=found[ds].copy();d['date']=dt;frames.append(d)
    if not any(start <= f['date'].iloc[0] <= end for f in frames):
        raise ValueError('No institutional history in requested range; see Render logs')
    d=pd.concat(frames,ignore_index=True)
    d['ItemEnglish']=d.Item.map(ITEM_EN)
    d=d.sort_values(['CallPut','ItemEnglish','date'])
    for oi,delta in [('OpenInterest(Net)','Delta_OI'),('ContractValueofOpenInterest(Net)(Thousands)','Delta_OI_Value')]:
        d[delta]=d.groupby(['CallPut','ItemEnglish'])[oi].diff()
    # Unknown weekday gaps may be holidays or missing data; never label a cross-gap difference daily.
    prev=d.groupby(['CallPut','ItemEnglish'])['date'].shift()
    gap=pd.Series([pd.notna(p) and any(x.weekday()<5 for x in pd.date_range(p+pd.Timedelta(days=1),t-pd.Timedelta(days=1))) for p,t in zip(prev,d.date)],index=d.index)
    d.loc[gap,['Delta_OI','Delta_OI_Value']]=np.nan
    others=[]
    fields=['OpenInterest(Net)','TradingVolume(Net)','ContractValueofOpenInterest(Net)(Thousands)','TradingValue(Net)(Thousands)','Delta_OI','Delta_OI_Value']
    for (dt,cp),g in d.groupby(['date','CallPut']):
        r={'date':dt,'CallPut':cp,'ItemEnglish':'Other Participants (Est.)'}
        for f in fields:r[f]=-g[f].sum() if g[f].notna().all() else np.nan
        others.append(r)
    d=pd.concat([d,pd.DataFrame(others)],ignore_index=True)
    return d[(d.date>=start)&(d.date<=end)].copy(),errors
print('Institutional functions loaded.')

# From V4 notebook cell 7
COLORS={'Call':'#c65a3a','Put':'#3274b8'}
def tidy(d):
    d=d.copy();d['cp']=d['cp'].astype(str).str.strip().replace({'CALL':'Call','PUT':'Put'})
    for c in ['strike','oi','volume','IV','F','moneyness','DTE']:
        if c in d:d[c]=pd.to_numeric(d[c],errors='coerce')
    return d

def contract_info(d):
    return (d.groupby('expiry').agg(DTE=('DTE','median'),OI=('oi','sum'),Volume=('volume','sum'),F=('F','median')).sort_values('DTE'))

def plot_strike(ax,d,field,title):
    d=d.dropna(subset=['strike',field]);strikes=sorted(d.strike.unique())
    if not strikes:return
    x=np.arange(len(strikes));w=.43
    for j,cp in enumerate(['Call','Put']):
        g=d[d.cp.eq(cp)].groupby('strike')[field].sum().reindex(strikes).fillna(0)
        ax.bar(x+(j-.5)*w,g.values,width=w,color=COLORS[cp],label=cp,alpha=.85)
    # Show manageable strike labels
    skip=max(1,int(np.ceil(len(strikes)/15)))
    ax.set_xticks(x[::skip]);ax.set_xticklabels([f'{v:,.0f}' for v in strikes[::skip]],rotation=45,ha='right',fontsize=8)
    ax.set_title(title);ax.grid(axis='y',alpha=.2);ax.legend(fontsize=8)

def smile_curve(d,cp,grid,normalized=False):
    a=d[(d.cp==cp)&d.IV.between(1,250)&d.moneyness.notna()].copy()
    a=a[np.isfinite(a.moneyness)];a=a.groupby('moneyness',as_index=False).IV.median().sort_values('moneyness')
    if len(a)<2:return np.full_like(grid,np.nan,dtype=float)
    x=a.moneyness.to_numpy(dtype=float);y=a.IV.to_numpy(dtype=float)
    vals=np.interp(grid,x,y,left=np.nan,right=np.nan)
    if normalized:
        atm=np.interp(0,x,y) if x.min()<=0<=x.max() else np.nan
        vals=vals-atm
    return vals

def single_day(d,expiry,rng=.05):
    d=tidy(d);a=d[d.expiry.eq(expiry)];a=a[a.moneyness.abs()<=rng]
    if a.empty:raise ValueError('No data within chosen ATM range')
    fig,ax=plt.subplots(2,2,figsize=(15,9),constrained_layout=True)
    plot_strike(ax[0,0],a,'oi','Open Interest by Strike')
    plot_strike(ax[0,1],a,'volume','Volume by Strike')
    grid=np.linspace(-rng,rng,201)*100
    for cp in ['Call','Put']:
        y=smile_curve(a,cp,grid/100)
        ax[1,0].plot(grid,y,label=cp,color=COLORS[cp]);ax[1,1].plot(grid,smile_curve(a,cp,grid/100,True),label=cp,color=COLORS[cp])
    for axis,title in zip(ax[1],['IV Smile (Fixed Moneyness)','ATM-Normalized IV Smile']):
        axis.set_title(title);axis.set_xlabel('Moneyness K/F - 1 (%)');axis.set_ylabel('IV (pp)' if axis is ax[1,1] else 'IV (%)');axis.axvline(0,color='gray',ls='--');axis.grid(alpha=.2);axis.legend()
    plt.show()

def two_days(a,b,expiry,rng=.05):
    a=tidy(a);b=tidy(b);a=a[a.expiry.eq(expiry)];b=b[b.expiry.eq(expiry)]
    if a.empty or b.empty:raise ValueError('Expiry not available on both days')
    F1=a.F.median();F2=b.F.median()
    if not np.isfinite(F1) or not np.isfinite(F2):raise ValueError('Forward missing')
    # Same-strike OI change; use baseline forward for strike window.
    a0=a[a.strike.between(F1*(1-rng),F1*(1+rng))];b0=b[b.strike.between(F1*(1-rng),F1*(1+rng))]
    fig,ax=plt.subplots(2,2,figsize=(16,10),constrained_layout=True)
    delta=a0.groupby(['strike','cp']).oi.sum().rename('oi1').to_frame().join(b0.groupby(['strike','cp']).oi.sum().rename('oi2'),how='inner')
    delta['delta']=delta.oi2-delta.oi1
    plot_strike(ax[0,0],delta.reset_index().rename(columns={'delta':'oi'}),'oi','Change in OI (D2 - D1)')
    strikes=sorted(set(a0.strike).union(b0.strike));x=np.arange(len(strikes));width=.22
    for j,(day,cp,dd) in enumerate([('D1','Call',a0),('D1','Put',a0),('D2','Call',b0),('D2','Put',b0)]):
        y=dd[dd.cp.eq(cp)].groupby('strike').volume.sum().reindex(strikes).fillna(0)
        ax[0,1].bar(x+(j-1.5)*width,y,width=width,label=f'{day} {cp}',alpha=.8)
    skip=max(1,int(np.ceil(len(strikes)/13)))
    ax[0,1].set_xticks(x[::skip]);ax[0,1].set_xticklabels([f'{v:,.0f}' for v in strikes[::skip]],rotation=45,ha='right',fontsize=8)
    ax[0,1].set_title('Daily Volume by Strike (Both Dates)');ax[0,1].legend(fontsize=8);ax[0,1].grid(axis='y',alpha=.2)
    grid=np.linspace(-rng,rng,201)
    rows=[]
    for cp in ['Call','Put']:
        for day,dd,style in [('D1',a,'--'),('D2',b,'-')]:
            yy=smile_curve(dd,cp,grid);yn=smile_curve(dd,cp,grid,True)
            ax[1,0].plot(grid*100,yy,ls=style,color=COLORS[cp],label=f'{day} {cp}')
            ax[1,1].plot(grid*100,yn,ls=style,color=COLORS[cp],label=f'{day} {cp}')
            at=smile_curve(dd,cp,np.array([0.]))[0]
            skew=smile_curve(dd,cp,np.array([-.03,.03]))
            slope=(skew[1]-skew[0])/6 if np.isfinite(skew).all() else np.nan
            rows.append({'Side':cp,'Day':day,'ATM_IV_%':at,'Skew_pp_per_1pct_m':slope})
    for axis,title in zip(ax[1],['Fixed-Moneyness IV Smile','ATM-Normalized IV Smile']):
        axis.set_title(title);axis.set_xlabel('Moneyness K/F - 1 (%)');axis.set_ylabel('IV (%)' if axis is ax[1,0] else 'IV difference (pp)');axis.axvline(0,color='gray',ls=':');axis.legend(fontsize=8);axis.grid(alpha=.2)
    plt.show()
    print('Forward D1 / D2:',round(F1,2),round(F2,2));display(pd.DataFrame(rows))

def cross_expiry(d,expiries,rng=.05):
    d=tidy(d);fig,ax=plt.subplots(1,2,figsize=(15,5),constrained_layout=True);grid=np.linspace(-rng,rng,201)
    term=[]
    for exp in expiries:
        sub=d[d.expiry.eq(exp)];
        if sub.empty:continue
        for cp in ['Call','Put']:
            y=smile_curve(sub,cp,grid);ax[0].plot(grid*100,y,label=f'{exp} {cp}',ls='-' if cp=='Call' else '--')
            atm=smile_curve(sub,cp,np.array([0.]))[0]
            term.append({'Expiry':exp,'DTE':sub.DTE.median(),'Side':cp,'ATM_IV':atm,'OI':sub.oi.sum(),'Volume':sub.volume.sum()})
    ax[0].set_title('IV Smiles by Expiry');ax[0].set_xlabel('Moneyness (%)');ax[0].set_ylabel('IV (%)');ax[0].legend(fontsize=8);ax[0].grid(alpha=.2)
    t=pd.DataFrame(term)
    if not t.empty:
        for cp in ['Call','Put']:
            z=t[t.Side==cp].sort_values('DTE');ax[1].plot(z.DTE,z.ATM_IV,'o-',label=cp,color=COLORS[cp])
    ax[1].set_title('ATM IV Term Structure');ax[1].set_xlabel('Days to Expiry');ax[1].set_ylabel('ATM IV (%)');ax[1].grid(alpha=.2);ax[1].legend()
    plt.show();display(t)

def institutional_charts(data,unit='Contracts'):
    fields=[('Net Open Interest','OpenInterest(Net)','ContractValueofOpenInterest(Net)(Thousands)'),('Change in Net OI','Delta_OI','Delta_OI_Value'),('Net Trading','TradingVolume(Net)','TradingValue(Net)(Thousands)')]
    dates=sorted(data.date.unique());x=np.arange(len(dates));width=.19
    colors=['#3274B8','#E49A36','#40966A','#9A69B5']
    fig,axes=plt.subplots(2,3,figsize=(18,9),constrained_layout=True)
    for i,cp in enumerate(['CALL','PUT']):
        dd=data[data.CallPut.eq(cp)]
        for j,(title,qty,val) in enumerate(fields):
            ax=axes[i,j];field=qty if unit=='Contracts' else val
            for k,player in enumerate(PLAYERS):
                series=dd[dd.ItemEnglish.eq(player)].set_index('date')[field].reindex(dates)
                ax.bar(x+(k-1.5)*width,series.values.astype(float),width,color=colors[k],label=player)
            ax.axhline(0,color='gray',lw=.8);ax.set_title(f'{cp} | {title}');ax.set_ylabel('Contracts' if unit=='Contracts' else 'NTD thousands');ax.set_xticks(x);ax.set_xticklabels([pd.Timestamp(v).strftime('%m/%d') for v in dates],rotation=45,ha='right',fontsize=8);ax.grid(axis='y',alpha=.2)
    handles,labels=axes[0,0].get_legend_handles_labels();fig.legend(handles,labels,loc='outside upper center',ncol=4,frameon=False);plt.show()
print('Chart functions loaded.')

# From V4 notebook cell 9

# Day vs Night: separate TAIFEX session records, no settlement-price carryover.
def normalize_session_opt(raw,ds,session):
    d=raw.copy();d.columns=d.columns.astype(str).str.strip();o=pd.DataFrame(index=d.index)
    o['date']=pd.to_datetime(pick(d,'交易日期','日期','Date').astype(str).str.replace('/','',regex=False).str.replace('-','',regex=False),format='%Y%m%d',errors='coerce')
    o['product']=pick(d,'契約','Contract').astype(str).str.strip()
    o['expiry']=pick(d,'到期月份(週別)','ContractMonth(Week)').astype(str).str.strip()
    o['strike']=clean_num(pick(d,'履約價','StrikePrice'))
    o['cp']=pick(d,'買賣權','CallPut').astype(str).str.strip().str.upper().replace({'買權':'Call','賣權':'Put','CALL':'Call','PUT':'Put','C':'Call','P':'Put'})
    for col,aliases in {'last':['收盤價','最後成交價','Last'],'settle':['結算價','SettlementPrice'],'volume':['成交量','Volume'],'oi':['未沖銷契約數','未沖銷契約量','OpenInterest'],'bid':['最後最佳買價','BestBid'],'ask':['最後最佳賣價','BestAsk']}.items():
        o[col]=clean_num(pick(d,*aliases))
    o['session']=pick(d,'交易時段','TradingSession').astype(str).str.strip()
    official=pick(d,'契約到期日','official_expiry_date')
    o['official_expiry_date']=pd.to_datetime(official.astype(str).str.replace('/','',regex=False).str.replace('-','',regex=False),format='%Y%m%d',errors='coerce')
    allowed=['一般','一般交易時段'] if session=='day' else ['盤後','盤後交易時段']
    o=o[o['date'].dt.strftime('%Y%m%d').eq(ds)&o['product'].str.upper().eq('TXO')&o['session'].isin(allowed)&o['cp'].isin(['Call','Put'])&(o['strike']>0)].copy()
    if o.empty:raise ValueError(f'No TXO {session} rows tagged {ds}; verify TAIFEX trading-date convention')
    return o.reset_index(drop=True)

def normalize_session_fut(raw,ds,session):
    d=repair_shifted_futures(raw);d.columns=d.columns.astype(str).str.strip();f=pd.DataFrame(index=d.index)
    f['date']=pd.to_datetime(pick(d,'交易日期','日期','Date').astype(str).str.replace('/','',regex=False).str.replace('-','',regex=False),format='%Y%m%d',errors='coerce')
    f['product']=pick(d,'契約','Contract').astype(str).str.strip()
    f['expiry']=pick(d,'到期月份(週別)','ContractMonth(Week)').astype(str).str.strip()
    f['last']=clean_num(pick(d,'收盤價','最後成交價','Last'))
    f['settle']=clean_num(pick(d,'結算價','SettlementPrice'))
    f['session']=pick(d,'交易時段','TradingSession').astype(str).str.strip()
    allowed=['一般','一般交易時段'] if session=='day' else ['盤後','盤後交易時段']
    f=f[f['date'].dt.strftime('%Y%m%d').eq(ds)&f['product'].str.upper().eq('MTX')&f['session'].isin(allowed)].copy()
    # Night has no official settlement; use night close, not daytime settlement.
    f['F']=f['last'] if session=='night' else f['settle'].where(f['settle']>0,f['last'])
    f=f[f.F>0].drop_duplicates('expiry')
    if f.empty:raise ValueError(f'No valid MTX {session} prices tagged {ds}')
    return f[['expiry','F']].reset_index(drop=True)


CACHE_VERSION = 'V5_MTX_FALLBACK_UNIFIED_DAY'


def load_market_session(ds, session='day', force=False):
    import time

    ds = pd.Timestamp(ds).strftime('%Y%m%d')

    if session not in ('day', 'night'):
        raise ValueError('session must be day or night')

    path = ROOT / f'TXO_MTX_{ds}_{session.upper()}_{CACHE_VERSION}.csv'
    total_start = time.perf_counter()

    # =====================================================
    # 1. Local / Supabase cache
    # =====================================================
    if not force:
        if path.exists():
            logging.warning("[CACHE] LOCAL HIT: %s", path.name)
        else:
            logging.warning("[CACHE] Checking Supabase: %s", path.name)

            t0 = time.perf_counter()
            restored = restore_cloud_cache(path, force=False)

            logging.warning(
                "[PERF] Supabase restore: %.2f sec",
                time.perf_counter() - t0
            )

            if restored:
                logging.warning("[CACHE] SUPABASE HIT: %s", path.name)
            else:
                logging.warning("[CACHE] SUPABASE MISS: %s", path.name)

    # =====================================================
    # 2. Read cached CSV
    # =====================================================
    if path.exists() and not force:
        t0 = time.perf_counter()

        d = pd.read_csv(path, dtype={'expiry': str})
        if ('cache_version' not in d.columns or
                not d['cache_version'].eq(CACHE_VERSION).all()):
            logging.warning('[CACHE] Version mismatch, rebuilding: %s', path.name)
            path.unlink(missing_ok=True)
            return load_market_session(ds, session=session, force=True)


        for col in ['date', 'expiry_date', 'official_expiry_date']:
            if col in d:
                d[col] = pd.to_datetime(d[col], errors='coerce')

        for col in [
            'strike', 'oi', 'volume', 'IV', 'F',
            'DTE', 'moneyness', 'bid', 'ask',
            'price', 'T'
        ]:
            if col in d:
                d[col] = pd.to_numeric(d[col], errors='coerce')

        if 'OTM' in d:
            d['OTM'] = (
                d['OTM'].astype(str).str.lower().eq('true')
            )

        logging.warning(
            "[PERF] CSV read and parse: %.2f sec | rows=%d",
            time.perf_counter() - t0,
            len(d)
        )

        # Reuse IV already calculated and saved in CSV.
        t0 = time.perf_counter()

        if 'IV' not in d.columns or d['IV'].notna().sum() == 0:
            logging.warning("[IV] Missing cached IV; recalculating")
            d = recalculate_iv(d)
        else:
            logging.warning(
                "[IV] Reusing cached IV: %d / %d valid",
                d['IV'].notna().sum(),
                len(d)
            )

        logging.warning(
            "[PERF] IV processing: %.2f sec",
            time.perf_counter() - t0
        )

        logging.warning(
            "[PERF] Total load_market_session (%s): %.2f sec",
            session,
            time.perf_counter() - total_start
        )

        return d

    # =====================================================
    # 3. Download TAIFEX data if cache is unavailable
    # =====================================================
    logging.warning(
        "[CACHE] Building fresh session data: %s",
        path.name
    )

    t0 = time.perf_counter()

    # Historical CSV includes both 一般 and 盤後 rows.
    ro, rf = historical_csv('opt', ds), historical_csv('fut', ds)

    o = normalize_session_opt(ro, ds, session)
    f = normalize_session_fut(rf, ds, session)

    o = assign_mtx_forward(o, f, ds)

    o['moneyness'] = o['strike'] / o['F'] - 1

    # =====================================================
    # 4. Preserve original day/night pricing rules
    # =====================================================
    if session == 'night':
        mid = (o['bid'] + o['ask']) / 2

        o['price'] = o['last'].where(
            o['last'] > 0,
            mid.where(
                (o['bid'] > 0)
                & (o['ask'] > 0)
                & (o['ask'] >= o['bid'])
            )
        )

        # Night OI is not directly comparable to day OI.
        o['oi'] = np.nan

    else:
        o['price'] = o['settle'].where(
            o['settle'] > 0,
            o['last']
        )

    # =====================================================
    # 5. Calculate IV for newly downloaded data
    # =====================================================
    o = recalculate_iv(o)

    o['OTM'] = np.where(
        o.cp.eq('Call'),
        o.strike >= o.F,
        o.strike <= o.F
    )

    logging.warning(
        "[PERF] TAIFEX processing + IV: %.2f sec",
        time.perf_counter() - t0
    )

    # =====================================================
    # 6. Save locally and upload to Supabase
    # =====================================================
    t0 = time.perf_counter()

    o['cache_version'] = CACHE_VERSION

    o.to_csv(
        path,
        index=False,
        encoding='utf-8-sig'
    )

    save_cloud_cache(path)

    logging.warning(
        "[PERF] CSV save + cloud upload: %.2f sec",
        time.perf_counter() - t0
    )

    logging.warning(
        "[PERF] Total load_market_session (%s): %.2f sec",
        session,
        time.perf_counter() - total_start
    )

    print(
        f'Saved {path} | '
        f'valid IV {o.IV.notna().sum():,}/{len(o):,}'
    )

    return o


def day_night_comparison(day,night,exp,rng=.06):
    """Match Two Days layout: OI delta, combined volumes, IV smile, normalized IV smile."""
    a=tidy(day);b=tidy(night);a=a[a.expiry.eq(exp)];b=b[b.expiry.eq(exp)]
    if a.empty or b.empty:raise ValueError('Expiry not available in both selected sessions')
    F1=a.F.median();F2=b.F.median()
    if not np.isfinite(F1) or not np.isfinite(F2):raise ValueError('Forward missing')
    a0=a[a.strike.between(F1*(1-rng),F1*(1+rng))]
    b0=b[b.strike.between(F1*(1-rng),F1*(1+rng))]
    fig,ax=plt.subplots(2,2,figsize=(16,10),constrained_layout=True)
    # Match Two Days: strike-level OI delta panel. Do not manufacture a delta from
    # missing/non-comparable official night OI.
    ax[0,0].set_title('Change in OI (Night - Day)')
    ax[0,0].set_xlabel('Strike');ax[0,0].set_ylabel('Contracts')
    if a0.oi.notna().any() and b0.oi.notna().any():
        v1=a0.groupby(['strike','cp']).oi.sum(min_count=1).rename('oi1')
        v2=b0.groupby(['strike','cp']).oi.sum(min_count=1).rename('oi2')
        delta=v1.to_frame().join(v2,how='inner').dropna()
        delta['oi']=delta.oi2-delta.oi1
        if not delta.empty:plot_strike(ax[0,0],delta.reset_index(),'oi','Change in OI (Night - Day)')
        else:ax[0,0].text(.5,.5,'Night OI not comparable / unavailable',ha='center',va='center',transform=ax[0,0].transAxes)
    else:
        ax[0,0].text(.5,.5,'Night OI not comparable / unavailable',ha='center',va='center',transform=ax[0,0].transAxes)
    ax[0,0].grid(alpha=.2)
    # Same grouped 4-series volume plot as Two Days.
    strikes=sorted(set(a0.strike).union(b0.strike));x=np.arange(len(strikes));width=.22
    for j,(tag,cp,dd) in enumerate([('Day','Call',a0),('Day','Put',a0),('Night','Call',b0),('Night','Put',b0)]):
        y=dd[dd.cp.eq(cp)].groupby('strike').volume.sum().reindex(strikes).fillna(0)
        ax[0,1].bar(x+(j-1.5)*width,y,width=width,label=f'{tag} {cp}',alpha=.8)
    skip=max(1,int(np.ceil(len(strikes)/13)))
    ax[0,1].set_xticks(x[::skip]);ax[0,1].set_xticklabels([f'{v:,.0f}' for v in strikes[::skip]],rotation=45,ha='right',fontsize=8)
    ax[0,1].set_title('Volume by Strike (Day and Night)');ax[0,1].legend(fontsize=8);ax[0,1].grid(axis='y',alpha=.2)
    grid=np.linspace(-rng,rng,201);rows=[]
    for cp in ['Call','Put']:
        for tag,dd,ls in [('Day',a,'--'),('Night',b,'-')]:
            yy=smile_curve(dd,cp,grid);yn=smile_curve(dd,cp,grid,True)
            ax[1,0].plot(grid*100,yy,ls=ls,color=COLORS[cp],label=f'{tag} {cp}')
            ax[1,1].plot(grid*100,yn,ls=ls,color=COLORS[cp],label=f'{tag} {cp}')
            atmiv=smile_curve(dd,cp,np.array([0.]))[0]
            z=smile_curve(dd,cp,np.array([-.03,.03]))
            skew=(z[1]-z[0])/6 if np.isfinite(z).all() else np.nan
            rows.append({'Side':cp,'Session':tag,'ATM_IV_%':atmiv,'Skew_pp_per_1pct_m':skew})
    for axis,title in zip(ax[1],['Fixed-Moneyness IV Smile','ATM-Normalized IV Smile']):
        axis.set_title(title);axis.set_xlabel('Moneyness K/F - 1 (%)');axis.set_ylabel('IV (%)' if axis is ax[1,0] else 'IV difference (pp)');axis.axvline(0,color='gray',ls=':');axis.legend(fontsize=8);axis.grid(alpha=.2)
    plt.show()
    print('Forward Day / Night:',round(F1,2),round(F2,2));display(pd.DataFrame(rows))
    print('Night IV: closing price or valid bid/ask midpoint. Night OI delta only if valid and comparable.')
    print('DTE uses calendar days, not intraday time-to-expiry precision.')
