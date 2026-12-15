"""Build versioned offline snapshots from official WDI API (no credentials).
Null observations are excluded, dates are not invented, existing snapshots survive failures.
See data/README.md for licensing and scope. Run from any working directory.
"""
import argparse
import csv
import gzip
import hashlib
import io
from zipfile import ZipFile, BadZipFile
import json
import time
from concurrent.futures import ThreadPoolExecutor,as_completed
from datetime import date, datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://api.worldbank.org/v2"
DATA = ROOT / "data"


def get(path, **params):
    response = requests.get(BASE + path, params={"format":"json", **params}, timeout=(12, 90))
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, list) or len(payload) != 2 or not isinstance(payload[1], list):
        raise ValueError(f"Unexpected API response for {path}")
    return payload


def write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    dest = path.with_suffix(path.suffix + ".tmp")
    dest.write_bytes(gzip.compress(raw, mtime=0) if path.suffix == ".gz" else raw)
    dest.replace(path)


def api_records(code, start, end, country_map):
    _, info = get("/indicator/" + code, source=2)
    if not info:
        raise ValueError("Indicator metadata is empty")
    meta = info[0]
    if meta["id"] != code or str(meta.get("source", {}).get("id")) != "2":
        raise ValueError("Not a WDI indicator")
    path = "/country/all/indicator/" + code
    query = dict(source=2,date=f"{start}:{end}",per_page=12000)
    header, values = get(path, **query, page=1)
    for page in range(2,int(header["pages"])+1):
        _, more=get(path,**query,page=page)
        values.extend(more)
    data=[[r["countryiso3code"],r["date"],r["value"]] for r in values
          if r.get("value") is not None and r.get("countryiso3code") in country_map]
    return meta,data,header.get("lastupdated") or "未公开更新时间",BASE+path


def csv_records(code,start,end,country_map):
    # Official downloadable per-indicator ZIP. This avoids a large JSON result
    # and is a documented alternative when the JSON endpoint is unavailable.
    url=BASE+"/en/indicator/"+code
    res=requests.get(url,params={"downloadformat":"csv","source":2},timeout=(15,100))
    res.raise_for_status()
    if len(res.content)>40*1024*1024:
        raise ValueError("WDI ZIP exceeds size limit")
    with ZipFile(io.BytesIO(res.content)) as z:
        files=z.namelist()
        meta_name=next(n for n in files if n.startswith("Metadata_Indicator") and n.lower().endswith(".csv"))
        data_name=next(n for n in files if n.startswith("API_") and n.lower().endswith(".csv"))
        meta_rows=list(csv.DictReader(io.TextIOWrapper(z.open(meta_name),encoding="utf-8-sig")))
        meta_row=next(r for r in meta_rows if r.get("INDICATOR_CODE")==code)
        meta={"id":code,"name":meta_row.get("INDICATOR_NAME") or code,
              "sourceNote":meta_row.get("SOURCE_NOTE") or "","sourceOrganization":meta_row.get("SOURCE_ORGANIZATION") or ""}
        reader=csv.reader(io.TextIOWrapper(z.open(data_name),encoding="utf-8-sig"))
        version="未公开更新时间"; data=[]
        header=None
        for row in reader:
            if row and row[0].strip()=="Last Updated Date" and len(row)>1:
                version=row[1]
            if row and row[0].strip()=="Country Name":
                header=row
                break
        if not header or "Country Code" not in header or "Indicator Code" not in header:
            raise ValueError("WDI CSV missing documented columns")
        years=[(i,y) for i,y in enumerate(header) if y.isdigit() and start<=int(y)<=end]
        for row in reader:
            if len(row)<4 or row[1] not in country_map or row[3]!=code:
                continue
            for i,year in years:
                if i<len(row) and row[i].strip():
                    data.append([row[1],year,float(row[i])])
        return meta,data,version,res.url


