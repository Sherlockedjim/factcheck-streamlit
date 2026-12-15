import io
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from openpyxl import load_workbook

from demo import BENCHMARK, DEMO_PATH, Demo
from engine import EvidenceSession, claims_from, decide, queries, run, verify, resume
from export_xlsx import DETAIL_HEADERS, detail_rows, workbook_bytes
from parse_document import parse_document
from providers import Budget, DeepSeek, ProviderError, QuotaExceeded, daily_request_limit, public_address, public_url
from quantities import quantity, source_quantity
from schema import Block, Claim, Result, Source


def product(value="2—500", unit="W", scope="1.0μm波段"):
    text = f"甲光电有限公司的{scope}激光器输出功率为{value}{unit}。"
    return Claim(Block("1", "第1页", text), text, "统计", "A", "激光器输出功率", value=value,
                 unit=unit, scope=scope, entity="甲光电有限公司", category="产品参数")


def evidence(text=None, url="https://science.example.gov.cn/product"):
    return Source(url, "甲光电有限公司产品参数", "甲光电有限公司", "", text or product().quote)


def response(quote, value="2—500", unit="W", relation="same"):
    return {"relation": relation, "quote": quote, "value": value, "unit": unit,
            "primary": True, "entity_match": True, "time_match": True, "field_match": True}


class FixedProvider:
    def __init__(self, source=None, answer=None):
        self.source = source
        self.answer = answer or {"relation": "unclear", "quote": ""}
        self.search_count = self.fetch_count = self.compare_count = 0
        self.payloads = []

    def search(self, query, domains):
        self.search_count += 1
        return [{"url": self.source.url, "title": self.source.title}] if self.source else []

    def fetch(self, item):
        self.fetch_count += 1
        return self.source

    def compare(self, payload):
        self.compare_count += 1
        self.payloads.append(payload)
        return self.answer


class QuantityTests(unittest.TestCase):
    def test_ranges_preserve_endpoints_and_units(self):
        for value in ("2—500", "2-500", "2~500", "2至500"):
            with self.subTest(value=value):
                self.assertEqual(source_quantity(value, "W", "功率2—500W", "功率2—500W"), ("2—500", "W"))
        self.assertIsNone(source_quantity("2—500", "W", "功率500W", "功率500W"))
        self.assertNotEqual(quantity("500", "W"), quantity("2—500", "W"))

    def test_list_with_shared_units(self):
        text = "波长780、795、840nm以及509、532、420、266、193nm。"
        value = "780、795、840、509、532、420、266、193"
        self.assertEqual(source_quantity(value, "nm", text, text), (value, "nm"))
        self.assertIsNone(source_quantity(value + "、999", "nm", text, text))

    def test_conversion_zero_invalid_values_and_table_header(self):
        self.assertEqual(quantity("1000", "mW"), quantity("1", "W"))
        self.assertIsNotNone(quantity("0", "W"))
        self.assertIsNone(quantity("NaN", "W"))
        self.assertIsNone(quantity("500—2", "W"))
        self.assertEqual(source_quantity("17.60", "%", "甲 | 17.6000%", "甲 | 17.6000%"), ("17.6000", "%"))
        self.assertEqual(source_quantity("100", "万元", "资本 | 100", "指标（万元） | 金额\n资本 | 100"), ("100", "万元"))
        self.assertIsNone(source_quantity("100", "万元", "资本 | 100", "资本 | 100"))

    def test_clipped_quote_is_repaired_with_own_paragraph(self):
        text = "甲公司持股28.80%；张三直\n接持股17.60%。"
        block = Block("1", "第1页", text)
        raw = {"claims": [{"block_id": "1", "quote": "甲公司持股28.80%；张三直", "kind": "统计", "grade": "A",
                           "subject": "张三持股比例", "value": "17.60", "unit": "%"}]}
        rows, _ = claims_from(raw, [block], 10)
        self.assertIsInstance(rows[0], Claim)
        self.assertIn("17.60%", rows[0].quote)

    def test_invented_value_is_still_rejected(self):
        block = Block("1", "第1页", "功率2—500W")
        raw = {"claims": [{"block_id": "1", "quote": block.text, "kind": "统计", "grade": "A",
                           "subject": "输出功率", "value": "2—900", "unit": "W"}]}
        rows, _ = claims_from(raw, [block], 10)
        self.assertEqual(rows[0].verdict, "提取待复核")


