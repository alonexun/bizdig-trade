# BizDig Trade 服务端部署手册（v1.2.1）

> 适用环境：Ubuntu 22.04 / Debian 12，已有域名且 DNS 已解析到本机。
> 架构：客户端 → **nginx (443, HTTPS)** → `127.0.0.1:8800`（FastMCP Streamable HTTP），
> 后端由 systemd 常驻管理，日志走 journalctl，鉴权走 `X-API-Key`，用量记入 `data/metering.sqlite`。
> 8800 端口**不对外**，仅本机回环可由 nginx 访问。

---

## 0. 部署总览

| 组件 | 说明 |
|---|---|
| `deploy/bizdig-trade.service` | systemd 单元（本仓库自带，复制即用） |
| `deploy/nginx-bizdig-trade.conf` | nginx 站点配置（本仓库自带，改 3 处占位符） |
| `deploy/env.example` | `.env` 模板（环境变量，含免费额度与拉取额度） |
| 运行用户 | 系统用户 `bizdig`（无登录 shell） |
| 部署目录 | `/opt/bizdig-trade`（代码 + venv + .env + data） |

以下所有命令默认以 sudo 权限在服务器上执行。

## 1. 前置：建系统用户与目录

```bash
# 建无登录权限的系统用户（同时创建同名组，家目录即部署目录）
sudo adduser --system --group --home /opt/bizdig-trade --shell /usr/sbin/nologin bizdig
sudo chown bizdig:bizdig /opt/bizdig-trade
sudo chmod 750 /opt/bizdig-trade
```

## 2. 获取代码（私有仓库）

```bash
sudo apt update && sudo apt install -y git
```

私有仓库二选一：

- **SSH deploy key（推荐，只读且不暴露凭据）**：

  ```bash
  sudo -u bizdig ssh-keygen -t ed25519 -f /opt/bizdig-trade/.ssh/id_ed25519 -N ""
  sudo cat /opt/bizdig-trade/.ssh/id_ed25519.pub
  # 把公钥添加到 Git 托管仓库的 Deploy Keys（只读即可）
  sudo -u bizdig git clone git@<你的git主机>:<org>/bizdig-trade.git /opt/bizdig-trade
  ```

- **PAT（个人访问令牌）**：`git clone https://<PAT>@<你的git主机>/<org>/bizdig-trade.git /opt/bizdig-trade`。
  注意 PAT 会留在 remote URL 里（`git remote -v` 可见），仅建议临时使用。

> 克隆目标目录已存在时须为空目录（第 1 步新建的家目录即为空，可直接克隆）。
> 克隆后确认属主：`sudo chown -R bizdig:bizdig /opt/bizdig-trade`。

## 2b. 同步数据字典（内部数据，不在仓库里）

`data/export/` 下的数据字典不随仓库分发，代码克隆后目录是空的，必须从维护者的私有备份单独拷入。在本机执行：

```powershell
scp -r <私有备份目录>\data-export\* xinolyn-ops:/tmp/
```

```bash
sudo mkdir -p /opt/bizdig-trade/data/export
sudo cp /tmp/*.json /opt/bizdig-trade/data/export/
sudo chown -R bizdig:bizdig /opt/bizdig-trade/data/export
ls -la /opt/bizdig-trade/data/export    # 应看到 hs_code_dict.json 等 6 个基础字典

v1.2.0 起另有 2 个内部数据文件，同样不随仓库分发，需单独同步（构建方式见根 README）：

| 文件 | 用途 | 构建 |
|---|---|---|
| `cluster_counts.json` | 产业集群"城市 × 行业"园区数排名（`bt_industry_map`、`bt_report`） | `python -m tools.build_cluster_counts` |
| `cbam_codes.json` | 欧盟碳关税覆盖清单与默认排放值（`bt_cbam`、`bt_report`），每季度复核 | `python -m tools.build_cbam_data` |

```powershell
scp cluster_counts.json cbam_codes.json xinolyn-ops:/tmp/
```

缺少这两个文件时服务照常启动：产业集群回退为每行业前 5 个城市，碳关税返回"数据文件待同步"的降级结果。
```

