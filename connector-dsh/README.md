# DeepSeek Harness 连接器

把 BizDig Trade 提交到 [dsh-mcp-connector-registry](https://github.com/duhu2000/dsh-mcp-connector-registry)——DeepSeek Harness「MCP 连接器」市场的公共目录。用户在 DSH 里安装 `dsh-mcp-connector` 插件后，在「调研分析」分类下能直接发现并连接本服务。

收录只代表目录格式兼容，不代表 DeepSeek 或目录维护方的官方背书。上架免费。

## 文件

| 文件 | 用途 |
|---|---|
| [`bizdig-trade.json`](bizdig-trade.json) | ConnectorDescriptor 源文件。提 PR 时复制为 Registry 的 `connectors/bizdig-trade.json`（文件名必须等于 `id`） |
| 图标 | 直接用仓库的 `connector/icon.svg`，由 nginx 在 `https://des-hy.com/icon.svg` 静态返回（见 `deploy/nginx-bizdig-trade.conf`） |

描述符里所有地址都是写死的：DSH 卡片绑定一个固定的公网 MCP 地址，不支持让用户自填服务域名（这与 WorkBuddy 连接器的 token 表单不同）。地址一律用裸域名 `des-hy.com`，不带 `www`。

## 提交前必须满足

Registry 的自动检查和维护者人工核验都会看这几项，缺一项 PR 就过不了：

- [ ] `https://des-hy.com/signup` 返回 200，且页面能自助申请到 Key（`.env` 里 `BIZDIG_SIGNUP_ENABLED=1`）
- [ ] `https://des-hy.com/icon.svg` 返回 200（现网 nginx 需已合并 `location = /icon.svg`）
- [ ] `https://des-hy.com/mcp` 无 Key 返回 401，带有效 Key 能完成 `initialize` 与 `tools/list`
- [ ] 描述符里没有任何真实 Key、Token 或带值的鉴权头
- [ ] 已单独签发一个给维护者验收用的最小权限测试 Key（见下文）

线上自检命令：

```bash
curl -s -o /dev/null -w "%{http_code}\n" https://des-hy.com/signup     # 200
curl -s -o /dev/null -w "%{http_code}\n" https://des-hy.com/icon.svg   # 200
curl -s -o /dev/null -w "%{http_code}\n" -X POST https://des-hy.com/mcp # 401
```

## 提交流程（6 步）

完整指南见 Registry 的 [`docs/ONBOARDING.md`](https://github.com/duhu2000/dsh-mcp-connector-registry/blob/main/docs/ONBOARDING.md)，以下是对应到本项目的操作。

**第 1 步：Fork 并建分支**

在 GitHub 上 Fork `duhu2000/dsh-mcp-connector-registry`，然后：

```bash
git clone https://github.com/<你的账号>/dsh-mcp-connector-registry.git
cd dsh-mcp-connector-registry
git checkout -b add-bizdig-trade
```

**第 2 步：放入描述符**

```bash
cp <本仓库路径>/connector-dsh/bizdig-trade.json connectors/bizdig-trade.json
```

**第 3 步：核对描述符**

以 Registry 的 `schema/connector.schema.json` 为准（`additionalProperties: false`，只能用 Schema 里列出的字段）。本仓库的描述符已按该 Schema 写好，改过的话重点核对：

- `id` 与文件名一致，`serverName` 在整个 Registry 内唯一
- `category` 是 9 个标准分类之一（本卡片为 `调研分析`），`featured` 为 `false`
- 所有 URL 为 HTTPS，Prompt 不含真实客户、个人信息或真实凭据
- `description` 写明数据来源、费用、只读无副作用

**第 4 步：本地校验**

需要 Node.js 24（与 Registry CI 同版本）：

```bash
npm ci --legacy-peer-deps
npm test && npm run validate && npm run assets:check
```

`validate` 会顺带重建 `catalog.json`、`catalog-stats.json`、README 分类数量和 `docs/` 下的目录文档；`assets:check` 检查图标的图片类型与跨域。

**第 5 步：提交并发 PR**

描述符和重建出来的目录产物必须放在同一个 PR 里：

```bash
git add connectors/bizdig-trade.json
git add --pathspec-from-file=.github/catalog-products.txt
git diff --cached --stat
git commit -m "Add bizdig-trade"
git push origin add-bizdig-trade
```

向 `duhu2000/dsh-mcp-connector-registry:main` 发起 PR，并在正文里填写 Registry 的 Connector PR checklist。需要主动说明的材料：

- **官方来源**：服务页面 `https://des-hy.com/signup`（含 MCP 接入配置），代码仓库 `https://github.com/alonexun/bizdig-trade`
- **鉴权方式**：`api-key`，请求头 `X-API-Key`
- **使用范围**：9 个只读工具，无写入或删除副作用；每个 Key 每日 20 次免费调用、3 次贸易数据拉取（已入库的数据不限），无付费档
- **图标来源**：本项目自有品牌，文件在仓库 `connector/icon.svg`
- **验收方式**：需要凭据，`probeStatus` 保持 `unverified`；测试 Key 私下提供，不写进 PR

**第 6 步：等 CI 与审核**

外部 fork 的 PR 会先显示 `Awaiting approval`，要等维护者放行 CI。之后维护者核对官方来源、鉴权和验收范围，通过后由有合并权限的人合并。合并后 CDN 缓存会被清理，用户在市场点「刷新」即可看到卡片。

## 给维护者的测试 Key

Registry 要求需要凭据的服务用"独立、最小权限测试账号"做人工验收。在部署机上签发一个专用 Key，只私下发给维护者：

```bash
cd /opt/bizdig-trade
sudo -u bizdig .venv/bin/python -m metering.gen_key "dsh-registry-review" --limit 5
```

限额 5 次/日足够跑通连接与 `tools/list`，也限制了泄露后的影响。验收结束后如需作废，直接从 `api_keys` 表删除该行。

## 合并后

- 在 PR 里记下合并编号；Registry 的 `docs/catalog-additions.json` 需要登记正式上架日期与 PR 编号（按 Registry 维护者指引处理）。
- 在 DSH 里刷新市场目录，按下文清单复验一次。

## 人工验证清单

1. DSH 安装 `dsh-mcp-connector` 插件（`dsh plugin --profile web add dsh-mcp-connector`），打开「MCP 连接器」市场
2. 「调研分析」分类下找到 **BizDig 贸易分析**，图标与简介正常
3. 点「自助申请 API Key」能打开 `https://des-hy.com/signup` 并申请到 Key
4. 回到卡片填入 Key，连接状态变为可用，工具列表出现 9 个 `bt_` 工具（前缀 `mcp__bizdig-trade__`）
5. 依次提问，确认 Agent 调用了对应工具：
   - 「锂电池的 HS 编码是什么？」→ `bt_hs_match`
   - 「锂电池出口东南亚，先筛选几个候选市场」→ `bt_market_screen`
   - 「越南从中国买了多少锂电池？年度金额」→ `bt_bilateral`
   - 「锂电池在日本的季度进口趋势怎么样」→ `bt_trade_curves`
   - 「锂电池的产业集群在哪些城市」→ `bt_industry_map`
6. 部署机上 `python -m metering.stats` 能看到这次验证的调用记录
7. 断开连接后 `bt_` 工具消失；服务端无需任何卸载动作

## 更新卡片

服务地址、鉴权方式或品牌信息变化时，改本目录的 `bizdig-trade.json`，再向 Registry 提更新 PR 修改原来的 `connectors/bizdig-trade.json`。不要新建 `id` 绕过兼容性。

### 待同步：工具数量变化（v1.2.0）

连接器目录 PR #142 提交时，卡片描述写的是 **6 个工具**。v1.2.0 起服务提供 **9 个工具**（新增 `bt_hs_browse`、`bt_cbam`、`bt_report`），并新增"拉取额度"的计费规则说明。需要向 Registry 提一个更新 PR，把下列内容与仓库内的 `connector-dsh/bizdig-trade.json` 保持一致：

- `summary` 与 `description`：6 个只读工具 → 9 个只读工具，补充碳关税测算与出口市场报告；
- `tags`：增加"碳关税"；
- `auth.credentialDescription`：补充"3 次贸易数据拉取"的说明；
- `prompts`：增加"欧盟碳关税"与"出口市场报告"两条示例。

服务端的工具列表由部署的版本决定，卡片描述只是文案；更新 PR 未合并前，用户连接后看到的仍是服务实际提供的 9 个工具。