class DecisionTests(unittest.TestCase):
    def test_static_parameter_does_not_require_invented_year(self):
        claim, source = product(), evidence()
        result = decide(claim, source, response(source.text))
        self.assertEqual(result.verdict, "证据支持")

    def test_macroeconomic_period_is_still_required(self):
        claim = replace(product(), category="官方统计", scope="", entity="", subject="粮食产量")
        self.assertIsNone(decide(claim, evidence(), response(evidence().text)))

    def test_different_product_band_cannot_support_claim(self):
        claim = product()
        source = evidence("甲光电有限公司1.5μm波段输出功率2—500W。")
        self.assertIsNone(decide(claim, source, response(source.text)))

    def test_endpoint_cannot_support_entire_range(self):
        source = evidence("甲光电有限公司1.0μm波段最高输出功率500W。")
        self.assertEqual(decide(product(), source, response(source.text, "500")).verdict, "证据不足")

    def test_wrong_team_award_rejected_despite_model_supports(self):
        claim = Claim(Block("1", "第1页", "张三团队获2014年度技术发明二等奖。"),
                      "张三团队获2014年度技术发明二等奖。", "事件", "A", "团队技术发明奖", period="2014",
                      entity="张三", category="科研获奖")
        source = Source("https://lab.example.ac.cn/awards", "李四团队获奖", "实验室", "2015", "李四团队获2014年度技术发明二等奖。")
        self.assertIsNone(decide(claim, source, response(source.text, relation="supports")))

    def test_award_project_must_also_match(self):
        quote = "张三参与的“高性能特种光纤材料技术”获2023年度二等奖。"
        claim = Claim(Block("1", "第1页", quote), quote, "事件", "A", "高性能特种光纤材料技术", period="2023",
                      entity="张三", category="科研获奖")
        source = Source("https://science.example.gov.cn/award", "2023年度获奖目录", "授奖机关", "2024", "张三参与的另一项芯片技术获2023年度二等奖。")
        self.assertIsNone(decide(claim, source, response(source.text, relation="supports")))

    def test_registered_capital_does_not_prove_prefinancing_capital(self):
        claim = replace(product("1750", "万元", "融资前认缴资本"), category="股权融资")
        source = evidence("甲光电有限公司注册资本1750万元。")
        self.assertIsNone(decide(claim, source, response(source.text, "1750", "万元")))

    def test_aggregator_is_not_primary_evidence(self):
        source = evidence(url="https://m.shuidi.cn/company/example")
        self.assertIsNone(decide(product(), source, response(source.text)))

    def test_matching_registry_field_is_only_a_lead_not_a_verdict(self):
        claim = replace(product("500", "万元", "认缴资本"), category="股权融资")
        source = evidence("甲光电有限公司认缴资本500万元。", "https://m.shuidi.cn/company/example")
        result = decide(claim, source, response(source.text, "500", "万元"))
        self.assertIsNone(result)

    def test_registry_scope_mismatch_is_not_indirect_support(self):
        claim = replace(product("500", "万元", "融资前认缴资本"), category="股权融资")
        source = evidence("甲光电有限公司注册资本500万元。", "https://m.shuidi.cn/company/example")
        self.assertIsNone(decide(claim, source, response(source.text, "500", "万元")))


