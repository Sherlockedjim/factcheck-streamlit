"""Build versioned offline snapshots from official WDI API (no credentials).
Null observations are excluded, dates are not invented, existing snapshots survive failures.
See data/README.md for licensing and scope. Run from any working directory.
"""
import argparse
import csv
import gzip
import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor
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


def download(spec, start, end, country_map, output):
    code = spec["code"]
    for attempt in range(3):
        try:
            _, info = get("/indicator/" + code, source=2)
            meta = info[0]
            if meta["id"] != code or str(meta.get("source", {}).get("id")) != "2":
                raise ValueError("Not a WDI indicator")
            note = meta.get("sourceNote", "")
            org = meta.get("sourceOrganization", "")
            # Respect metadata indicating special redistribution restrictions.
            restricted = ("not for redistribution", "not be redistributed", "permission is required", "all rights reserved")
            if any(marker in (note + " " + org).lower() for marker in restricted):
                return {"code":code, "status":"restricted", "detail":"Metadata requires review"}
            path = "/country/all/indicator/" + code
            query = dict(source=2, date=f"{start}:{end}", per_page=20000)
            header, values = get(path, **query, page=1)
            for page in range(2, int(header["pages"])+1):
                _, more = get(path, **query, page=page)
                values.extend(more)
            data = [[row["countryiso3code"],row["date"],row["value"]] for row in values
                    if row.get("value") is not None and row.get("countryiso3code") in country_map]
            if not data:
                raise ValueError("No observations")
            if len({(x[0],x[1]) for x in data}) != len(data):
                raise ValueError("Duplicate country-period")
            checked = datetime.now(timezone.utc).date().isoformat()
            version = header.get("lastupdated") or "未公开更新时间"
            digest = hashlib.sha256(json.dumps(data,sort_keys=True).encode()).hexdigest()[:12]
            payload = {"spec":spec,"name":meta["name"],"definition":note,"data_provider":org,
                       "version":version,"retrieved":checked,"publication_date":"逐条发布日期未提供",
                       "source":"World Bank: World Development Indicators: "+org,"license":"https://data.worldbank.org/summary-terms-of-use",
                       "url":"https://data.worldbank.org/indicator/"+code,"api_url":BASE+path,"countries":country_map,"observations":data}
            file = f"{code}.{digest}.json.gz"
            write_json(output/file,payload)
            return {"code":code,"status":"ok","file":file,"observations":len(data),"version":version,"retrieved":checked}
        except (requests.RequestException,ValueError,KeyError,TypeError) as error:
            if attempt == 2:
                return {"code":code,"status":"failed","detail":str(error)[:250]}
            time.sleep(2 ** attempt)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--start",type=int,default=1990)
    parser.add_argument("--end",type=int,default=date.today().year)
    parser.add_argument("--workers",type=int,default=4)
    parser.add_argument("--limit",type=int,default=0,help="Smoke test first N indicators")
    args=parser.parse_args()
    if args.start<1960 or args.end<args.start or args.end>date.today().year:
        parser.error("invalid year range")
    with (DATA/"wdi_indicators.csv").open() as stream:
        specs=list(csv.DictReader(stream))
    if args.limit:
        specs=specs[:args.limit]
    _, countries=get("/country",per_page=400)
    # Exclude World Bank aggregates, retain individual economies and territories.
    country_map={row["id"]:row["name"] for row in countries if row.get("region",{}).get("id")!="NA"}
    if len(country_map)<150:
        raise RuntimeError("Incomplete economy catalog")
    output=DATA/"wdi"
    index=output/"manifest.json"
    previous=json.loads(index.read_text()) if index.exists() else {"series":{}}
    latest=dict(previous["series"])
    with ThreadPoolExecutor(max_workers=min(max(1,args.workers),4)) as pool:
        attempts=list(pool.map(lambda spec:download(spec,args.start,args.end,country_map,output),specs))
    for row in attempts:
        print(row["code"],row["status"],row.get("observations",row.get("detail","")),flush=True)
        if row["status"]=="ok":
            latest[row["code"]]=row
    manifest={"series":latest,"attempts":attempts,"checked":date.today().isoformat(),"range":[args.start,args.end],
              "countries":len(country_map),"license":"https://data.worldbank.org/summary-terms-of-use"}
    write_json(index,manifest)
    print("Current snapshot:",len(latest),"indicators;",sum(x["observations"] for x in latest.values()),"observations")
    if not any(row["status"]=="ok" for row in attempts):
        raise SystemExit("No successful downloads; retained last snapshot.")

if __name__=="__main__":
    main()
