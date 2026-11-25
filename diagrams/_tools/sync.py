#!/usr/bin/env python3
"""手書きの SVG の図に、共通の CSS（common.css）を埋め込む。

SVG を <img> として表示すると外部の CSS を読めないので、色の変数とフォントを各ファイルに複製する。
各 SVG の <style> の中で /* BEGIN COMMON */ から /* END COMMON */ までを common.css の中身で置き換え、
置き換えたあとのファイルが XML として読めるかを確かめる。印の無い SVG（d2 が出力したもの）は対象にしない。

    python3 -I diagrams/_tools/sync.py          # 置き換える
    python3 -I diagrams/_tools/sync.py --check  # 書き換えず、古いファイルがあれば名前を出して終了コード 1

新しい図を書くときは、<style> の先頭に次の 2 行を置いてから実行する。

    /* BEGIN COMMON */
    /* END COMMON */
"""
import pathlib
import re
import sys
import xml.dom.minidom

TOOLS = pathlib.Path(__file__).resolve().parent
DIAGRAMS = TOOLS.parent
BLOCK = re.compile(r"/\* BEGIN COMMON \*/.*?/\* END COMMON \*/", re.S)


def main() -> int:
    check = "--check" in sys.argv[1:]
    css = (TOOLS / "common.css").read_text()
    block = "/* BEGIN COMMON */\n" + css + "/* END COMMON */"
    stale, broken = [], []
    for f in sorted(DIAGRAMS.rglob("*.svg")):
        text = f.read_text()
        if "/* BEGIN COMMON */" not in text:
            continue
        new = BLOCK.sub(lambda _: block, text)
        try:
            xml.dom.minidom.parseString(new.encode())
        except Exception as e:  # XML として壊れている図は、どのモードでも報告する
            broken.append(f"{f.relative_to(DIAGRAMS)}: {e}")
            continue
        if new != text:
            stale.append(str(f.relative_to(DIAGRAMS)))
            if not check:
                f.write_text(new)
    for b in broken:
        print("XML のエラー:", b)
    for s in stale:
        print(("古い: " if check else "更新: ") + s)
    if broken or (check and stale):
        return 1
    if check:
        print("diagrams: 共通の CSS は最新")
    return 0


if __name__ == "__main__":
    sys.exit(main())
