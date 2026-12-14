#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
GitHub の実績から、DORA の4指標と PR の回数を集計する。期間を複数指定すると、前後を並べて比べられる。

  デプロイ    DORA_DEPLOY_WORKFLOW（既定 deploy.yml）が、対象ブランチで実行されたもの
  4指標
    デプロイ頻度        期間内に成功したデプロイの回数と、週あたりの回数
    変更のリードタイム  デプロイ対象のコミットの時刻から、その後で最初に成功したデプロイが終わるまで（中央値・p90）
    変更失敗率          取り消し・ホットフィックスの PR のマージ数 ÷ 成功したデプロイの回数
                        参考として、失敗したデプロイ ÷（成功＋失敗）も出す
    復旧時間            取り消し・ホットフィックスの PR を作ってから、マージ後の最初の成功デプロイが終わるまで（中央値）
                        参考として、失敗したデプロイの開始から、次の成功デプロイが終わるまでも出す
  PR・Issue（流れを見る補助の指標）
    PR の作成数・マージ数・マージまでの時間・最初のレビューまでの時間・PR を通さない直接コミットの割合・Issue の起票数と完了数

  GitHub の REST API だけを使う（Python 3.9 以上・標準ライブラリのみ）。
  トークンは環境変数 GITHUB_TOKEN か GH_TOKEN から読む（Actions では自動で渡る）。
  トークンが無いと、公開リポジトリだけを1時間に60回まで読める。

  設定（引数が優先。引数が無ければ環境変数を使う）
    --deploy-workflow  DORA_DEPLOY_WORKFLOW  デプロイのワークフローのファイル名（既定 deploy.yml）
    --deploy-path      DORA_DEPLOY_PATHS     デプロイを起こすパス（環境変数はカンマ区切り）。空なら対象ブランチの全コミットを数える
    --branch           DORA_BRANCH           対象ブランチ。空ならリポジトリの既定ブランチ
  期間の書き方        名前=[owner/repo:]開始日..終了日（日付は UTC）  例）導入後=2026-10-01..2026-12-31

  近似と限界
    リードタイムは「コミット時刻の後で最初に成功したデプロイ」で近似する（コミットの祖先関係は見ない）。
    デプロイの完了時刻は、実行の updated_at を使う。開始から6時間を超えるときは、ジョブの記録から取り直す。
    変更失敗率と復旧時間は、PR のタイトルとラベルの目印（revert・hotfix）から数える。目印の無い失敗は数えられない。

実行例（リポジトリのルートで）
  python3 .github/dora/dora_metrics.py --repo owner/repo --period 直近90日=2026-09-16..2026-12-14
  python3 .github/dora/dora_metrics.py --repo owner/repo --period 前=2026-07-01..2026-09-30 --period 後=2026-10-01..2026-12-31
  python3 .github/dora/dora_metrics.py --load dora-raw.json --period 前=2026-07-01..2026-09-30   # 保存した素データから再集計する
