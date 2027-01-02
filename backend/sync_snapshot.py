"""Capture official daily reports. Default to a fresh local directory."""
import argparse
import os
import logging
from pathlib import Path
import tempfile

import pandas as pd
import requests

import cloud_cache
import v4_engine as engine

REPORTS = {
    "opt": "DailyMarketReportOpt",
    "fut": "DailyMarketReportFut",
    "inst": "MarketDataOfMajorInstitutionalTradersDetailsOfCallsAndPutsBytheDate",
}


def download(kind):
    response = requests.get(engine.API + REPORTS[kind], timeout=(10, 60))
    response.raise_for_status()
    return pd.DataFrame(response.json())


def report_date(frame):
    dates = frame["Date"].astype(str).unique()
    if len(dates) != 1:
        raise ValueError("Expected exactly one reported date")
    return pd.to_datetime(dates[0], format="%Y%m%d").strftime("%Y%m%d")


def market(options, futures, session):
    day = report_date(options)
    if day != report_date(futures):
        raise ValueError("TXO and futures dates disagree")
    if "Last" not in options:
        options = options.rename(columns={"Close": "Last"}, errors="raise")
    data = engine.calculate_session(options, futures, day, session)
    return validate_market(data, day, session)


def validate_market(data, day, session):
    if data.empty or not data.date.dt.strftime("%Y%m%d").eq(day).all():
        raise ValueError(f"Unexpected market date for {day}")
    keys = ["expiry", "strike", "cp"]
    if data.duplicated(keys).any() or data[keys + ["volume", "F"]].isna().any().any():
        raise ValueError("Duplicate or incomplete TXO data")
    if not data.IV.notna().any() or set(data.cp) != {"Call", "Put"}:
        raise ValueError("Missing IV or option side")
    if session == "day" and data[["oi", "settle"]].isna().all().any():
        raise ValueError("Incomplete day report")
    if data.official_expiry_date.isna().any():
        logging.warning("Using V4 code estimates for missing contract dates")
    return f"TXO_MTX_{day}_{session.upper()}_{engine.CACHE_VERSION}.csv", data


def save(directory, name, data, publish):
    path = directory / name
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as tmp:
        temp = Path(tmp.name)
    try:
        data.to_csv(temp, index=False, encoding="utf-8-sig")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
    print(name, len(data), flush=True)
    if publish:
        url, key = cloud_cache._config()
        endpoint = f"{url}/storage/v1/object/{cloud_cache.BUCKET}/{cloud_cache._object_key(name)}"
        headers = {**cloud_cache._headers(key), "Content-Type": "text/csv", "x-upsert": "false"}
        response = requests.post(endpoint, headers=headers, data=path.read_bytes(), timeout=(10, 90))
        if response.status_code in (400, 409) and response.json().get("error") in ("Duplicate", "KeyAlreadyExists"):
            print("Existing object retained", name)
            return
        response.raise_for_status()


def run(fetch, directory, publish=False, night_only=False):
    failures = []
    if not night_only:
        try:
            raw = fetch("inst")
            day = report_date(raw)
            data = engine._institutional_records(raw, day)
            save(directory, f"TXO_INSTITUTIONAL_{day}.csv", data, publish)
        except Exception:
            logging.exception("Institution report failed")
            failures.append("inst")
    options, futures = fetch("opt"), fetch("fut")
    for session in (["night"] if night_only else ["night", "day"]):
        try:
            save(directory, *market(options, futures, session), publish)
        except Exception:
            logging.exception("Market report failed for %s", session)
            failures.append(session)
    if failures:
        raise RuntimeError(f"Failed reports: {failures}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--publish", action="store_true")
    parser.add_argument("--night-only", action="store_true")
    args = parser.parse_args()
    output = Path(tempfile.mkdtemp(prefix="lf-snapshot-"))
    print(output)
    run(download, output, args.publish, args.night_only)


def requested_market(ds, session):
    if os.getenv("LF_HISTORY_TRIAL") == "1":
        # Route older dates directly to the existing historical downloader.
        # Never fall through to another source on denial.
        today = pd.Timestamp.now(tz="Asia/Taipei").date()
        if (today - pd.Timestamp(ds).date()).days > 7:
            return historical_market(ds, session)
    options = download("opt")
    actual = report_date(options)
    if actual != ds:
        if actual > ds and os.getenv("LF_HISTORY_TRIAL") == "1":
            return historical_market(ds, session)
        raise ValueError(f"Missing {ds} {session}. Official options snapshot is {actual}.")
    return market(options, download("fut"), session)[1]


def historical_market(ds, session):
    try:
        options = engine.historical_csv("opt", ds)
        futures = engine.historical_csv("fut", ds)
        for frame in (options, futures):
            dates = engine.pick(frame, "交易日期").astype(str).str.strip().str.replace(r"[-/]", "", regex=True)
            if frame.empty or not dates.eq(ds).all():
                raise ValueError("Date mismatch in historical CSV")
        data = engine.calculate_session(options, futures, ds, session)
        return validate_market(data, ds, session)[1]
    except (RuntimeError, ValueError, requests.RequestException) as exc:
        raise ValueError(f"Missing {ds} {session}. TAIFEX historical download failed: {exc}") from exc
