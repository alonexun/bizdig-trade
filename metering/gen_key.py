"""API key 生成与提额 CLI
========================
用法:
    python -m metering.gen_key "标签"                # 新建 key，默认额度
    python -m metering.gen_key "标签" --limit 500    # 新建 key，每日 500 次
    python -m metering.gen_key "标签" --fetch-limit 50   # 新建 key，每日 50 次拉取
    python -m metering.gen_key --key <已有key> --limit 500   # 给已有 key 提额
    python -m metering.gen_key --key <已有key> --fetch-limit 50   # 单独调高拉取额度
    python -m metering.gen_key --key <已有key> --limit default  # 恢复默认额度

行为:
    - 首次运行自动建表（store.connect 幂等建表 + 旧库补列，无需单独 init）
    - 新建 key 必须提供标签；未提供时只打印用法并以状态码 2 退出，不签发 key
    - key 格式: "bt_" + 32 位小写 hex（secrets.token_hex(16)，不可预测）
    - 写入 api_keys 表并打印 key、标签、限额与创建时间
    - --limit 为非正数表示该 key 不限调用次数；--fetch-limit 为非正数表示不限拉取次数
    - --key 模式只改指定的限额，不动标签与创建时间
    - 拉取额度（未命中收费）：读取已入库数据不消耗；需要向 UN Comtrade 拉取新数据时
      每次消耗 1 次，免费 key 默认每日 3 次（BIZDIG_FETCH_LIMIT_PER_KEY）

生成的 key 同时具备鉴权效力（X-API-Key 中间件 env 列表 ∪ api_keys 表）。
"""

import argparse
import sys
from secrets import token_hex

from metering import store


def generate_key(label: str, daily_limit: int | None = None,
                 source: str = "gen_key",
                 contact: str | None = None,
                 fetch_limit: int | None = None) -> str:
    """生成一个 bt_ 前缀的 key 并写入 api_keys 表，返回 key。"""
    key = "bt_" + token_hex(16)
    store.insert_api_key(key, label, source=source, contact=contact,
                         daily_limit=daily_limit, fetch_limit=fetch_limit)
    return key


def _parse_limit(value: str) -> int | None:
    """'default' → None（清除覆盖）；其余须为整数（<=0 表示不限）。"""
    if value.strip().lower() == "default":
        return None
    try:
        return int(value)
    except ValueError:
        raise SystemExit(f"限额需为整数或 default，收到: {value!r}") from None


def _fmt_limit(limit: int | None) -> str:
    if limit is None:
        return "默认额度（跟随 BIZDIG_DAILY_LIMIT_PER_KEY）"
    return "不限额" if limit <= 0 else f"每日 {limit} 次"


def _fmt_fetch_limit(limit: int | None) -> str:
    if limit is None:
        return "默认拉取额度（跟随 BIZDIG_FETCH_LIMIT_PER_KEY）"
    return "拉取不限额" if limit <= 0 else f"每日拉取 {limit} 次"


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:]) if argv is None else list(argv)
    parser = argparse.ArgumentParser(
        prog="python -m metering.gen_key",
        description="生成 API Key，或调整已有 Key 的每日调用限额 / 拉取限额（提额）")
    parser.add_argument("label", nargs="*", help="标签（新建 key 时必填；可含空格；--key 模式忽略）")
    parser.add_argument("--limit", metavar="N|default",
                        help="每日工具调用上限；<=0 不限；default 恢复跟随全局默认")
    parser.add_argument("--fetch-limit", dest="fetch_limit", metavar="N|default",
                        help="每日拉取次数上限；<=0 不限；default 恢复跟随全局默认")
    parser.add_argument("--key", help="已有 Key：只调整其限额，不新建")
    args = parser.parse_args(argv)

    limit = _parse_limit(args.limit) if args.limit is not None else None
    fetch_limit = (_parse_limit(args.fetch_limit)
                   if args.fetch_limit is not None else None)

    if args.key:
        if args.limit is None and args.fetch_limit is None:
            parser.error("--key 模式必须同时给 --limit 或 --fetch-limit")
        if args.limit is not None and not store.set_daily_limit(args.key, limit):
            print(f"未找到 key: {args.key}", file=sys.stderr)
            return 1
        if args.fetch_limit is not None and not store.set_fetch_limit(args.key, fetch_limit):
            print(f"未找到 key: {args.key}", file=sys.stderr)
            return 1
        print(f"key: {args.key}")
        if args.limit is not None:
            print(f"限额: {_fmt_limit(limit)}")
        if args.fetch_limit is not None:
            print(f"拉取额度: {_fmt_fetch_limit(fetch_limit)}")
        return 0

    label = " ".join(args.label).strip()
    if not label:
        parser.error('新建 key 须提供标签，例如: python -m metering.gen_key "客户名称"')
    key = generate_key(label, daily_limit=limit, fetch_limit=fetch_limit)
    print(f"key: {key}")
    print(f"label: {label}")
    print(f"限额: {_fmt_limit(limit)}")
    print(f"拉取额度: {_fmt_fetch_limit(fetch_limit)}")
    print("（该 key 已写入 api_keys 表生效：X-API-Key 中间件 env 列表 ∪ 表均放行）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
