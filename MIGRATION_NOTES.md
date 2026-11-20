# bizdig-trade 迁移说明（任务 1/6：迁移核心资产）

自 `bizdig-webapp` 只读迁移核心贸易资产业务逻辑到独立模块 `bizdig-trade`，为 WorkBuddy MCP 插件做准备。
原 webapp 文件未做任何修改。

## 1. 文件对应关系

| 原文件（bizdig-webapp） | 新文件（bizdig-trade） | 说明 |
|---|---|---|
| `api/comtrade_client.py` | `tools/comtrade_client.py` | UN Comtrade API 客户端：拉取/缓存/限速/聚合 |
| `api/export_compute.py` | `tools/export_compute.py` | 13 个纯本地计算函数（HS 匹配/行业分类/市场筛选/生命周期/GeoJSON） |
| `api/export_store.py` | `tools/export_store.py` | 出口报告 SQLite 持久化（含 cache_key 报告缓存，非点数计费） |
| `api/market_analyzer.py` | **未迁移** | 见下 |
| `data/export/*.json`（5 个） | `data/export/*.json` | hs_code_dict / market_profiles / trade_baseline / market_regions / industry_keywords |
| `tests/export/test_dict_builders.py` | `tests/test_dict_builders.py` | DATA_DIR 适配新目录层级 |
| `tests/test_market_recommend_fix.py` | `tests/test_market_recommend_fix.py` | import 适配 `tools.*`；新增真实 API 冒烟测试（skipif） |
| `tests/export/test_export_engine.py` | `tests/test_export_compute.py` | 剥离后更名；见测试一节 |
| `tests/test_trade_baseline_injection.py` | 部分并入 `tests/test_export_compute.py` | 仅保留 extract_trade_baseline 3 个用例 |

## 2. 剥离清单

### export_compute.py（删除的函数，均因依赖未迁移模块或纯 LLM）
- `_ai_map_to_park_tags()` — **纯 DeepSeek 调用**（关键词→产业园标签映射），整个删除
- `_get_park_tag_options()` / `_PARK_TAG_OPTIONS` — 依赖未迁移的 `processors._load_industrial_park()`（pandas），删除
- `count_parks_for_cities()` — 依赖 `processors` + pandas + 上述 AI 标签函数，删除
- `_keyword_fallback_terms()` — 仅为 count_parks_for_cities 服务的死代码，删除
- `from api.intel_linker import geocode` — 剥离外部地理编码依赖；`enrich_geo()` 简化为
  本地 COORD_MAP 命中 → (0,0) 兜底（原 L2-L4 动态天地图回退已移除）
- 文案类：模块 docstring、"路径B …DeepSeek 兜底"、`pre_screen_geopolitical_risk`
  的 Tavily/DeepSeek 描述改为本地桩说明；函数签名与返回结构不变

### comtrade_client.py
- `_stats.source_type` 值 `"DeepSeek_estimated"` → `"unavailable"`；键 `deepseek_count` → `unavailable_count`
  （结构其余键保持不变；上层消费方需注意此键名变更）
- 日志文案"降级到 DeepSeek AI 估算"→"停止本次拉取"
- **保留** `DAILY_QUOTA_*` / `QuotaExhausted` / HTTP 403 quota 响应处理：
  这是 **UN Comtrade API 自身的每日调用配额管理**（保护共享 API key 的外部 API 防护），
  **不是**用户点数/计费拦截，属客户端核心功能，故不剥离。grep `quota` 的 29 处命中全部源于此。
- 缓存机制自足：`market_profiles.json` 读写 + `_invalidate_compute_cache()`（相对导入 `tools.export_compute`，包内自洽）

### export_store.py
- DB 路径 `data/intel.db`（共享原 webapp 库）→ `data/export_reports.sqlite`（模块相对定位，独立库）

## 3. 未迁移文件及原因
- `api/market_analyzer.py` — 氢市场 AI 分析，`score_trade()`/`generate_insight()` 全部为 DeepSeek
  HTTP 调用（纯 LLM 模块），且 **不被 export_compute/comtrade_client 依赖**，整体不迁移
- `api/export_engine.py`、`api/export_prompts.py` — LLM 编排层，属后续 MCP server 层职责
- `api/ai_search.py`、`api/search_providers.py` — Tavily/GLM 联网搜索，不在迁移范围
- `api/intel_linker.py`、`api/processors.py` — geocode 与产业园 DataFrame 加载，依赖面大，未列入迁移清单

## 4. 数据文件
- 5 个 JSON 原样复制；`market_profiles.json` 副本中删除了 1 条运行时缓存残留
  （`BN` 条目：原 webapp 运行时 Comtrade 拉取失败写入的空 import_trend，无 gdp_usd，导致
  `test_market_profiles` 字典完整性断言失败）。原 webapp 文件未动。
- 注意：`market_profiles.json` 同时是 comtrade_client 的运行时缓存文件（会写入
  `_china_export`/`_annual_imports` 等键），属预期行为。

## 5. 测试

### 运行方式
本地 Python 3.11+（pytest 8.x / requests 2.32.x 已装）：

```powershell
Push-Location "<项目根目录>\bizdig-trade"
python -m pytest tests -v
```

### 结果：60 passed / 1 skipped

### 删除的用例（含原因）
- `test_export_compute.py`（原 test_export_engine.py）：
  - `test_recommend_source_mock` / `test_recommend_market_mock` / `test_recommend_scenario_mock`
    + `init_db` autouse fixture 依赖 `mock_deepseek`（原 tests/export/conftest.py）— 被测对象
    `export_engine` 未迁移，删除；conftest 的 mock_deepseek fixture 一并不迁移
  - `test_analyze_lifecycle_with_sample_data` — 引用 `export_compute._analyze_lifecycle`，
    该函数在源码中已不存在（过时用例），删除
- `test_trade_baseline_injection.py` 移植部分：删除 3 个依赖 `export_prompts`
  （`build_source_user_message`/`SOURCE_PROMPT`）的用例 — 该模块未迁移

### skip 的用例（含原因）
- `test_market_recommend_fix.py::test_fetch_china_exports_real_api_smoke` — 新增的真实
  Comtrade API 冒烟测试，`pytest.mark.skipif`（无 `COMTRADE_API_KEY` 环境变量时跳过），
  配置真实 key 后运行会消耗 1 次真实调用
- 其余全部用例通过 monkeypatch/patch mock `requests`，不消耗真实配额、不需网络

### 已知无害告警
- `tools/export_compute.py:57 DeprecationWarning: invalid escape sequence '\s'` —
  上游原代码即如此（normalize_keyword 正则字符串因中文引号拼接被拆为两段，后者非 raw），
  行为正确，迁移保持原样未修。

## 6. 依赖（requirements.txt）
`requests>=2.32`（comtrade_client）、`pytest>=8.0`（tests）。
export_compute / export_store 剥离后仅依赖标准库。