没有这些文件服务也能启动，但匹配类工具只会返回空结果。数据字典每次更新后都要重复这一步。

> **已部署的旧版本首次升级到“数据不在仓库”之后的提交时**：拉取会把服务器上原本由 git 跟踪的 5 个字典文件删掉。拉取前先把它们移到目录外，拉取后再移回：

```bash
cd /opt/bizdig-trade
sudo -u bizdig mkdir -p /tmp/bizdig-data-keep
sudo -u bizdig mv data/export/*.json /tmp/bizdig-data-keep/     # 拉取前
# ……执行第 8 节的更新流程（git pull 或 git bundle）……
sudo -u bizdig mv /tmp/bizdig-data-keep/*.json data/export/      # 拉取后
ls -la data/export
```

之后这些文件不再被 git 跟踪，以后拉取不会再影响它们。

## 3. Python 3.11 虚拟环境与依赖

- **Debian 12**：自带 Python 3.11，直接 `sudo apt install -y python3.11 python3.11-venv`。
- **Ubuntu 22.04**：默认 Python 3.10，需先启用 deadsnakes PPA：

  ```bash
  sudo add-apt-repository ppa:deadsnakes/ppa && sudo apt update
  sudo apt install -y python3.11 python3.11-venv
  ```

建 venv 并装依赖：

```bash
sudo -u bizdig /usr/bin/python3.11 -m venv /opt/bizdig-trade/.venv
sudo -u bizdig /opt/bizdig-trade/.venv/bin/pip install -r /opt/bizdig-trade/requirements.txt
```

## 4. 编写 .env 与生成首个 API Key

```bash
cd /opt/bizdig-trade
sudo -u bizdig cp deploy/env.example .env
sudo -u bizdig nano .env        # 或 vim，填写下述变量
sudo chmod 600 .env
```

变量（详见 `deploy/env.example` 内注释）：

| 变量 | 说明 |
|---|---|
| `COMTRADE_API_KEY` | UN Comtrade API Key（comtradeplus.un.org 注册获取；不配则实时拉取类工具降级） |
| `BIZDIG_PORT` | 监听端口，默认 8800；改了须同步改 nginx 的 `proxy_pass` |
| `BIZDIG_API_KEYS` | `X-API-Key` 白名单（逗号分隔）；**推荐留空**，改用下面命令生成 |
| `BIZDIG_DAILY_LIMIT_PER_KEY` | 每免费 Key 每日工具调用上限，默认 20；**公共实例务必保持开启**（服务端共享单个 Comtrade key 的 450 次/日配额）；<=0 不限制 |
| `BIZDIG_FETCH_LIMIT_PER_KEY` | 每免费 Key 每日**拉取次数**上限（未命中收费），默认 3；<=0 不限制。已入库的贸易数据免费读，只有需要向 UN Comtrade 拉取未入库数据时每次消耗 1 次 |
| `BIZDIG_CONTACT_EMAIL` | 拉取额度用完时返回给用户的联系邮箱（引导提额/购买）；不配则提示联系服务方 |
| `BIZDIG_FETCH_BUDGET_SEC` | 工具等待 UN Comtrade 拉取的时间上限（秒），默认 20，允许 5 到 120，非法值回退 20。超时后拉取在后台继续写入贸易数据库，下次查询直接读库 |
| `BIZDIG_TRADE_DB` | 贸易数据库路径，默认 `data/trade_cache.sqlite`（按时期长期保存拉取到的贸易数据）；一般不改 |
| `BIZDIG_CACHE_DIR` | 运行时目录（每日配额计数 + 碳价日缓存），默认 `data/cache/`，一般不改 |
| `BIZDIG_SIGNUP_ENABLED` | 自助申请 API Key 总开关，默认关闭；公共实例设为 `1` 开放 `https://<域名>/signup` |
| `BIZDIG_SIGNUP_IP_PER_DAY` | 同一 IP 每日申请上限，默认 3 |
| `BIZDIG_SIGNUP_DAILY_CAP` | 全部用户每日申请总上限，默认 50 |
| `BIZDIG_SIGNUP_URL` | 额度用完时返回给用户的申请/提额地址，如 `https://des-hy.com/signup`；不配则不提示 |

