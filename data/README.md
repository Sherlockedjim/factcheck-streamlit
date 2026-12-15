# 官方离线数据

- 中国：`china_official.json` 是国家统计局 2023—2025 年年度公报及专项发布的结构化数值记录，保留发布版本、口径和官方链接，具有明确的观察期，不是实时数据。GDP、投资、财政金融等可修订指标必须核对声明版本或联网复核。同一名称不能替换不同单位或统计范围。
- 国际：`wdi_indicators.csv` 是 World Development Indicators (WDI) 下载目录。执行 `python tools/download_official.py` 下载 1990 年起各经济体实际可取得的非空观察值；每条指标保留世界银行原始元数据、数据提供方、更新时间和下载日。空值不填充，旧版本按哈希保留。只有 manifest 指向的成功快照才在网页计数，失败不会伪造数据。Actions 提供手动刷新及初次功能分支推送时下载。实际覆盖以 manifest 为准，不以配置目录数冒充数据量。
- WDI 署名：World Bank: World Development Indicators: 对应指标的 data_provider。适用 [World Bank 数据条款](https://data.worldbank.org/summary-terms-of-use)，通常 CC BY 4.0；第三方指标可能另有限制，分发前审阅原始指标元数据。脚本排除明确标记不得再分发的元数据，不能替代人工许可证审核。未提供逐条发布日期时明示未知。
- 居民、企业、收入分组、Findex 与企业调查汇总是微观相关统计，不等同于住户/个体/企业原始样本。ACS PUMS、世行微观数据库、SEC EDGAR 官方下载入口在导航页。注册/协议受限微观样本不自动复制；禁止将个体样本值当作国家总体事实。
- 政策：`policies.json` 是历史发布元数据，当前有效性不由旧文件推定。官网导航在 `sources.json`。本地数据每条展示最近核验时间；访问失败或版本冲突应明确待复核。

- 公开微观数据下载：`python tools/download_micro.py` 从美国人口普查局官方 2024 ACS 1-year PUMS 下载 AK、NV、DE 的匿名个人和住房样本，保留教育、就业、工资、收入/房价/租金及必要权重字段，不保留身份序列号和精细地理。可使用 `--states all` 扩展至所有州（体积很大，建议本地研究，不要全量提交 Git）。该数据仅供研究、离线查询或导出，不进入判定引擎。

数据下载任务执行环境需网络。仓库未出现相应 manifest 前，仅有下载配置，不表示下载成功。

重试使用 `python tools/download_official.py --only-missing`，JSON API 失败时尝试同一机构官方 CSV ZIP，已成功的数据快照保留。ACS 如有字段缺失仅保留实际提供字段，并在 manifest 明示。
