#!/usr/bin/env python
"""构建中国《进出口税则》中文品名字典 data/export/cn_tariff.json。

税则每年更新一次，更新时依次执行以下三步（项目根目录）：

    python -m tools.build_cn_tariff parse  <进出口税则PDF>      # 1. 解析财政部税则 PDF -> data/export/_tariff_lines8.json
    python -m tools.build_cn_tariff crawl10                     # 2. 抓取 10 位海关商品编号的中文名称 -> data/export/_tariff_code10.jsonl
    python -m tools.build_cn_tariff build                       # 3. 合并生成 cn_tariff.json（并删除两个中间文件）

crawl10 结束时输出抓取失败（品名为空）的编号数量与清单，有失败时以状态码 1 退出；
失败的编号已以空名称写入中间文件，重新运行 crawl10 会自动重试。

数据来源：
    - 8 位税则号列及品名：国务院关税税则委员会《中华人民共和国进出口税则》（PDF 进口税则部分），
      发布页 https://gss.mof.gov.cn/gzdt/zhengcefabu/ （每年 12 月发布次年税则）
    - 10 位海关商品编号及品名：hsciq.com 公开编码页（第三方整理，运行 build 时会逐条核对
      其前 8 位是否存在于税则 PDF 中，不存在的剔除）
"""

from __future__ import annotations

import gzip
import html
import json
import re
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data" / "export"
OUT_PATH = DATA_DIR / "cn_tariff.json"
LINES8_PATH = DATA_DIR / "_tariff_lines8.json"
CODE10_PATH = DATA_DIR / "_tariff_code10.jsonl"

HSCIQ_BASE = "https://www.hsciq.com/HSCN/Code/"
HSCIQ_SITEMAPS = ("sitemap-hscn-codes-0001.xml.gz", "sitemap-hscn-codes-0002.xml.gz")
HSCIQ_TITLE_SUFFIX = re.compile(r"的CIQ代码,申报要素_中国海关编码_HSCIQ\s*$")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"

ROW_RE = re.compile(r"^(?:(\d{1,5})\s+)?(\d{4}\.\d{2,4})\s+(-*)(.*)$")
EX_RE = re.compile(r"^ex(\d{8})\s*(.*)$")
HEAD_RE = re.compile(r"^(\d{2}\.\d{2})$")
SUBCH_RE = re.compile(r"^第[一二三四五六七八九十]+分章")
CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def cn_chapter_to_int(title: str) -> int:
    """"第八十五章 ..." -> 85，"第九十七章 ..." -> 97。"""
    num = re.match(r"^第([一二三四五六七八九十]+)章", title).group(1)
    if "十" in num:
        tens, _, ones = num.partition("十")
        return (CN_NUM.get(tens, 1) if tens else 1) * 10 + CN_NUM.get(ones, 0)
    return CN_NUM[num]


