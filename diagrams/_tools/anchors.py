"""wiki のページ間リンクとページ内リンクの行き先が実在するかを確かめる。

    python3 -I anchors.py <wiki のディレクトリ>

`[文](Page#アンカー)`、`[文](#アンカー)`、`[文](Page)` を拾い、行き先のページと見出しのアンカーがあるかを見る。
アンカーは GitHub の作り方に合わせる。小文字にし、文字・数字・結合文字・下線・空白・ハイフン以外を消し、空白をハイフンにする。
同じページで同じアンカーが 2 回目に出たら `-1` を付ける。コードブロックの中の見出しとリンクは数えない。
節を別のページへ移したあとに回す。見つからないリンクを 1 行ずつ出し、最後に件数を出す。0 件でなければ終了コード 1。
"""
import os, re, sys, unicodedata

W = sys.argv[1]

def slug(h):
    h = re.sub(r'<[^>]+>', '', h).strip().lower()
    keep = (ch for ch in h if ch in ' -' or unicodedata.category(ch)[0] in 'LNM' or unicodedata.category(ch) == 'Pc')
    return ''.join(keep).replace(' ', '-')

pages = {}
for f in os.listdir(W):
    if not f.endswith('.md'):
        continue
    text = re.sub(r'```.*?```', '', open(os.path.join(W, f), encoding='utf-8').read(), flags=re.S)
    seen, anchors = {}, set()
    for m in re.finditer(r'^#{1,6} (.+)$', text, re.M):
        a = slug(m.group(1))
        k = seen.get(a, 0)
        seen[a] = k + 1
        anchors.add(a if k == 0 else f'{a}-{k}')
    pages[f[:-3]] = (anchors, text)

bad = 0
for name, (_, text) in sorted(pages.items()):
    for m in re.finditer(r'\]\(([A-Z][A-Za-z0-9-]*)?#([^)]+)\)', text):
        page, a = m.group(1) or name, m.group(2)
        if page not in pages:
            print(f'{name}: ページが無い: {page}')
            bad += 1
        elif a not in pages[page][0]:
            print(f'{name}: アンカーが無い: {page}#{a}')
            bad += 1
    for m in re.finditer(r'\]\(([A-Z][A-Za-z0-9-]*)\)', text):
        if m.group(1) not in pages:
            print(f'{name}: ページが無い: {m.group(1)}')
            bad += 1
print(f'見つからないリンク: {bad}')
sys.exit(1 if bad else 0)