def download(spec,start,end,country_map,output):
    code=spec["code"]
    errors=[]
    for attempt, method in enumerate((api_records,csv_records,api_records,csv_records)):
        try:
            meta,data,version,api_url=method(code,start,end,country_map)
            note=meta.get("sourceNote","")
            org=meta.get("sourceOrganization","")
            restricted=("not for redistribution","not be redistributed","permission is required","all rights reserved")
            if any(marker in (note+" "+org).lower() for marker in restricted):
                return {"code":code,"status":"restricted","detail":"Metadata requires review"}
            if not data:
                raise ValueError("No observations")
            if len({(x[0],x[1]) for x in data})!=len(data):
                raise ValueError("Duplicate economy-period")
            checked=datetime.now(timezone.utc).date().isoformat()
            digest=hashlib.sha256(json.dumps([version,data],sort_keys=True).encode()).hexdigest()[:12]
            payload={"spec":spec,"name":meta["name"],"definition":note,"data_provider":org,
                     "version":version,"retrieved":checked,"publication_date":"逐条发布日期未提供",
                     "source":"World Bank: World Development Indicators: "+org,
                     "license":"https://data.worldbank.org/summary-terms-of-use","url":"https://data.worldbank.org/indicator/"+code,
                     "api_url":api_url,"countries":country_map,"observations":data}
            file=f"{code}.{digest}.json.gz"
            write_json(output/file,payload)
            return {"code":code,"status":"ok","file":file,"observations":len(data),"version":version,"retrieved":checked,"method":method.__name__}
        except (requests.RequestException,ValueError,KeyError,TypeError,IndexError,StopIteration,BadZipFile) as error:
            errors.append(f"{method.__name__}: {str(error)[:120]}")
            time.sleep(min(8,2**attempt))
    return {"code":code,"status":"failed","detail":"; ".join(errors)[:500]}


def recover_snapshots(output,known):
    """Index complete, validated snapshots even if an earlier batch stopped
    before it could write the manifest; retain older versions on disk."""
    recovered=dict(known)
    for path in sorted(output.glob("*.json.gz")):
        try:
            with gzip.open(path,"rt",encoding="utf-8") as f:
                payload=json.load(f)
            code=payload["spec"]["code"]
            values=payload["observations"]
            if not values or not path.name.startswith(code+".") or not payload["url"].startswith("https://data.worldbank.org/indicator/"):
                continue
            if len({(x[0],x[1]) for x in values})!=len(values) or any(x[0] not in payload["countries"] or x[2] is None for x in values):
                continue
            prior=recovered.get(code,{})
            if code not in recovered or (payload["retrieved"],payload["version"])>(prior.get("retrieved",""),prior.get("version","")):
                recovered[code]={"code":code,"status":"ok","file":path.name,"observations":len(values),
                                 "version":payload["version"],"retrieved":payload["retrieved"],"method":"recovered_verified_snapshot"}
        except (OSError,ValueError,KeyError,TypeError,IndexError):
            continue
    return recovered


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--start",type=int,default=1990)
    parser.add_argument("--end",type=int,default=date.today().year)
    parser.add_argument("--workers",type=int,default=4)
    parser.add_argument("--limit",type=int,default=0,help="Smoke test first N indicators")
    parser.add_argument("--only-missing",action="store_true",help="Retain completed snapshots, retry only missing indicators")
    args=parser.parse_args()
    if args.start<1960 or args.end<args.start or args.end>date.today().year:
        parser.error("invalid year range")
    with (DATA/"wdi_indicators.csv").open() as stream:
        specs=list(csv.DictReader(stream))
    if args.limit:
        specs=specs[:args.limit]
    output=DATA/"wdi"
    index=output/"manifest.json"
    previous=json.loads(index.read_text()) if index.exists() else {"series":{}}
    latest=recover_snapshots(output,previous["series"])
    attempts=[]
    try:
        _,countries=get("/country",per_page=400)
        country_map={row["id"]:row["name"] for row in countries if row.get("region",{}).get("id")!="NA"}
        if len(country_map)<150:
            raise ValueError("Incomplete economy catalog")
    except (requests.RequestException,ValueError,KeyError):
        if not latest:
            raise
        # Country metadata has already been verified in a prior API snapshot.
        with gzip.open(output/next(iter(latest.values()))["file"],"rt",encoding="utf-8") as f:
            country_map=json.load(f)["countries"]
    if args.only_missing:
        specs=[spec for spec in specs if spec["code"] not in latest]
    def checkpoint():
        manifest={"series":latest,"attempts":attempts,"checked":date.today().isoformat(),"range":[args.start,args.end],
                  "countries":len(country_map),"license":"https://data.worldbank.org/summary-terms-of-use"}
        write_json(index,manifest)
    checkpoint()
    if not specs:
        print("All requested WDI indicators available; validated snapshots indexed.")
        return
    with ThreadPoolExecutor(max_workers=min(max(1,args.workers),4)) as pool:
        futures={pool.submit(download,spec,args.start,args.end,country_map,output):spec["code"] for spec in specs}
        for future in as_completed(futures):
            try:
                row=future.result()
            except Exception as error:
                row={"code":futures[future],"status":"failed","detail":str(error)[:300]}
            attempts.append(row)
            print(row["code"],row["status"],row.get("observations",row.get("detail","")),flush=True)
            if row["status"]=="ok":
                latest[row["code"]]=row
            checkpoint()
    print("Current snapshot:",len(latest),"indicators;",sum(x["observations"] for x in latest.values()),"observations")
    if not latest:
        raise SystemExit("No successful downloads; retained last snapshot.")

if __name__=="__main__":
    main()
