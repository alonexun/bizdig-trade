"""HTML 报告生成（tools/report_builder.py）
==========================================
把 bt_report 的返回数据渲染成**单文件 HTML**：图表为内联 SVG（折线图、横向柱状图），
样式为内联 <style>，不引用任何外部脚本、样式或图片，离线可打开。

字段表与图表使用同一份数值（fmt_num 格式化），保证"报告里的数字 = 工具返回的图数据"。
平台不调用大模型：报告只呈现数据与指标，分析结论由宿主 agent 撰写。
"""

import html

_W, _H = 720, 320          # 折线图画布
_PAD_L, _PAD_R, _PAD_T, _PAD_B = 70, 24, 20, 46
_COLORS = ("#1f6feb", "#e07b39", "#2a9d8f", "#8e44ad", "#c0392b")


def _indicator_kind(name) -> str:
    """按指标名判断数值的展示类型：增长率、份额为百分比；标明币种的为金额；其余按数值类型。"""
    name = str(name)
    if any(mark in name for mark in ("增长率", "份额")):
        return "percent"
    if any(mark in name for mark in ("（美元）", "（欧元）")):
        return "amount"
    return "number"


def fmt_num(value, kind: str = "number") -> str:
    """按类型格式化数值：None → "—"；bool → "是"/"否"。

    kind="number"（默认，按数值类型）：int（园区数、候选市场数等）不带小数位，其余小数（评分等）
    保留 2 位小数并加千分位；kind="amount"（金额）：不论整数还是小数都保留 2 位小数并加千分位；
    kind="percent"（增长率、份额）：百分比，保留 2 位小数；
    两个数字组成的列表（成本区间）显示为"下限 ~ 上限"。
    """
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, list) and len(value) == 2 and all(
            isinstance(v, (int, float)) and not isinstance(v, bool) for v in value):
        return f"{fmt_num(value[0], kind)} ~ {fmt_num(value[1], kind)}"
    if isinstance(value, (int, float)):
        if kind == "percent":
            return f"{value:.2%}"
        if isinstance(value, int) and kind != "amount":
            return f"{value:,}"
        return f"{value:,.2f}"
    return str(value)


