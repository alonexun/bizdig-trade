"""
Comtrade API 客户端
==================
按需拉取 UN Comtrade 真实贸易数据，为市场生命周期分析提供双曲线数据源。

功能：
  - 拉取中国全球出口月度数据 (flowCode=X, reporter=156)
  - 拉取目标国自华进口 / 全球进口月度数据 (flowCode=M, reporter=target)
  - 拉取目标国年度进口总额 (freq=A)
  - 按时期长期入库 (data/trade_cache.sqlite，见 tools/trade_store.py)：
    已入库的时期直接读库，只拉取缺失或需要核对的时期
  - 月度→季度聚合 / 年度汇总
  - 全局速率限制 (1 req/sec)
  - 配额感知 (每日上限检测，计数落 data/cache/comtrade_quota.json)
  - 终端配额提示输出
"""

import contextvars
import json
import os
import random
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# 强制 stdout 行缓冲，确保 Uvicorn 进程下 print 即时可见
sys.stdout.reconfigure(line_buffering=True)

import requests

from tools import trade_store

# ── 常量和路径 ──
BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data" / "export"
# 运行时目录：每日配额计数写这里（gitignore 掉，绝不进仓库快照）。可用环境变量
# BIZDIG_CACHE_DIR 重定向（测试隔离 / 多实例分盘）。旧版的 JSON 拉取缓存
# comtrade_cache.json 已由贸易数据库取代，首次启动时自动导入。
CACHE_DIR = Path(os.environ.get(
    "BIZDIG_CACHE_DIR", str(BASE_DIR / "data" / "cache")))
CACHE_PATH = CACHE_DIR / "comtrade_cache.json"   # 旧版缓存文件（仅迁移时读取）
QUOTA_STATE_PATH = CACHE_DIR / "comtrade_quota.json"

COMTRADE_KEY = os.environ.get("COMTRADE_API_KEY", "")

# ISO-3166-1 alpha-2 → UN numeric code
ALPHA2_TO_NUMERIC: dict[str, int] = {
    "US": 842, "CN": 156, "DE": 276, "JP": 392, "GB": 826,
    "FR": 251, "IT": 381, "CA": 124, "KR": 410, "AU": 36,
    "NL": 528, "BE": 56, "SE": 752, "PL": 616, "CZ": 203,
    "HU": 348, "RO": 642, "BG": 100, "VN": 704, "TH": 764,
    "IN": 356, "ID": 360, "MY": 458, "PH": 608, "SG": 702,
    "AE": 784, "SA": 682, "ZA": 710, "BR": 76, "MX": 484,
    "TR": 792, "RU": 643, "UA": 804, "KZ": 398, "EG": 818,
    "NG": 566, "KE": 404, "ET": 231, "MA": 504, "DZ": 12,
    "PE": 604, "CO": 170, "CL": 152, "AR": 32, "NZ": 554,
    "CH": 756, "AT": 40, "DK": 208, "NO": 578, "FI": 246,
    "PT": 620, "IE": 372, "GR": 300, "SK": 703, "LT": 440,
    "LV": 428, "EE": 233, "HR": 191, "SI": 705, "TW": 158,
    "HK": 344, "IL": 376, "KW": 414, "QA": 634, "VE": 862,
}

# ── 模块级状态 ──
_rate_lock = threading.Lock()
_file_lock = threading.Lock()
_quota_lock = threading.Lock()
_last_call_time: float = 0.0
_daily_call_count: int = 0
_daily_date: str = ""


