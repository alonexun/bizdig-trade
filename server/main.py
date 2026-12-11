"""bizdig-trade MCP Server（Streamable HTTP）
=============================================
基于官方 MCP Python SDK（FastMCP）的确定性贸易工具服务。

部署形态:
    - 传输: Streamable HTTP，挂载路径 /mcp（SDK 默认）
    - 监听: host 0.0.0.0，端口读环境变量 BIZDIG_PORT（默认 8800）
    -     鉴权: 请求头 X-API-Key 与有效 key 集合比对（环境变量 BIZDIG_API_KEYS
             逗号分隔列表 ∪ metering SQLite 的 api_keys 表）；
             两边都未配置时全放行；任一来源有 key 则必须命中，否则 401。
             免费额度: 每 API Key 每日工具调用上限（BIZDIG_DAILY_LIMIT_PER_KEY，
             默认 20，<=0 不限），超限返回 degraded 降级结果，详见 metering/limits.py；
             所有调用记 metering.call_log（观测 + 配额依据）。
    - 公开路径: /signup（GET 申请页 / POST 自助签发 Key）与 /terms、/privacy（服务条款、
               隐私说明静态页）不要求 X-API-Key，由 metering/signup.py 对 /signup 做开关与防刷；
               其余路径鉴权规则不变。

运行:
    python server/main.py            # 或
    BIZDIG_PORT=9000 python server/main.py

工具清单（详见 server/tools_register.py，全部为确定性计算，不含 LLM）:
    bt_hs_match / bt_hs_browse / bt_market_screen / bt_trade_curves /
    bt_bilateral / bt_industry_map / bt_validate
"""

import json
import os
import re
import sys
from pathlib import Path

# 保证包根目录（bizdig-trade/）可导入 tools 与 server 包（支持脚本直跑与 pytest 两种方式）
BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from mcp.server.fastmcp import FastMCP  # noqa: E402
from starlette.concurrency import run_in_threadpool  # noqa: E402
from starlette.requests import Request  # noqa: E402
from starlette.responses import HTMLResponse, JSONResponse, Response  # noqa: E402

from metering import limits, signup  # noqa: E402
from server.tools_register import register_all_tools  # noqa: E402
from tools import comtrade_client, trade_store  # noqa: E402

_SIGNUP_PAGE = Path(__file__).resolve().parent / "signup_page.html"
_TERMS_PAGE = Path(__file__).resolve().parent / "terms_page.html"
_PRIVACY_PAGE = Path(__file__).resolve().parent / "privacy_page.html"
_SIGNUP_BODY_MAX = 4096
_BLOCK_OPEN = re.compile(r"<!--BEGIN_OPEN-->.*?<!--END_OPEN-->", re.S)
_BLOCK_CLOSED = re.compile(r"<!--BEGIN_CLOSED-->.*?<!--END_CLOSED-->", re.S)


class ApiKeyMiddleware:
    """纯 ASGI 中间件：X-API-Key 请求头校验（额度拦截在 metering/limits.py 工具层）。

    规则:
        - 公开路径 PUBLIC_PATHS（/signup）不校验，直接透传；
        - 有效 key 集合 = 环境变量 BIZDIG_API_KEYS（逗号分隔）∪
          metering SQLite 的 api_keys 表；两边都为空 → 全放行；
        - 集合非空 → 请求头 X-API-Key 命中任一 key 放行，否则 401；
        - api_keys 表读取失败（表损坏/IO 异常）只记日志、退回 env 列表，
          鉴权绝不因 metering 层异常而误拦或 500；
        - 放行前把 key 存入 ContextVar，供工具计量装饰器与免费额度
          归因（metering/instrument.py，取不到记 "anonymous"）；
        - 仅拦截 http 请求，lifespan 等其它 scope 原样透传。
    """

    HEADER_NAME = b"x-api-key"
    # /terms 与 /privacy 为公开静态页面，无需鉴权
    PUBLIC_PATHS = frozenset({"/signup", "/terms", "/privacy"})

    def __init__(self, app):
        self.app = app

    @staticmethod
    def _allowed_keys() -> list[str]:
        raw = os.environ.get("BIZDIG_API_KEYS", "")
        env_keys = [k.strip() for k in raw.split(",") if k.strip()]
        db_keys: list[str] = []
        try:
            from metering import store
            db_keys = [k[0] for k in store.get_all_keys()]
        except Exception as exc:  # noqa: BLE001 —— 鉴权不因 metering 挂掉
            print(f"[METERING] 读取 api_keys 表失败（本次仅用 env 列表鉴权）: "
                  f"{exc!r}", file=sys.stderr, flush=True)
        return list(dict.fromkeys(env_keys + db_keys))

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        if scope.get("path") in self.PUBLIC_PATHS:
            await self.app(scope, receive, send)
            return

        allowed = self._allowed_keys()
        if allowed:
            provided = ""
            for name, value in scope.get("headers") or []:
                if name.lower() == self.HEADER_NAME:
                    provided = value.decode("latin-1")
                    break
            if provided not in allowed:
                body = json.dumps({
                    "error": "unauthorized",
                    "message": "无效的 X-API-Key，请检查 BIZDIG_API_KEYS 配置"
                              "或向管理员申请 key",
                }, ensure_ascii=False).encode("utf-8")
                await send({
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [
                        (b"content-type", b"application/json; charset=utf-8"),
                        (b"content-length", str(len(body)).encode("latin-1")),
                    ],
                })
                await send({"type": "http.response.body", "body": body})
                return
            try:
                from metering.instrument import set_api_key
                set_api_key(provided)
            except Exception:  # noqa: BLE001 —— 归因失败不影响放行
                pass

        await self.app(scope, receive, send)


