"""生成知识库卡片使用的思源宋体子集（woff2）。

输入：系统已安装的 Noto Serif SC 可变字体（SIL OFL 1.1，可随软件分发）。
处理：字重轴裁到 400–600；字符集取 ASCII、常用中文标点、GB2312 一级汉字，
      以及本地知识库标题与简介中出现的全部字符。
输出：app/ui/fonts/NotoSerifSC-Subset.woff2

用法：python tools/build_serif_subset.py [--font 路径] [--db 路径]
依赖：fonttools、brotli（仅生成时需要，产品运行时不依赖）。
"""
from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

CORE_ROOT = Path(__file__).resolve().parents[1]
PRODUCT_ROOT = CORE_ROOT.parents[2]
DEFAULT_FONT = Path(r"C:\Windows\Fonts\NotoSerifSC-VF.ttf")
DEFAULT_DB = PRODUCT_ROOT / "local" / "knowledge.db"
OUTPUT = CORE_ROOT / "app" / "ui" / "fonts" / "NotoSerifSC-Subset.woff2"

PUNCTUATION = "，。、；：？！“”‘’（）《》〈〉【】「」『』—…·～￥％＋－＝／＃＠＆｜"


def gb2312_level1() -> str:
    chars = []
    for high in range(0xB0, 0xD8):
        for low in range(0xA1, 0xFF):
            try:
                chars.append(bytes([high, low]).decode("gb2312"))
            except UnicodeDecodeError:
                continue
    return "".join(chars)


def library_text(db_path: Path) -> str:
    if not db_path.exists():
        return ""
    connection = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    try:
        rows = connection.execute(
            "select coalesce(title, ''), coalesce(introduction, '') from content_items"
        ).fetchall()
    finally:
        connection.close()
    return "".join(title + introduction for title, introduction in rows)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--font", type=Path, default=DEFAULT_FONT)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    args = parser.parse_args()

    text = "".join(chr(code) for code in range(0x20, 0x7F)) + PUNCTUATION
    text += gb2312_level1() + library_text(args.db)
    codepoints = sorted({ord(char) for char in text if not char.isspace() or char == " "})

    font = TTFont(args.font)
    options = subset.Options()
    options.layout_features = ["*"]
    options.name_IDs = ["*"]
    options.notdef_outline = True
    subsetter = subset.Subsetter(options)
    subsetter.populate(unicodes=codepoints)
    subsetter.subset(font)
    font = instancer.instantiateVariableFont(font, {"wght": (400, 600)})

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    font.flavor = "woff2"
    font.save(OUTPUT)
    print(f"{len(codepoints)} codepoints -> {OUTPUT} ({OUTPUT.stat().st_size / 1024:.0f} KB)")


if __name__ == "__main__":
    main()
