# WorkBuddy Connector 包

本目录是提交到 [WorkBuddy 开放平台](https://open.workbuddy.cn/) Connector 市场的发布包（MCP + Skill 方案，token 认证模式）。

## 包结构

```
connector/
├── connector-meta.json    # 连接器元信息（名称/描述/示例/版本）
├── mcp.json               # MCP 连接配置（Streamable HTTP + X-API-Key 头）
├── token-schema.json      # 用户自填凭证表单（服务地址 + API Key）
├── icon.svg               # 市场展示图标
└── skills/
    ├── bizdig-trade/SKILL.md            # 工具选用与置信度规则
    ├── export-market-research/SKILL.md  # 出口市场调研方法论（脚本生成）
    ├── sourcing-supply-chain/SKILL.md   # 货源与供应链方法论（脚本生成）
    └── customer-dev-geo-risk/SKILL.md   # 客户开发与地缘风险方法论（脚本生成）
```

`skills/` 下三份方法论文档由脚本从根目录 `skills/` 生成，**修改方法论文档后须重新生成**：

```powershell
python -m tools.build_connector_skills
```

## 提交上架流程

1. **入驻**：在 open.workbuddy.cn 完成开发者/企业入驻（"立即入驻"入口）；
2. **部署服务**：BizDig Trade 需部署在公网可访问的 HTTPS 服务器上（见 `deploy/DEPLOY.md`），并为 Connector 准备专用 API Key（`python -m metering.gen_key "workbuddy-connector"`）。公共实例有免费额度（每 Key 每日默认 20 次工具调用，`BIZDIG_DAILY_LIMIT_PER_KEY` 可调），用户在工具描述与首次调用的 `quota.notice` 中会收到提示；
3. **自查**：对照开放平台「提交检查清单」核对——token-schema.json 含 title/description/fields 必填项、敏感字段为 password 类型、配置 docUrl；**用真实凭证实测 MCP Server 可正常连接并调用工具**；
4. **打包提交**：将本目录压缩为 zip 提交至 WorkBuddy 开放平台审核；
5. **发布**：审核通过后转为待发布状态，点击发布上架 Connector 市场。

## 版本更新

修改任何包内文件后，递增 `connector-meta.json` 的 `version` 字段再重新提交审核。