生成首个 API Key（写入 SQLite 的 `api_keys` 表，自动具备鉴权效力，且被计量统计覆盖）：

```bash
cd /opt/bizdig-trade
sudo -u bizdig .venv/bin/python -m metering.gen_key "首个用户"
# 输出形如: bt_1a2b3c4d...  ← 完整复制保存，配置到客户端的 X-API-Key 请求头
```

> 鉴权规则：有效 key 集合 = `BIZDIG_API_KEYS` 环境变量 ∪ `api_keys` 表；两边都为空 = 完全不鉴权（公网部署务必至少生成一个 key）。
> 额度规则（三层）：
> 1. 每 Key 每日默认 20 次工具调用（超出当日返回降级结果、UTC 0 点重置）；
> 2. 每 Key 每日默认 3 次**拉取额度**（未命中收费）：读取已入库数据不消耗；需要向 UN Comtrade 拉取尚未入库的数据时消耗 1 次，拉取到的数据长期入库、之后任何人查询同一数据都免费；
> 3. 全局 UN Comtrade 接口每日 450 次软上限（所有 Key 共享）。

**按 Key 提额**（线下收款后给某个 Key 单独调高，不动全局默认，也不动该 Key 的标签）：

```bash
sudo -u bizdig .venv/bin/python -m metering.gen_key --key <完整Key> --limit 500          # 每日调用 500 次；0 = 不限
sudo -u bizdig .venv/bin/python -m metering.gen_key --key <完整Key> --limit default      # 调用次数恢复默认
sudo -u bizdig .venv/bin/python -m metering.gen_key --key <完整Key> --fetch-limit 50     # 每日拉取 50 次；0 = 不限
sudo -u bizdig .venv/bin/python -m metering.gen_key --key <完整Key> --fetch-limit default  # 拉取次数恢复默认
sudo -u bizdig .venv/bin/python -m metering.gen_key "付费客户" --limit 500 --fetch-limit 50   # 新签发时同时指定
```

> 提额要保守：服务端共享单个 Comtrade key 的 450 次/日软限，一个高额度 Key 的缓存未命中调用就可能吃光当日配额（超限工具降级不报错）。拉取额度转嫁的是接口额度成本：新数据第一次被查询时才消耗接口额度，之后永久入库。

## 5. systemd 安装、启动与防火墙

```bash
sudo cp /opt/bizdig-trade/deploy/bizdig-trade.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now bizdig-trade
systemctl status bizdig-trade --no-pager     # 应为 active (running)
```

防火墙只放行 80/443（8800 不对外；服务监听 0.0.0.0:8800，靠防火墙拦截）：

```bash
sudo ufw allow OpenSSH
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw enable
sudo ufw status verbose        # 确认 8800 不在放行列表
```

> 若服务器在云上且未用 ufw，改用云厂商安全组放行 80/443，不放行 8800。

## 6. nginx 站点（两个分支）

### 分支 A：服务器已有 nginx 与证书（常见情况）

```bash
sudo cp /opt/bizdig-trade/deploy/nginx-bizdig-trade.conf /etc/nginx/sites-available/bizdig-trade.conf
sudo nano /etc/nginx/sites-available/bizdig-trade.conf
# 改 3 处占位符：<域名>（两处 server_name + 证书路径）、
# ssl_certificate / ssl_certificate_key 换成已有证书实际路径
sudo ln -s /etc/nginx/sites-available/bizdig-trade.conf /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```

### 分支 B：服务器还没有 nginx（或没有证书）

```bash
sudo apt install -y nginx certbot python3-certbot-nginx
```

证书还没办过，先申请（`--standalone` 会临时占用 80 端口，保持 nginx 未启动即可）：

```bash
sudo systemctl stop nginx 2>/dev/null || true
sudo certbot certonly --standalone -d <域名> -m <你的邮箱> --agree-tos
# 证书生成在 /etc/letsencrypt/live/<域名>/ 下，正是站点配置里的默认示例路径
```

然后按**分支 A** 的步骤放置并启用站点配置（certbot 默认证书路径无需再改），最后：

```bash
sudo systemctl enable --now nginx
sudo nginx -t && sudo systemctl reload nginx
```

