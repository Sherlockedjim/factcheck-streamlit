import ipaddress
import json
import re
import socket
import sqlite3
from datetime import datetime
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urldefrag, urljoin, urlsplit
from zoneinfo import ZoneInfo

import certifi
import requests
from urllib3 import HTTPSConnectionPool, Timeout
from urllib3.exceptions import HTTPError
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


INSTITUTIONS = {
    "un.org": "联合国", "worldbank.org": "世界银行", "imf.org": "国际货币基金组织",
    "oecd.org": "经合组织", "who.int": "世界卫生组织", "wto.org": "世界贸易组织",
}
HOST_PATTERN = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}$")


class ProviderError(RuntimeError):
    pass


def public_url(url):
    if not isinstance(url, str) or len(url) > 2000 or re.search(r"[\s\\]", url):
        return ""
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        if (parsed.scheme not in {"https", "http"} or parsed.username is not None
                or not HOST_PATTERN.fullmatch(host)
                or parsed.port not in {None, 443 if parsed.scheme == "https" else 80}):
            return ""
    except ValueError:
        return ""
    return urldefrag(url)[0]


def publisher(url):
    if not public_url(url):
        return ""
    host = urlsplit(url).hostname
    for domain, name in (OFFICIAL | INSTITUTIONS).items():
        if host == domain or host.endswith("." + domain):
            if domain == "gov.cn" and host not in {"gov.cn", "www.gov.cn"}:
                continue
            return name
    return host if host.endswith(".gov.cn") else ""


def public_address(host, port):
    addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(row[4][0]).is_global for row in addresses):
        raise ValueError("nonpublic DNS result")
    return addresses[0][4][0]


@contextmanager
def public_response(url):
    parsed = urlsplit(url)
    # General public websites require HTTPS. Pin the resolved public IP while
    # preserving TLS verification for the original hostname.
    if parsed.scheme != "https":
        raise ValueError("HTTPS is required for general public websites")
    address = public_address(parsed.hostname, 443)
    pool = HTTPSConnectionPool(address, port=443, server_hostname=parsed.hostname,
                               assert_hostname=parsed.hostname, cert_reqs="CERT_REQUIRED",
                               ca_certs=certifi.where())
    target = (parsed.path or "/") + ("?" + parsed.query if parsed.query else "")
    try:
        response = pool.urlopen("GET", target, headers={"Host": parsed.hostname}, redirect=False,
                                preload_content=False, retries=False, timeout=Timeout(connect=4, read=7))
        try:
            yield response.status, response.headers, response.stream(32768)
        finally:
            response.close()
    finally:
        pool.close()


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
        query = (query[:128-len(clause)-1] + " " + clause).strip() if clause else query[:128]
        data = self.post("/v1/tools/search", {"query": query, "count": 10})
        results = data.get("results") if isinstance(data, dict) else None
        if not isinstance(results, list):
            raise ProviderError("搜索接口返回格式异常。")
        return results

    @contextmanager
    def response(self, url):
        if publisher(url):
            with self.session.get(url, timeout=(4, 7), allow_redirects=False, stream=True) as response:
                yield response.status_code, response.headers, response.iter_content(32768)
        else:
            with public_response(url) as response:
                yield response

    def fetch(self, item):
        url = public_url(item.get("url", ""))
        for _ in range(4):
            if not url:
                return None
            try:
                with self.response(url) as (status, headers, chunks):
                    if status in {301, 302, 303, 307, 308} and headers.get("Location"):
                        url = public_url(urljoin(url, headers["Location"]))
                        continue
                    if status != 200:
                        return None
                    content_type = headers.get("Content-Type", "").lower()
                    if "html" not in content_type and "application/pdf" not in content_type:
                        return None
                    raw = bytearray()
                    for chunk in chunks:
                        raw.extend(chunk)
                        if len(raw) > 2_000_000:
                            return None
            except (requests.RequestException, HTTPError, OSError, ValueError):
                return None
            name = publisher(url) or urlsplit(url).hostname
            date = str(item.get("date") or "")
            try:
                stamp = datetime.fromisoformat(date.replace("Z", "+00:00"))
                date = str(stamp.astimezone(ZoneInfo("Asia/Shanghai")).date()) if stamp.tzinfo else str(stamp.date())
            except ValueError:
                date = ""
            if "application/pdf" in content_type:
                import io
                import pdfplumber

                try:
                    with pdfplumber.open(io.BytesIO(raw)) as pdf:
                        content = "\n".join(page.extract_text() or "" for page in pdf.pages[:30])
                except Exception:
                    return None
                title = str(item.get("title") or name)
            else:
                soup = BeautifulSoup(bytes(raw), "html.parser")
                heading = soup.select_one("h1, .pages-title, #title")
                title = (heading.get_text(" ", strip=True) if heading else "") or str(item.get("title") or "")
                if not title:
                    title = soup.title.get_text(" ", strip=True) if soup.title else name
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
            if content.strip():
                return Source(url, title, name, date, content)
            return None
        return None
