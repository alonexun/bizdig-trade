"""50 问工具选型评测器
====================
模拟 WorkBuddy 宿主 LLM 的工具选型能力：

  1. 读取 9 个 bt_ 工具注册到 FastMCP 后的 name / description / inputSchema
     （即宿主在 tools/list 看到的准确描述，改 docstring 后自动生效）；
  2. 对 questions.json 里的 58 个中文问题（v1.2.0 在原 50 问基础上补充 bt_cbam、
     bt_report、bt_hs_browse 与"关键词无匹配改用编码"共 8 题），让评测模型选出工具并给参数；
  3. 与每题标注的期望工具 / 关键参数比对（参数按子集匹配 + 归一化）。

评测模式:
  - LLM 模式（默认）: 读 DEEPSEEK_API_KEY（bizdig-trade/.env 或环境变量），
    调 DeepSeek chat API（model=deepseek-chat, temperature=0,
    response_format=json_object）。API 不可达时自动退化为基线模式。
  - 基线模式（--baseline 强制，或无 key / API 不可达）: 关键词路由规则，
    仅作下界基线 —— 报告中会注明"基线不是 LLM 评测"。

用法（项目根目录）:
    python -m tests.eval.eval_50            # LLM 模式（有 key 时）
    python -m tests.eval.eval_50 --baseline  # 强制基线模式
    python -m tests.eval.eval_50 --round 2   # 标注迭代轮次（改 docstring 后重测）

输出:
    tests/eval/EVAL_REPORT.md   —— 评测报告（入库）
    tests/eval/tmp/             —— 逐题预测明细与轮次历史（gitignored 临时产物）

退出码: 总体通过率 >= 80% 为 0，否则 1。
"""
import argparse
import json
import re
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

PROJ_ROOT = Path(__file__).resolve().parents[2]
if str(PROJ_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJ_ROOT))

EVAL_DIR = Path(__file__).resolve().parent
TMP_DIR = EVAL_DIR / "tmp"
REPORT_PATH = EVAL_DIR / "EVAL_REPORT.md"
RUNS_PATH = TMP_DIR / "runs.json"
DEEPSEEK_URL = "https://api.deepseek.com/chat/completions"

# 中文国家名 → ISO alpha-2（参数归一化用）
CN_TO_A2 = {
    "德国": "DE", "越南": "VN", "日本": "JP", "美国": "US", "泰国": "TH",
    "法国": "FR", "马来西亚": "MY", "印度尼西亚": "ID", "印尼": "ID",
    "菲律宾": "PH", "韩国": "KR", "印度": "IN", "英国": "GB", "新加坡": "SG",
    "澳大利亚": "AU", "巴西": "BR", "俄罗斯": "RU", "墨西哥": "MX",
    "加拿大": "CA", "意大利": "IT", "荷兰": "NL", "西班牙": "ES",
    "波兰": "PL", "沙特": "SA", "阿联酋": "AE", "土耳其": "TR",
}
# 区域中文名 → 区域代码（与 data/export/market_regions.json 对齐）
REGION_ALIASES = {
    "东南亚": "southeast_asia", "东亚": "east_asia", "南亚": "south_asia",
    "中东": "middle_east", "北美": "north_america", "欧盟": "europe",
    "欧洲": "europe", "英国": "uk_britain", "独联体": "cis_russia",
    "拉美": "latin_america", "拉丁美洲": "latin_america", "大洋洲": "oceania",
    "非洲": "africa",
}
# 产品词表（基线路由的 keyword 抽取，长词优先）
PRODUCT_LEXICON = ["燃料电池", "锂电池", "半导体器件", "蓄电池", "太阳能",
                   "光伏", "电池", "变压器"]


# ═══════════════════════════════════════════
#  工具描述获取（宿主视角）
# ═══════════════════════════════════════════

def get_tool_specs() -> list[dict]:
    """经 in-memory MCP 会话 list_tools，拿到宿主可见的工具描述与参数 schema。"""
    import anyio
    from mcp.shared.memory import create_connected_server_and_client_session
    from server.main import mcp

    async def _run():
        async with create_connected_server_and_client_session(mcp) as session:
            await session.initialize()
            resp = await session.list_tools()
            return [{"name": t.name, "description": t.description or "",
                     "inputSchema": t.inputSchema}
                    for t in resp.tools if t.name.startswith("bt_")]

    return anyio.run(_run)


# ═══════════════════════════════════════════
#  评测模式 1：DeepSeek LLM 模拟宿主选型
# ═══════════════════════════════════════════