class RetrievalTests(unittest.TestCase):
    def test_company_numbers_never_start_at_statistics_bureau(self):
        for claim in (product(), replace(product(), category="股权融资", region="广东")):
            self.assertFalse(any("stats.gov.cn" in sites or "stats.gd.gov.cn" in sites for _, sites in queries(claim)))

    def test_cache_reuses_search_fetch_and_identical_comparison(self):
        source = evidence()
        provider = FixedProvider(source, response(source.text))
        session = EvidenceSession(provider)
        for _ in range(2):
            self.assertEqual(verify(product(), provider, session).verdict, "证据支持")
        self.assertEqual((provider.search_count, provider.fetch_count, provider.compare_count), (1, 1, 1))
        sent = provider.payloads[0]["source"]
        self.assertEqual(sent["url"], source.url)
        self.assertEqual(sent["title"], source.title)
        self.assertEqual(sent["text"], source.text)

    def test_readable_but_unclear_retains_source_and_true_stage(self):
        source = evidence()
        result = verify(product(), FixedProvider(source))
        self.assertEqual((result.verdict, result.stage), ("证据不足", "comparison"))
        self.assertEqual(result.source.url, source.url)
        self.assertTrue(result.evidence)
        self.assertNotIn("未取得", result.reason)

    def test_indirect_match_does_not_stop_search_for_original_source(self):
        claim = replace(product("500", "万元", "认缴资本"), subject="认缴资本", category="股权融资")
        text = "甲光电有限公司认缴资本500万元。"
        indirect = evidence(text, "https://m.shuidi.cn/company/example")
        original = evidence(text, "https://register.example.gov.cn/company")
        class TwoStage(FixedProvider):
            def search(self, query, domains):
                self.search_count += 1
                source = indirect if self.search_count == 1 else original
                return [{"url": source.url, "title": source.title}]
            def fetch(self, item):
                return indirect if item["url"] == indirect.url else original
        provider = TwoStage(answer=response(text, "500", "万元"))
        result = verify(claim, provider)
        self.assertEqual(result.verdict, "证据支持")
        self.assertEqual(result.source.url, original.url)
        self.assertEqual(provider.search_count, 2)

    def test_unreadable_source_keeps_candidate_link(self):
        provider = FixedProvider(evidence())
        provider.fetch = lambda item: None
        result = verify(product(), provider)
        self.assertEqual((result.verdict, result.stage), ("来源读取失败", "fetch"))
        self.assertEqual(result.source.url, evidence().url)
        self.assertFalse(result.evidence)

    def test_no_results_has_search_stage(self):
        result = verify(product(), FixedProvider())
        self.assertEqual((result.verdict, result.stage), ("证据不足", "search"))
        self.assertIsNone(result.source)

    def test_quota_is_not_insufficient_evidence_and_stops_later_calls(self):
        provider = FixedProvider()
        provider.search = Mock(side_effect=QuotaExceeded())
        session = EvidenceSession(provider)
        for _ in range(2):
            result = verify(product(), provider, session)
            self.assertEqual((result.verdict, result.stage), ("未完成核查", "quota"))
        provider.search.assert_called_once()

    def test_file_claim_limit_is_execution_status(self):
        records = [{"quote": f"甲机构于{year}年成立。", "claim": {"kind": "事件", "grade": "A", "subject": "甲机构成立", "period": str(year)}} for year in (2023,2024)]
        block = Block("1", "第1页", "\n".join(record["quote"] for record in records))
        result, capped = run([block], Demo(records), maximum=1)
        self.assertTrue(capped)
        self.assertEqual(result[-1].verdict, "未完成核查")
        self.assertEqual(result[-1].stage, "claim_limit")

    def test_resume_preserves_completed_results_and_reuses_source(self):
        source = evidence()
        done = Result(product(), "证据支持", "已核对", "保留", source, source.text)
        pending = Result(product(), "未完成核查", "额度不足", "继续", stage="quota")
        provider = FixedProvider(source, response(source.text))
        results = resume([done, pending], provider)
        self.assertIs(results[0], done)
        self.assertEqual(results[1].verdict, "证据支持")
        self.assertEqual((provider.search_count, provider.fetch_count, provider.compare_count), (0,0,1))

    def test_extraction_transport_error_is_execution_status(self):
        provider = FixedProvider()
        provider.extract = Mock(side_effect=ProviderError("服务暂不可用", stage="model", code="request_failed"))
        results, _ = run([Block("1", "第1页", "甲机构于2023年成立。")], provider)
        self.assertEqual((results[0].verdict, results[0].stage), ("未完成核查", "model"))
        provider.extract.assert_called_once()

    def test_irrelevant_cached_year_is_not_a_source_match(self):
        source = Source("https://www.stats.gov.cn/example", "2025年统计公报", "国家统计局", "2026", "2025年国内生产总值100亿元")
        session = EvidenceSession(FixedProvider())
        session.sources[source.url] = source
        claim = replace(product(), category="其他", entity="", subject="另一项指标", period="2025")
        result = verify(claim, session.provider, session)
        self.assertEqual(result.stage, "search")
        self.assertIsNone(result.source)


