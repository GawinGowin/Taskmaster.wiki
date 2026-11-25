#!/bin/bash
# SVG の図を <img> として表示し、ライトとダークの画面を撮る。
#
#   diagrams/_tools/shot.sh <svg>...
#   SHOT_DIR=<出力先> diagrams/_tools/shot.sh <svg>...   # 既定は mktemp -d で作るディレクトリ
#
# 幅 860px の HTML に <img> で並べ、google-chrome --headless=new で撮って light.png と dark.png のパスを出力する。
# ダークは --force-dark-mode で prefers-color-scheme: dark にする。
#
# ページは file:// で開く。raw.githubusercontent.com が付ける CSP（default-src 'none'; style-src 'unsafe-inline'; sandbox）
# は再現していない。ローカルの HTTP サーバーから返すと、headless Chrome が何も出力しないまま止まった（Chrome 156、Linux）。
# <img> の SVG はもともとスクリプトも外部の資源も読まないので、手書きの図の確認には差が出ない。
set -euo pipefail
[ $# -ge 1 ] || { echo "usage: $0 <svg>..." >&2; exit 2; }
out=${SHOT_DIR:-$(mktemp -d)}
mkdir -p "$out"
exec python3 -I - "$out" "$@" <<'PY'
import html, pathlib, re, subprocess, sys

out = pathlib.Path(sys.argv[1])
files = [pathlib.Path(p).resolve() for p in sys.argv[2:]]
WIDTH = 860

def scaled_height(f):
    head = f.read_text()[:400]
    h = re.search(r'\bheight="(\d+(?:\.\d+)?)"', head)
    w = re.search(r'\bwidth="(\d+(?:\.\d+)?)"', head)
    return float(h.group(1)) * WIDTH / float(w.group(1)) if h and w else 600

parts = ['<!doctype html><meta charset="utf-8"><meta name="color-scheme" content="light dark">'
         f'<style>body{{margin:16px;background:Canvas;color:CanvasText;font:12px sans-serif;width:{WIDTH}px}}'
         f'img{{display:block;width:{WIDTH}px;margin:4px 0 20px}}</style>']
for f in files:
    parts.append(f'<div>{html.escape(f.name)}</div><img src="{f.as_uri()}">')
page = out / "view.html"
page.write_text("".join(parts))
total = int(sum(scaled_height(f) + 40 for f in files) + 40)

for mode, flags in (("light", []), ("dark", ["--force-dark-mode"])):
    png = out / f"{mode}.png"
    subprocess.run(["timeout", "60", "google-chrome", "--headless=new", "--disable-gpu", "--hide-scrollbars",
                    *flags, f"--window-size={WIDTH + 40},{total}", f"--screenshot={png}", page.as_uri()],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print(png)
PY
