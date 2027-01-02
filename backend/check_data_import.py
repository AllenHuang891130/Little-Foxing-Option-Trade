"""Run with the folder of three real OpenAPI report JSON files. No external writes."""
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch
import io
import zipfile
import secrets
import pandas as pd
from fastapi.testclient import TestClient

with tempfile.TemporaryDirectory() as folder:
    for key in ("SUPABASE_URL","SUPABASE_SECRET_KEY"):
        os.environ.pop(key, None)
    os.environ.update(TAIFEX_DATA_DIR=folder, RESEARCH_ADMIN_PASSWORD=secrets.token_hex())
    import server
    import data_import as imp
    api = TestClient(server.app)
    headers = {"X-Research-Password":os.environ["RESEARCH_ADMIN_PASSWORD"]}
    source = list(Path(sys.argv[1]).glob("*.json"))
    reports = [p for p in source if p.name.startswith(("DailyMarketReport","MarketDataOfMajorInstitutional"))]
    assert len(reports) == 3
    files = [("files",(p.name,p.read_bytes())) for p in reports]
    saved = {}
    def insert(name, body):
        if name in saved:
            return "exists"
        saved[name] = body
        return "saved"
    def upload(batch,token=""):
        r=api.post("/data/import",headers=headers,files=batch,data={"token":token})
        print(r.status_code,r.text[:500],flush=True)
        return r
    with patch("requests.sessions.Session.request",side_effect=AssertionError("network")),patch.object(imp,"insert",side_effect=insert):
        assert api.post("/data/import",files=files).status_code == 401
        assert upload([f for f in files if "Opt" in f[1][0]]).status_code == 422
        preview = upload(files).json()
        assert len(preview["rows"])==3 and not saved
        assert upload(files,"invalid").status_code == 422 and not saved
        result=upload(files,preview["token"]).json()
        assert len(saved)==3 and all(x["status"]=="saved" for x in result["rows"])
        assert all(x["status"]=="exists" for x in upload(files,preview["token"]).json()["rows"])
        for name,body in saved.items():
            Path(folder,name).write_bytes(body)
        day=result["rows"][0]["date"]
        assert len(server.v4.get_institutional_history(day))==6
        payload=dict(mode="daynight",date1=day,date2=day)
        opts=api.post("/expiries",json=payload).json()
        print(day,opts,flush=True)
        exp=next(x for x in opts["expiries"] if len(x)==6)
        analysis=api.post("/analyze",json=dict(payload,expiry=exp))
        assert analysis.status_code==200 and analysis.json()["image"].startswith("data:image/png;base64,")
        buf=io.BytesIO()
        with zipfile.ZipFile(buf,"w",zipfile.ZIP_DEFLATED) as z:
            for p in reports:
                df=pd.read_json(p,dtype=False)
                z.writestr(p.stem+".csv",df.to_csv(index=False).encode("utf-8-sig"))
        assert len(upload([("files",("data.zip",buf.getvalue()))]).json()["rows"])==3
        print("PASS",day,flush=True)
