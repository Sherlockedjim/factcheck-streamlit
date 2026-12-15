# FactCheck · 研究证据工作台

面向高校学生和初级研究人员的中文研究文稿核查应用。支持 PDF（最多10页）和 DOCX（按正文段落、表格定位），文件不超过10MB。扫描件、图片图表、观点预测、二手测算、深度公司财务不属于本轮自动核查范围。

## 运行

```bash
python -m pip install -r requirements.txt
streamlit run app.py
```

使用「试用样例」无需 API Key。联网核查需要服务器环境变量 `DEEPSEEK_API_KEY` 或 Streamlit Secrets；可选 `DEEPSEEK_MODEL`（默认 deepseek-flash）、`FACTCHECK_MAX_CLAIMS`、`FACTCHECK_DAILY_REQUESTS`、`FACTCHECK_DAILY_REQUEST_MULTIPLIER`、`FACTCHECK_BUDGET_DB`。如需管理员调试区，可设置 `FACTCHECK_ADMIN_TOKEN`；额度信息不出现在普通结果页。不把密钥或用户文档提交至 Git。联网运行前须确认第三方文本处理。

## 页面

- **文稿核查**：上传或体验样例。文档解析、事实提取、资料库匹配、官方检索、证据判定、Excel 生成按实际完成情况更新进度。
- **官方资料库**：中国年度统计、国际 WDI 观察值（成功下载后）、政策和官方来源导航、匿名 ACS PUMS 样本（成功下载后）。可独立筛选、查看版本和出处、下载当前数据。
- **关于网站**：产品目的、核查边界、结论规则和隐私说明。
- **结果页**：总览、六类结论分布、数量卡片、优先复核、结论/等级/类型筛选、逐条原文及证据；紧凑表格可选；Excel 始终全量导出，未完成时明确标为部分底稿。Excel 核查明细 11 列，另有来源、轨迹与运行说明。

## 本地官方数据

初始仓库收录 106 条国家统计局年度公报/专项发布数值（2023–2025），两份重要政策历史发布元数据和 11 个官方来源入口。来源口径、数据版本、核验日期、资料 ID 可追溯。年度版本可能修订，不声明是最新数据。

```bash
python tools/download_official.py     # World Bank WDI: 80 indicator entries; 1990 onwards
python tools/download_micro.py        # ACS 2024: AK, NV, DE public-use person/housing CSV.GZ
```

GitHub Actions 的 **Download official offline data** 在新版功能分支首次推送时尝试下载，亦可手动运行。成功快照及 manifest 写回运行分支，失败不会虚构数值或覆盖旧快照。国际数据库只计实际落地且 manifest 记录的有效非空值，不把配置指标长度当作覆盖量。下载地区和期间以原始数据存在性为准。数据源和许可详情见 [data/README.md](data/README.md)。原始微观样本需遵守其数据许可及调查权重规则，不用于直接证明全国事实。

## 核查方式

A/B 进入核查，C 二手测算或超范围事实仅保留原文，D 观点或预测标记非事实性判断。先严格对齐本地指标、年份、地区、单位、口径与版本；动态、可能修订或有冲突的历史版本必须转官方检索。模型判断不能扩大白名单；商业聚合平台、媒体与搜索摘要仅为线索。六类结论以外，提取待复核、未完成核查、来源读取失败、未进入核查为执行状态。找不到证据不等于错误。PDF 按页及文本块定位，DOCX 按段和表格定位，目前不提供文档原位高亮。

## 测试

```bash
python -m unittest discover -s tests -v
```

包括原有解析、数值范围、证据读取、限额与恢复测试，以及离线命中不联网、未命中回退、口径拒绝、C/D 跳过、数据来源唯一性、DOCX 定位、Excel 行列数、Streamlit 页面导航、结果筛选。试用样例为测试构造，不是用户上传文档或实时联网核查的结果。上线前请用真实 API 和团队独立用户验收。
