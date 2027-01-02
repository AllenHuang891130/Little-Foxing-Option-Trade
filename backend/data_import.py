"""Manual uploads only. Never call a download function during conversion."""
import hashlib
import io
import json
import re
import zipfile
from datetime import date, timedelta
import pandas as pd
import requests
import cloud_cache as cloud
import v4_engine as v4

LIMIT = 24 * 1024 * 1024
MAX_DAYS = 31


def names(ds):
    return {**{k: f"TXO_MTX_{ds}_{k.upper()}_{v4.CACHE_VERSION}.csv" for k in ("day", "night")},
            "inst": f"TXO_INSTITUTIONAL_{ds}.csv"}


def storage():
    url, key = cloud._config()
    return f"{url}/storage/v1/object", cloud._headers(key)


def inventory(start, end):
    if not 0 <= (end - start).days <= 365:
        raise ValueError("請選擇 1 至 366 個日曆日")
    base, headers = storage()
    found = set()
    for offset in range(0, 50000, 500):
        result = requests.post(f"{base}/list/{cloud.BUCKET}", headers=headers, timeout=(5, 30),
                               json=dict(prefix=cloud.PREFIX, limit=500, offset=offset,
                                         sortBy=dict(column="name", order="asc")))
        result.raise_for_status()
        page = result.json()
        if not isinstance(page, list):
            raise ValueError("雲端清單格式錯誤")
        for obj in page:
            if obj.get("id") and (obj.get("metadata") or {}).get("size") != 0:
                found.add(obj["name"])
        if len(page) < 500:
            break
    else:
        raise ValueError("清單過長，無法確認所有日期")
    rows = []
    while end >= start:
        flags = {k: v in found for k, v in names(end.strftime("%Y%m%d")).items()}
        rows.append(dict(date=end.isoformat(), **flags))
        end -= timedelta(days=1)
    return rows


def unpack(files):
    total = count = 0
    for blob in files:
        if blob.startswith(b"PK"):
            with zipfile.ZipFile(io.BytesIO(blob)) as z:
                for member in z.infolist():
                    if member.is_dir():
                        continue
                    if not member.filename.lower().endswith((".csv", ".json")):
                        raise ValueError("ZIP 僅能包含行情或法人 CSV、JSON")
                    total += member.file_size
                    count += 1
                    if total > LIMIT or count > 16:
                        raise ValueError("解壓後限 24 MB、16 個檔案")
                    yield z.read(member)
        else:
            count += 1
            total += len(blob)
            if count > 16 or total > LIMIT:
                raise ValueError("每批限 24 MB、16 個檔案")
            yield blob


def parse(blob):
    if blob.removeprefix(b'\xef\xbb\xbf').lstrip().startswith(b"["):
        frame = pd.DataFrame(json.loads(blob))
    else:
        frame = v4.read_csv_bytes(blob)
    if frame.empty:
        raise ValueError("檔案沒有資料")
    frame.columns = frame.columns.str.strip()
    if "ContractCode" in frame or any(re.search("身[份分]", c) for c in frame):
        kind = "inst"
        raw_dates = v4.pick(frame, "Date", "日期", "交易日期")
    else:
        if "Close" in frame and "Last" not in frame:
            frame = frame.rename(columns={"Close": "Last"})
        products = v4.pick(frame, "契約", "Contract").astype(str).str.strip()
        kind = "opt" if products.eq("TXO").any() else "fut"
        frame = frame.loc[products.eq("TXO" if kind == "opt" else "MTX")].copy()
        if frame.empty:
            raise ValueError("請選擇 TXO、MTX 每日行情或買賣權分計，逐筆成交檔不適用")
        raw_dates = v4.pick(frame, "交易日期", "Date")
    ds = raw_dates.astype(str).str.strip().str.replace(r"[-/]", "", regex=True)
    if not ds.str.fullmatch(r"\d{8}").all() or pd.to_datetime(ds, format="%Y%m%d", errors="coerce").isna().any():
        raise ValueError("無法辨識交易日期")
    return kind, frame.groupby(ds)


def convert(files):
    groups = {}
    for blob in unpack(files):
        kind, grouped = parse(blob)
        for ds, part in grouped:
            if len(groups) >= MAX_DAYS and ds not in groups:
                raise ValueError("單批最多 31 個日期")
            groups.setdefault(ds, {}).setdefault(kind, []).append(part)
    if not groups:
        raise ValueError("未找到可用的資料")
    for ds, parts in sorted(groups.items()):
        data = {k: pd.concat(v, ignore_index=True) for k, v in parts.items()}
        if "inst" in data:
            yield ds, "inst", v4._institutional_records(data["inst"], ds)
        if not ({"opt", "fut"} & data.keys()):
            continue
        if not {"opt", "fut"} <= data.keys():
            raise ValueError(f"{ds} 請同時上傳 TXO 和 MTX 每日行情")
        opt, fut = data["opt"], data["fut"]
        sessions = set(v4.pick(opt, "交易時段", "TradingSession").astype(str).str.strip())
        if not sessions or not sessions <= {"一般", "一般交易時段", "盤後", "盤後交易時段"}:
            raise ValueError(f"{ds} 交易時段無法辨識")
        for key, prefix in [("day", "一般"), ("night", "盤後")]:
            if not any(s.startswith(prefix) for s in sessions):
                continue
            frame = v4.calculate_session(opt, fut, ds, key)
            if (frame.duplicated(["expiry", "strike", "cp"]).any() or
                    set(frame.cp) != {"Call", "Put"} or frame.IV.notna().sum() == 0 or
                    frame[["volume", "F"]].isna().any().any() or
                    (key == "day" and frame[["oi", "settle"]].isna().all().any())):
                raise ValueError(f"{ds} {key} 行情重複或缺少必要欄位")
            yield ds, key, frame


def insert(name, content):
    base, headers = storage()
    url = f"{base}/{cloud.BUCKET}/{cloud._object_key(name)}"
    response = requests.post(url, data=content, timeout=(5, 45), allow_redirects=False,
                             headers={**headers, "Content-Type": "text/csv; charset=utf-8", "x-upsert": "false"})
    if response.status_code in (400, 409):
        body = response.json()
        if body.get("error") in ("Duplicate", "KeyAlreadyExists") or body.get("code") in ("Duplicate", "KeyAlreadyExists"):
            return "exists"
    if response.status_code not in (200, 201):
        raise RuntimeError(f"Storage HTTP {response.status_code}")
    return "saved"


def process(files, token=""):
    digest = hashlib.sha256()
    output = []
    for ds, kind, frame in convert(files):
        name = names(ds)[kind]
        content = frame.to_csv(index=False).encode("utf-8-sig")
        digest.update(name.encode() + hashlib.sha256(content).digest())
        estimate = kind != "inst" and frame.official_expiry_date.isna().any()
        output.append((dict(date=date.fromisoformat(f"{ds[:4]}-{ds[4:6]}-{ds[6:]}").isoformat(),
                            kind=kind, name=name, count=len(frame), estimate=bool(estimate), status="preview"), content))
    if token:
        if token != digest.hexdigest():
            raise ValueError("檔案或轉換結果已變動，請重新預覽")
        for row, content in output:
            try:
                row["status"] = insert(row["name"], content)
            except (ValueError, RuntimeError, requests.RequestException):
                row["status"] = "failed"
    return dict(token=digest.hexdigest(), rows=[r for r, _ in output])