> 已有证书的环境**无需**安装 certbot；certbot 只在"无证书"分支需要。
> 两个分支启用站点后，均可顺手验证 80 跳转：`curl -I http://<域名>/mcp` 应返回 `301`。

**域名根路径已被其他站点占用时（des-hy.com 现网即此情况）**：`https://des-hy.com/` 是公司官网（WordPress），站点配置是 `/etc/nginx/sites-enabled/des-hy.com.conf`，服务监听 **8810** 端口（`.env` 的 `BIZDIG_PORT=8810`，不是默认的 8800；8800 被同机的其他服务占用）。此时不要整份复制本仓库的站点配置，只把 `location /mcp`、`location = /signup`、`location = /icon.svg` 三段合并进那个 server 块的 `location /` 之前，`proxy_pass` 端口改为 8810，`location /` 保持原样：

```bash
sudo nginx -t && sudo systemctl reload nginx
```

`/signup` 段必须带 `proxy_set_header X-Real-IP $remote_addr;`——自助申请的防刷按这个头归桶，缺了会把所有用户算成同一个 IP。

## 7. 冒烟验证清单（部署完必做）

以下 `<域名>`/`<key>` 替换为实际值。

**① 服务与端口**

```bash
systemctl status bizdig-trade --no-pager      # active (running)，无报错栈
ss -tlnp | grep 8800                          # 仅本机可见（0.0.0.0:8800 由防火墙拦外网）
```

**② MCP 初始化握手（HTTPS + 反代 + 鉴权全链路）**

```bash
curl -N -X POST https://<域名>/mcp \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -H "X-API-Key: <key>" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"smoke-test","version":"1.0.0"}}}'
```

预期：HTTP 200，响应体为 JSON-RPC result，含 `"serverInfo"`；`Content-Type` 为 `application/json` 或 `text/event-stream`。
`-N` 禁用 curl 缓冲，SSE 响应需实时可见。
若响应头含 `mcp-session-id: <会话ID>`，记下来供 ③ 使用。

**③ 真实工具调用（可选，为 ④ 制造一条计量记录）**

```bash
# 已初始化通知（携带 ② 的会话 ID；若 ② 未返回会话头则省略该头）
curl -s -X POST https://<域名>/mcp \
  -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" \
  -H "X-API-Key: <key>" -H "mcp-session-id: <会话ID>" \
  -d '{"jsonrpc":"2.0","method":"notifications/initialized"}'

# 调用一次 bt_hs_match
curl -s -X POST https://<域名>/mcp \
  -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" \
  -H "X-API-Key: <key>" -H "mcp-session-id: <会话ID>" \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"bt_hs_match","arguments":{"keyword":"燃料电池"}}}'
```

**④ 计量记录确认**

```bash
cd /opt/bizdig-trade
sudo -u bizdig .venv/bin/python -m metering.stats
```

预期：总调用 ≥ 1，按 Key 分布里出现 `<key>` 后 6 位与标签"首个用户"，按工具分布出现 `bt_hs_match`。
> 注意：计量层记录的是 **bt_ 工具调用**，② 的 initialize 握手本身不产生记录——所以先做 ③（或在 WorkBuddy 里实际问一次"燃料电池出口东南亚怎么样？"）再看 ④。

**⑤ 自助申请页与图标（公开路径，不带 Key）**

```bash
curl -s -o /dev/null -w "%{http_code}\n" https://<域名>/signup       # 200；开启自助申请后页面含 signup-form
curl -s -o /dev/null -w "%{http_code}\n" https://<域名>/icon.svg     # 200，Content-Type: image/svg+xml
curl -s -X POST https://<域名>/signup -H "Content-Type: application/json" -d '{"contact":"smoke@example.com"}'
# 开启时: {"api_key":"bt_...","daily_limit":20}    未开启时: 403 {"error":"signup_disabled"}
curl -s -o /dev/null -w "%{http_code}\n" -X POST https://<域名>/mcp   # 无 Key 仍为 401
```

预期：`/signup` 与 `/icon.svg` 均 200，`/mcp` 无 Key 仍 401。返回 404 说明 nginx 还没合并这两个 location（见第 6 节）。
冒烟签发的 Key 可事后用 `python -m metering.gen_key --key <Key> --limit default` 管理，或在库里直接删除。

