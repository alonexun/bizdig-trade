#!/usr/bin/env python
"""把根目录 skills/ 的三份方法论文档生成 WorkBuddy Connector 技能包。

从 skills/SKILL_*.md 读取方法论文档，注入 YAML frontmatter 后写入
connector/skills/<kebab-name>/SKILL.md。幂等：重复运行覆盖生成结果。

用法（项目根目录）：
    python -m tools.build_connector_skills

修改根目录 skills/ 的方法论文档后，请重新运行本脚本同步 Connector 包。
"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "skills"
DST_DIR = REPO_ROOT / "connector" / "skills"

# 源文件名 → (技能目录名 kebab-case, frontmatter description)
SKILL_MAP = {
    "SKILL_出口市场调研.md": (
        "export-market-research",
        "出口目标市场选择与评估方法论：市场粗筛、六维评分、生命周期定位与置信度标注",
    ),
    "SKILL_货源与供应链.md": (
        "sourcing-supply-chain",
        "货源与供应链调研方法论：产业集群定位、内外贸对比、货源城市清单验证",
    ),
    "SKILL_客户开发与地缘风险.md": (
        "customer-dev-geo-risk",
        "客户开发与地缘风险方法论：客户类型画像、开发渠道与逐国风险检索清单",
    ),
}


def build() -> None:
    for src_name, (kebab, description) in SKILL_MAP.items():
        src = SRC_DIR / src_name
        if not src.exists():
            raise FileNotFoundError(f"缺少源方法论文档: {src}")
        body = src.read_text(encoding="utf-8")
        frontmatter = (
            "---\n"
            f"name: {kebab}\n"
            f"description: {description}\n"
            "version: 1.0.0\n"
            "author: alonexun\n"
            "---\n\n"
        )
        dst = DST_DIR / kebab / "SKILL.md"
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(frontmatter + body, encoding="utf-8")
        print(f"生成 {dst.relative_to(REPO_ROOT)}")


if __name__ == "__main__":
    build()