def _load_quota_state_from(path) -> tuple[str, int]:
    """从指定文件读取当日配额计数（服务重启后不归零，防止超限）。"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            state = json.load(f)
        return str(state.get("date", "")), max(0, int(state.get("count", 0)))
    except (FileNotFoundError, json.JSONDecodeError, ValueError, OSError):
        return "", 0


def _load_quota_state() -> tuple[str, int]:
    """从磁盘读取当日配额计数（服务重启后不归零，防止超限）。"""
    return _load_quota_state_from(QUOTA_STATE_PATH)


def _save_quota_state() -> None:
    """原子写盘当日配额计数（tmp + replace，防并发写坏）。失败只告警。"""
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = QUOTA_STATE_PATH.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"date": _daily_date, "count": _daily_call_count}, f)
        tmp.replace(QUOTA_STATE_PATH)
    except OSError as exc:
        print(f"[COMRADE] [WARN] 配额状态写盘失败（重启后计数将归零）: {exc!r}",
              file=sys.stderr, flush=True)


def _ensure_daily_date() -> None:
    """保证模块级计数日期与 UTC 今日对齐（调用方需持有 _quota_lock）。"""
    global _daily_call_count, _daily_date
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if _daily_date != today:
        disk_date, disk_count = _load_quota_state()
        if disk_date == today:
            _daily_date, _daily_call_count = disk_date, disk_count
        else:
            _daily_date, _daily_call_count = today, 0
            _save_quota_state()


def _increment_daily_count(n: int = 1) -> None:
    """当日 API 调用计数 +n 并持久化（所有 requests 成功发出后调用）。"""
    global _daily_call_count
    with _quota_lock:
        _ensure_daily_date()
        _daily_call_count += n
        _save_quota_state()


def _daily_count() -> int:
    """读取当日 API 调用计数（模块级 _daily_call_count）。

    计数的自增、跨天归零和这里的读取共用 _quota_lock：工具在工作线程里并发执行时，
    配额判断、终端提示和统计里的计数都是同一次加锁下的完整值。
    """
    with _quota_lock:
        return _daily_call_count


# 进程启动时恢复上次运行遗留的当日计数（跨天则归零）
_daily_date, _daily_call_count = _load_quota_state()

# ── 取消令牌 (ContextVar，自动跨 ThreadPoolExecutor 传播) ──
_cancel_event_ctx: contextvars.ContextVar = contextvars.ContextVar(
    'comtrade_cancel_event', default=None
)


def set_cancel_event(event) -> None:
    """设置当前异步上下文中的取消令牌。"""
    _cancel_event_ctx.set(event)


def _is_cancelled() -> bool:
    """检查当前上下文是否已被取消（线程安全）。"""
    ev = _cancel_event_ctx.get(None)
    return ev is not None and ev.is_set()


class QuotaExhausted(Exception):
    """Comtrade API 每日配额已耗尽。"""
    pass


class ClientDisconnected(Exception):
    """客户端已断开连接，后台任务应立即停止。"""
    pass


def _sum_records(records: list) -> float:
    """汇总一组 Comtrade 记录（同一上报国、伙伴、流量、时期）的贸易额。

    部分上报国（如德国）会把同一笔贸易按报关关区（customsCode）、运输方式（motCode）、
    第二伙伴国（partner2Code）拆成多行返回。把所有行直接相加会成倍重复计算
    （实例：德国自华进口 HS 850760 的 2025 年度额，全部行相加 1496 亿，实际 187 亿）。
    因此只取未拆分的合计行（关区 C00、运输方式 0、第二伙伴国 0），并按商品编码去重后求和——
    4 位编码查询会返回多个子目，各子目的合计行相加即总数。
    上报国不提供合计行时（返回里没有任何满足条件的行），退回按"拆分维度组合"分组：
    每一行根据关区、运输方式、第二伙伴国中哪些取了非默认值归入对应的组，每组内按
    （编码、该组各维度的取值）去重后求和，最后取各组合计的最大值。同一笔贸易若被按
    多个维度分别拆分，它在每个维度下各出现一次，各组合计都等于总额；取最大值而不是
    把各组相加，避免成倍放大。

    已知限制：如果上报国只把一部分贸易拆分、其余保留为未拆分行（或不同部分按不同
    维度拆分），这种回退算法可能少算——未拆分行会被当成完整的合计行，分组后取最大值
    也只相当于其中一组。需要真实的返回样例才能进一步改进。
    """
    totals: dict[str, float] = {}
    # 拆分维度组合（哪些维度取了非默认值）→ {(编码, 该组各维度的取值): 贸易额}
    groups: dict[tuple, dict[tuple, float]] = {}
    for r in records:
        value = float(r.get("primaryValue") or 0)
        customs = str(r.get("customsCode") or "C00")
        mot, partner2 = r.get("motCode"), r.get("partner2Code")
        if customs in ("C00", "0", "") and not mot and not partner2:
            totals[str(r.get("cmdCode"))] = value
            continue
        split = (customs not in ("C00", "0", ""), bool(mot), bool(partner2))
        key = (str(r.get("cmdCode")),) + tuple(
            v for v, is_split in zip((customs, mot, partner2), split) if is_split)
        groups.setdefault(split, {})[key] = value
    if totals:
        return sum(totals.values())
    return max((sum(group.values()) for group in groups.values()), default=0.0)


class ComtradeFetcher:
    """Comtrade API 客户端 — 按时期入库、限速、配额管理。"""

    BASE_URL_TEMPLATE = "https://comtradeapi.un.org/data/v1/get/C/{freq}/HS"
    RATE_LIMIT_SEC = 1.5
    MAX_RETRIES = 3
    DAILY_QUOTA_SOFT_LIMIT = 450
    DAILY_QUOTA_HARD_LIMIT = 500

    def __init__(self, api_key: str = ""):
        self.api_key = api_key or COMTRADE_KEY
        self._reset_daily_if_needed()

    @staticmethod
    def _hs_fallback_chain(hs_code: str) -> list[str]:
        """HS 编码父级回退链：6位 → 4位(heading) → 2位(chapter)。

        UN Comtrade API 接受少于6位的 cmdCode，返回该层级下所有子目聚合数据。
        当6位子目无数据时（小众产品或新编码），回退到父级可获取近似聚合数据。
        去重保序，仅保留长度合法（2/4/6）的编码。
        """
        if not hs_code:
            return []
        seen: set[str] = set()
        chain: list[str] = []
        for code in (hs_code, hs_code[:4], hs_code[:2]):
            if len(code) in (2, 4, 6) and code not in seen and code.isdigit():
                seen.add(code)
                chain.append(code)
        return chain

    @staticmethod
    def _api_url(freq: str) -> str:
        """根据频率返回正确的 API 端点（A=年度, M=月度）。"""
        return ComtradeFetcher.BASE_URL_TEMPLATE.format(freq=freq)

    @staticmethod
    def _annual_year_candidates(year: str = "") -> list[str]:
        """年度数据可用年份候选链（按优先级降序）。

        UN Comtrade 年度数据通常滞后 12-18 个月才完整发布，
        因此默认从 year-1 起向前回退最多 4 年，确保至少命中一个有数据的年份。
        """
        if year:
            base = int(year)
        else:
            base = datetime.now().year - 1
        return [str(base - i) for i in range(4)]

    @staticmethod
    def _latest_year_sum_from_quarterly(q_data: list, q_labels: list) -> tuple[float, str]:
        """从季度数据按年份分组加总，返回 (最新年份总额, 年份)。

        用于年度数据拉取不到时，从全球月度聚合的季度数据计算年度总额。
        标签格式：'2024Q1' 等。
        """
        if not q_data or not q_labels:
            return 0.0, ""
        year_sums: dict[str, float] = {}
        for val, lbl in zip(q_data, q_labels):
            yr_key = str(lbl).split("Q")[0]
            if yr_key.isdigit():
                year_sums[yr_key] = year_sums.get(yr_key, 0) + float(val or 0)
        if not year_sums:
            return 0.0, ""
        latest_yr = max(year_sums.keys())
        return round(year_sums[latest_yr], 2), latest_yr

    @staticmethod
    def _monthly_year_candidates() -> list[str]:
        """月度数据可用年份候选链。

        策略：取最近 2 个完整自然年（去年 + 前年）。
        当前年（今年）月度数据通常不完整，避免拉取以节省配额。
        若需拉当年数据，至少需要当年已过 6 个月，否则跳过。
        """
        now = datetime.now()
        last_complete = now.year - 1
        years = [str(last_complete), str(last_complete - 1)]
        # 当年已过 6 月才纳入（数据相对完整）
        if now.month >= 7:
            years.insert(0, str(now.year))
        return years

    # ══════════════════════════════════════════════════════════
    #  公开接口
    # ══════════════════════════════════════════════════════════

    def fetch_china_exports(self, hs_code: str) -> dict:
        """拉取中国全球出口月度数据（X flow），聚合成季度。

        GET .../C/A/HS?reporterCode=156&flowCode=X&partnerCode=0&cmdCode={hs_code}
        """
        return self._fetch_and_aggregate(
            reporter=156, flow="X", hs_code=hs_code,
            label=f"CN exports HS{hs_code}",
        )

    def fetch_country_imports(self, hs_code: str, country_code: str) -> dict:
        """拉取目标国从中国进口的月度数据（M flow, partner=156），聚合成季度。

        口径：目标国报告进口(reporter=target) + 从中国(partnerCode=156) + flow=M，
        与 fetch_bilateral_from_china 年度双边数据口径一致，保证季度曲线与
        双边年度总额可互相验证。

        GET .../C/M/HS?reporterCode={numeric}&flowCode=M&partnerCode=156&cmdCode={hs_code}
        """
        numeric = ALPHA2_TO_NUMERIC.get(country_code)
        if not numeric:
            return {
                "quarterly_data": [],
                "data_source": "unavailable",
                "error": f"Unknown country code: {country_code}",
            }
        return self._fetch_and_aggregate(
            reporter=numeric, flow="M", hs_code=hs_code,
            label=f"{country_code} imports from CN HS{hs_code}",
            partner=156,
            country_code=country_code,
        )

    def fetch_lifecycle_batch(self, hs_code: str,
                              country_codes: list[str]) -> dict:
        """批量拉取入口：中国出口 + N 国进口（逐国串行），按时期先读库、只补拉缺失时期。

        1. 检查配额
        2. 中国出口与各国进口的月度序列：已入库的年份直接读库，只向接口拉取
           尚未入库的年份，以及超过 7 天未核对的最近两个年份（见 tools/trade_store.py）
        3. 各国全球年度进口总额、全球季度序列同样按时期入库
        4. 清除 export_compute 内存缓存

        Returns: {
            "china_export": {quarterly_data, data_source, ...},
            "countries": {CC: {quarterly_data, data_source, ...}},
            "_stats": {source_type, cached/fetched/unavailable_count, quota_used,
                       request_failures（本次失败请求的个数）, ...}
        }
        有请求失败时不记录"无数据"标记（即使其余请求都成功且结果为空），留待下次补拉。
        """
        global _daily_call_count
        if not self.api_key:
            print("[COMTRADE] COMTRADE_API_KEY 未配置，跳过 API 拉取")
            return self._empty_batch_result(country_codes, hs_code)

        self._reset_daily_if_needed()

        # 1. 配额检查
        used = _daily_count()
        if used >= self.DAILY_QUOTA_SOFT_LIMIT:
            print(
                f"[COMTRADE] [WARN] 今日配额已接近上限 "
                f"({used}/{self.DAILY_QUOTA_HARD_LIMIT}），"
                f"停止本次拉取"
            )
            raise QuotaExhausted(
                f"Daily quota soft limit: {used}"
            )

        years = self._monthly_year_candidates()
        annual_years = self._annual_year_candidates()

        # 2. 规划：哪些时期需要向接口拉取（其余直接读库）
        planned = len(trade_store.monthly_plan(
            trade_store.KIND_CN_EXPORT, hs_code, "", years)[1])
        for cc in country_codes:
            for kind in (trade_store.KIND_CC_IMPORT, trade_store.KIND_GLOBAL_IMPORT):
                planned += len(trade_store.monthly_plan(kind, hs_code, cc, years)[1])
            planned += len(trade_store.annual_needed(
                trade_store.KIND_GLOBAL_ANNUAL, hs_code, cc, annual_years))

        # 3. 终端打印启动信息（始终打印）
        print(f"\n{'=' * 52}")
        print(f"  [COMTRADE] 数据来源: UN Comtrade API")
        print(f"  [COMTRADE] 产品 HS 编码: {hs_code}")
        if planned:
            print(f"  [COMTRADE] 需向接口拉取的时期: {planned} 个（其余已入库，直接读库）")
        else:
            print(f"  [COMTRADE] [DB] 全部时期已入库，无需 API 调用")
        print(f"  [COMTRADE] 今日已用: {_daily_count()} / "
              f"{self.DAILY_QUOTA_HARD_LIMIT}")
        print(f"{'=' * 52}")

        calls_before = _daily_count()
        total_calls = 0
        failures = 0

        # 4a. 中国出口（库内齐全时不调用接口）
        china_export: dict = {"quarterly_data": [], "data_source": "unavailable"}
        try:
            china_export = self.fetch_china_exports(hs_code)
            failures += china_export.get("request_failures", 0)
            print(f"  [COMTRADE] [OK] 中国出口 HS{hs_code} "
                  f"{'已入库' if china_export.get('from_store') else '拉取完成'}")
        except QuotaExhausted:
            raise
        except Exception as e:
            print(f"  [COMTRADE] [FAIL] 中国出口拉取失败: {e}")

        # 4b. 逐国串行拉取（Comtrade 并发请求会失败，串行为有意设计）
        all_countries: dict[str, dict] = {}
        for cc in country_codes:
            if _is_cancelled():
                raise ClientDisconnected("Client disconnected")
            print(f"  [COMTRADE] 读取 {cc} 进口 HS{hs_code} ... ", end="", flush=True)
            try:
                entry = self.fetch_country_imports(hs_code, cc)
            except QuotaExhausted:
                raise
            except Exception as e:
                print(f"\r  [COMTRADE] [FAIL] {cc} 进口拉取失败: {e}")
                entry = {"quarterly_data": [], "data_source": "unavailable",
                         "error": str(e)}
            failures += entry.get("request_failures", 0)

            # 5. 全球年度进口总额（partner=0 全球口径）与全球季度序列
            numeric = ALPHA2_TO_NUMERIC.get(cc)
            if numeric:
                for yr in trade_store.annual_needed(
                        trade_store.KIND_GLOBAL_ANNUAL, hs_code, cc, annual_years):
                    value = self._request_annual(numeric, 0, yr, hs_code)
                    if value is None:
                        failures += 1
                        continue
                    trade_store.put_period(
                        trade_store.KIND_GLOBAL_ANNUAL, hs_code, cc, yr,
                        {"value": value})
                    if value > 0:
                        break
                annual_value, annual_year = trade_store.annual_best(
                    trade_store.KIND_GLOBAL_ANNUAL, hs_code, cc, annual_years)
                if annual_value:
                    entry["annual_import_value"] = round(annual_value, 2)
                    entry["annual_import_year"] = annual_year
                try:
                    g = self._fetch_and_aggregate(
                        reporter=numeric, flow="M", hs_code=hs_code,
                        label=f"{cc} global quarterly for lifecycle HS{hs_code}",
                        partner=0, country_code=cc)
                except QuotaExhausted:
                    raise
                except Exception:
                    g = {}
                failures += g.get("request_failures", 0)
                g_q = g.get("quarterly_data", [])
                g_l = g.get("quarterly_labels", [])
                if g_q:
                    entry["global_quarterly_data"] = g_q
                    entry["global_quarterly_labels"] = g_l
                # 年度接口取不到时，用全球季度序列加总最新完整年作为年度总额
                if not annual_value and g_q:
                    yr_sum, latest_yr = self._latest_year_sum_from_quarterly(g_q, g_l)
                    if yr_sum > 0:
                        entry["annual_import_value"] = yr_sum
                        entry["annual_import_year"] = latest_yr
                # 到这里为止的请求（中国出口与该国的进口、年度、全球序列）全部成功且确无数据：
                # 24 小时内不再重复查询。有任何请求失败时不记录，留待下次补拉失败的时期
                if not failures and not entry.get("quarterly_data") and not g_q:
                    trade_store.record_no_data(hs_code, cc, "curves")

            all_countries[cc] = entry
            if entry.get("data_source") == "UNComtrade_API":
                qd = entry.get("quarterly_data", [])
                mc = entry.get("monthly_count", 0)
                tv = entry.get("total_value", 0)
                print(f"\r  [COMTRADE] [OK] {cc} 进口 HS{hs_code} "
                      f"({mc}月→{len(qd)}季度, 总额 ${tv:,.0f})")
            else:
                print(f"\r  [COMTRADE] [FAIL] {cc} 进口 HS{hs_code}")

        total_calls = max(0, _daily_count() - calls_before)

        # 6. 统计
        used = _daily_count()
        comtrade_ok = sum(
            1 for v in all_countries.values()
            if v.get("data_source") == "UNComtrade_API"
        )
        unavailable_count = len(all_countries) - comtrade_ok
        if china_export.get("data_source") == "UNComtrade_API":
            source_type = (
                "UNComtrade_API" if unavailable_count == 0
                else "mixed" if comtrade_ok > 0
                else "unavailable"
            )
        else:
            source_type = "mixed" if comtrade_ok > 0 else "unavailable"

        # 7. 终端汇总（强制刷新确保终端可见）
        print(flush=True)
        print(f"{'-' * 52}", flush=True)
        icons = []
        for cc in country_codes:
            d = all_countries.get(cc, {})
            icon = "[OK]" if d.get("data_source") == "UNComtrade_API" else "[FAIL]"
            icons.append(f"{cc}{icon}")
        print(f"  [COMTRADE] 目标国: {'  '.join(icons)}", flush=True)
        remaining = self.DAILY_QUOTA_HARD_LIMIT - used
        print(f"  [COMTRADE] 本次接口调用: {total_calls} 次  |  "
              f"今日已用: {used} / "
              f"{self.DAILY_QUOTA_HARD_LIMIT}  |  剩余: {remaining}",
              flush=True)
        print(f"  [COMTRADE] 有数据: {comtrade_ok} 国  |  "
              f"无数据: {unavailable_count} 国",
              flush=True)
        print(f"{'-' * 52}\n", flush=True)

        # 8. 清除内存缓存（market_profiles 叠加层需重新读取数据库）
        self._invalidate_compute_cache()

        return {
            "china_export": china_export,
            "countries": all_countries,
            "_stats": {
                "source_type": source_type,
                "comtrade_count": comtrade_ok,
                "unavailable_count": unavailable_count,
                "cached_count": 0,
                "fetched_count": comtrade_ok,
                "quota_used": used,
                "quota_limit": self.DAILY_QUOTA_HARD_LIMIT,
                "hs_code": hs_code,
                "total_calls": total_calls,
                "request_failures": failures,
            },
        }

    def fetch_bilateral_from_china(self, hs_code: str,
                                   country_codes: list[str],
                                   year: str = "") -> dict:
        """获取各目标国从中国进口的年度总额（双边数据），按年份入库。

        使用目标国报告进口 (flow=M, reporter=target, partner=156)
        获取镜像数据，比中国自报出口更完整可靠。
        已入库的年份直接读库；只拉取缺失年份和超过 7 天未核对的最近两个年份，
        按年份候选链顺序取第一个有数据的年份。

        Returns: {
            "VN": {"import_value_usd": 23980184, "year": "2023",
                   "data_source": "UNComtrade_API", "cached": False,
                   "request_failures": 0},
            ...
        }
        request_failures 是该国失败请求的个数；有请求失败且没有取到数据时，
        不记录"无数据"标记，留待下次补拉失败的年份。
        """
        # 动态年份：默认上一年，无数据时回退上上年
        if not year:
            year = str(datetime.now().year - 1)
        if not self.api_key:
            return {
                cc: {"import_value_usd": 0, "year": year,
                     "data_source": "unavailable", "cached": False}
                for cc in country_codes
            }

        self._reset_daily_if_needed()

        # 配额检查
        if _daily_count() >= self.DAILY_QUOTA_SOFT_LIMIT:
            print("[COMTRADE] 双边数据：配额接近上限，跳过 API")
            return {
                cc: {"import_value_usd": 0, "year": year,
                     "data_source": "unavailable", "cached": False}
                for cc in country_codes
            }

        result: dict[str, dict] = {}
        default_year = year
        # 年度数据回退链：默认年 → 向前回退 3 年（共 4 个候选）
        candidates = self._annual_year_candidates(default_year)

        for cc in country_codes:
            numeric = ALPHA2_TO_NUMERIC.get(cc)
            if not numeric:
                result[cc] = {
                    "import_value_usd": 0, "year": year,
                    "data_source": "unavailable", "cached": False,
                    "error": f"Unknown country code: {cc}",
                }
                continue

            failures = 0   # 该国失败请求的个数（请求失败返回 None）
            for yr in trade_store.annual_needed(
                    trade_store.KIND_BILATERAL, hs_code, cc, candidates):
                total = self._request_annual(numeric, 156, yr, hs_code)
                if total is None:
                    failures += 1
                    continue
                trade_store.put_period(
                    trade_store.KIND_BILATERAL, hs_code, cc, yr, {"value": total})
                if total > 0:
                    break

            value, year_hit = trade_store.annual_best(
                trade_store.KIND_BILATERAL, hs_code, cc, candidates)
            if value:
                result[cc] = {
                    "import_value_usd": round(value, 2),
                    "year": year_hit,
                    "data_source": "UNComtrade_API",
                    "cached": False,
                    "request_failures": failures,
                }
                continue
            if not failures:
                # 请求均成功但候选年份内确无数据：24 小时内不再重复查询
                trade_store.record_no_data(hs_code, cc, "bilateral")
            result[cc] = {
                "import_value_usd": 0, "year": default_year,
                "data_source": "unavailable", "cached": False,
                "request_failures": failures,
            }

        return result


    def _empty_batch_result(self, country_codes: list[str],
                            hs_code: str = "") -> dict:
        """无 API key 或完全失败时返回空结果。"""
        empty = {"quarterly_data": [], "data_source": "unavailable"}
        return {
            "china_export": dict(empty),
            "countries": {cc: dict(empty) for cc in country_codes},
            "_stats": {
                "source_type": "unavailable",
                "comtrade_count": 0,
                "unavailable_count": len(country_codes),
                "cached_count": 0,
                "fetched_count": 0,
                "quota_used": _daily_count(),
                "quota_limit": self.DAILY_QUOTA_HARD_LIMIT,
                "hs_code": hs_code,
                "total_calls": 0,
            },
        }

    def _request_year(self, reporter: int, flow: str, hs: str,
                      partner: int, year: str) -> dict | None:
        """请求某一年的 12 个月月度数据，返回 {YYYYMM: 数值}；请求失败返回 None。"""
        months_param = ",".join(f"{year}{m:02d}" for m in range(1, 13))
        for attempt in range(self.MAX_RETRIES):
            try:
                self._rate_limit()
                resp = requests.get(
                    self._api_url("M"),
                    headers={
                        "Ocp-Apim-Subscription-Key": self.api_key,
                    },
                    params={
                        "reporterCode": reporter,
                        "partnerCode": partner,
                        "period": months_param,
                        "flowCode": flow,
                        "cmdCode": hs,
                        "freq": "M",
                    },
                    timeout=45,
                )
                _increment_daily_count()

                if resp.status_code == 429:
                    wait = min(2 ** attempt * 2 + random.uniform(0, 1), 15)
                    print(f"    [429 retry {wait}s]", end=" ", flush=True)
                    time.sleep(wait)
                    continue

                if resp.status_code == 403:
                    body = resp.text[:200] if resp.text else ""
                    if ("quota" in body.lower() or "volume" in body.lower()):
                        raise QuotaExhausted(f"Quota exhausted: {body.strip()}")
                    print(f"    [HTTP 403] {body[:80]}")
                    return None

                if resp.status_code != 200:
                    print(f"    [HTTP {resp.status_code}]", end=" ", flush=True)
                    return None

                records = resp.json().get("data", [])
                by_month: dict[str, list] = {}
                for r in records:
                    period = str(r.get("period", ""))
                    if len(period) >= 6:
                        by_month.setdefault(period[:6], []).append(r)
                return {mk: _sum_records(rows) for mk, rows in by_month.items()}

            except QuotaExhausted:
                raise
            except Exception as e:
                print(f"    [err: {e}]", end=" ", flush=True)
                if attempt < self.MAX_RETRIES - 1:
                    time.sleep(1)
        return None

    def _request_annual(self, reporter: int, partner: int, year: str,
                        hs_code: str) -> float | None:
        """请求某一年的年度总额（freq=A）；请求失败返回 None，无数据返回 0。"""
        for attempt in range(self.MAX_RETRIES):
            try:
                self._rate_limit()
                resp = requests.get(
                    self._api_url("A"),
                    headers={
                        "Ocp-Apim-Subscription-Key": self.api_key,
                    },
                    params={
                        "reporterCode": reporter,
                        "partnerCode": partner,
                        "period": year,
                        "flowCode": "M",
                        "cmdCode": hs_code,
                        "freq": "A",
                    },
                    timeout=45,
                )
                _increment_daily_count()

                if resp.status_code == 429:
                    wait = min(2 ** attempt * 2 + random.uniform(0, 1), 15)
                    time.sleep(wait)
                    continue

                if resp.status_code == 403:
                    body = resp.text[:200] if resp.text else ""
                    if ("quota" in body.lower() or "volume" in body.lower()):
                        raise QuotaExhausted(f"Quota exhausted: {body.strip()}")
                    return None

                if resp.status_code != 200:
                    return None

                records = resp.json().get("data", [])
                return round(_sum_records(records), 2)

            except QuotaExhausted:
                raise
            except Exception:
                if attempt < self.MAX_RETRIES - 1:
                    time.sleep(1)
        return None

    # ══════════════════════════════════════════════════════════
    #  内部：按时期入库的月度拉取 + 聚合
    # ══════════════════════════════════════════════════════════

    def _fetch_and_aggregate(self, reporter: int, flow: str,
                             hs_code: str, label: str,
                             partner: int = 0,
                             country_code: str = "") -> dict:
        """读取（必要时拉取）月度数据并聚合为季度，结果按年份长期保存在贸易数据库。

        partner: 0=全球；156=从中国进口（用于目标国进口曲线）。
        country_code: 目标国 alpha-2 代码，用于确定数据库里的存储键。
        已入库的年份直接读库；只拉取缺失的年份和超过 7 天未核对的最近两个年份。
        HS 编码父级回退：6位子目无数据时自动回退到 4位(heading)/2位(chapter)，
        返回结果中标注实际使用的 HS 编码（used_hs_code），便于上层追溯。
        """
        if reporter == 156 and partner == 0:
            kind, country = trade_store.KIND_CN_EXPORT, ""
        elif partner == 0:
            kind, country = trade_store.KIND_GLOBAL_IMPORT, country_code
        else:
            kind, country = trade_store.KIND_CC_IMPORT, country_code
        year_candidates = self._monthly_year_candidates()
        attempted: set[tuple[str, str]] = set()
        failures = 0
        api_calls = 0
        while True:
            _, needed = trade_store.monthly_plan(kind, hs_code, country, year_candidates)
            todo = [item for item in needed if item not in attempted]
            if not todo:
                break
            for hs, year in todo:
                if _is_cancelled():
                    raise ClientDisconnected("Client disconnected")
                attempted.add((hs, year))
                api_calls += 1
                months = self._request_year(reporter, flow, hs, partner, year)
                if months is None:
                    failures += 1
                    continue
                trade_store.put_period(kind, hs, country, year, {"months": months})

        all_monthly, used_hs_code = trade_store.monthly_read(
            kind, hs_code, country, year_candidates)
        if len(all_monthly) < 4:
            return {
                "quarterly_data": [],
                "quarterly_labels": [],
                "data_source": "unavailable",
                "used_hs_code": used_hs_code,
                "fetched_at": datetime.now(timezone.utc).isoformat(),
                "note": f"仅 {len(all_monthly)} 个月有效数据，不足以聚合季度",
                "request_failures": failures,
                "api_calls": api_calls,
                "from_store": api_calls == 0,
            }

        quarterly, quarterly_labels = self._aggregate_monthly(all_monthly)
        return {
            "quarterly_data": quarterly,
            "quarterly_labels": quarterly_labels,
            "monthly_count": len(all_monthly),
            "total_value": round(sum(quarterly), 2) if quarterly else 0,
            "data_source": "UNComtrade_API",
            "used_hs_code": used_hs_code,
            "fetched_at": trade_store.latest_checked_at(kind, hs_code, country, year_candidates),
            "request_failures": failures,
            "api_calls": api_calls,
            "from_store": api_calls == 0,
        }

    @staticmethod
    def _aggregate_monthly(monthly: dict[str, float]) -> tuple[list[float], list[str]]:
        """月度数据 → 季度数据（同一自然年连续三个月求和）+ 季度标签（如 2024Q1）。"""
        return trade_store.aggregate_monthly(monthly)

    @staticmethod
    def _invalidate_compute_cache():
        """清除 export_compute._loaded 中的 market_profiles 缓存。"""
        try:
            from . import export_compute
            export_compute._loaded.pop("market_profiles", None)
        except Exception:
            pass


    # ══════════════════════════════════════════════════════════
    #  内部：限速 & 配额管理
    # ══════════════════════════════════════════════════════════

    def _rate_limit(self):
        """全局速率限制：确保两次 API 调用间隔 >= 1 秒。"""
        global _rate_lock, _last_call_time
        with _rate_lock:
            now = time.time()
            elapsed = now - _last_call_time
            if elapsed < self.RATE_LIMIT_SEC:
                time.sleep((self.RATE_LIMIT_SEC - elapsed) * random.uniform(0.75, 1.25))
            _last_call_time = time.time()

    def _reset_daily_if_needed(self):
        """跨天自动重置每日调用计数（与磁盘状态对齐，重启不丢当日计数）。"""
        with _quota_lock:
            _ensure_daily_date()


# ── 模块级单例 ──
_fetcher: ComtradeFetcher | None = None


def get_fetcher() -> ComtradeFetcher:
    """获取 ComtradeFetcher 单例（复用实例，保持配额计数连续）。"""
    global _fetcher
    if _fetcher is None:
        _fetcher = ComtradeFetcher()
    return _fetcher