**⑥ 客户端接入**：按根 README「一、WorkBuddy 个人用户接入指引」配置地址 `https://<域名>/mcp` 与 `X-API-Key`，确认 9 个 `bt_` 工具可见。

## 8. 日常运维

**看日志（实时跟踪）：**

```bash
journalctl -u bizdig-trade -f          # 实时
journalctl -u bizdig-trade -n 100      # 最近 100 行
journalctl -u bizdig-trade --since "1 hour ago"
```

**更新流程（代码或依赖变更后）：**

```bash
cd /opt/bizdig-trade
sudo -u bizdig git pull
sudo -u bizdig .venv/bin/pip install -r requirements.txt   # 仅依赖变更时需要
sudo systemctl restart bizdig-trade
systemctl status bizdig-trade --no-pager                   # 确认拉起
```

数据字典不随 `git pull` 更新：字典有变化时，按第 2b 节单独同步 `data/export/`，再重启服务。

> **服务器拉不动 GitHub 时**：这台机器访问 GitHub 常见 `GnuTLS recv error (-110): The TLS connection was non-properly terminated`。改用 git bundle 经 SSH 送过去，提交号与远端完全一致：
>
> ```powershell
> # 本机（项目根目录）
> git bundle create $env:TEMP\bt.bundle <服务器当前提交>..main
> scp $env:TEMP\bt.bundle xinolyn-ops:/tmp/bt.bundle
> ssh xinolyn-ops
> ```
>
> ```bash
> # 服务器
> sudo chown bizdig:bizdig /tmp/bt.bundle
> sudo -u bizdig git -C /opt/bizdig-trade pull --ff-only /tmp/bt.bundle main
> sudo -u bizdig git -C /opt/bizdig-trade update-ref refs/remotes/origin/main "$(sudo -u bizdig git -C /opt/bizdig-trade rev-parse HEAD)"
> ```
>
> 现网实际布局：SSH 别名 `xinolyn-ops`（`~/.ssh/config`），部署目录 `/opt/bizdig-trade`，站点配置 `/etc/nginx/sites-enabled/des-hy.com.conf`，服务端口 **8810**。

**备份数据（`data/` 下的 SQLite，含 key 表、用量记录与已入库的贸易数据）：**

```bash
sudo mkdir -p /var/backups/bizdig
# 在线安全备份（sqlite3 .backup，不停服）
sudo sqlite3 /opt/bizdig-trade/data/metering.sqlite ".backup '/var/backups/bizdig/metering-$(date +%F).sqlite'"
# 贸易数据库：按时期保存的 UN Comtrade 数据（每次拉取都消耗接口额度，丢了要重新拉）
sudo sqlite3 /opt/bizdig-trade/data/trade_cache.sqlite ".backup '/var/backups/bizdig/trade_cache-$(date +%F).sqlite'"
```

建议 crontab 每日备份（`sudo crontab -e`）：

```
30 3 * * * sqlite3 /opt/bizdig-trade/data/metering.sqlite ".backup '/var/backups/bizdig/metering-$(date +\%F).sqlite'"
30 3 * * * sqlite3 /opt/bizdig-trade/data/trade_cache.sqlite ".backup '/var/backups/bizdig/trade_cache-$(date +\%F).sqlite'"
```

> **首次升级到 v1.2.0**：服务启动时会把旧的 JSON 拉取缓存 `data/cache/comtrade_cache.json` 自动导入 `trade_cache.sqlite`，导入后该文件改名为 `comtrade_cache.json.migrated`（停用）。7 天内已导入的数据直接使用；超过 7 天后，最近两个时期会在下次查询时重新核对（消耗 1 次拉取额度）。

## 8b. 碳关税政策季度复核

欧盟碳关税（CBAM）的覆盖范围、默认排放值和证书价格来源可能调整。**每季度首月**执行一次复核（清单也见根 README「碳关税季度复核清单」）：

