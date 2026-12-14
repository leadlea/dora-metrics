#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
template/ のファイルを tools/runbook_template.html に埋め込み、配布用の runbook.html を作る。

  {{FILE:パス}}   template/パス の中身（HTML の特殊文字をエスケープして入れる）
  {{LINES:パス}}  template/パス の行数
  {{SAMPLE}}      単体テストの合成データで集計した表（HTML）

書き出した後に、埋め込んだコードが template/ の中身と1文字も違わないかを確かめる。違えば終了コード 1 で止まる。

実行（リポジトリのルートで）
  python3 tools/build_runbook.py           # runbook.html を書き出す
  python3 tools/build_runbook.py --check   # 書き出さずに、今の runbook.html が template/ と同じかだけを確かめる（CI 用）
"""
import argparse
import html
import os
import re
import sys
from html.parser import HTMLParser

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, 'template')
TEMPLATE = os.path.join(ROOT, 'tools', 'runbook_template.html')
OUT = os.path.join(ROOT, 'runbook.html')


def read(rel):
    with open(os.path.join(SRC, rel), encoding='utf-8') as f:
        return f.read()


def md_tables_to_html(md):
    """dora_metrics.render() が出す Markdown の表だけを HTML の表にする"""
    out, rows = [], []

    def flush():
        if rows:
            head, body = rows[0], rows[2:]
            out.append('<table><thead><tr>' + ''.join(f'<th>{html.escape(c)}</th>' for c in head) + '</tr></thead><tbody>'
                       + ''.join('<tr>' + ''.join(f'<td>{html.escape(c)}</td>' for c in r) + '</tr>' for r in body)
                       + '</tbody></table>')
            rows.clear()

    for line in md.splitlines():
        if line.startswith('|'):
            rows.append([c.strip(' ') for c in line.strip().strip('|').split('|')])   # 全角の空白（字下げ）は残す
        else:
            flush()
    flush()
    return '\n'.join(out)


def sample():
    sys.path.insert(0, os.path.join(SRC, '.github', 'dora'))
    import dora_metrics as d
    import test_dora_metrics as t
    results = {}
    for spec in ('前半=2026-10-01..2026-10-07', '後半=2026-10-08..2026-10-14'):
        name, _, st, en = d.parse_period(spec, 'o/r')
        results[name] = d.compute(t.DATA, st, en)
    return md_tables_to_html(d.render(results))


class CodeGrabber(HTMLParser):
    """<code id="f-…"> の中身（実体参照を戻した文字列）を集める"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.cur, self.codes = None, {}

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == 'code' and a.get('id', '').startswith('f-'):
            self.cur = a['id']
            self.codes[self.cur] = ''

    def handle_endtag(self, tag):
        if tag == 'code':
            self.cur = None

    def handle_data(self, data):
        if self.cur:
            self.codes[self.cur] += data


def build():
    """runbook.html の中身と、埋め込んだ code の id と元のパスの対応を返す"""
    with open(TEMPLATE, encoding='utf-8') as f:
        tpl = f.read()

    def repl(m):
        kind, rel = m.group(1), m.group(2)
        text = read(rel)
        if kind == 'LINES':
            return str(text.count('\n') + (0 if text.endswith('\n') else 1))
        return html.escape(text, quote=False)

    embedded = {m.group(1): m.group(2)
                for m in re.finditer(r'<code id="(f-[\w-]+)">\{\{FILE:([^}]+)\}\}</code>', tpl)}
    tpl = tpl.replace('{{SAMPLE}}', sample())   # ファイルを埋め込む前に置き換える（埋め込んだ中身を書き換えないため）
    out = re.sub(r'\{\{(FILE|LINES):([^}]+)\}\}', repl, tpl)   # 1回で置き換えるので、埋め込んだ中身は読み直さない
    return out, embedded


def verify(out, embedded):
    g = CodeGrabber()
    g.feed(out)
    bad = [cid for cid, rel in embedded.items() if g.codes.get(cid) != read(rel)]
    if bad or not embedded:
        sys.exit(f'埋め込んだコードが元のファイルと違います: {bad or "埋め込みなし"}')


def main():
    ap = argparse.ArgumentParser(description='runbook.html を作る')
    ap.add_argument('--check', action='store_true', help='書き出さずに、今の runbook.html が最新かを確かめる')
    a = ap.parse_args()
    out, embedded = build()
    verify(out, embedded)
    if a.check:
        with open(OUT, encoding='utf-8') as f:
            if f.read() != out:
                sys.exit('runbook.html が template/ と合っていません。python3 tools/build_runbook.py で作り直してください')
        print(f'runbook.html は最新です（埋め込み {len(embedded)} ファイル）')
        return
    with open(OUT, 'w', encoding='utf-8') as f:
        f.write(out)
    print(f'書き出し: {OUT}（{len(out.encode("utf-8")):,} バイト）')
    for cid, rel in embedded.items():
        print(f'  一致: template/{rel}（id={cid}）')


if __name__ == '__main__':
    main()
