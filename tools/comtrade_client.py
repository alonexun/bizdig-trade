"""
Comtrade API 客户端
==================
按需拉取 UN Comtrade 真实贸易数据，为市场生命周期分析提供双曲线数据源。

功能：
  - 拉取中国全球出口月度数据 (flowCode=X, reporter=156)
  - 拉取目标国全球进口月度数据 (flowCode=M, reporter=target)
  - 拉取目标国年度进口总额 (freq=A, 场景客户用)
  - 月度→季度聚合 / 年度汇总
  - 30天文件缓存 (data/cache/comtrade_cache.json，与静态基线数据隔离)
  - 全局速率限制 (1 req/sec)
  - 配额感知 (每日上限检测)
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

# ── 常量和路径 ──
BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data" / "export"
PROFILES_PATH = DATA_DIR / "market_profiles.json"
# 运行时缓存目录：Comtrade 拉取缓存与配额计数只写这里，与 data/export/ 的
# 静态基线数据物理隔离（gitignore 掉，绝不进仓库快照）。可用环境变量
# BIZDIG_CACHE_DIR 重定向（测试隔离 / 多实例分盘）。
CACHE_DIR = Path(os.environ.get(
    "BIZDIG_CACHE_DIR", str(BASE_DIR / "data" / "cache")))
CACHE_PATH = CACHE_DIR / "comtrade_cache.json"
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


def _load_quota_state() -> tuple[str, int]:
    """从磁盘读取当日配额计数（服务重启后不归零，防止超限）。"""
    try:
        with open(QUOTA_STATE_PATH, "r", encoding="utf-8") as f:
            state = json.load(f)
        return str(state.get("date", "")), max(0, int(state.get("count", 0)))
    except (FileNotFoundError, json.JSONDecodeError, ValueError, OSError):
        return "", 0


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


class ComtradeFetcher:
    """Comtrade API 客户端 — 按需拉取、缓存、限速、配额管理。"""

    BASE_URL_TEMPLATE = "https://comtradeapi.un.org/data/v1/get/C/{freq}/HS"
    RATE_LIMIT_SEC = 1.5
    MAX_RETRIES = 3
    CACHE_TTL_HOURS = 720       # 30 天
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
        )

    def fetch_lifecycle_batch(self, hs_code: str,
                              country_codes: list[str]) -> dict:
        """批量拉取入口：中国出口（1次）+ N 国进口（并行最多3并发）。

        1. 检查配额
        2. 分离缓存命中/未命中
        3. 拉取中国出口数据（所有国家共享）
        4. 并行拉取未命中缓存的各国进口数据
        5. 写入 market_profiles.json 缓存
        6. 终端打印配额消耗汇总
        7. 清除 export_compute 内存缓存

        Returns: {
            "china_export": {quarterly_data, data_source, ...},
            "countries": {CC: {quarterly_data, data_source, ...}},
            "_stats": {source_type, cached/fetched/unavailable_count, quota_used, ...}
        }
        """
        global _daily_call_count
        if not self.api_key:
            print("[COMRADE] COMTRADE_API_KEY 未配置，跳过 API 拉取")
            return self._empty_batch_result(country_codes, hs_code)

        self._reset_daily_if_needed()

        # 1. 配额检查
        if _daily_call_count >= self.DAILY_QUOTA_SOFT_LIMIT:
            print(
                f"[COMRADE] [WARN] 今日配额已接近上限 "
                f"({_daily_call_count}/{self.DAILY_QUOTA_HARD_LIMIT})，"
                f"停止本次拉取"
            )
            raise QuotaExhausted(
                f"Daily quota soft limit: {_daily_call_count}"
            )

        # 2. 分离缓存命中/未命中
        cached_countries: dict[str, dict] = {}
        fetch_countries: list[str] = []
        for cc in country_codes:
            c = self._check_cache(hs_code, cc)
            if c:
                cached_countries[cc] = c
            else:
                fetch_countries.append(cc)

        china_cached = self._check_cache(hs_code, None)
        est_calls = (0 if china_cached else 1) + len(fetch_countries)

        # 3. 终端打印启动信息（始终打印）
        print(f"\n{'=' * 52}")
        print(f"  [COMRADE] 数据来源: UN Comtrade API")
        print(f"  [COMRADE] 产品 HS 编码: {hs_code}")
        if fetch_countries or not china_cached:
            print(f"  [COMRADE] 预计调用: {est_calls} 次 "
                  f"(中国出口 {0 if china_cached else 1} "
                  f"+ 目标国进口 {len(fetch_countries)})")
            print(f"  [COMRADE] 缓存命中: {len(cached_countries)} 国, "
                  f"需拉取: {len(fetch_countries)} 国")
        else:
            print(f"  [COMRADE] [CACHE] 全部命中 ({len(cached_countries)} 国)，无需 API 调用")
        print(f"  [COMRADE] 今日已用: {_daily_call_count} / "
              f"{self.DAILY_QUOTA_HARD_LIMIT}")
        print(f"{'=' * 52}")

        # 4. 拉取数据
        fetched_imports: dict[str, dict] = {}
        china_export: dict = china_cached or {
            "quarterly_data": [],
            "data_source": "unavailable",
        }
        total_calls = 0

        # 4a. 中国出口
        if not china_cached:
            try:
                china_export = self.fetch_china_exports(hs_code)
                total_calls += 1
                self._save_china_export_cache(hs_code, china_export)
                print(f"  [COMRADE] [OK] 中国出口 HS{hs_code} 拉取完成")
            except QuotaExhausted:
                raise
            except Exception as e:
                print(f"  [COMRADE] [FAIL] 中国出口拉取失败: {e}")

        # 4b. 并行拉取各国进口
        if fetch_countries:
            import concurrent.futures

            def _fetch_one(cc: str) -> tuple[str, dict]:
                if _is_cancelled():
                    raise ClientDisconnected("Client disconnected")
                try:
                    return cc, self.fetch_country_imports(hs_code, cc)
                except QuotaExhausted:
                    raise
                except Exception as e:
                    print(f"  [COMRADE] [FAIL] {cc} 进口拉取失败: {e}")
                    return cc, {
                        "quarterly_data": [],
                        "data_source": "unavailable",
                        "error": str(e),
                    }

            max_workers = min(1, len(fetch_countries))
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=max_workers
            ) as pool:
                futs = {}
                for c in fetch_countries:
                    print(f"  [COMRADE] 正在拉取: {c} 进口 HS{hs_code} ... ",
                          end="", flush=True)
                    futs[pool.submit(_fetch_one, c)] = c
                for future in concurrent.futures.as_completed(futs):
                    try:
                        cc, result = future.result(timeout=45)
                        fetched_imports[cc] = result
                        if result.get("data_source") == "UNComtrade_API":
                            total_calls += 1
                            qd = result.get("quarterly_data", [])
                            mc = result.get("monthly_count", 0)
                            tv = result.get("total_value", 0)
                            print(f"\r  [COMRADE] [OK] {cc} 进口 HS{hs_code} "
                                  f"({mc}月→{len(qd)}季度, 总额 ${tv:,.0f})")
                        self._save_country_import_cache(
                            hs_code, cc, result,
                        )
                    except QuotaExhausted:
                        for f in futs:
                            f.cancel()
                        raise
                    except Exception as e:
                        print(f"  [COMRADE] [FAIL] {futs[future]} 异常: {e}")

        # 5. 合并结果
        all_countries: dict[str, dict] = {}
        all_countries.update(cached_countries)
        all_countries.update(fetched_imports)

        # 5b. 全球年度进口总额（市场年度概览用，partner=0 全球口径）
        # 无论月度是否成功都拉取：月度曲线为"从中国进口"(partner=156)口径，
        # 而市场概览需要"全球总进口"(partner=0)口径，二者不同，必须单独拉取。
        # 使用动态年份候选链，避免硬编码年份过期。
        annual_year_chain = self._annual_year_candidates()
        for cc in country_codes:
            if _is_cancelled():
                raise ClientDisconnected("Client disconnected")
            entry = all_countries.get(cc, {})
            # 已有年度总额则跳过（避免重复拉取）
            if entry.get("annual_import_value", 0) > 0:
                continue
            numeric = ALPHA2_TO_NUMERIC.get(cc, 0)
            annual_hit = False
            # 优先：全球年度数据 (partner=0, freq=A)
            for yr in annual_year_chain:
                try:
                    self._rate_limit()
                    resp = requests.get(
                        self._api_url("A"),
                        headers={
                            "Ocp-Apim-Subscription-Key": self.api_key,
                        },
                        params={
                            "reporterCode": numeric,
                            "partnerCode": 0,
                            "period": yr,
                            "flowCode": "M",
                            "cmdCode": hs_code,
                            "freq": "A",
                        },
                        timeout=45,
                    )
                    _increment_daily_count()
                    if resp.status_code == 200:
                        records = resp.json().get("data", [])
                        # 4位编码时 Comtrade 返回多条子目/分项记录，需全部加总得总额
                        # （按 partner/flow 去重会折叠子目导致严重低估，见 8504 案例）
                        annual_total = sum(float(r.get("primaryValue") or 0) for r in records)
                        if annual_total > 0:
                            entry["annual_import_value"] = round(annual_total, 2)
                            entry["annual_import_year"] = yr
                            annual_hit = True
                            break  # 命中即停止年份回退
                except Exception:
                    pass  # 兜底失败不影响主流程
            # Fallback：年度数据全部拉取不到时，拉全球月度(partner=0)加总最新完整年
            # 注意：此处 partner=0 为全球口径，与季度曲线(从中国 partner=156)不同
            if not annual_hit and numeric:
                try:
                    monthly_result = self._fetch_and_aggregate(
                        reporter=numeric, flow="M", hs_code=hs_code,
                        label=f"{cc} global monthly fallback HS{hs_code}",
                        partner=0,
                    )
                    q_data = monthly_result.get("quarterly_data", [])
                    q_labels = monthly_result.get("quarterly_labels", [])
                    yr_sum, latest_yr = self._latest_year_sum_from_quarterly(q_data, q_labels)
                    if yr_sum > 0:
                        entry["annual_import_value"] = yr_sum
                        entry["annual_import_year"] = latest_yr
                    # 复用已拉取的月度聚合季度序列，作为全球总进口季度时间序列
                    # （用于生命周期"全球进口增长率"计算，0 次额外 API 调用）
                    if q_data:
                        entry["global_quarterly_data"] = q_data
                        entry["global_quarterly_labels"] = q_labels
                except Exception:
                    pass  # fallback 失败不影响主流程
            # 年度命中时额外拉取全球总进口月度序列以获取季度时间序列
            # （年度 freq=A 不含季度数据，需补充拉取月度 partner=0 聚合为季度）
            if annual_hit and numeric and not entry.get("global_quarterly_data"):
                try:
                    g_monthly = self._fetch_and_aggregate(
                        reporter=numeric, flow="M", hs_code=hs_code,
                        label=f"{cc} global quarterly for lifecycle HS{hs_code}",
                        partner=0,
                    )
                    g_q_data = g_monthly.get("quarterly_data", [])
                    g_q_labels = g_monthly.get("quarterly_labels", [])
                    if g_q_data:
                        entry["global_quarterly_data"] = g_q_data
                        entry["global_quarterly_labels"] = g_q_labels
                except Exception:
                    pass  # 季度序列拉取失败不影响年度总额
            # 全球季度序列新增后回写缓存（首次保存仅有双边数据）
            if entry.get("global_quarterly_data") and entry.get("quarterly_data"):
                try:
                    self._save_country_import_cache(hs_code, cc, entry)
                except Exception:
                    pass

        # 6. 统计
        comtrade_ok = sum(
            1 for v in all_countries.values()
            if v.get("data_source") == "UNComtrade_API"
        )
        unavailable_count = sum(
            1 for v in all_countries.values()
            if v.get("data_source") != "UNComtrade_API"
        )

        if china_export.get("data_source") == "UNComtrade_API":
            source_type = (
                "UNComtrade_API" if unavailable_count == 0
                else "mixed" if comtrade_ok > 0
                else "unavailable"
            )
        else:
            source_type = (
                "mixed" if comtrade_ok > 0 else "unavailable"
            )

        # 7. 终端汇总（强制刷新确保终端可见）
        print(flush=True)
        print(f"{'-' * 52}", flush=True)
        icons = []
        for cc in country_codes:
            d = all_countries.get(cc, {})
            icon = "[OK]" if d.get("data_source") == "UNComtrade_API" else "[FAIL]"
            icons.append(f"{cc}{icon}")
        print(f"  [COMRADE] 目标国: {'  '.join(icons)}", flush=True)
        remaining = self.DAILY_QUOTA_HARD_LIMIT - _daily_call_count
        print(f"  [COMRADE] 本次调用: {total_calls} 次  |  "
              f"今日已用: {_daily_call_count} / "
              f"{self.DAILY_QUOTA_HARD_LIMIT}  |  剩余: {remaining}",
              flush=True)
        print(f"  [COMRADE] 真实数据: {comtrade_ok} 国  |  "
              f"缓存命中: {len(cached_countries)} 国  |  "
              f"无数据: {unavailable_count} 国",
              flush=True)
        print(f"{'-' * 52}\n", flush=True)

        # 8. 清除内存缓存
        self._invalidate_compute_cache()

        return {
            "china_export": china_export,
            "countries": all_countries,
            "_stats": {
                "source_type": source_type,
                "comtrade_count": comtrade_ok,
                "unavailable_count": unavailable_count,
                "cached_count": len(cached_countries),
                "fetched_count": len(fetched_imports),
                "quota_used": _daily_call_count,
                "quota_limit": self.DAILY_QUOTA_HARD_LIMIT,
                "hs_code": hs_code,
                "total_calls": total_calls,
            },
        }

    def fetch_bilateral_from_china(self, hs_code: str,
                                   country_codes: list[str],
                                   year: str = "") -> dict:
        # 动态年份：默认上一年，无数据时回退上上年
        if not year:
            year = str(datetime.now().year - 1)
        """获取各目标国从中国进口的年度总额（双边数据）。

        使用目标国报告进口 (flow=M, reporter=target, partner=156)
        获取镜像数据，比中国自报出口更完整可靠。

        Returns: {
            "VN": {"import_value_usd": 23980184, "year": "2023",
                   "data_source": "UNComtrade_API", "cached": false},
            ...
        }
        """
        global _daily_call_count
        if not self.api_key:
            return {
                cc: {"import_value_usd": 0, "year": year,
                     "data_source": "unavailable", "cached": False}
                for cc in country_codes
            }

        self._reset_daily_if_needed()

        # 配额检查
        if _daily_call_count >= self.DAILY_QUOTA_SOFT_LIMIT:
            print("[COMRADE] 双边数据：配额接近上限，跳过 API")
            return {
                cc: {"import_value_usd": 0, "year": year,
                     "data_source": "unavailable", "cached": False}
                for cc in country_codes
            }

        result: dict[str, dict] = {}
        default_year = year
        # 年度数据回退链：默认年 → 向前回退 3 年（共 4 个候选）
        # UN Comtrade 年度数据滞后 12-18 个月，避免单一年份无数据即降级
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

            # 按候选年份链依次尝试，取第一个有数据的年份
            found = False
            for yr in candidates:
                ok = False
                for attempt in range(self.MAX_RETRIES):
                    try:
                        self._rate_limit()
                        resp = requests.get(
                            self._api_url("A"),
                            headers={
                                "Ocp-Apim-Subscription-Key": self.api_key,
                            },
                            params={
                                "reporterCode": numeric,
                                "partnerCode": 156,
                                "period": yr,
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

                        if resp.status_code != 200:
                            break

                        ok = True
                        records = resp.json().get("data", [])
                        # 4位编码时 Comtrade 返回多条子目/分项记录（按 motCode/2ndPartner 拆分），
                        # 这些是部分值需全部加总得总额；6位编码通常单条记录。
                        # 直接 sum 全部行（去重会折叠子目导致严重低估，见 8504 案例）
                        total = sum(float(r.get("primaryValue") or 0) for r in records)
                        if total > 0:
                            result[cc] = {
                                "import_value_usd": round(total, 2),
                                "year": yr,
                                "data_source": "UNComtrade_API",
                                "cached": False,
                            }
                            found = True
                        break
                    except QuotaExhausted:
                        raise
                    except Exception:
                        if attempt < self.MAX_RETRIES - 1:
                            time.sleep(1)

                if found:
                    break

            if not found:
                result[cc] = {
                    "import_value_usd": 0, "year": default_year,
                    "data_source": "unavailable", "cached": False,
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
                "quota_used": _daily_call_count,
                "quota_limit": self.DAILY_QUOTA_HARD_LIMIT,
                "hs_code": hs_code,
                "total_calls": 0,
            },
        }

    def fetch_annual_imports(self, hs_code: str,
                             country_codes: list[str],
                             year: str = "2024") -> dict:
        """按国家拉取某 HS 产品的年度进口总额（缓存优先，缺失才调 API）。

        缓存策略：
          1. 检查 market_profiles.json → _annual_imports.{hs_code}.{cc}
          2. fetched_at 在 30 天内 → 命中缓存，跳过 API
          3. 缓存未命中 → 调用 Comtrade API（freq=A, flowCode=M）
          4. 成功后写入 _annual_imports.{hs_code}.{cc}（附 fetched_at）

        Returns: {
          "US": {"import_value_usd": 123456789, "year": "2024",
                 "data_source": "UNComtrade_API", "cached": false},
          ...
        }
        单国失败时降级为 {import_value_usd: 0, data_source: "unavailable"}。
        """
        if not self.api_key:
            print("[COMRADE] API_KEY 未配置，年度进口数据不可用")
            return {
                cc: {
                    "import_value_usd": 0,
                    "year": year,
                    "data_source": "unavailable",
                    "cached": False,
                }
                for cc in country_codes
            }

        self._reset_daily_if_needed()

        # 1. 配额检查
        if _daily_call_count >= self.DAILY_QUOTA_SOFT_LIMIT:
            print(
                f"[COMRADE] [WARN] 年度进口拉取：今日配额已接近上限，"
                f"跳过 API，使用缓存降级数据"
            )
            return self._fallback_annual_from_cache(hs_code, country_codes, year)

        # 2. 读缓存，分离命中/未命中
        cached: dict[str, dict] = {}
        fetch_list: list[str] = []
        for cc in country_codes:
            entry = self._check_annual_cache(hs_code, cc)
            if entry:
                cached[cc] = {**entry, "cached": True, "year": year}
            else:
                fetch_list.append(cc)

        # 3. 逐个拉取未缓存的（年度数据各不共享，1req/s 限速）
        fetched: dict[str, dict] = {}
        for cc in fetch_list:
            result = self._fetch_one_annual(hs_code, cc, year)
            fetched[cc] = result
            if result.get("data_source") == "UNComtrade_API":
                self._save_annual_cache(hs_code, cc, result)

        # 4. 合并
        all_result: dict[str, dict] = {}
        all_result.update(cached)
        all_result.update(fetched)

        return all_result

    # ══════════════════════════════════════════════════════════
    #  内部：年度进口缓存
    # ══════════════════════════════════════════════════════════

    def _check_annual_cache(self, hs_code: str,
                            country_code: str) -> dict | None:
        """检查 _annual_imports 缓存是否有效（< 30 天）。

        注意：实时拉取为有意设计 — 始终调用 Comtrade API 以保证数据时效性，
        缓存仅作为断网降级 fallback（当前禁用读取）。
        """
        return None  # 有意禁用缓存读取 — 始终实时拉取 Comtrade API
        try:
            with open(PROFILES_PATH, "r", encoding="utf-8") as f:
                profiles = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            return None

        annual = profiles.get("_annual_imports", {})
        if not isinstance(annual, dict):
            return None
        hs_entry = annual.get(hs_code, {})
        if not isinstance(hs_entry, dict):
            return None
        country_entry = hs_entry.get(country_code, {})
        if (not country_entry.get("import_value_usd")
                or country_entry.get("data_source") != "UNComtrade_API"):
            return None

        fetched_at = country_entry.get("fetched_at", "")
        if fetched_at:
            try:
                fetched_dt = datetime.fromisoformat(fetched_at)
                age_hours = (datetime.now(timezone.utc)
                             - fetched_dt).total_seconds() / 3600
                if age_hours > self.CACHE_TTL_HOURS:
                    return None
            except (ValueError, TypeError):
                pass

        return {
            "import_value_usd": country_entry.get("import_value_usd", 0),
            "data_source": "UNComtrade_API",
            "fetched_at": fetched_at,
        }

    def _save_annual_cache(self, hs_code: str, country_code: str,
                           data: dict):
        """保存年度进口数据到 _annual_imports。"""
        def updater(profiles: dict):
            annual = profiles.setdefault("_annual_imports", {})
            hs_entry = annual.setdefault(hs_code, {})
            hs_entry[country_code] = {
                "import_value_usd": data.get("import_value_usd", 0),
                "year": data.get("year", "2024"),
                "data_source": data.get("data_source",
                                        "UNComtrade_API"),
                "fetched_at": data.get(
                    "fetched_at",
                    datetime.now(timezone.utc).isoformat(),
                ),
            }
        self._update_profiles(updater)
        self._invalidate_compute_cache()

    def _fallback_annual_from_cache(self, hs_code: str,
                                    country_codes: list[str],
                                    year: str) -> dict:
        """配额耗尽时，仅从缓存读取（不调 API）。"""
        result: dict[str, dict] = {}
        for cc in country_codes:
            entry = self._check_annual_cache(hs_code, cc)
            if entry:
                result[cc] = {**entry, "cached": True, "year": year}
            else:
                result[cc] = {
                    "import_value_usd": 0,
                    "year": year,
                    "data_source": "unavailable",
                    "cached": False,
                }
        return result

    def _fetch_one_annual(self, hs_code: str, country_code: str,
                          year: str) -> dict:
        """拉取单个国家对某 HS 产品的年度进口总额。

        若指定 year 无数据（total=0），自动按年份候选链向前回退，
        避免 UN Comtrade 数据滞后导致单年无数据即降级。
        """
        global _daily_call_count
        numeric = ALPHA2_TO_NUMERIC.get(country_code)
        if not numeric:
            return {
                "import_value_usd": 0,
                "year": year,
                "data_source": "unavailable",
                "error": f"Unknown country code: {country_code}",
            }

        # 年份候选链：从请求年向前回退，避免数据滞后导致降级
        # HS 编码父级回退链：6位 → 4位 → 2位
        year_chain = self._annual_year_candidates(year)
        hs_chain = self._hs_fallback_chain(hs_code)
        used_hs = hs_code
        for hs in hs_chain:
            used_hs = hs
            for yr in year_chain:
                for attempt in range(self.MAX_RETRIES):
                    try:
                        self._rate_limit()
                        resp = requests.get(
                            self._api_url("A"),
                            headers={
                                "Ocp-Apim-Subscription-Key": self.api_key,
                            },
                            params={
                                "reporterCode": numeric,
                                "partnerCode": 0,
                                "period": yr,
                                "flowCode": "M",
                                "cmdCode": hs,
                                "freq": "A",
                            },
                            timeout=45,
                        )
                        _increment_daily_count()

                        if resp.status_code == 429:
                            wait = 3 * (attempt + 1)
                            time.sleep(wait)
                            continue

                        if resp.status_code == 403:
                            body = resp.text[:200] if resp.text else ""
                            if ("quota" in body.lower()
                                    or "volume" in body.lower()):
                                raise QuotaExhausted(
                                    f"Quota exhausted: {body.strip()}"
                                )
                            break

                        if resp.status_code != 200:
                            break

                        records = resp.json().get("data", [])
                        # 4位编码时 Comtrade 返回多条子目/分项记录，需全部加总得总额
                        # （按 partner/flow 去重会折叠子目导致严重低估，见 8504 案例）
                        total = sum(float(r.get("primaryValue") or 0) for r in records)
                        # 命中有数据即返回；否则继续尝试下一个候选年份
                        if total > 0:
                            return {
                                "import_value_usd": round(total, 2),
                                "year": yr,
                                "data_source": "UNComtrade_API",
                                "used_hs_code": used_hs,
                                "fetched_at": datetime.now(
                                    timezone.utc
                                ).isoformat(),
                            }
                        break  # 当前年份 HTTP 200 但无数据，跳出重试，换下一年份

                    except QuotaExhausted:
                        raise
                    except Exception:
                        if attempt < self.MAX_RETRIES - 1:
                            time.sleep(1)
            # 当前 HS 编码所有年份均无数据 → 尝试父级 HS 编码

        return {
            "import_value_usd": 0,
            "year": year,
            "data_source": "unavailable",
            "used_hs_code": used_hs,
        }

    # ══════════════════════════════════════════════════════════
    #  内部：API 调用 + 聚合
    # ══════════════════════════════════════════════════════════

    def _fetch_and_aggregate(self, reporter: int, flow: str,
                             hs_code: str, label: str,
                             partner: int = 0) -> dict:
        """调用 Comtrade API 拉取月度数据并聚合为季度。

        partner: 0=全球（默认，用于中国全球出口）；156=从中国进口（用于目标国进口曲线）。
        HS 编码父级回退：6位子目无数据时自动回退到 4位(heading)/2位(chapter)，
        返回结果中标注实际使用的 HS 编码（used_hs_code），便于上层追溯。
        """
        global _daily_call_count
        # HS 编码父级回退链：6位 → 4位 → 2位
        hs_chain = self._hs_fallback_chain(hs_code)
        used_hs_code = hs_code
        last_note = ""

        for hs in hs_chain:
            all_monthly: dict[str, float] = {}
            used_hs_code = hs

            # 按完整性优先的年份候选链：去年、前年（+当年若已过7月）
            year_candidates = self._monthly_year_candidates()
            for year in year_candidates:
                if _is_cancelled():
                    raise ClientDisconnected("Client disconnected")
                months = ",".join(f"{year}{m:02d}" for m in range(1, 13))
                ok = False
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
                                "period": months,
                                "flowCode": flow,
                                "cmdCode": hs,
                                "freq": "M",
                            },
                            timeout=45,
                        )
                        _increment_daily_count()

                        if resp.status_code == 429:
                            wait = min(2 ** attempt * 2 + random.uniform(0, 1), 15)
                            print(f"    [429 retry {wait}s]", end=" ",
                                  flush=True)
                            time.sleep(wait)
                            continue

                        if resp.status_code == 403:
                            body = resp.text[:200] if resp.text else ""
                            if ("quota" in body.lower()
                                    or "volume" in body.lower()):
                                raise QuotaExhausted(
                                    f"Quota exhausted: {body.strip()}"
                                )
                            print(f"    [HTTP 403] {body[:80]}")
                            break

                        if resp.status_code != 200:
                            print(f"    [HTTP {resp.status_code}]",
                                  end=" ", flush=True)
                            break

                        ok = True
                        records = resp.json().get("data", [])
                        # 4位编码时 Comtrade 返回多条子目/分项记录，需全部加总得月度总额
                        # （按 period/partner/flow 去重会折叠子目导致严重低估，见 8504 案例：
                        #   修复前季度总和 $21M vs 年度 $94亿，相差约 280 倍）
                        for r in records:
                            period = str(r.get("period", ""))
                            if len(period) >= 6:
                                mk = period[:6]
                                all_monthly[mk] = (
                                    all_monthly.get(mk, 0)
                                    + float(r.get("primaryValue") or 0)
                                )
                        break

                    except QuotaExhausted:
                        raise
                    except Exception as e:
                        print(f"    [err: {e}]", end=" ", flush=True)
                        if attempt < self.MAX_RETRIES - 1:
                            time.sleep(1)

                if not ok:
                    break
                time.sleep(0.3)

            # 6位子目数据足够 → 直接返回；否则尝试父级 HS 编码回退
            if len(all_monthly) >= 4:
                break
            last_note = (
                f"HS{hs} 仅 {len(all_monthly)} 个月有效数据，"
                f"尝试父级编码"
            )

        if len(all_monthly) < 4:
            return {
                "quarterly_data": [],
                "quarterly_labels": [],
                "data_source": "unavailable",
                "used_hs_code": used_hs_code,
                "fetched_at": datetime.now(timezone.utc).isoformat(),
                "note": last_note or (
                    f"仅 {len(all_monthly)} 个月有效数据，不足以聚合季度"
                ),
            }

        quarterly, quarterly_labels = self._aggregate_monthly(all_monthly)
        return {
            "quarterly_data": quarterly,
            "quarterly_labels": quarterly_labels,
            "monthly_count": len(all_monthly),
            "total_value": round(sum(quarterly), 2) if quarterly else 0,
            "data_source": "UNComtrade_API",
            "used_hs_code": used_hs_code,
            "fetched_at": datetime.now(timezone.utc).isoformat(),
        }

    @staticmethod
    def _aggregate_monthly(monthly: dict[str, float]) -> tuple[list[float], list[str]]:
        """月度数据 → 季度数据（每3月求和）+ 季度标签（如 2024Q1）。"""
        sorted_months = sorted(monthly.keys())
        quarterly: list[float] = []
        labels: list[str] = []
        for i in range(0, len(sorted_months) - 2, 3):
            q_sum = sum(monthly[m] for m in sorted_months[i:i + 3])
            quarterly.append(round(q_sum, 2))
            # 从 month key (如 "202401") 提取年份和季度序号
            first_month = sorted_months[i]
            year = first_month[:4]
            month_num = int(first_month[4:6])  # 月份（01-12）
            quarter_num = (month_num - 1) // 3 + 1  # 按实际月份算季度
            labels.append(f"{year}Q{quarter_num}")
        return quarterly, labels

    # ══════════════════════════════════════════════════════════
    #  内部：缓存读写
    # ══════════════════════════════════════════════════════════

    def _check_cache(self, hs_code: str,
                     country_code: str | None) -> dict | None:
        """检查缓存是否有效（< 30天且 data_source == UNComtrade_API）。

        country_code=None 时检查 _china_export 缓存。
        注意：实时拉取为有意设计 — 始终调用 Comtrade API 以保证数据时效性，
        缓存仅作为断网降级 fallback（当前禁用读取）。
        """
        return None  # 有意禁用缓存读取 — 始终实时拉取 Comtrade API
        try:
            with open(PROFILES_PATH, "r", encoding="utf-8") as f:
                profiles = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            return None

        now_utc = datetime.now(timezone.utc)

        if country_code is None:
            china_exp = profiles.get("_china_export", {})
            hs_cache = (
                china_exp.get(hs_code, {})
                if isinstance(china_exp, dict) else {}
            )
        else:
            profile = profiles.get(country_code, {})
            trend = profile.get("import_trend", {})

            if isinstance(trend, dict) and hs_code in trend:
                hs_cache = trend[hs_code]
            elif (isinstance(trend, dict)
                  and "quarterly_data" in trend
                  and "hs_code" in trend):
                # 兼容旧格式：flat import_trend
                if trend.get("hs_code") == hs_code:
                    hs_cache = trend
                else:
                    return None
            else:
                return None

        if (not hs_cache.get("quarterly_data")
                or hs_cache.get("data_source") != "UNComtrade_API"):
            return None

        # 检查时效
        fetched_at = hs_cache.get("fetched_at", "")
        if fetched_at:
            try:
                fetched_dt = datetime.fromisoformat(fetched_at)
                age_hours = (
                    now_utc - fetched_dt
                ).total_seconds() / 3600
                if age_hours > self.CACHE_TTL_HOURS:
                    return None
            except (ValueError, TypeError):
                pass

        return {
            "quarterly_data": hs_cache.get("quarterly_data", []),
            "data_source": "UNComtrade_API",
            "fetched_at": fetched_at,
        }

    def _save_china_export_cache(self, hs_code: str, data: dict):
        """保存中国出口数据到 _china_export（含 quarterly_labels）。"""
        def updater(profiles: dict):
            china_exp = profiles.setdefault("_china_export", {})
            china_exp[hs_code] = {
                "quarterly_data": data.get("quarterly_data", []),
                "quarterly_labels": data.get("quarterly_labels", []),
                "data_source": data.get("data_source",
                                        "UNComtrade_API"),
                "fetched_at": data.get(
                    "fetched_at",
                    datetime.now(timezone.utc).isoformat(),
                ),
            }
        self._update_profiles(updater)

    def _save_country_import_cache(self, hs_code: str,
                                   country_code: str, data: dict):
        """保存目标国进口数据到 import_trend（嵌套结构）。"""
        def updater(profiles: dict):
            profile = profiles.setdefault(country_code, {})
            trend = profile.get("import_trend", {})

            # 旧格式迁移
            if (isinstance(trend, dict)
                    and "quarterly_data" in trend
                    and "hs_code" in trend):
                old = trend
                trend = {}
                if old.get("hs_code") and old.get("quarterly_data"):
                    trend[old["hs_code"]] = {
                        "quarterly_data": old["quarterly_data"],
                        "data_source": old.get("data_source", ""),
                        "fetched_at": old.get("fetched_at", ""),
                    }
            if not isinstance(trend, dict):
                trend = {}

            hs_entry = trend.get(hs_code, {})
            # 合并而非覆盖：年度全球总进口数据可能在首次保存后追加
            hs_entry["quarterly_data"] = data.get("quarterly_data", [])
            hs_entry["quarterly_labels"] = data.get("quarterly_labels", [])
            hs_entry["data_source"] = data.get("data_source",
                                    "UNComtrade_API")
            hs_entry["fetched_at"] = data.get(
                "fetched_at",
                datetime.now(timezone.utc).isoformat(),
            )
            # 全球总进口季度序列（partner=0, 用于生命周期"全球进口增长率"）
            if data.get("global_quarterly_data"):
                hs_entry["global_quarterly_data"] = data.get("global_quarterly_data")
                hs_entry["global_quarterly_labels"] = data.get("global_quarterly_labels", [])
            # 年度全球总进口总额（市场概览用）
            if data.get("annual_import_value"):
                hs_entry["annual_import_value"] = data.get("annual_import_value")
                hs_entry["annual_import_year"] = data.get("annual_import_year")
            trend[hs_code] = hs_entry
            profile["import_trend"] = trend
        self._update_profiles(updater)

    def _update_profiles(self, updater):
        """线程安全地读取、修改、写回运行时缓存 data/cache/comtrade_cache.json。

        缓存键（_china_export / import_trend / _annual_imports）只落 CACHE_PATH，
        与 data/export/market_profiles.json（静态 WDI 基线，随仓库分发）物理隔离。
        """
        global _file_lock
        with _file_lock:
            try:
                with open(CACHE_PATH, "r",
                          encoding="utf-8") as f:
                    profiles = json.load(f)
            except (FileNotFoundError, json.JSONDecodeError):
                profiles = {}

            updater(profiles)

            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            with open(CACHE_PATH, "w",
                      encoding="utf-8") as f:
                json.dump(profiles, f, ensure_ascii=False, indent=2)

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