class BizdigMCP(FastMCP):
    """FastMCP 子类：为 Streamable HTTP app 包一层 X-API-Key 中间件。

    mcp.run(transport="streamable-http") 内部会调用 streamable_http_app()
    构建 uvicorn 应用，覆写此方法即可让中间件对所有 HTTP 流量生效。
    """

    def streamable_http_app(self):
        return ApiKeyMiddleware(super().streamable_http_app())


mcp = BizdigMCP(
    name="bizdig-trade",
    host="0.0.0.0",
    port=int(os.environ.get("BIZDIG_PORT", "8800")),
)
register_all_tools(mcp)


def _signup_page() -> HTMLResponse:
    """渲染申请页：按开关只保留"申请表单"或"未开放提示"其中一个区块。"""
    html = _SIGNUP_PAGE.read_text(encoding="utf-8")
    limit = limits.get_daily_limit()
    html = html.replace("__DAILY_LIMIT__", "不限" if limit <= 0 else str(limit))
    if signup.is_enabled():
        html = _BLOCK_CLOSED.sub("", html)
    else:
        html = _BLOCK_OPEN.sub("", html)
    return HTMLResponse(html)


@mcp.custom_route("/signup", methods=["GET", "POST"], include_in_schema=False)
async def signup_endpoint(request: Request) -> Response:
    """公开路径：GET 返回申请页，POST 自助签发 Key（逻辑见 metering/signup.py）。"""
    if request.method == "GET":
        return _signup_page()
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > _SIGNUP_BODY_MAX:
            return JSONResponse(
                {"error": "invalid_request", "message": "请求体过大"}, status_code=400)
    peer = request.client.host if request.client else None
    # 签发要读写 SQLite，放到工作线程执行，避免阻塞事件循环（与工具层同理）
    status, payload = await run_in_threadpool(signup.issue, bytes(body), request.headers, peer)
    return JSONResponse(payload, status_code=status)

@mcp.custom_route("/terms", methods=["GET"], include_in_schema=False)
async def terms_endpoint(request: Request) -> Response:
    """公开静态页：服务条款（运营主体 / 数据来源与上游条款 / 使用限制 / 免责声明）。"""
    return HTMLResponse(_TERMS_PAGE.read_text(encoding="utf-8"))


@mcp.custom_route("/privacy", methods=["GET"], include_in_schema=False)
async def privacy_endpoint(request: Request) -> Response:
    """公开静态页：隐私说明（收集内容 / 用途 / 存储 / 第三方传输）。"""
    return HTMLResponse(_PRIVACY_PAGE.read_text(encoding="utf-8"))

if __name__ == "__main__":
    # v1.2.0 起贸易数据按时期存入 data/trade_cache.sqlite；首次启动时把旧版 JSON 拉取
    # 缓存导入数据库（幂等，导入后旧缓存文件改名停用）。
    trade_store.migrate_legacy_cache(comtrade_client.CACHE_PATH)
    mcp.run(transport="streamable-http")
