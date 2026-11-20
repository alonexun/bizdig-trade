"""bizdig-trade 计量层：观测 + 免费额度限额
==========================================
组成:
    store.py       SQLite 存储（api_keys + call_log 两张表）
    instrument.py  bt_ 工具计量装饰器 + api_key ContextVar（observe-only）
    limits.py      每 API Key 每日免费额度拦截 + 使用前提示
    gen_key.py     API key 生成 CLI（python -m metering.gen_key "标签"）
    stats.py       用量统计 CLI（python -m metering.stats [--from --to]）

包装链（server/tools_register.py 注册时）: limit_tool → instrument_tool → 原函数。
原则: 计量/限额层自身任何异常都被吞掉只记日志，绝不影响工具本身的返回；
工具永不抛异常，超限走 degraded 降级返回。
"""