SYSTEM_PROMPT = (
    "你是一个外贸分析宿主 Agent（类似 WorkBuddy），下面给出的 MCP 工具是你可"
    "调用的全部能力。请根据用户问题，选出能最直接回答该问题的一个工具，并给出"
    "调用参数。只输出一个 JSON 对象，格式："
    '{"tool": "工具名", "params": {"参数名": 参数值}}，'
    "不要输出 markdown 代码块或任何解释文字。注意：产品关键词若未在问题中给出"
    " HS 编码，请填入你判断正确的 4 或 6 位 HS 编码；国家使用 ISO 3166-1 "
    "alpha-2 代码；区域使用中文名或区域代码；问题未涉及的参数可以省略。"
)


def _parse_llm_json(text: str) -> dict:
    """解析 LLM 输出为 {"tool":..., "params":{...}}；失败抛 ValueError。"""
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError(f"输出中不含 JSON: {text[:120]!r}")
    data = json.loads(text[start:end + 1])
    if not isinstance(data, dict) or "tool" not in data:
        raise ValueError(f"JSON 缺少 tool 字段: {text[:120]!r}")
    params = data.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise ValueError(f"params 不是对象: {text[:120]!r}")
    return {"tool": str(data["tool"]), "params": params}


def llm_predict(question: str, tool_specs: list[dict], api_key: str) -> dict:
    """调 DeepSeek chat API 选型；网络/解析失败抛原始异常（由调用方重试）。"""
    import requests
    payload = {
        "model": "deepseek-chat",
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content":
                "可用工具（含描述与 JSON Schema 参数）:\n"
                + json.dumps(tool_specs, ensure_ascii=False, indent=1)
                + "\n\n用户问题：" + question},
        ],
        "temperature": 0,
        "max_tokens": 300,
        "response_format": {"type": "json_object"},
    }
    resp = requests.post(
        DEEPSEEK_URL, headers={"Authorization": f"Bearer {api_key}"},
        json=payload, timeout=120)
    resp.raise_for_status()
    content = resp.json()["choices"][0]["message"]["content"]
    return _parse_llm_json(content)


def llm_predict_retry(question, tool_specs, api_key,
                      attempts: int = 3) -> tuple[dict, str]:
    """带重试的 LLM 选型：返回 (预测, 备注)。全部失败返回 ({}, 错误说明)。"""
    last_err = ""
    for i in range(attempts):
        try:
            return llm_predict(question, tool_specs, api_key), ""
        except Exception as exc:  # noqa: BLE001 —— 重试后仍失败则记原因
            last_err = f"{type(exc).__name__}: {exc}"
            if i < attempts - 1:
                time.sleep(5)
    return {}, f"API 调用失败（重试 {attempts} 次）: {last_err}"


# ═══════════════════════════════════════════
#  评测模式 2：关键词路由基线（无 key 时的下界）
# ═══════════════════════════════════════════

def _extract_country(q: str) -> str:
    for name in sorted(CN_TO_A2, key=len, reverse=True):
        if name in q:
            return CN_TO_A2[name]
    m = re.search(r"(?<![A-Za-z])(US|JP|DE|VN|TH|FR|MY|ID|PH|KR|GB|SG)(?![A-Za-z])",
                  q)
    return m.group(1) if m else ""


def _extract_region(q: str) -> str:
    for name in sorted(REGION_ALIASES, key=len, reverse=True):
        if name in q:
            return REGION_ALIASES[name]
    return ""


def _extract_hs(q: str) -> str:
    m = re.search(r"(?<!\d)(\d{4,6})(?!\d)", q)
    return m.group(1) if m else ""


def _extract_keyword(q: str) -> str:
    for prod in PRODUCT_LEXICON:
        if prod in q:
            return prod
    return ""