def _esc(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _table(headers: list[str], rows: list[list]) -> str:
    head = "".join(f"<th>{_esc(h)}</th>" for h in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{_esc(c)}</td>" for c in row) + "</tr>"
        for row in rows)
    if not body:
        body = f'<tr><td colspan="{len(headers)}">（无数据）</td></tr>'
    return (f"<table><thead><tr>{head}</tr></thead>"
            f"<tbody>{body}</tbody></table>")


def _nice_max(values: list[float]) -> float:
    vmax = max([abs(v) for v in values if v is not None] or [0.0])
    if vmax <= 0:
        return 1.0
    magnitude = 10 ** (len(str(int(vmax))) - 1)
    # 向上取整到"整洁"的刻度
    for step in (1, 2, 2.5, 5, 10):
        if step * magnitude >= vmax:
            return step * magnitude
    return 10 * magnitude


def line_chart_svg(labels: list[str], series: list[tuple[str, list[float | None]]]) -> str:
    """多序列折线图（内联 SVG）。labels 为共享的 X 轴标签（如 2024Q1）。"""
    n = len(labels)
    if n == 0 or not any(any(v is not None for v in vals) for _, vals in series):
        return "<p class=\"empty\">（暂无图表数据）</p>"
    top = _nice_max([v for _, vals in series for v in vals if v is not None])
    plot_w, plot_h = _W - _PAD_L - _PAD_R, _H - _PAD_T - _PAD_B

    def x(i: int) -> float:
        return _PAD_L + (plot_w * i / (n - 1) if n > 1 else plot_w / 2)

    def y(v: float) -> float:
        return _PAD_T + plot_h * (1 - v / top)

    parts = [f"<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 {_W} {_H}\" "
             f"width=\"{_W}\" height=\"{_H}\" role=\"img\" aria-label=\"折线图\">"]
    # 网格与 Y 轴刻度（5 档）
    for k in range(5):
        value = top * k / 4
        yy = y(value)
        parts.append(f"<line x1=\"{_PAD_L}\" y1=\"{yy:.1f}\" x2=\"{_W - _PAD_R}\" y2=\"{yy:.1f}\" "
                     f"stroke=\"#e5e7eb\" stroke-width=\"1\"/>")
        parts.append(f"<text x=\"{_PAD_L - 6}\" y=\"{yy + 4:.1f}\" text-anchor=\"end\" "
                     f"class=\"tick\">{fmt_num(round(value, 2), 'amount')}</text>")
    # X 轴标签（标签过多时隔一个显示）
    stride = 1 if n <= 12 else 2
    for i, label in enumerate(labels):
        if i % stride:
            continue
        parts.append(f"<text x=\"{x(i):.1f}\" y=\"{_H - 14}\" text-anchor=\"middle\" "
                     f"class=\"tick\">{_esc(label)}</text>")
    # 折线与数据点
    for s, (name, values) in enumerate(series):
        color = _COLORS[s % len(_COLORS)]
        pts = [(x(i), y(v)) for i, v in enumerate(values) if v is not None]
        if len(pts) > 1:
            d = " ".join(f"{'M' if i == 0 else 'L'}{px:.1f},{py:.1f}"
                         for i, (px, py) in enumerate(pts))
            parts.append(f"<path d=\"{d}\" fill=\"none\" stroke=\"{color}\" stroke-width=\"2\"/>")
        for px, py in pts:
            parts.append(f"<circle cx=\"{px:.1f}\" cy=\"{py:.1f}\" r=\"3\" fill=\"{color}\"/>")
    parts.append("</svg>")
    return "".join(parts)


def legend_html(series: list[tuple[str, list]]) -> str:
    """折线图图例（与折线使用同一组颜色）。"""
    return "<p class=\"legend\">" + "　".join(
        f"<span style=\"color:{_COLORS[i % len(_COLORS)]}\">■</span> {_esc(name)}"
        for i, (name, _) in enumerate(series)) + "</p>"


def bar_chart_svg(items: list[tuple[str, float]]) -> str:
    """横向柱状图（内联 SVG），items 为 (名称, 数值)，按传入顺序自上而下。"""
    items = [(name, value) for name, value in items if value is not None]
    if not items:
        return "<p class=\"empty\">（暂无图表数据）</p>"
    row_h = 30
    height = _PAD_T + _PAD_B + row_h * len(items)
    width = 640
    label_w = 120
    plot_w = width - label_w - 90
    top = _nice_max([v for _, v in items])
    parts = [f"<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 {width} {height}\" "
             f"width=\"{width}\" height=\"{height}\" role=\"img\" aria-label=\"柱状图\">"]
    for i, (name, value) in enumerate(items):
        yy = _PAD_T + i * row_h
        bar_w = plot_w * (value / top)
        parts.append(f"<text x=\"{label_w - 8}\" y=\"{yy + 15}\" text-anchor=\"end\" "
                     f"class=\"tick\">{_esc(name)}</text>")
        parts.append(f"<rect x=\"{label_w}\" y=\"{yy + 4}\" width=\"{bar_w:.1f}\" height=\"18\" "
                     f"fill=\"{_COLORS[i % len(_COLORS)]}\"/>")
        parts.append(f"<text x=\"{label_w + bar_w + 6:.1f}\" y=\"{yy + 18}\" class=\"tick\">"
                     f"{fmt_num(value)}</text>")
    parts.append("</svg>")
    return "".join(parts)


_CSS = """
body{font-family:-apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
color:#1f2937;max-width:860px;margin:32px auto;padding:0 20px;line-height:1.6;background:#fff}
h1{font-size:24px;margin:0 0 4px}h2{font-size:18px;margin:28px 0 10px;border-left:4px solid #1f6feb;
padding-left:10px}.meta{color:#6b7280;font-size:13px;margin:0 0 8px}
table{border-collapse:collapse;width:100%;font-size:14px;margin:8px 0}
th,td{border:1px solid #e5e7eb;padding:6px 10px;text-align:left;word-break:break-all}
th{background:#f3f4f6}td.num,th.num{text-align:right;font-variant-numeric:tabular-nums}
.tick{font-size:11px;fill:#6b7280}.legend{font-size:12px}.empty{color:#9ca3af}
.note{background:#fff7ed;border:1px solid #fed7aa;padding:10px 12px;font-size:13px;border-radius:6px}
section{page-break-inside:avoid}
"""


def build_html(report: dict) -> str:
    """把 bt_report 的返回 dict 渲染为单文件 HTML（内联 SVG + 字段表，无外部资源）。"""
    chart = report.get("图表数据") or {}
    title = _esc(report.get("标题") or "BizDig 出口市场报告")
    meta = report.get("报告信息") or {}
    parts = [
        "<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">",
        f"<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">",
        f"<title>{title}</title><style>{_CSS}</style></head><body>",
        f"<h1>{title}</h1>",
        "<p class=\"meta\">" + " ｜ ".join(_esc(v) for v in meta if v) + "</p>",
    ]

    # 1. 图表 + 与图数据逐点一致的数据表
    parts.append("<section><h2>趋势图表</h2>")
    line = chart.get("双曲线图")
    bars = chart.get("市场评分排名图")
    if line:
        series = [(name, line.get(name)) for name in ("目标国自华进口", "中国全球出口")]
        parts.append(legend_html(series))
        parts.append(line_chart_svg(line.get("标签", []), series))
        rows = [[label, fmt_num(line["目标国自华进口"][i], 'amount'), fmt_num(line["中国全球出口"][i], 'amount')]
                for i, label in enumerate(line.get("标签", []))]
        parts.append(_table(["季度", "目标国自华进口（美元）", "中国全球出口（美元）"], rows))
    if bars:
        parts.append(bar_chart_svg([(b["国家"], b["评分"]) for b in bars]))
        rows = [[str(i + 1), b["国家"], b["国家代码"], fmt_num(b["评分"]),
                 fmt_num(b.get("进口规模_usd"), 'amount')]
                for i, b in enumerate(bars)]
        parts.append(_table(["排名", "国家", "国家代码", "评分", "进口规模（美元）"], rows))
    if not line and not bars:
        parts.append("<p class=\"empty\">（暂无图表数据）</p>")
    parts.append("</section>")

    # 2. 结构化信息：字段表
    parts.append("<section><h2>关键指标</h2>")
    parts.append(_table(["指标", "数值", "说明"],
                        [[k["指标"], fmt_num(k["数值"], _indicator_kind(k["指标"])), k.get("说明", "")]
                         for k in report.get("关键指标") or []]))
    parts.append("</section>")

    fields = []
    bilateral = report.get("双边贸易额")
    if bilateral:
        fields.append(["目标国自华进口额（美元）", fmt_num(bilateral.get("目标国自华进口额_usd"), 'amount')])
        fields.append(["年度", bilateral.get("年度")])
    cbam = report.get("碳关税")
    if cbam:
        fields.append(["欧盟碳关税是否适用", fmt_num(cbam.get("适用"))])
        if cbam.get("适用"):
            cost = cbam.get("每吨成本区间_eur") or [None, None]
            fields.append(["碳关税每吨成本区间（欧元）",
                           f"{fmt_num(cost[0], 'amount')} ~ {fmt_num(cost[1], 'amount')}"])
            fields.append(["碳关税风险等级", cbam.get("风险等级")])
        fields.append(["碳关税政策版本", cbam.get("政策版本")])
    if fields:
        parts.append("<section><h2>贸易与碳关税</h2>" + _table(["字段", "值"], fields) + "</section>")

    # 3. 产业集群排名
    clusters = report.get("产业集群排名") or []
    parts.append("<section><h2>产业集群排名" + (
        f"（{report['主要行业']}）" if report.get("主要行业") else "") + "</h2>")
    parts.append(_table(["排名", "城市", "省份", "园区数"],
                        [[str(c.get("rank", i + 1)), c.get("city"), c.get("province"),
                          fmt_num(c.get("park_count"))] for i, c in enumerate(clusters)]))
    parts.append("</section>")

    # 4. 缺失数据
    missing = report.get("缺失数据") or []
    parts.append("<section><h2>缺失数据</h2>")
    if missing:
        parts.append(_table(["缺失项", "应先调用的工具"],
                            [[m["项目"], m.get("应先调用", "")] for m in missing]))
    else:
        parts.append("<p>所需数据齐全。</p>")
    parts.append("</section>")

    if report.get("说明"):
        parts.append(f"<p class=\"note\">{_esc(report['说明'])}</p>")
    parts.append("</body></html>")
    return "\n".join(parts)
