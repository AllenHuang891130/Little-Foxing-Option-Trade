"""Capture official daily reports. Default to a fresh local directory."""
import argparse
import time
from threading import Lock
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


# Keep at most one date in memory. Both official reports contain day and night.
_pair = None
_pair_lock = Lock()
_blocked = {}


def requested_market(ds, session, force=False):
    global _pair
    key = (engine.ROOT, ds, os.getenv("LF_HISTORY_TRIAL"))
    with _pair_lock:
        now = time.monotonic()
        if not force and _pair and _pair[0] == key and now < _pair[1]:
            options, futures, historical = _pair[2]
        else:
            if force and _pair and _pair[0] == key:
                _pair = None
            try:
                options, futures, historical = _fetch_pair(ds)
            except requests.HTTPError as exc:
                raise ValueError(f"Missing {ds} {session}. TAIFEX HTTP {exc.response.status_code}") from exc
            _pair = (key, time.monotonic() + 60, (options, futures, historical))
    if historical:
        data = engine.calculate_session(options, futures, ds, session)
        return validate_market(data, ds, session)[1]
    return market(options, futures, session)[1]


def _source(name, fetch):
    if time.monotonic() < _blocked.get(name, 0):
        raise ValueError(f"TAIFEX {name}: HTTP 403, requests paused")
    try:
        return fetch()
    except (requests.HTTPError, ValueError) as exc:
        cause = exc.__cause__ or exc
        if getattr(getattr(cause, "response", None), "status_code", None) == 403:
            _blocked[name] = time.monotonic() + 300
        raise


def _fetch_pair(ds):
    if os.getenv("LF_HISTORY_TRIAL") == "1":
        # Route older dates directly to the existing historical downloader.
        # Never fall through to another source on denial.
        today = pd.Timestamp.now(tz="Asia/Taipei").date()
        if (today - pd.Timestamp(ds).date()).days > 7:
            return _historical_pair(ds)
    options = _source("daily options", lambda: download("opt"))
    actual = report_date(options)
    if actual != ds:
        if actual > ds and os.getenv("LF_HISTORY_TRIAL") == "1":
            return _historical_pair(ds)
        raise ValueError(f"Missing {ds}. Official options snapshot is {actual}.")
    futures = _source("daily futures", lambda: download("fut"))
    if report_date(futures) != ds:
        raise ValueError(f"Missing {ds}. Futures date mismatch")
    return options, futures, False


def _historical_pair(ds):
    try:
        options = _source("historical options", lambda: engine.historical_csv("opt", ds))
        futures = _source("historical futures", lambda: engine.historical_csv("fut", ds))
        for frame in (options, futures):
            dates = engine.pick(frame, "交易日期").astype(str).str.strip().str.replace(r"[-/]", "", regex=True)
            if frame.empty or not dates.eq(ds).all():
                raise ValueError("Date mismatch in historical CSV")
        return options, futures, True
    except (RuntimeError, ValueError, requests.RequestException) as exc:
        raise ValueError(f"Missing {ds}. TAIFEX historical download failed: {exc}") from exc