def parse(pdf_path: str) -> None:
    """步骤 1：解析税则 PDF 的进口税则部分，输出 8 位税则号列 + 中文品名 + 层级路径。"""
    import fitz  # PyMuPDF，仅构建字典时需要

    doc = fitz.open(pdf_path)
    toc = doc.get_toc()
    chapters = [(page - 1, cn_chapter_to_int(title), " ".join(title.split()))
                for _, title, page in toc if re.match(r"^第[一二三四五六七八九十]+章", title)]
    start = chapters[0][0]
    end = next((p - 1 for _, t, p in toc if t.startswith("出口税则")), doc.page_count)

    out = []
    ch_i = 0
    heading, head_name, sub = "", "", []
    pending = None
    for pno in range(start, end):
        while ch_i + 1 < len(chapters) and chapters[ch_i + 1][0] <= pno:
            ch_i += 1
        ch_num, ch_title = chapters[ch_i][1], chapters[ch_i][2]
        page = doc[pno]
        width, bottom = page.rect.width, page.rect.height - 70
        rows = []
        for block in page.get_text("dict")["blocks"]:
            for line in block.get("lines", []):
                x0, y0 = line["bbox"][0], line["bbox"][1]
                text = "".join(s["text"] for s in line["spans"]).strip()
                if text and x0 < width * 0.40 and 80 <= y0 <= bottom:
                    rows.append((round(y0, 1), round(x0, 1), text))
        rows.sort()
        last_y = None  # 上一行号列/品目/续行的纵坐标
        for y0, x0, text in rows:
            m = ROW_RE.match(text)
            if m and x0 < width * 0.14:
                code8, dashes, name = m.group(2).replace(".", ""), m.group(3), m.group(4).strip()
                rec = {"code8": code8, "name": name, "path": "".join(s[1] for s in sub if s[0] < len(dashes)),
                       "heading_name": "".join(head_name), "chapter": ch_num, "chapter_title": ch_title}
                out.append(rec)
                pending, last_y = len(out) - 1, y0
                continue
            m = EX_RE.match(text)
            if m and x0 < width * 0.14:
                # ex 行：暂定税率商品，品名作为其 8 位号列所在 HS6 的补充名称
                out.append({"code8": m.group(1), "name": m.group(2).strip(),
                            "path": "".join(s[1] for s in sub), "heading_name": "".join(head_name),
                            "chapter": ch_num, "chapter_title": ch_title, "ex": True})
                pending, last_y = len(out) - 1, y0
                continue
            if HEAD_RE.match(text) and x0 < width * 0.14:
                heading, head_name, sub, pending = text, [], [], "head"
                last_y = y0
                continue
            if x0 < width * 0.15:
                continue  # 序号独占一行等无关内容
            if x0 < width * 0.182:
                # 续行必须紧跟上一行（行距 ≤16pt）：章注、子目注释等说明文字虽在同一缩进带，
                # 但与上一行相隔较远（或缩进更深），不能并入号列品名
                adjacent = last_y is not None and 0 <= y0 - last_y <= 16
                if SUBCH_RE.match(text):
                    sub, pending = [(0, text)], None
                elif text.startswith("-"):
                    n = len(text) - len(text.lstrip("-"))
                    sub, pending = [s for s in sub if s[0] < n] + [(n, text.lstrip("-").strip())], None
                elif adjacent and pending == "head":
                    head_name.append(text)
                    last_y = y0
                elif adjacent and isinstance(pending, int):
                    out[pending]["name"] += text
                    last_y = y0
    LINES8_PATH.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    print(f"[parse] {len(out)} 条 8 位税则号列 -> {LINES8_PATH}")


def _fetch(url: str, stop_at_title: bool = False) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9"})
    with urllib.request.urlopen(req, timeout=40) as r:
        if not stop_at_title:
            return r.read().decode("utf-8", "replace")
        buf = b""
        while len(buf) < 65536:  # 只读到 </title> 即止，避免下载整页
            chunk = r.read(2048)
            if not chunk:
                break
            buf += chunk
            if b"</title>" in buf:
                break
    return buf.decode("utf-8", "replace")


def report_crawl10_failures(records: list[dict]) -> int:
    """输出一轮 crawl10 的抓取失败（品名为空）情况，返回失败数量。

    records 为本轮抓取结果 [{"code10": ..., "name": ...}, ...]；返回值非 0 时
    命令以状态码 1 退出。
    """
    failed = [rec["code10"] for rec in records if not rec.get("name")]
    if failed:
        print(f"[crawl10] 抓取失败 {len(failed)} 个"
              "（品名为空，已写入中间文件；重新运行 crawl10 会自动重试）：", flush=True)
        print(" ".join(failed), flush=True)
    else:
        print("[crawl10] 抓取失败 0 个", flush=True)
    return len(failed)