1. 按官方来源核对覆盖范围（Regulation (EU) 2023/956 附件一及后续修订）、默认排放值、证书价格来源是否有变化；
2. 无变化：`python -m tools.build_cbam_data --confirm-reviewed`（刷新复核时间，下次复核时间顺延一个季度）；
3. 有变化：更新 `data/cbam_sources/` 下的来源文件后，`python -m tools.build_cbam_data --policy-version <年份>Q<季度>`；
4. 把重新生成的 `data/export/cbam_codes.json` 按第 2b 节同步到服务器并重启服务。

## 9. 故障排查表

| 现象 | 最可能原因 | 解法 |
|---|---|---|
| **502 Bad Gateway** | 后端未运行，或 8800 未监听/端口不一致 | `systemctl status bizdig-trade`、`journalctl -u bizdig-trade -n 50`；`ss -tlnp | grep 8800`；核对 `.env` 的 `BIZDIG_PORT` 与 nginx `proxy_pass` 端口一致 |
| **404 Not Found** | 路径不是 `/mcp`，或站点未启用/命中默认站点 | 客户端地址必须以 `/mcp` 结尾；确认 `sites-enabled` 软链存在、`nginx -t && systemctl reload nginx`；检查 `server_name` 是否与域名匹配 |
| **SSE 断流 / 响应被截断 / 长时间无输出** | nginx 缓冲未关、读超时过短，或客户端侧缓冲 | 确认站点配置含 `proxy_buffering off`、`proxy_cache off`、`proxy_read/send_timeout 3600s`、`proxy_http_version 1.1` + `Connection ""`；验证用 `curl -N`；客户端保持 MCP 心跳 |
| **401 无效的 X-API-Key** | 请求头未带 key、key 拼错，或 nginx 剥离了自定义头 | 核对客户端 `X-API-Key` 与第 4 步生成的 key；重新 `python -m metering.gen_key "用户标签"`（新建密钥必须带标签）；确认站点配置显式 `proxy_set_header X-API-Key $http_x_api_key;` |
| **/signup 或 /icon.svg 返回 404** | nginx 缺对应 location，请求落到了同域名的其他站点 | 按第 6 节把 `location = /signup`、`location = /icon.svg` 合并进现网 server 块后 `nginx -t && systemctl reload nginx` |
| **自助申请所有人同时 429** | nginx 没透传 `X-Real-IP`，所有用户被算成同一个 IP | `/signup` 段补上 `proxy_set_header X-Real-IP $remote_addr;` |
| **工具返回 quota_exceeded** | 该 Key 当日免费额度用完（默认 20 次） | 属预期，UTC 0 点重置；付费用户用 `gen_key --key <Key> --limit N` 提额（第 4 节） |
| **工具返回 fetch_quota_exceeded** | 该 Key 当日拉取额度用完（默认 3 次），且查询的数据尚未入库 | 属预期；已有入库数据仍可读。需要更多拉取额度用 `gen_key --key <Key> --fetch-limit N`，用完的用户见 `metering.stats` 的「拉取额度」一节 |
| **工具返回"响应缓慢"** | UN Comtrade 接口在等待上限内未返回 | 属预期；拉取在后台继续并写入贸易数据库，稍后重试将直接读库、不再消耗拉取额度。可用 `BIZDIG_FETCH_BUDGET_SEC`（5-120 秒）调长等待 |

## 10. 后续版本：计费上线（v1.1 预留位）

免费额度拦截已随 v1 上线（`BIZDIG_DAILY_LIMIT_PER_KEY`，见第 4 节），自助申请与按 Key 提额已就绪。v1.2.0 在此之上加入**拉取额度（未命中收费）**：读取已入库数据免费，需要向 UN Comtrade 拉取新数据时按密钥计次（默认 3 次/日，`gen_key --fetch-limit` 可单独调高）。判断要不要做付费，看 `python -m metering.stats` 里的两处信号：「免费额度撞顶信号」（调用次数用完的用户）与「拉取额度」（拉取次数用完的用户，明细带联系方式）。计费版本接入支付后，只需按套餐用 `--fetch-limit` 给密钥分配拉取次数，工具与数据库结构都不需要再改；部署拓扑完全不变：systemd 单元、nginx 配置、`.env` 变量、备份与更新流程全部沿用。
