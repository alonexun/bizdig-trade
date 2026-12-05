"""用量统计 CLI
==============
用法:
    python -m metering.stats [--from 2026-11-01] [--to 2026-11-19]

输出（纯 SQLite 聚合，无第三方依赖）:
    - 总调用量 / 成功 / 失败
    - 日调用量（按 ts 前 10 位分组）
    - 缓存命中率（仅统计 cache_hit 可判定的行，即返回带 data_source 的工具）
    - Comtrade 总消耗（SUM(comtrade_calls)）
    - 按 Key 分布（key 后 6 位 + 标签 + 次数；anonymous 单独标注未认证；
      设了独立限额的 Key 标注限额）
    - 免费额度撞顶信号（撞顶 Key 数、超限尝试次数、含联系方式的明细）
    - 按工具分布
    - 工具耗时（每个工具的最大耗时、95 分位耗时、超过 5 秒的调用次数）
    - 拉取额度（未命中收费）：拉取消耗次数，以及拉取额度用完的用户及联系方式

--from/--to 为闭区间（YYYY-MM-DD），可只给一端；库不存在/无数据时输出 0。
"""

import argparse
import math
import sys

from metering import store

_KEY_ANONYMOUS = "anonymous"
_SLOW_MS = 5000.0


def _fmt_pct(hit: int, total: int) -> str:
    if not total:
        return "—（无可判定调用）"
    return f"{hit / total * 100:.1f}%（可判定调用的 {total} 次中 {hit} 次命中）"


def _fmt_ms(ms: float) -> str:
    return f"{ms / 1000:.2f} 秒" if ms >= 1000 else f"{ms:.0f} 毫秒"


def _p95(values: list[float]) -> float:
    """95 分位（最近秩法：排序后第 ceil(0.95*n) 个）。"""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]