class ProviderTests(unittest.TestCase):
    def test_default_and_existing_configured_quotas_double(self):
        self.assertEqual(daily_request_limit(), 240)
        self.assertEqual(daily_request_limit(120), 240)
        self.assertEqual(daily_request_limit(500), 1000)

    def test_budget_is_bounded_and_reports_remaining(self):
        with tempfile.TemporaryDirectory() as directory:
            budget = Budget(Path(directory) / "usage.sqlite3", 2)
            budget.take()
            budget.take()
            self.assertEqual(budget.status(), (2, 2, 0))
            with self.assertRaises(QuotaExceeded):
                budget.take()

    def test_search_requests_real_content(self):
        provider = DeepSeek("dummy", "dummy", Mock())
        provider.post = Mock(return_value={"results": []})
        provider.search("公司产品", ())
        self.assertIs(provider.post.call_args[0][1]["need_content"], True)

    def test_search_summary_is_not_evidence(self):
        provider = DeepSeek("dummy", "dummy", Mock())
        provider._direct_fetch = Mock(return_value=None)
        provider.post = Mock(return_value={"content": ""})
        with patch("providers.public_address", return_value="8.8.8.8"):
            source = provider.fetch({"url": "https://example.com/item", "summary": "甲公司产品为500W", "snippet": "500W"})
        self.assertIsNone(source)

    def test_search_body_and_fetch_fallback_keep_original_url(self):
        provider = DeepSeek("dummy", "dummy", Mock())
        item = {"url": "https://example.com/item", "title": "产品目录", "content": "正文\n[参数页](/details)"}
        source = provider.fetch(item)
        self.assertEqual((source.url, source.method), (item["url"], "search_content"))
        self.assertIn(("https://example.com/details", "参数页"), source.links)
        provider._direct_fetch = Mock(return_value=None)
        provider.post = Mock(return_value={"title": "原文", "content": "读取到的真实正文"})
        with patch("providers.public_address", return_value="8.8.8.8"):
            source = provider.fetch({"url": item["url"]})
        self.assertEqual((source.url, source.method), (item["url"], "fetch_api"))

    def test_temporary_failure_retries_and_counts_each_attempt(self):
        provider = DeepSeek("dummy", "dummy", Mock())
        busy, ready = Mock(), Mock()
        busy.status_code = 503
        ready.status_code = 200
        ready.json.return_value = {"results": []}
        provider.session.post = Mock(side_effect=[busy, ready])
        with patch("providers.time.sleep"):
            self.assertEqual(provider.post("/v1/tools/search", {"query": "example"}), {"results": []})
        self.assertEqual(provider.budget.take.call_count, 2)

    def test_html_table_and_same_site_links_survive_direct_read(self):
        from contextlib import contextmanager
        html = b'<html><head><title>Product</title></head><body><main><h1>Laser</h1><table><tr><th>Power (W)</th><td>500</td></tr></table><a href="/details">Details</a><a href="https://other.example.com/">Other</a></main></body></html>'
        provider = DeepSeek("dummy", "dummy", Mock())
        @contextmanager
        def page(url):
            yield 200, {"Content-Type": "text/html"}, [html]
        provider.response = page
        source = provider._direct_fetch({"url": "https://example.com/product"})
        self.assertIn("Power (W) | 500", source.text)
        self.assertEqual(source.title, "Laser · Product")
        self.assertEqual(source.links, (("https://example.com/details", "Details"),))

    def test_url_and_dns_restrictions_remain(self):
        for url in ("http://localhost/", "http://127.0.0.1/", "https://a:b@example.com/", "https://example.com:8443/", "file:///etc/passwd"):
            self.assertFalse(public_url(url))
        with patch("providers.socket.getaddrinfo", return_value=[(2,1,6,"",("127.0.0.1",443))]):
            with self.assertRaises(ValueError):
                public_address("example.com", 443)

    def test_official_html_fragment_without_body_is_readable(self):
        from contextlib import contextmanager
        provider = DeepSeek("dummy", "dummy", Mock())
        @contextmanager
        def page(url):
            yield 200, {"Content-Type": "text/html"}, [b'<html><head><title>Awards</title><meta name="site" content="official"><table><tr><td>Project Alpha</td><td>Second Prize</td></tr></table></head></html>']
        provider.response = page
        source = provider._direct_fetch({"url": "https://science.example.gov.cn/award"})
        self.assertIn("Project Alpha | Second Prize", source.text)
        self.assertNotIn("Awards", source.text)

    def test_title_only_page_is_not_body_evidence(self):
        from contextlib import contextmanager
        provider = DeepSeek("dummy", "dummy", Mock())
        @contextmanager
        def page(url):
            yield 200, {"Content-Type": "text/html"}, [b'<html><head><title>Some supposed fact</title></head></html>']
        provider.response = page
        self.assertIsNone(provider._direct_fetch({"url": "https://example.com/empty"}))


