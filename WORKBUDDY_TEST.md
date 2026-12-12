# WorkBuddy 实机接入人工验证清单

> 本文档供人工在 WorkBuddy（或任意支持 MCP Streamable HTTP 的宿主）中
> 实机验证 bizdig-trade 服务使用。自动化测试已覆盖本地 HTTP 链路
> （`tests/test_e2e_http.py`），以下步骤验证真实宿主端的接入体验。
> 预计耗时 10 分钟。

## 前置：启动服务并生成 API Key（服务提供方）

```powershell
# 在 bizdig-trade 项目根目录（Python 3.11，已 pip install -r requirements.txt）
python -m metering.gen_key "WorkBuddy 验证"     # 生成 key（自动写入 api_keys 表）
$env:BIZDIG_PORT = "8800"                        # 可选，默认 8800
python -m server.main                            # 启动：0.0.0.0:8800，路径 /mcp
```

记下 `gen_key` 打印的 key（形如 `bt_xxxxxxxx...`）与服务地址
（本机 `http://127.0.0.1:8800/mcp`，线上 `https://<域名>/mcp`）。

## 第 1 步：添加 MCP 连接

1. 在 WorkBuddy 的设置/工具市场中找到「添加 MCP 服务」（或等价入口）；
2. 传输类型选择 **Streamable HTTP**；
3. 地址填写 `http://127.0.0.1:8800/mcp`（注意必须以 `/mcp` 结尾）；
4. 请求头添加 `X-API-Key: bt_xxxxxxxx...`（上一步生成的 key）；
5. 保存并等待连接状态变为可用。

**预期**：连接成功，无 401/超时报错。
若失败排查：收到 401 → key 抄错或未生效（env 白名单 ∪ api_keys 表任一命中即可）；
工具不可见 → 地址少了 `/mcp` 后缀；连接超时 → 服务未启动或端口/防火墙问题。

## 第 2 步：问验证问题（完整业务链路）

向 WorkBuddy 依次提出以下问题，观察 Agent 是否正确调用 bt_* 工具：

1. 「锂电池的 HS 编码是什么？」 → 预期调用 `bt_hs_match`
2. 「锂电池出口东南亚先筛选几个候选市场」 → 预期调用 `bt_market_screen`
3. 「越南从中国买了多少锂电池？年度金额」 → 预期调用 `bt_bilateral`
   （注意：问年度金额应走双边额，而不是季度双曲线）
4. 「锂电池在日本的季度进口趋势怎么样」 → 预期调用 `bt_trade_curves`
5. 「锂电池的产业集群在哪些城市」 → 预期调用 `bt_industry_map`

**预期**：Agent 按 HS 编码 → 市场筛选 → 曲线/双边额 → 集群的顺序组合调用，
回答中带 HS 编码、国家、金额/趋势与数据来源说明；服务端控制台可见
`[COMTRADE]` 日志（真实拉取时）。

## 第 3 步：检查技能（工具）结构

让 WorkBuddy 列出可用工具，或在调试界面查看 tools/list 返回。**预期**为 6 个
`bt_` 前缀工具，且均有中文描述与参数说明：

| 工具名 | 用途 |
|---|---|
| `bt_hs_match` | 中文/英文关键词 → HS 编码匹配 |
| `bt_market_screen` | WDI 宏观指标候选市场筛选 |
| `bt_trade_curves` | 自华进口季度双曲线 + yoy_growth_rate（滚动 4 季同比）+ 生命周期 |
| `bt_bilateral` | 目标国自华年度进口额（镜像口径） |
| `bt_industry_map` | 行业分类 + 国内产业集群匹配 |
| `bt_validate` | 结果交叉验证 + 综合置信度 |

## 第 4 步：查服务端计量记录

在服务端机器上执行：

```powershell
python -m metering.stats --from <今天日期 YYYY-MM-DD>
```

**预期**：总调用量 ≈ 第 2 步的提问次数（每次工具调用 +1）；按 Key 分布中
出现第 1 步的 key（后 6 位）与标签「WorkBuddy 验证」；按工具分布覆盖
上述 9 个 bt_ 工具；`ok` 全部为成功、失败为 0。
（注：若同一 key 当日调用超过免费额度 BIZDIG_DAILY_LIMIT_PER_KEY（默认 20），
超出部分会以 ok=0 / err=quota_exceeded 记录，属预期行为。）

## 第 5 步：卸载

在 WorkBuddy 中**移除该 MCP 连接**即完成卸载（客户端无本地残留）。
如需服务端侧彻底停用该用户，删除对应 API Key（从 `BIZDIG_API_KEYS`
环境变量移除，或清空 metering SQLite `api_keys` 表中该行），然后可停服：

```powershell
# 停止 server.main 进程（Ctrl+C 或终止进程）
```

**预期**：移除后 WorkBuddy 不再显示 bt_* 工具；旧 key 再次连接返回 401。