def build_report(date_from: str | None = None,
                 date_to: str | None = None) -> str:
    """聚合 call_log / api_keys，返回多行文本报告。"""
    calls = store.fetch_calls(date_from, date_to)
    where = f"{date_from or '…'} ~ {date_to or '…'}"

    lines = [f"═══ bizdig-trade 用量统计（{where}）═══"]
    lines.append(f"总调用量: {len(calls)} 次 | "
                  f"成功 {sum(1 for c in calls if c['ok'])} | "
                  f"失败 {sum(1 for c in calls if not c['ok'])}")
    lines.append(f"Comtrade 总消耗: "
                 f"{sum(int(c['comtrade_calls'] or 0) for c in calls)} 次")

    judged = [c for c in calls if c["cache_hit"] is not None]
    hits = sum(1 for c in judged if c["cache_hit"] == 1)
    lines.append(f"缓存命中率: {_fmt_pct(hits, len(judged))}")

    # 日调用量
    daily: dict[str, int] = {}
    for c in calls:
        day = str(c["ts"])[:10]
        daily[day] = daily.get(day, 0) + 1
    lines.append("")
    lines.append("── 日调用量 ──")
    if daily:
        for day in sorted(daily):
            lines.append(f"  {day}  {daily[day]:>6} 次")
    else:
        lines.append("  （时间范围内无调用记录）")

    # 按 Key 分布（key 后 6 位 + 标签 + 次数）
    label_map = {k[0]: k[1] for k in store.get_all_keys()}
    meta_map = {m["key"]: m for m in store.get_all_key_meta()}
    by_key: dict[str, int] = {}
    for c in calls:
        by_key[c["api_key"] or _KEY_ANONYMOUS] = \
            by_key.get(c["api_key"] or _KEY_ANONYMOUS, 0) + 1
    lines.append("")
    lines.append("── 按 Key 分布 ──")
    if by_key:
        for api_key, n in sorted(by_key.items(), key=lambda x: -x[1]):
            label = label_map.get(api_key, "未认证" if api_key == _KEY_ANONYMOUS
                                  else "（表外 key）")
            line = f"  …{api_key[-6:]}  [{label}]  {n:>6} 次"
            limit = meta_map.get(api_key, {}).get("daily_limit")
            if limit is not None:
                line += f"（限额 {'不限' if limit <= 0 else limit}）"
            lines.append(line)
    else:
        lines.append("  （无）")

    # 免费额度撞顶信号：有 Key 撞到免费上限 = 存在提额/付费需求
    exceeded = [c for c in calls if str(c["err"] or "").startswith("quota_exceeded")]
    ex_by_key: dict[str, int] = {}
    ok_by_key: dict[str, int] = {}
    for c in calls:
        bucket = c["api_key"] or _KEY_ANONYMOUS
        if c["ok"]:
            ok_by_key[bucket] = ok_by_key.get(bucket, 0) + 1
    for c in exceeded:
        bucket = c["api_key"] or _KEY_ANONYMOUS
        ex_by_key[bucket] = ex_by_key.get(bucket, 0) + 1
    anon_exceeded = ex_by_key.pop(_KEY_ANONYMOUS, 0)
    lines.append("")
    lines.append("── 免费额度撞顶信号 ──")
    summary = f"撞顶 Key 数: {len(ex_by_key)} 个 | 超限尝试: {len(exceeded)} 次"
    if anon_exceeded:
        summary += f"（anonymous 共享桶 {anon_exceeded} 次，未计入 Key 数）"
    lines.append(summary)
    if ex_by_key:
        for api_key, n in sorted(ex_by_key.items(), key=lambda x: -x[1]):
            meta = meta_map.get(api_key, {})
            limit = meta.get("daily_limit")
            limit_txt = "默认" if limit is None else ("不限" if limit <= 0 else str(limit))
            contact = f"  联系方式: {meta['contact']}" if meta.get("contact") else ""
            lines.append(
                f"  …{api_key[-6:]}  [{label_map.get(api_key, '（表外 key）')}]  "
                f"超限 {n} 次 / 成功 {ok_by_key.get(api_key, 0)} 次 / "
                f"限额 {limit_txt}{contact}")
    else:
        lines.append("  （无）")

    # 按工具分布 + 耗时（最大 / 95 分位 / 超过 5 秒的次数）
    by_tool: dict[str, int] = {}
    durations_by_tool: dict[str, list[float]] = {}
    for c in calls:
        by_tool[c["tool"]] = by_tool.get(c["tool"], 0) + 1
        if c["duration_ms"] is not None:
            durations_by_tool.setdefault(c["tool"], []).append(float(c["duration_ms"]))
    lines.append("")
    lines.append("── 按工具分布 ──")
    if by_tool:
        for tool, n in sorted(by_tool.items(), key=lambda x: -x[1]):
            lines.append(f"  {tool:<20} {n:>6} 次")
    else:
        lines.append("  （无）")

    lines.append("")
    lines.append("── 工具耗时 ──")
    if durations_by_tool:
        for tool, ds in sorted(durations_by_tool.items()):
            slow = sum(1 for d in ds if d > _SLOW_MS)
            lines.append(
                f"  {tool:<20} 最大 {_fmt_ms(max(ds))} | "
                f"95 分位 {_fmt_ms(_p95(ds))} | 超过 5 秒 {slow} 次")
    else:
        lines.append("  （无）")

    # 拉取额度（未命中收费）：谁用完了拉取额度 = 最直接的付费意向
    fetch_used: dict[str, int] = {}
    for row in store.fetch_credit_usage(date_from, date_to):
        key = row["api_key"] or _KEY_ANONYMOUS
        fetch_used[key] = fetch_used.get(key, 0) + 1
    fetch_blocked: dict[str, int] = {}
    for c in calls:
        if str(c["err"] or "").startswith("fetch_quota_exceeded"):
            key = c["api_key"] or _KEY_ANONYMOUS
            fetch_blocked[key] = fetch_blocked.get(key, 0) + 1
    lines.append("")
    lines.append("── 拉取额度（未命中收费）──")
    lines.append(f"拉取消耗: {sum(fetch_used.values())} 次 | "
                 f"拉取额度用完的 Key 数: {len(fetch_blocked)} 个")
    for api_key, n in sorted(fetch_blocked.items(), key=lambda x: -x[1]):
        meta = meta_map.get(api_key, {})
        limit = meta.get("fetch_limit")
        limit_txt = "默认" if limit is None else ("不限" if limit <= 0 else str(limit))
        contact = f"  联系方式: {meta['contact']}" if meta.get("contact") else ""
        lines.append(
            f"  …{api_key[-6:]}  [{label_map.get(api_key, '未认证' if api_key == _KEY_ANONYMOUS else '（表外 key）')}]  "
            f"已消耗 {fetch_used.get(api_key, 0)} 次 / 被拦 {n} 次 / "
            f"每日拉取上限 {limit_txt}{contact}")
    if not fetch_blocked:
        lines.append("  （无）")

    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m metering.stats",
        description="bizdig-trade 用量统计（日调用量/缓存命中率/配额消耗/"
                    "按 Key 与按工具分布）")
    parser.add_argument("--from", dest="date_from", default=None,
                        metavar="YYYY-MM-DD", help="起始日期（含）")
    parser.add_argument("--to", dest="date_to", default=None,
                        metavar="YYYY-MM-DD", help="结束日期（含）")
    args = parser.parse_args(argv)
    try:
        print(build_report(args.date_from, args.date_to))
    except Exception as exc:  # noqa: BLE001 —— CLI 不裸抛栈
        print(f"统计失败: {exc!r}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
