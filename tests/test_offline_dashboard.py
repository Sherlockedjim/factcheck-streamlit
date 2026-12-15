import io
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock,patch
from zipfile import ZipFile

from openpyxl import load_workbook

from official_library import china_records,local_check,wdi_catalog
from schema import Block,Claim,VERDICTS,PROCESS_STATES
from engine import verify,run
from export_xlsx import DETAIL_HEADERS,workbook_bytes
from parse_document import parse_document,UPLOAD_TYPES
from providers import ProviderError
from demo import Demo,DEMO_PATH

ROOT=Path(__file__).resolve().parents[1]

def grain(value="71488",scope="",year="2025",region="全国",unit="万吨",subject="粮食产量"):
    text=f"{year}年{region}{subject}为{value}{unit}。"
    return Claim(Block("1","第1页",text),text,"统计","A",subject,period=year,region=region,value=value,unit=unit,scope=scope)

class OfflineTests(unittest.TestCase):
    def test_real_seed_unique_traceable(self):
        records=china_records()
        self.assertGreaterEqual(len(records),100)
        self.assertEqual(len(records),len({r["id"] for r in records}))
        for record in records:
            self.assertTrue(record["url"].startswith("https://www.stats.gov.cn/"))
            self.assertTrue(all(record[k] for k in ("scope","period","publisher","published","verified","version")))
        self.assertEqual(len(wdi_catalog()),80)

    def test_exact_match_never_calls_network(self):
        p=Mock()
        result=verify(grain(),p)
        self.assertEqual(result.verdict,"证据支持")
        self.assertEqual(result.stage,"local")
        self.assertTrue(result.source.dataset_id)
        p.search.assert_not_called()
        p.compare.assert_not_called()

    def test_same_scope_conflict(self):
        p=Mock()
        self.assertEqual(verify(grain("72000"),p).verdict,"与证据不符")
        p.search.assert_not_called()

    def test_wrong_currency_scope_time_or_region_refused(self):
        for claim in [grain(unit="亿元"),grain(scope="夏粮"),grain(year="2025年12月"),grain(region="广东省"),
                      grain(subject="粮食出口量"),replace(grain(),quote="2025年全国粮食产量最新预测为71488万吨。")]:
            with self.subTest(claim=claim):
                self.assertIsNone(local_check(claim).result)
        # The GDP record is explicitly a preliminary release and must be rechecked.
        claim=grain("1401879",unit="亿元",subject="国内生产总值")
        self.assertIsNone(local_check(claim).result)
        self.assertIsNotNone(local_check(claim).candidate)

    def test_missing_data_falls_back_to_official_search(self):
        p=Mock()
        p.search.return_value=[]
        result=verify(grain(year="2001"),p)
        self.assertEqual(result.verdict,"证据不足")
        p.search.assert_called()
        self.assertIn("本地",result.trace[0])

    def test_database_error_falls_back_and_reports_reason(self):
        p=Mock()
        p.search.return_value=[]
        with patch("engine.local_check",side_effect=OSError("bad data")):
            result=verify(grain(),p)
        self.assertIn("读取异常",result.trace[0])
        p.search.assert_called()

    def test_c_d_skip_and_status_separate(self):
        p=Mock()
        c=verify(replace(grain(),grade="C"),p)
        d=verify(replace(grain(),grade="D"),p)
        self.assertEqual(c.status,"未进入核查")
        self.assertEqual(c.conclusion,"")
        self.assertEqual(d.conclusion,"非事实性判断")
        p.search.assert_not_called()

    def test_error_is_not_conclusion(self):
        p=Mock()
        p.search.side_effect=ProviderError("HTTP failed",stage="search")
        result=verify(grain(year="2001"),p)
        self.assertEqual(result.status,"未完成核查")
        self.assertEqual(result.conclusion,"")

    def test_progress_and_workbook_count_match(self):
        blocks,_=parse_document("sample.pdf",DEMO_PATH.read_bytes())
        messages=[]
        rows,_=run(blocks,Demo(),progress=lambda n,s:messages.append(s))
        self.assertEqual(len(rows),6)
        self.assertTrue(any("本地资料库匹配" in msg for msg in messages))
        self.assertTrue(any(r.stage=="local" for r in rows))
        for row in rows:
            self.assertIn(row.verdict,(*VERDICTS,*PROCESS_STATES))
        book=load_workbook(io.BytesIO(workbook_bytes(rows,"test")))
        self.assertEqual(book["核查明细"].max_row,7)
        self.assertEqual(book["核查明细"].max_column,11)
        self.assertEqual(len(DETAIL_HEADERS),11)

    def test_docx_locations_real_order(self):
        buff=io.BytesIO()
        xml='''<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>
        <w:p><w:r><w:t>第一段</w:t></w:r></w:p><w:p/><w:tbl><w:tr><w:tc><w:p><w:r><w:t>指标</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
        <w:p><w:r><w:t>第三段</w:t></w:r></w:p></w:body></w:document>'''
        with ZipFile(buff,"w") as z:
            z.writestr("word/document.xml",xml)
        blocks,_=parse_document("test.docx",buff.getvalue())
        self.assertEqual([b.location for b in blocks],["DOCX 第 1 段","DOCX 第 1 张表","DOCX 第 3 段"])
        self.assertEqual(UPLOAD_TYPES,("pdf","docx"))

class SnapshotRecoveryTests(unittest.TestCase):
    def test_completed_snapshot_recovered_when_manifest_missing(self):
        from tools.download_official import recover_snapshots,write_json
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            payload={"spec":{"code":"TEST.CODE"},"observations":[["CHN","2020",17]],"countries":{"CHN":"China"},
                     "url":"https://data.worldbank.org/indicator/TEST.CODE","version":"2026-01-01","retrieved":"2026-12-15"}
            write_json(root/"TEST.CODE.hash.json.gz",payload)
            (root/"incorrect.json.gz").write_bytes(b"broken")
            restored=recover_snapshots(root,{})
            self.assertEqual(restored["TEST.CODE"]["observations"],1)
            self.assertEqual(restored["TEST.CODE"]["file"],"TEST.CODE.hash.json.gz")
    def test_empty_indicator_metadata_is_explicit_error(self):
        from tools.download_official import api_records
        with patch("tools.download_official.get",return_value=({},[])):
            with self.assertRaisesRegex(ValueError,"metadata is empty"):
                api_records("TEST",1990,2025,{"CHN":"China"})

class DashboardTests(unittest.TestCase):
    def test_library_about_and_card_filter(self):
        from streamlit.testing.v1 import AppTest
        app=AppTest.from_file(str(ROOT/"app.py"),default_timeout=45).run()
        app.radio(key="page").set_value("官方资料库").run()
        self.assertFalse(app.exception)
        self.assertEqual(app.metric[0].value,str(len(china_records())))
        app.radio(key="page").set_value("关于网站").run()
        self.assertFalse(app.exception)
        app.radio(key="page").set_value("文稿核查").run()
        app.radio(key="mode").set_value("试用样例").run()
        app.button(key="start").click().run()
        self.assertFalse(app.exception)
        app.button(key="filter_与证据不符").click().run()
        self.assertFalse(app.exception)
        app.radio(key="result_view").set_value("紧凑表格").run()
        self.assertEqual(len(app.dataframe[0].value),1)
        app.button(key="filter_all").click().run()
        self.assertEqual(len(app.dataframe[0].value),6)

if __name__=="__main__": unittest.main()
