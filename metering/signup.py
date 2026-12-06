"""自助申请 API Key（公开入口 /signup 的业务逻辑）
====================================================
用户无需 Key 即可在 https://<域名>/signup 申请一个 bt_ Key，服务端签发后
写入 api_keys 表（source=signup），立即具备鉴权效力并按默认免费额度计量。

防刷三道闸（公共实例共享单个 Comtrade key 的 450 次/日软限，放开申请
必须限流，否则批量刷 Key 即可绕过"每 Key 每日 20 次"的免费额度）:
    ① 总开关    BIZDIG_SIGNUP_ENABLED   仅值为 "1" 时开启（默认关闭）
    ② 单 IP 日限 BIZDIG_SIGNUP_IP_PER_DAY 同一 IP 当日（UTC）最多申请次数，默认 3
    ③ 全局日上限 BIZDIG_SIGNUP_DAILY_CAP  当日全部申请数上限，默认 50

已知残留风险（接受）: 换 IP 可绕过 ②，但受 ③ 约束；计数、签发与写入由进程内锁
串行执行，单进程内并发请求不会超上限（多进程部署时锁不共享，仍可能略超）。

客户端 IP 取值顺序: X-Real-IP（nginx 用 $remote_addr 覆盖写入，最可信）→
X-Forwarded-For 首项 → 连接对端地址；都取不到归入 "unknown" 共享桶。

返回约定（HTTP 层在 server/main.py）:
    200 {"api_key", "daily_limit"}                 签发成功（Key 只返回这一次）
    400 {"error": "invalid_request"}               请求体不是 JSON 对象 / contact 超长
    403 {"error": "signup_disabled"}               总开关未开
    429 {"error": "ip_limit_reached" | "daily_cap_reached"}
"""

import json
import os
import threading

from metering import gen_key, limits, store

CONTACT_MAX_LEN = 100
_UNKNOWN_IP = "unknown"
# "按 IP 计数、全局计数、签发、写入"的进程内锁：申请在工作线程里并发处理，
# 同一 IP 的并发请求必须逐个完成这四步，否则都会看到"还有余量"而全部签发成功
_issue_lock = threading.Lock()


def is_enabled() -> bool:
    return os.environ.get("BIZDIG_SIGNUP_ENABLED", "").strip() == "1"


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def ip_per_day() -> int:
    return _int_env("BIZDIG_SIGNUP_IP_PER_DAY", 3)


def daily_cap() -> int:
    return _int_env("BIZDIG_SIGNUP_DAILY_CAP", 50)


def client_ip(headers, peer: str | None = None) -> str:
    """解析客户端 IP。headers 为大小写不敏感的映射（如 Starlette Headers）。"""
    real_ip = (headers.get("X-Real-IP") or "").strip()
    if real_ip:
        return real_ip
    forwarded = (headers.get("X-Forwarded-For") or "").strip()
    if forwarded:
        return forwarded.split(",")[0].strip()
    return peer or _UNKNOWN_IP


def _reject(status: int, error: str, message: str) -> tuple[int, dict]:
    return status, {"error": error, "message": message}


def issue(body: bytes, headers, peer: str | None = None) -> tuple[int, dict]:
    """处理一次申请：校验 → 限流 → 签发。返回 (HTTP 状态码, JSON 响应体)。"""
    if not is_enabled():
        return _reject(403, "signup_disabled", "自助申请暂未开放，请联系服务方获取 API Key")

    contact = _parse_contact(body)
    if contact is None:
        return _reject(400, "invalid_request",
                       f"请求体须为 JSON 对象，contact 为不超过 {CONTACT_MAX_LEN} 字符的字符串")

    ip = client_ip(headers, peer)
    # 计数、签发与写入在同一把锁内完成：并发申请不会一起越过单 IP 日限或全局日上限
    with _issue_lock:
        if store.count_signups_today(ip) >= ip_per_day():
            return _reject(429, "ip_limit_reached", "该 IP 今日申请次数已达上限，请明日再试")
        if store.count_signups_today() >= daily_cap():
            return _reject(429, "daily_cap_reached", "今日申请总量已达上限，请明日再试")

        key = gen_key.generate_key("自助申请", source="signup", contact=contact or None)
        store.insert_signup(ip, key)
    return 200, {"api_key": key, "daily_limit": limits.get_daily_limit()}


def _parse_contact(body: bytes) -> str | None:
    """提取 contact；请求体不合法时返回 None（空串表示未填）。

    返回前剔除控制字符（换行、回车、制表符等，Unicode 类别 Cc）：联系方式会原样
    出现在运营统计报告里，带换行的内容可以在报告里伪造一行。
    """
    import unicodedata

    try:
        data = json.loads(body.decode("utf-8")) if body else {}
    except (ValueError, UnicodeDecodeError, RecursionError):
        # RecursionError：JSON 嵌套过深（如整串 "["），同属请求体不合法
        return None
    if not isinstance(data, dict):
        return None
    contact = data.get("contact")
    if contact is None:
        return ""
    if not isinstance(contact, str) or len(contact) > CONTACT_MAX_LEN:
        return None
    return "".join(c for c in contact if unicodedata.category(c) != "Cc").strip()
