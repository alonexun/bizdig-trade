"""API key 生成 CLI
==================
用法:
    python -m metering.gen_key "标签"

行为:
    - 首次运行自动建表（store.connect 幂等建表，无需单独 init）
    - key 格式: "bt_" + 32 位小写 hex（secrets.token_hex(16)，不可预测）
    - 写入 api_keys 表并打印 key、标签与创建时间

生成的 key 同时具备鉴权效力（X-API-Key 中间件 env 列表 ∪ api_keys 表）。
"""

import sys
from secrets import token_hex

from metering import store


def generate_key(label: str) -> str:
    """生成一个 bt_ 前缀的 key 并写入 api_keys 表，返回 key。"""
    key = "bt_" + token_hex(16)
    store.insert_api_key(key, label)
    return key


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:]) if argv is None else list(argv)
    if not argv or argv[0] in ("-h", "--help"):
        print("用法: python -m metering.gen_key \"标签\"   "
              "（标签支持空格，可省略引号）")
        return 0
    label = " ".join(argv).strip() or "未命名"
    key = generate_key(label)
    print(f"key: {key}")
    print(f"label: {label}")
    print("（该 key 已写入 api_keys 表生效：X-API-Key 中间件 env 列表 ∪ 表均放行）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
