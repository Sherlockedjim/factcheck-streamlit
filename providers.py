import json
import sqlite3
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

from schema import Source

ROOT = Path(__file__).parent
OFFICIAL = {
    "gov.cn": "中国政府网",
    "stats.gov.cn": "国家统计局",
    "ndrc.gov.cn": "国家发展和改革委员会",
    "mof.gov.cn": "财政部",
    "miit.gov.cn": "工业和信息化部",
    "mee.gov.cn": "生态环境部",
    "stats.gd.gov.cn": "广东省统计局",
    "tjj.beijing.gov.cn": "北京市统计局",
    "tjj.sh.gov.cn": "上海市统计局",
}


class ProviderError(RuntimeError):
    pass


def publisher(url):
    try:
        parsed = urlsplit(url)
        if (parsed.scheme not in {"http", "https"} or parsed.username is not None
                or parsed.port not in {None, 80, 443} or not parsed.hostname):
            return ""
    except ValueError:
        return ""
    host = parsed.hostname.lower()
    for domain in OFFICIAL:
        if host in {domain, "www." + domain}:
            return OFFICIAL[domain]
    return ""


class Budget:
    def __init__(self, path, maximum):
        self.path, self.maximum = path, maximum

    def take(self):
        day = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
        try:
            with sqlite3.connect(self.path, timeout=5) as db:
                db.execute("CREATE TABLE IF NOT EXISTS usage (day TEXT PRIMARY KEY, calls INTEGER NOT NULL)")
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT calls FROM usage WHERE day = ?", (day,)).fetchone()
                if row and row[0] >= self.maximum:
                    raise ProviderError("今日调用限额已用完。")
                db.execute("INSERT INTO usage VALUES (?, 1) ON CONFLICT(day) DO UPDATE SET calls = calls + 1", (day,))
        except sqlite3.Error as err:
            raise ProviderError("调用计数暂不可用。") from err


class DeepSeek:
    def __init__(self, key, model, budget):
        self.key, self.model, self.budget = key, model, budget
        self.session = requests.Session()

    def post(self, route, body):
        self.budget.take()
        try:
            response = self.session.post("https://api.deepseek.com" + route,
                                         headers={"Authorization": f"Bearer {self.key}"}, json=body, timeout=(5, 35))
            response.raise_for_status()
            return response.json()
        except requests.HTTPError as err:
            status = err.response.status_code
            raise ProviderError(f"DeepSeek 请求失败（HTTP {status}），请检查账户配置、余额或额度。") from err
        except (requests.RequestException, ValueError) as err:
            raise ProviderError("DeepSeek 请求超时或返回格式异常。") from err

    def chat(self, prompt, payload, max_tokens):
        result = self.post("/chat/completions", {
            "model": self.model, "thinking": {"type": "disabled"},
            "messages": [{"role": "system", "content": prompt},
                         {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
            "response_format": {"type": "json_object"}, "max_tokens": max_tokens,
        })
        try:
            reply = result["choices"][0]
            if reply["finish_reason"] == "length":
                raise ValueError("output truncated")
            data = json.loads(reply["message"]["content"])
            if not isinstance(data, dict):
                raise ValueError("expected an object")
            return data
        except (KeyError, IndexError, TypeError, ValueError) as err:
            raise ProviderError("模型输出为空、被截断或不是所需 JSON。") from err

    def extract(self, payload):
        return self.chat((ROOT / "prompts/extract.txt").read_text(), payload, 5200)

    def compare(self, payload):
        return self.chat((ROOT / "prompts/compare.txt").read_text(), payload, 750)

    def search(self, query, domains):
        clause = " OR ".join("site:" + domain for domain in domains)
        data = self.post("/v1/tools/search", {"query": f"{query[:128-len(clause)-1]} {clause}", "count": 5})
        results = data.get("results") if isinstance(data, dict) else None
        if not isinstance(results, list):
            raise ProviderError("搜索接口返回格式异常。")
        return results

    def fetch(self, item):
        url = item.get("url", "")
        for _ in range(4):
            if not isinstance(url, str) or not publisher(url):
                return None
            try:
                with self.session.get(url, timeout=(4, 7), allow_redirects=False, stream=True) as response:
                    if response.is_redirect:
                        url = urljoin(url, response.headers["Location"])
                        continue
                    response.raise_for_status()
                    if "html" not in response.headers.get("Content-Type", "").lower():
                        return None
                    chunks = bytearray()
                    for chunk in response.iter_content(32768):
                        chunks.extend(chunk)
                        if len(chunks) > 2_000_000:
                            return None
            except (requests.RequestException, KeyError):
                return None
            soup = BeautifulSoup(bytes(chunks), "html.parser")
            title = soup.title.get_text(" ", strip=True) if soup.title else str(item.get("title") or "")
            for tag in soup.select("script,style,nav,footer,header,noscript"):
                tag.decompose()
            body = soup.select_one("article, #zoom, .pages_content, #UCAP-CONTENT") or soup.body
            if not body:
                return None
            for table in body.select("table"):
                rows = [" | ".join(cell.get_text(" ", strip=True) for cell in row.select("th,td"))
                        for row in table.select("tr")]
                table.replace_with("\n" + "\n".join(rows) + "\n")
            content = body.get_text("\n", strip=True)
            if not content:
                return None
            return Source(url, title, publisher(url), str(item.get("date") or "")[:10], content)
        return None