def baseline_predict(q: str) -> dict:
    """确定性关键词路由（仅作无 key 时的下界基线，不代表 LLM 能力）。"""
    params: dict = {}
    country = _extract_country(q)
    if country:
        params["country"] = country
    if any(k in q for k in ("验证", "置信", "靠谱", "准不准", "交叉验证")):
        tool = "bt_validate"
    elif any(k in q for k in ("碳关税", "CBAM", "碳成本")):
        tool = "bt_cbam"
        hs = _extract_hs(q)
        if hs:
            params["hs_code"] = hs
    elif any(k in q for k in ("报告",)):
        tool = "bt_report"
        hs = _extract_hs(q)
        if hs:
            params["hs_code"] = hs
        region = _extract_region(q)
        if region and "country" not in params:
            params["region"] = region
    elif any(k in q for k in ("品目", "税则", "第 85 章", "第85章", "逐层")):
        tool = "bt_hs_browse"
        chapter = re.search(r"第\s*(\d+)\s*章", q)
        if chapter:
            params["chapter"] = chapter.group(1)
        heading = re.search(r"品目\s*(\d{4})", q)
        if heading:
            params["heading"] = heading.group(1)
            params.setdefault("chapter", params["heading"][:2])
    elif any(k in q for k in ("产业集群", "产业带", "产业园区", "行业分类",
                              "制造业")):
        tool = "bt_industry_map"
    elif any(k in q for k in ("双曲线", "季度", "趋势", "走势", "生命周期",
                              "涨", "跌", "势头", "还行不行")):
        tool = "bt_trade_curves"
    elif any(k in q for k in ("双边", "年度", "进口额", "买了多少", "多少钱",
                              "金额", "总额", "一年")):
        tool = "bt_bilateral"
    elif any(k in q for k in ("市场", "国家", "筛选", "潜力", "评分")):
        tool = "bt_market_screen"
    else:
        tool = "bt_hs_match"

    if tool == "bt_trade_curves" or tool == "bt_bilateral":
        hs = _extract_hs(q)
        if hs:
            params["hs_code"] = hs
    elif tool == "bt_market_screen":
        hs = _extract_hs(q)
        if hs:
            params["hs_code"] = hs
        region = _extract_region(q)
        if region:
            params["region"] = region
    elif tool == "bt_industry_map":
        kw = _extract_keyword(q)
        if kw:
            params["keyword"] = kw
    elif tool == "bt_hs_match":
        hs = _extract_hs(q)
        kw = _extract_keyword(q)
        params["keyword"] = hs or kw or q.strip()
    return {"tool": tool, "params": params}


# ═══════════════════════════════════════════
#  比对逻辑（归一化 + 关键参数子集匹配）
# ═══════════════════════════════════════════

def _norm_param(key: str, value):
    """单参数归一化：国家→alpha-2、区域→区域代码、编码→strip、门槛→float。"""
    s = str(value).strip()
    if key == "country":
        return CN_TO_A2.get(s, s.upper())
    if key == "region":
        return REGION_ALIASES.get(s, s.lower())
    if key == "hs_code":
        return s
    if key == "min_gdp":
        try:
            return float(s)
        except ValueError:
            return s
    return s


def compare_expected(expected: dict, predicted: dict,
                     known_tools: set) -> tuple[bool, str]:
    """返回 (是否通过, 失败原因)。参数只校验期望中标注的关键参数（子集匹配）。"""
    exp_tool = expected.get("tool", "")
    pred_tool = predicted.get("tool", "")
    if pred_tool not in known_tools:
        return False, f"输出了未知工具 {pred_tool!r}"
    if pred_tool != exp_tool:
        return False, f"选错工具：期望 {exp_tool}，实际 {pred_tool}"
    exp_params = expected.get("params") or {}
    pred_params = predicted.get("params") or {}
    if not isinstance(pred_params, dict):
        return False, f"params 不是对象: {pred_params!r}"
    for key, exp_val in exp_params.items():
        if key not in pred_params:
            return False, f"缺少关键参数 {key}（期望 {exp_val!r}）"
        got = pred_params[key]
        if key == "keyword":
            # 关键词双向包含（"电池" vs "电池行业" 视为一致）
            if str(exp_val) not in str(got) and str(got) not in str(exp_val):
                return False, f"参数 keyword 期望 {exp_val!r}，实际 {got!r}"
        elif key == "min_gdp":
            try:
                if abs(float(got) - float(exp_val)) > abs(float(exp_val)) * 0.05:
                    return False, f"参数 min_gdp 期望 {exp_val!r}，实际 {got!r}"
            except (TypeError, ValueError):
                return False, f"参数 min_gdp 期望 {exp_val!r}，实际 {got!r}"
        else:
            if _norm_param(key, got) != _norm_param(key, exp_val):
                return False, (f"参数 {key} 期望 {exp_val!r}，"
                               f"实际 {got!r}")
    return True, ""


# ═══════════════════════════════════════════
#  主流程
# ═══════════════════════════════════════════

def _load_api_key() -> str:
    env_file = PROJ_ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("DEEPSEEK_API_KEY="):
                return line.split("=", 1)[1].strip()
    import os
    return os.environ.get("DEEPSEEK_API_KEY", "")