class IntegrationTests(unittest.TestCase):
    def test_app_starts_and_demo_renders_six_results(self):
        from streamlit.testing.v1 import AppTest
        app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=45).run()
        self.assertFalse(app.exception)
        app.radio(key="mode").set_value("试用样例").run()
        app.button(key="start").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.metric[0].value, "6")
        app.radio(key="result_view").set_value("紧凑表格").run()
        self.assertEqual(len(app.dataframe[0].value), 6)

    def test_existing_demo_benchmark(self):
        blocks, _ = parse_document("sample.pdf", DEMO_PATH.read_bytes())
        results, capped = run(blocks, Demo())
        expected = {item["claim"]["subject"]: item["expected"] for item in json.loads(BENCHMARK.read_text())["cases"]}
        self.assertFalse(capped)
        self.assertEqual({r.claim.subject: r.verdict for r in results}, expected)

    def test_export_preserves_source_links_and_trace_without_formulas(self):
        source = evidence()
        result = verify(product(), FixedProvider(source))
        data = workbook_bytes([result], "test", "仅离线测试")
        book = load_workbook(io.BytesIO(data))
        self.assertIn("核查过程", book.sheetnames)
        self.assertEqual(book["核查明细"]["K2"].hyperlink.target, source.url)
        self.assertEqual(book["来源网址"]["A2"].hyperlink.target, source.url)
        self.assertGreater(book["核查过程"].max_row, 1)
        self.assertEqual(len(next(detail_rows([result]))), len(DETAIL_HEADERS))
        for sheet in book:
            self.assertFalse(any(cell.data_type == "f" for row in sheet for cell in row))


if __name__ == "__main__":
    unittest.main()