def crawl10(workers: int = 4) -> int:
    """步骤 2：抓取 10 位海关商品编号的中文名称（可重复执行，已抓取的编号自动跳过）。

    返回本轮抓取失败（品名为空）的编号数量，0 表示全部成功。
    """
    codes: set[str] = set()
    for name in HSCIQ_SITEMAPS:
        with urllib.request.urlopen(urllib.request.Request(HSCIQ_BASE.rsplit("/", 2)[0] + "/" + name,
                                                           headers={"User-Agent": UA}), timeout=60) as r:
            codes |= set(re.findall(r"/HSCN/Code/(\d{10})", gzip.decompress(r.read()).decode("utf-8", "replace")))
    done = set()
    if CODE10_PATH.exists():
        for line in CODE10_PATH.read_text(encoding="utf-8").splitlines():
            rec = json.loads(line)
            if rec.get("name"):
                done.add(rec["code10"])
    todo = sorted(codes - done)
    print(f"[crawl10] 共 {len(codes)} 个编号，已完成 {len(done)}，待抓取 {len(todo)}", flush=True)
    lock = threading.Lock()

    def work(code: str) -> dict:
        rec = {"code10": code, "name": ""}
        for attempt in range(3):
            try:
                page = _fetch(HSCIQ_BASE + code, stop_at_title=True)
                title = html.unescape((re.search(r"<title>(.*?)</title>", page, re.S) or [None, ""])[1])
                title = HSCIQ_TITLE_SUFFIX.sub("", title).strip()
                if title.startswith(code):
                    rec["name"] = title[len(code):].strip()
                break
            except Exception:
                time.sleep(1.5 * (attempt + 1))
        with lock:
            with open(CODE10_PATH, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return rec

    t0 = time.time()
    records: list[dict] = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for i, rec in enumerate(ex.map(work, todo), 1):
            records.append(rec)
            if i % 500 == 0:
                print(f"[crawl10] {i}/{len(todo)}  {time.time() - t0:.0f}s", flush=True)
    print(f"[crawl10] 完成 -> {CODE10_PATH}")
    return report_crawl10_failures(records)


def build() -> None:
    """步骤 3：合并 8 位税则号列与 10 位商品编号，生成 cn_tariff.json。"""
    lines = json.loads(LINES8_PATH.read_text(encoding="utf-8"))
    codes10: dict[str, str] = {}
    if CODE10_PATH.exists():
        for line in CODE10_PATH.read_text(encoding="utf-8").splitlines():
            rec = json.loads(line)
            if rec.get("name"):
                codes10[rec["code10"]] = rec["name"]

    valid8 = {ln["code8"] for ln in lines}
    chapters: dict[str, dict] = {}
    hs6: dict[str, dict] = {}
    for ln in lines:
        code8 = ln["code8"]
        ch = f"{ln['chapter']:02d}"
        chapters.setdefault(ch, {"title": ln["chapter_title"], "headings": []})
        if code8[:4] not in chapters[ch]["headings"]:
            chapters[ch]["headings"].append(code8[:4])
        entry = hs6.setdefault(code8[:6], {"chapter": ch, "heading_name": ln["heading_name"], "lines": []})
        if ln.get("ex"):
            name = ln["path"] + ln["name"]
            if name not in entry.setdefault("ex_names", []):
                entry["ex_names"].append(name)
            continue
        if ln["path"] + ln["name"] not in [x["path"] + x["name"] for x in entry["lines"]]:
            entry["lines"].append({"code8": code8, "path": ln["path"], "name": ln["name"]})

    dropped = 0
    for code10, name in codes10.items():
        entry = hs6.get(code10[:6])
        if entry is None or code10[:8] not in valid8:
            dropped += 1  # 第三方数据滞后于当年税则的编号
            continue
        entry.setdefault("codes10", {})[code10] = name

    meta = {
        "edition_note": "8 位税则号列/品名：国务院关税税则委员会《中华人民共和国进出口税则》进口税则；"
                        "10 位商品编号/品名：hsciq.com 公开编码页（第三方整理，前 8 位已与税则核对）",
        "source_pdf": "https://gss.mof.gov.cn/gzdt/zhengcefabu/",
        "source_code10": "https://www.hsciq.com/HSCN/Code/",
        "built_at": time.strftime("%Y-%m-%d"),
        "stats": {"lines8": len(lines), "hs6": len(hs6), "codes10_kept": len(codes10) - dropped,
                  "codes10_dropped": dropped},
    }
    OUT_PATH.write_text(json.dumps({"_meta": meta, "chapters": chapters, "hs6": hs6},
                                   ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    LINES8_PATH.unlink(missing_ok=True)
    CODE10_PATH.unlink(missing_ok=True)
    print(f"[build] {meta['stats']} -> {OUT_PATH} ({OUT_PATH.stat().st_size / 1024:.0f} KB)")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "build"
    if cmd == "parse":
        parse(sys.argv[2])
    elif cmd == "crawl10":
        if crawl10(int(sys.argv[2]) if len(sys.argv) > 2 else 4):
            sys.exit(1)  # 有抓取失败的编号
    elif cmd == "build":
        build()
    else:
        sys.exit(__doc__)