def run_eval(mode: str, round_no: int) -> dict:
    data = json.loads((EVAL_DIR / "questions.json").read_text(encoding="utf-8"))
    questions = data["questions"]
    tool_specs = get_tool_specs()
    known_tools = {t["name"] for t in tool_specs}

    api_key = _load_api_key()
    if mode == "llm" and not api_key:
        print("[WARN] 未找到 DEEPSEEK_API_KEY，退化为关键词路由基线评测"
              "（基线不是 LLM 评测）")
        mode = "baseline"

    # LLM 模式先用第 1 题探测 API 连通性，不通则整体退化基线
    if mode == "llm":
        probe, note = llm_predict_retry(questions[0]["question"],
                                        tool_specs, api_key, attempts=1)
        if not probe:
            print(f"[WARN] DeepSeek API 不可达（{note}），退化为关键词路由基线"
                  f"评测（基线不是 LLM 评测）")
            mode = "baseline"

    results = []
    for i, q in enumerate(questions, 1):
        if mode == "llm":
            predicted, note = llm_predict_retry(q["question"], tool_specs,
                                                api_key)
        else:
            predicted, note = baseline_predict(q["question"]), ""
        if not predicted:
            ok, reason = False, note or "预测为空"
        else:
            ok, reason = compare_expected(q["expected"], predicted,
                                          known_tools)
        results.append({
            "id": q["id"], "category": q["category"], "question": q["question"],
            "expected": q["expected"], "predicted": predicted,
            "pass": ok, "reason": reason,
        })
        mark = "PASS" if ok else "FAIL"
        print(f"[{i:>2}/{len(questions)}] {mark}  {q['category']:<3} {q['question']}"
              + ("" if ok else f"  ← {reason}"))

    summary = _summarize(results, mode, round_no)
    _write_artifacts(results, summary)
    return summary


def _summarize(results: list[dict], mode: str, round_no: int) -> dict:
    total = len(results)
    passed = sum(1 for r in results if r["pass"])
    by_cat = {}
    for cat in ("明确", "口语", "易混淆"):
        sub = [r for r in results if r["category"] == cat]
        by_cat[cat] = {"total": len(sub),
                       "passed": sum(1 for r in sub if r["pass"])}
    return {
        "round": round_no, "mode": mode,
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "total": total, "passed": passed,
        "rate": round(passed / total, 4) if total else 0.0,
        "by_category": by_cat,
    }