"""
import argparse
import json
import os
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

API = os.environ.get('GITHUB_API_URL', 'https://api.github.com')   # GitHub Enterprise Server では Actions が自動で設定する
MARKS = ('revert', 'hotfix')   # 取り消し・ホットフィックスの目印（タイトルの先頭か、ラベル）
DEFAULT_MAX_LOOKUPS = 300      # PR ごと・コミットごと・実行ごとの補助の問い合わせの上限（API の回数制限を守るため）
JOB_MAX_HOURS = 6              # GitHub ホストのランナーでは、ジョブは6時間で打ち切られる


# ---------------------------------------------------------------- 時刻
def parse_ts(s):
    """GitHub の ISO 8601（末尾 Z）を aware datetime にする（Python 3.9 の fromisoformat は Z を読めない）"""
    if not s:
        return None
    return datetime.fromisoformat(s.replace('Z', '+00:00'))


def iso(dt):
    return dt.strftime('%Y-%m-%dT%H:%M:%SZ')


def hours(a, b):
    return (b - a).total_seconds() / 3600.0


def median(xs):
    return statistics.median(xs) if xs else None


def p90(xs):
    if not xs:
        return None
    xs = sorted(xs)
    k = max(0, min(len(xs) - 1, int(round(0.9 * (len(xs) - 1)))))
    return xs[k]


def parse_period(spec, default_repo):
    """'名前=[owner/repo:]開始..終了' を (名前, repo, 開始, 終了) にする。終了はその日の終わり（UTC）"""
    name, _, rest = spec.partition('=')
    if not rest or '..' not in rest:
        raise ValueError(f'--period は 名前=開始日..終了日 の形で指定してください: {spec}')
    repo = default_repo
    if ':' in rest:
        repo, _, rest = rest.partition(':')
    a, _, b = rest.partition('..')
    start = datetime.fromisoformat(a.strip()).replace(tzinfo=timezone.utc)
    end = datetime.fromisoformat(b.strip()).replace(tzinfo=timezone.utc) + timedelta(days=1) - timedelta(seconds=1)
    if end < start:
        raise ValueError(f'終了日が開始日より前です: {spec}')
    return name.strip(), repo, start, end


def split_paths(s):
    """'infra, src/app/' を ['infra', 'src/app'] にする"""
    return [p.strip().strip('/') for p in (s or '').split(',') if p.strip().strip('/')]


# ---------------------------------------------------------------- GitHub API
class Client:
    RETRY_WAIT = (2, 5, 10)   # 5xx・429 のときに待つ秒数（3回まで再試行する）
    HINTS = {
        401: 'トークンが無効です。',
        403: '権限が足りないか、API の回数制限に達しました。ワークフローの permissions とトークンを確かめてください。',
        404: 'リポジトリ名か、デプロイのワークフローのファイル名（DORA_DEPLOY_WORKFLOW）を確かめてください。',
    }

    def __init__(self, token):
        self.token = token
        self.calls = 0

    def get(self, path, params=None, soft=False):
        """GET する。5xx・429 は待って再試行する。soft=True なら、最後まで失敗しても None を返す（件ごとの補助の問い合わせ用）"""
        url = API + path + ('?' + urllib.parse.urlencode(params) if params else '')
        req = urllib.request.Request(url, headers={
            'Accept': 'application/vnd.github+json',
            'X-GitHub-Api-Version': '2022-11-28',
            'User-Agent': 'dora-metrics',
            **({'Authorization': f'Bearer {self.token}'} if self.token else {}),
        })
        for wait in list(self.RETRY_WAIT) + [None]:
            self.calls += 1
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    return json.load(r)
            except urllib.error.HTTPError as e:
                if (e.code >= 500 or e.code == 429) and wait is not None:
                    time.sleep(wait)
                    continue
                if soft:
                    print(f'警告: 取得できなかったので、除いて続けます（{e.code}）: {url}', file=sys.stderr)
                    return None
                body = e.read().decode('utf-8', 'replace')[:300]
                raise SystemExit(f'GitHub API エラー {e.code}: {url}\n{self.HINTS.get(e.code, "")}\n{body}')

    def pages(self, path, params, key=None, limit=20):
        """100件ずつ順に返す。呼び出し側が途中で止めると、残りのページは取りに行かない"""
        for page in range(1, limit + 1):
            data = self.get(path, {**params, 'per_page': 100, 'page': page})
            items = data[key] if key else data
            yield from items
            if len(items) < 100:
                return


def fetch(client, repo, start, end, workflow='deploy.yml', paths=(), branch=None, max_lookups=DEFAULT_MAX_LOOKUPS):
    """repo の start〜end の素データを集める。集計に要る項目だけを残す"""
    s, e = iso(start), iso(end)
    branch = branch or client.get(f'/repos/{repo}')['default_branch']
    # 失敗から復旧までの組を作るため、デプロイは期間の終わりの14日後まで見る
    e_ext = iso(end + timedelta(days=14))
    runs = [{k: r.get(k) for k in ('id', 'conclusion', 'created_at', 'run_started_at', 'updated_at', 'head_sha', 'event')}
            for r in client.pages(f'/repos/{repo}/actions/workflows/{urllib.parse.quote(workflow)}/runs',
                                  {'branch': branch, 'status': 'completed', 'created': f'{s}..{e_ext}'},
                                  key='workflow_runs')]
    # 実行の updated_at は、完了した後にも変わることがある（数か月前の実行が、最近の日付になっている例がある）。
    # 開始から JOB_MAX_HOURS を超えているときだけ、ジョブの記録から完了時刻を取り直す（古い実行から順に、上限まで）
    lookups = 0
    for r in sorted(runs, key=lambda r: r['created_at']):
        if r['conclusion'] not in ('success', 'failure'):
            continue
        started = r.get('run_started_at') or r['created_at']
        r['completed_at'] = r['updated_at']
        if hours(parse_ts(started), parse_ts(r['updated_at'])) <= JOB_MAX_HOURS:
            continue
        r['completed_at'] = started   # ジョブの記録が取れないときは、開始時刻で代える
        if lookups < max_lookups:
            lookups += 1
            jobs = client.get(f'/repos/{repo}/actions/runs/{r["id"]}/jobs', {'per_page': 100}, soft=True) or {}
            ts = [j['completed_at'] for j in jobs.get('jobs', []) if j.get('completed_at')]
            if ts:
                r['completed_at'] = max(ts)

    # 更新日の新しい順に読み、期間の開始より前に更新された PR が出たら止める。
    # こうすると、期間の前に作られて期間内にマージされた PR も拾える
    prs = []
    for p in client.pages(f'/repos/{repo}/pulls', {'state': 'all', 'sort': 'updated', 'direction': 'desc'}, limit=30):
        if parse_ts(p['updated_at']) < start:
            break
        prs.append({'number': p['number'], 'title': p['title'], 'created_at': p['created_at'],
                    'merged_at': p['merged_at'], 'closed_at': p['closed_at'], 'base': p['base']['ref'],
                    'labels': [x['name'] for x in p.get('labels', [])], 'first_review_at': None})
    created_in = sorted((p for p in prs if start <= parse_ts(p['created_at']) <= end),
                        key=lambda p: p['created_at'], reverse=True)
    for p in created_in[:max_lookups]:
        rv = client.get(f'/repos/{repo}/pulls/{p["number"]}/reviews', {'per_page': 100}, soft=True) or []
        ts = sorted(x['submitted_at'] for x in rv if x.get('submitted_at'))
        p['first_review_at'] = ts[0] if ts else None

    def commits(path=None):
        prm = {'sha': branch, 'since': s, 'until': e}
        if path:
            prm['path'] = path
        return [{'sha': c['sha'], 'date': c['commit']['committer']['date'],
                 'message': c['commit']['message'].split('\n')[0]}
                for c in client.pages(f'/repos/{repo}/commits', prm)]

    all_commits = commits()
    if paths:
        found = {}
        for path in paths:
            for c in commits(path):
                found[c['sha']] = c
        deploy_commits = list(found.values())
    else:
        deploy_commits = list(all_commits)

    # PR に紐づかないコミット（main への直接 push）を数える。件数が多いときは、新しい方から上限まで調べる
    linked = {}
    for c in all_commits[:max_lookups]:
        got = client.get(f'/repos/{repo}/commits/{c["sha"]}/pulls', {'per_page': 1}, soft=True)
        if got is not None:   # 取得できなかったコミットは、割合の分母から外す
            linked[c['sha']] = bool(got)

    issues = []
    for i in client.pages(f'/repos/{repo}/issues', {'state': 'all', 'since': s, 'sort': 'created', 'direction': 'desc'},
                          limit=10):
        if 'pull_request' not in i:
            issues.append({'number': i['number'], 'created_at': i['created_at'], 'closed_at': i['closed_at'],
                           'labels': [x['name'] for x in i.get('labels', [])]})
    return {'repo': repo, 'branch': branch, 'workflow': workflow, 'paths': list(paths), 'fetched_for': [s, e],
            'runs': runs, 'prs': prs, 'commits': all_commits, 'deploy_commits': deploy_commits,
            'commit_pr_linked': linked, 'issues': issues}


# ---------------------------------------------------------------- 集計
def is_revert(title, labels):
    t = (title or '').strip().lower()
    return t.startswith(MARKS) or bool(set(MARKS) & {x.lower() for x in labels or []})


def compute(data, start, end):
    """素データから指標を計算する。API を呼ばない純粋関数。end はその日の終わり"""
    weeks = max((end - start).total_seconds() / 86400.0 / 7.0, 1e-9)

    def inrange(ts):
        return ts is not None and start <= parse_ts(ts) <= end

    def done_at(r):
        return parse_ts(r.get('completed_at') or r['updated_at'])

    def first_ok_after(t, strict=False):
        """時刻 t の後で最初に成功したデプロイ（無ければ None）"""
        for r in ok:
            c = parse_ts(r['created_at'])
            if c > t or (c == t and not strict):
                return r
        return None

    runs = sorted((r for r in data['runs'] if r['conclusion'] in ('success', 'failure')),
                  key=lambda r: parse_ts(r['created_at']))
    ok = [r for r in runs if r['conclusion'] == 'success']
    ok_in = [r for r in ok if inrange(r['created_at'])]
    fail_in = [r for r in runs if r['conclusion'] == 'failure' and inrange(r['created_at'])]

    # 変更のリードタイム：コミットの時刻から、その後で最初に成功したデプロイが終わるまで
    lead = []
    for c in data['deploy_commits']:
        if not inrange(c['date']):
            continue
        r = first_ok_after(parse_ts(c['date']))
        if r:
            lead.append(hours(parse_ts(c['date']), done_at(r)))

    prs = [p for p in data['prs'] if inrange(p['created_at'])]
    merged = [p for p in data['prs'] if inrange(p['merged_at'])]
    reverts_pr = [p for p in merged if is_revert(p['title'], p['labels'])]

    # 復旧時間：取り消し・ホットフィックスの PR の作成から、マージ後の最初の成功デプロイが終わるまで
    restore = []
    for p in reverts_pr:
        r = first_ok_after(parse_ts(p['merged_at']))
        if r:
            restore.append(hours(parse_ts(p['created_at']), done_at(r)))

    # 参考：失敗したデプロイの開始から、次の成功デプロイが終わるまで
    deploy_restore = []
    for f in fail_in:
        r = first_ok_after(parse_ts(f['created_at']), strict=True)
        if r:
            deploy_restore.append(hours(parse_ts(f['created_at']), done_at(r)))

    n_deploy = len(ok_in) + len(fail_in)
    cycle = [hours(parse_ts(p['created_at']), parse_ts(p['merged_at'])) for p in merged]
    review = [hours(parse_ts(p['created_at']), parse_ts(p['first_review_at'])) for p in prs if p.get('first_review_at')]

    commits = [c for c in data['commits'] if inrange(c['date'])]
    linked = data.get('commit_pr_linked', {})
    checked = [c for c in commits if c['sha'] in linked]
    direct = [c for c in checked if not linked[c['sha']]]
    reverts_commit = [c for c in commits if is_revert(c['message'], [])]
    issues = data.get('issues', [])

    return {
        'repo': data.get('repo'), 'branch': data.get('branch'), 'workflow': data.get('workflow'),
        'days': round((end - start).total_seconds() / 86400.0, 1),
        'deploy_success': len(ok_in),
        'deploy_failure': len(fail_in),
        'deploy_per_week': round(len(ok_in) / weeks, 2),
        'lead_time_h_median': median(lead), 'lead_time_h_p90': p90(lead), 'lead_time_n': len(lead),
        'revert_prs': len(reverts_pr), 'revert_commits': len(reverts_commit),
        'change_failure_rate': (len(reverts_pr) / len(ok_in)) if ok_in else None,
        'deploy_failure_rate': (len(fail_in) / n_deploy) if n_deploy else None,
        'restore_h_median': median(restore), 'restore_n': len(restore),
        'deploy_restore_h_median': median(deploy_restore), 'deploy_restore_n': len(deploy_restore),
        'pr_opened': len(prs), 'pr_merged': len(merged), 'pr_merged_per_week': round(len(merged) / weeks, 2),
        'pr_cycle_h_median': median(cycle), 'pr_first_review_h_median': median(review), 'pr_reviewed_n': len(review),
        'commits_main': len(commits),
        'commits_direct_ratio': (len(direct) / len(checked)) if checked else None, 'commits_checked': len(checked),
        'issues_opened': sum(1 for i in issues if inrange(i['created_at'])),
        'issues_closed': sum(1 for i in issues if inrange(i['closed_at'])),
    }


# ---------------------------------------------------------------- 表示
def fmt_h(x):
    if x is None:
        return '―'
    return f'{x:.1f} 時間' if x < 48 else f'{x / 24:.1f} 日'


def fmt_pct(x):
    return '―' if x is None else f'{x * 100:.1f}%'


ROWS = [
    ('デプロイ頻度（成功・回）', lambda m: str(m['deploy_success'])),
    ('　週あたり', lambda m: f'{m["deploy_per_week"]}'),
    ('変更のリードタイム（中央値）', lambda m: f'{fmt_h(m["lead_time_h_median"])}（n={m["lead_time_n"]}）'),
    ('　p90', lambda m: fmt_h(m['lead_time_h_p90'])),
    ('変更失敗率（取り消し・ホットフィックスの PR ÷ 成功デプロイ）',
     lambda m: f'{fmt_pct(m["change_failure_rate"])}（{m["revert_prs"]}／{m["deploy_success"]}）'),
    ('　参考：デプロイの失敗率', lambda m: f'{fmt_pct(m["deploy_failure_rate"])}（失敗 {m["deploy_failure"]}）'),
    ('　参考：取り消し・ホットフィックスのコミット', lambda m: str(m['revert_commits'])),
    ('復旧時間（取り消し・ホットフィックス・中央値）', lambda m: f'{fmt_h(m["restore_h_median"])}（n={m["restore_n"]}）'),
    ('　参考：デプロイの失敗から次の成功まで',
     lambda m: f'{fmt_h(m["deploy_restore_h_median"])}（n={m["deploy_restore_n"]}）'),
    ('PR 作成数', lambda m: str(m['pr_opened'])),
    ('PR マージ数', lambda m: f'{m["pr_merged"]}（週 {m["pr_merged_per_week"]}）'),
    ('　マージまでの時間（中央値）', lambda m: fmt_h(m['pr_cycle_h_median'])),
    ('　最初のレビューまで（中央値）', lambda m: f'{fmt_h(m["pr_first_review_h_median"])}（n={m["pr_reviewed_n"]}）'),
    ('対象ブランチへのコミット数', lambda m: str(m['commits_main'])),
    ('　PR を通さない直接コミットの割合', lambda m: f'{fmt_pct(m["commits_direct_ratio"])}（確認 {m["commits_checked"]}）'),
    ('Issue 起票／完了', lambda m: f'{m["issues_opened"]}／{m["issues_closed"]}'),
]


def render(results):
    names = list(results)
    lines = ['# DORA の指標と PR の集計', '',
             '> `.github/dora/dora_metrics.py` の出力。デプロイは、指定したワークフローの成功した実行として数える。'
             '変更失敗率と復旧時間は、PR の目印（revert・hotfix）から数える。読み方は `docs/dora-metrics.md`。', '',
             '| 指標 | ' + ' | '.join(names) + ' |', '|---|' + '---|' * len(names)]
    for label, f in ROWS:
        lines.append(f'| {label} | ' + ' | '.join(f(results[n]) for n in names) + ' |')
    lines += ['', '| 期間の補足 | ' + ' | '.join(names) + ' |', '|---|' + '---|' * len(names),
              '| リポジトリ・ブランチ | ' + ' | '.join(f'{results[n]["repo"]}・{results[n]["branch"]}' for n in names) + ' |',
              '| デプロイのワークフロー | ' + ' | '.join(f'{results[n]["workflow"]}' for n in names) + ' |',
              '| 日数 | ' + ' | '.join(f'{results[n]["days"]}日' for n in names) + ' |']
    return '\n'.join(lines) + '\n'


# ---------------------------------------------------------------- main
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[1], formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--repo', default=os.environ.get('GITHUB_REPOSITORY'), help='owner/repo（Actions では自動）')
    ap.add_argument('--period', action='append', required=True, help='名前=[owner/repo:]開始日..終了日（複数可）')
    ap.add_argument('--deploy-workflow', default=os.environ.get('DORA_DEPLOY_WORKFLOW') or 'deploy.yml',
                    help='デプロイのワークフローのファイル名')
    ap.add_argument('--deploy-path', action='append', help='デプロイを起こすパス（複数可）。省略時は DORA_DEPLOY_PATHS')
    ap.add_argument('--branch', default=os.environ.get('DORA_BRANCH') or None, help='対象ブランチ（省略時は既定ブランチ）')
    ap.add_argument('--max-lookups', type=int, default=DEFAULT_MAX_LOOKUPS,
                    help=f'PR ごと・コミットごとの補助の問い合わせの上限（既定 {DEFAULT_MAX_LOOKUPS}）')
    ap.add_argument('--out', help='Markdown の出力先（省略時は標準出力）')
    ap.add_argument('--json', help='集計結果の JSON の出力先')
    ap.add_argument('--dump', help='取得した素データの保存先（--load で、API を呼ばずに再集計できる）')
    ap.add_argument('--load', help='保存した素データを読む。API を呼ばない')
    a = ap.parse_args(argv)

    try:
        periods = [parse_period(p, a.repo) for p in a.period]
    except ValueError as e:
        ap.error(str(e))
    paths = [p.strip('/') for p in a.deploy_path] if a.deploy_path else split_paths(os.environ.get('DORA_DEPLOY_PATHS'))

    raw = {}
    client = None
    if a.load:
        with open(a.load, encoding='utf-8') as f:
            for d in json.load(f):
                raw[d['name']] = d
    else:
        token = os.environ.get('GITHUB_TOKEN') or os.environ.get('GH_TOKEN')
        if not token:
            print('警告: トークンがありません。公開リポジトリだけを、1時間に60回まで読めます。', file=sys.stderr)
        client = Client(token)
        for name, repo, st, en in periods:
            if not repo:
                sys.exit('--repo か、環境変数 GITHUB_REPOSITORY を指定してください')
            d = fetch(client, repo, st, en, workflow=a.deploy_workflow, paths=paths, branch=a.branch,
                      max_lookups=a.max_lookups)
            d['name'] = name
            raw[name] = d

    results = {}
    for name, _, st, en in periods:
        if name not in raw:
            sys.exit(f'素データに期間「{name}」がありません')
        results[name] = compute(raw[name], st, en)

    if a.dump and not a.load:
        with open(a.dump, 'w', encoding='utf-8') as f:
            json.dump(list(raw.values()), f, ensure_ascii=False, indent=1)
    if a.json:
        with open(a.json, 'w', encoding='utf-8') as f:
            json.dump(results, f, ensure_ascii=False, indent=1)
    md = render(results)
    if a.out:
        os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
        with open(a.out, 'w', encoding='utf-8') as f:
            f.write(md)
        print(f'書き出し: {a.out}')
    else:
        print(md)
    if client:
        print(f'GitHub API の呼び出し: {client.calls} 回', file=sys.stderr)


if __name__ == '__main__':
    main()
