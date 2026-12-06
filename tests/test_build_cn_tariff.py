"""税则品名字典构建脚本（tools/build_cn_tariff.py）测试
=====================================================
只覆盖 crawl10 的失败统计，全程不联网、不写仓库 data/：
  1. 统计函数：用假抓取结果（其中 3 个失败）检查输出的失败数量与编号清单
  2. 离线跑完整 crawl10：用假的编码页响应，失败项以空名称落盘并返回失败数量
  3. 命令行入口：有失败时以状态码 1 退出，全部成功时正常退出
"""
import gzip
import json
import runpy
import shutil
import sys
import urllib.request

import pytest

from tools import build_cn_tariff

CODES = ("0101010101", "0101010102", "0101010103", "0101020101", "0101020102")
FAILING = {"0101010102", "0101020101", "0101020102"}   # 编码页返回异常标题（如访问验证页）


class _FakeResponse:
    """urlopen 的假返回值：只需支持 with 与 read()。"""

    def __init__(self, payload: bytes):
        self._payload = payload

    def read(self, *args):
        data, self._payload = self._payload, b""
        return data

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _install_fake_site(monkeypatch, failing=FAILING) -> list[str]:
    """用假站点替换 urlopen：站点地图返回 CODES，编号在 failing 里的编码页标题异常。

    返回本次收到的请求 URL 列表（用于确认没有发出其他请求）。
    """
    urls: list[str] = []

    def fake_urlopen(req, timeout=None):
        url = req.full_url if isinstance(req, urllib.request.Request) else str(req)
        urls.append(url)
        if url.endswith(".xml.gz"):
            body = "".join(f"<loc>{build_cn_tariff.HSCIQ_BASE}{code}</loc>" for code in CODES)
            return _FakeResponse(gzip.compress(body.encode("utf-8")))
        code = url.rsplit("/", 1)[1]
        title = "访问验证" if code in failing else f"{code}某种商品的CIQ代码,申报要素_中国海关编码_HSCIQ"
        return _FakeResponse(f"<html><head><title>{title}</title></head><body></body></html>"
                             .encode("utf-8"))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    return urls


# ── 1. 统计函数 ──

def test_report_crawl10_failures_lists_failed_codes(capsys):
    """假抓取结果 5 条、其中 3 条品名为空：输出失败数量 3 与对应编号清单，返回 3。"""
    records = [
        {"code10": "0101010101", "name": "改良种用野马"},
        {"code10": "0101010102", "name": ""},
        {"code10": "0101010103", "name": "改良种用驴"},
        {"code10": "0101020101", "name": ""},
        {"code10": "0101020102", "name": ""},
    ]

    assert build_cn_tariff.report_crawl10_failures(records) == 3

    out = capsys.readouterr().out
    assert "抓取失败 3 个" in out
    assert out.strip().splitlines()[-1].split() == ["0101010102", "0101020101", "0101020102"]


def test_report_crawl10_failures_without_failures(capsys):
    """全部成功时输出失败 0 个，返回 0，不输出编号清单。"""
    records = [{"code10": "0101010101", "name": "改良种用野马"}]

    assert build_cn_tariff.report_crawl10_failures(records) == 0
    assert build_cn_tariff.report_crawl10_failures([]) == 0

    out = capsys.readouterr().out
    assert "抓取失败 0 个" in out and "0101010101" not in out


# ── 2. 离线跑完整 crawl10 ──

def test_crawl10_offline_counts_failures(tmp_path, monkeypatch, capsys):
    """失败的编号以空名称写入中间文件；返回失败数量并输出数量与清单。"""
    urls = _install_fake_site(monkeypatch)
    monkeypatch.setattr(build_cn_tariff, "CODE10_PATH", tmp_path / "_tariff_code10.jsonl")

    assert build_cn_tariff.crawl10(workers=2) == 3

    lines = (tmp_path / "_tariff_code10.jsonl").read_text(encoding="utf-8").splitlines()
    names = {rec["code10"]: rec["name"] for rec in map(json.loads, lines)}
    assert names == {code: ("" if code in FAILING else "某种商品") for code in CODES}

    out = capsys.readouterr().out
    assert "抓取失败 3 个" in out
    assert out.strip().splitlines()[-1].split() == ["0101010102", "0101020101", "0101020102"]
    # 只请求了 2 个站点地图与 5 个编码页
    assert sorted(urls) == sorted(
        [f"https://www.hsciq.com/HSCN/{name}" for name in build_cn_tariff.HSCIQ_SITEMAPS]
        + [build_cn_tariff.HSCIQ_BASE + code for code in CODES])


# ── 3. 命令行入口的退出码 ──

def _run_cli(tmp_path, monkeypatch, argv: list[str]) -> None:
    """以 __main__ 方式运行脚本副本：其数据目录随之落在 tmp_path，不触碰仓库 data/。"""
    script = tmp_path / "tools" / "build_cn_tariff.py"
    script.parent.mkdir()
    (tmp_path / "data" / "export").mkdir(parents=True)
    shutil.copy(build_cn_tariff.__file__, script)
    monkeypatch.setattr(sys, "argv", ["build_cn_tariff.py", *argv])
    runpy.run_path(str(script), run_name="__main__")


def test_crawl10_command_exits_1_when_fetch_failed(tmp_path, monkeypatch, capsys):
    """有抓取失败：命令以状态码 1 退出，并输出失败数量与清单。"""
    _install_fake_site(monkeypatch)

    with pytest.raises(SystemExit) as exc:
        _run_cli(tmp_path, monkeypatch, ["crawl10", "2"])

    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "抓取失败 3 个" in out
    assert out.strip().splitlines()[-1].split() == ["0101010102", "0101020101", "0101020102"]
    assert (tmp_path / "data" / "export" / "_tariff_code10.jsonl").exists()


def test_crawl10_command_exits_0_without_failures(tmp_path, monkeypatch):
    """全部抓取成功：命令正常结束（退出码 0）。"""
    _install_fake_site(monkeypatch, failing=set())

    _run_cli(tmp_path, monkeypatch, ["crawl10"])        # 未调用 sys.exit

    names_file = tmp_path / "data" / "export" / "_tariff_code10.jsonl"
    assert len(names_file.read_text(encoding="utf-8").splitlines()) == len(CODES)