def _write_artifacts(results: list[dict], summary: dict) -> None:
    TMP_DIR.mkdir(exist_ok=True)
    # 逐题明细（临时产物，gitignored）
    detail_path = TMP_DIR / f"predictions_round{summary['round']}.json"
    detail_path.write_text(
        json.dumps({"summary": summary, "results": results},
                   ensure_ascii=False, indent=1), encoding="utf-8")
    # 轮次历史（临时产物；报告会内嵌其内容）
    runs = []
    if RUNS_PATH.exists():
        try:
            runs = json.loads(RUNS_PATH.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            runs = []
    runs = [r for r in runs if r.get("round") != summary["round"]]
    runs.append(summary)
    runs.sort(key=lambda r: r.get("round", 0))
    RUNS_PATH.write_text(json.dumps(runs, ensure_ascii=False, indent=1),
                         encoding="utf-8")
    _write_report(results, summary, runs)


def _mode_label(mode: str) -> str:
    if mode == "llm":
        return ("DeepSeek LLM 模拟宿主选型（deepseek-chat, temperature=0, "
                "response_format=json_object）")
    return "关键词路由基线（非 LLM 评测，仅作无 DEEPSEEK_API_KEY 时的下界）"


def _write_report(results: list[dict], summary: dict, runs: list[dict]) -> None:
    mode = summary["mode"]
    lines = ["# bizdig-trade 50 问工具选型评测报告", ""]
    lines.append(f"- 评测模式：{_mode_label(mode)}")
    lines.append(f"- 评测时间（UTC）：{summary['ts']}")
    lines.append(f"- 当前轮次：第 {summary['round']} 轮")
    lines.append("- 判定口径：工具名完全一致 + 期望关键参数子集匹配"
                 "（国家归一化为 alpha-2、区域归一化为区域代码、关键词双向包含）")
    lines.append("")
    lines.append("## 总体结果")
    lines.append("")
    lines.append("| 类别 | 题数 | 通过 | 通过率 |")
    lines.append("|---|---|---|---|")
    for cat, s in summary["by_category"].items():
        rate = f"{s['passed'] / s['total'] * 100:.1f}%" if s["total"] else "—"
        lines.append(f"| {cat} | {s['total']} | {s['passed']} | {rate} |")
    rate_pct = f"{summary['rate'] * 100:.1f}%"
    lines.append(f"| **总体** | **{summary['total']}** | "
                 f"**{summary['passed']}** | **{rate_pct}** |")
    lines.append("")

    if len(runs) > 1:
        lines.append("## 轮次历史（工具描述迭代）")
        lines.append("")
        lines.append("| 轮次 | 模式 | 通过率 | 明确 | 口语 | 易混淆 |")
        lines.append("|---|---|---|---|---|---|")
        for r in runs:
            cat = r.get("by_category", {})
            def _p(c):
                s = cat.get(c, {})
                return f"{s.get('passed', 0)}/{s.get('total', 0)}"
            m = "LLM" if r.get("mode") == "llm" else "基线"
            lines.append(f"| {r.get('round')} | {m} | "
                         f"{r.get('rate', 0) * 100:.1f}% | "
                         f"{_p('明确')} | {_p('口语')} | {_p('易混淆')} |")
        lines.append("")

    failures = [r for r in results if not r["pass"]]
    lines.append("## 失败题目清单与原因分析")
    lines.append("")
    if not failures:
        lines.append(f"本轮无失败题目，{len(results)} 问全部通过。")
    else:
        lines.append(f"共 {len(failures)} 题失败：")
        lines.append("")
        lines.append("| # | 类别 | 问题 | 期望 | 实际 | 原因 |")
        lines.append("|---|---|---|---|---|---|")
        for r in failures:
            exp = r["expected"]
            exp_s = f"{exp['tool']} {json.dumps(exp.get('params', {}), ensure_ascii=False)}"
            pred = r["predicted"]
            pred_s = (f"{pred.get('tool', '—')} "
                      f"{json.dumps(pred.get('params', {}), ensure_ascii=False)}"
                      if pred else "—（无输出）")
            lines.append(f"| {r['id']} | {r['category']} | {r['question']} "
                         f"| {exp_s} | {pred_s} | {r['reason']} |")
        lines.append("")
        # 简要归类原因
        tool_err = [r for r in failures if r["reason"].startswith("选错工具")]
        param_err = [r for r in failures if not r["reason"].startswith(("选错工具", "输出了未知", "API"))]
        api_err = [r for r in failures if r["reason"].startswith("API")]
        lines.append("原因归类：")
        if tool_err:
            pairs = Counter(f"{r['expected']['tool']} → {r['predicted'].get('tool', '?')}"
                            for r in tool_err)
            detail = "、".join(f"{k}（{v} 题）" for k, v in pairs.most_common())
            lines.append(f"- 选错工具 {len(tool_err)} 题：{detail}")
        if param_err:
            keys = Counter(r["reason"].split("：")[0] for r in param_err)
            detail = "、".join(f"{k}（{v} 题）" for k, v in keys.most_common())
            lines.append(f"- 参数不符 {len(param_err)} 题：{detail}")
        if api_err:
            lines.append(f"- API 调用失败 {len(api_err)} 题（网络问题，"
                         f"非选型能力问题）")
        lines.append("")

    lines.append("## 结论")
    lines.append("")
    if summary["rate"] >= 0.8:
        lines.append(f"总体通过率 {rate_pct} ≥ 80%，工具描述对宿主选型的引导"
                     "达到验收标准。")
    else:
        lines.append(f"总体通过率 {rate_pct} < 80%，未达验收标准，"
                     "失败原因见上表（如属工具描述歧义，需修改 "
                     "server/tools_register.py 的 docstring 后重测）。")
    if mode == "baseline":
        lines.append("")
        lines.append("> 注意：本轮为关键词路由基线评测（未配置 "
                     "DEEPSEEK_API_KEY 或 API 不可达），**不是 LLM 评测**，"
                     "通过率仅代表规则下界。")
    lines.append("")
    REPORT_PATH.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n报告已写入: {REPORT_PATH}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tests.eval.eval_50",
        description="bizdig-trade 50 问工具选型评测（LLM 模拟宿主 / 关键词基线）")
    parser.add_argument("--baseline", action="store_true",
                        help="强制使用关键词路由基线（不调 LLM）")
    parser.add_argument("--round", type=int, default=1, metavar="N",
                        help="轮次编号（修改工具描述后重测时递增，默认 1）")
    args = parser.parse_args(argv)

    mode = "baseline" if args.baseline else "llm"
    summary = run_eval(mode, args.round)

    print(f"\n总体通过率: {summary['rate'] * 100:.1f}% "
          f"（{summary['passed']}/{summary['total']}）")
    for cat, s in summary["by_category"].items():
        rate = f"{s['passed'] / s['total'] * 100:.1f}%" if s["total"] else "—"
        print(f"  {cat}: {rate}（{s['passed']}/{s['total']}）")
    return 0 if summary["rate"] >= 0.8 else 1


if __name__ == "__main__":
    sys.exit(main())
