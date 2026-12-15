"""Download public-use ACS PUMS records, retaining selected economic fields and
survey weights. Not used as national fact-check evidence. No private records,
serial identifiers or precise geographies are retained.
"""
import argparse
import csv
import gzip
import hashlib
import io
import json
from datetime import date
from pathlib import Path
from zipfile import ZipFile, BadZipFile

import requests

DATA=Path(__file__).resolve().parents[1]/"data"/"micro"
BASE="https://www2.census.gov/programs-surveys/acs/data/pums/2024/1-Year/"
DOCUMENTATION="https://www.census.gov/programs-surveys/acs/microdata/documentation.2024.html"
FIELDS={
 "p":("ST","AGEP","SCHL","ESR","WKHP","WAGP","PINCP","ADJINC","PWGTP"),
 "h":("ST","NP","HINCP","ADJINC","ADJHSG","TEN","RNTP","VALP","GRNTP","WGTP"),
}
STATES="ak al ar az ca co ct dc de fl ga hi ia id il in ks ky la ma md me mi mn mo ms mt nc nd ne nh nj nm nv ny oh ok or pa ri sc sd tn tx ut va vt wa wi wv wy".split()


def download(state,kind):
    url=BASE+f"csv_{kind}{state}.zip"
    res=requests.get(url,timeout=(15,120))
    res.raise_for_status()
    if len(res.content)>100*1024*1024:
        raise ValueError("Archive exceeds size limit")
    rows=0
    buffer=io.StringIO()
    requested=FIELDS[kind]
    fields=None
    writer=None
    skipped=[]
    with ZipFile(io.BytesIO(res.content)) as archive:
        for member in archive.infolist():
            if not member.filename.lower().endswith(".csv"):
                continue
            if member.file_size>750*1024*1024:
                raise ValueError("CSV exceeds size limit")
            with archive.open(member) as contents:
                reader=csv.DictReader(io.TextIOWrapper(contents,encoding="utf-8-sig"))
                columns={f.strip().upper():f for f in (reader.fieldnames or [])}
                # Some releases contain supplemental CSVs; skip those. Require
                # real economic data and the correct sample weight, never invent
                # missing fields. Accept case differences and geography aliases.
                if "STATE" in columns and "ST" not in columns:
                    columns["ST"]=columns["STATE"]
                weight="PWGTP" if kind=="p" else "WGTP"
                money={"WAGP","PINCP"} if kind=="p" else {"HINCP","RNTP","VALP","GRNTP"}
                available=tuple(f for f in requested if f in columns)
                if weight not in columns or not money.intersection(columns):
                    skipped.append(member.filename+": missing "+str(sorted(set(requested)-set(columns))))
                    continue
                if fields is None:
                    fields=available
                    writer=csv.DictWriter(buffer,fieldnames=fields)
                    writer.writeheader()
                if not set(fields)<=set(columns):
                    raise ValueError("Data parts have incompatible fields")
                for row in reader:
                    writer.writerow({f:row[columns[f]] for f in fields})
                    rows+=1
    if not rows:
        raise ValueError("No matching data records; "+("; ".join(skipped))[:350])
    data=buffer.getvalue().encode()
    file=f"acs2024-{kind}-{state}.{hashlib.sha256(data).hexdigest()[:12]}.csv.gz"
    DATA.mkdir(parents=True,exist_ok=True)
    temp=DATA/(file+".tmp")
    temp.write_bytes(gzip.compress(data,mtime=0))
    temp.replace(DATA/file)
    return {"file":file,"rows":rows,"state":state.upper(),"type":"个人" if kind=="p" else "住房/家庭",
            "year":"2024","version":"2024 ACS 1-Year PUMS","retrieved":date.today().isoformat(),
            "url":url,"documentation":DOCUMENTATION,"fields":list(fields),"missing_fields":sorted(set(requested)-set(fields)),"status":"ok"}


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--states",nargs="+",default=["ak","nv","de"])
    args=parser.parse_args()
    states=STATES if args.states==["all"] else args.states
    if any(state not in STATES for state in states):
        parser.error("Choose US postal state codes or all")
    index=DATA/"manifest.json"
    old=json.loads(index.read_text()) if index.exists() else {"datasets":{}}
    attempts=[]
    for state in states:
        for kind in FIELDS:
            try:
                row=download(state,kind)
                old["datasets"][state+kind]=row
            except (requests.RequestException,ValueError,KeyError,OSError,BadZipFile) as error:
                row={"state":state,"type":kind,"status":"failed","detail":str(error)[:250]}
            attempts.append(row)
            print(row,flush=True)
    DATA.mkdir(parents=True,exist_ok=True)
    old["attempts"]=attempts
    tmp=index.with_suffix(".tmp")
    tmp.write_text(json.dumps(old,ensure_ascii=False,indent=2))
    tmp.replace(index)
    if not any(row["status"]=="ok" for row in attempts):
        raise SystemExit("No microdata downloaded; previous snapshots retained.")
if __name__=="__main__":
    main()
