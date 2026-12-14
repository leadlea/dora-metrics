# -*- coding: utf-8 -*-
"""dora_metrics.py の単体テスト。合成データだけを使い、GitHub の API は呼ばない。

リポジトリのルートで実行: python3 .github/dora/test_dora_metrics.py
"""
import io
import json
import os
import sys
import unittest
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dora_metrics as d  # noqa: E402

START, END = d.parse_period('t=2026-10-01..2026-10-14', 'o/r')[2:]   # 14日間 = 2週


def run(i, conclusion, created, updated):
    return {'id': i, 'conclusion': conclusion, 'created_at': created, 'updated_at': updated,
            'head_sha': f's{i}', 'event': 'push'}


DATA = {
    'repo': 'o/r', 'branch': 'main', 'workflow': 'deploy.yml',
    'runs': [
        run(1, 'success', '2026-10-02T01:00:00Z', '2026-10-02T01:10:00Z'),
        run(2, 'failure', '2026-10-05T01:00:00Z', '2026-10-05T01:05:00Z'),
        run(3, 'success', '2026-10-05T03:00:00Z', '2026-10-05T03:20:00Z'),   # run2 の開始 01:00 から 03:20 まで = 2h20m
        run(4, 'success', '2026-10-10T00:00:00Z', '2026-10-10T00:30:00Z'),
        run(5, 'cancelled', '2026-10-11T00:00:00Z', '2026-10-11T00:01:00Z'),   # 数えない
        run(6, 'success', '2026-10-20T00:00:00Z', '2026-10-20T00:30:00Z'),   # 期間外（復旧の相手としては使う）
    ],
    'deploy_commits': [
        {'sha': 'a', 'date': '2026-10-02T00:00:00Z', 'message': 'x'},   # run1 の完了 01:10 まで = 1h10m
        {'sha': 'b', 'date': '2026-10-04T23:00:00Z', 'message': 'y'},   # run2 は失敗なので run3 の完了 03:20 まで = 4h20m
        {'sha': 'c', 'date': '2026-10-09T22:00:00Z', 'message': 'z'},   # run4 の完了 00:30 まで = 2h30m
    ],
    'commits': [
        {'sha': 'a', 'date': '2026-10-02T00:00:00Z', 'message': 'feat'},
        {'sha': 'b', 'date': '2026-10-04T23:00:00Z', 'message': 'Revert "feat"'},
        {'sha': 'c', 'date': '2026-10-09T22:00:00Z', 'message': 'fix'},
        {'sha': 'd', 'date': '2026-10-12T00:00:00Z', 'message': 'docs'},
    ],
    'commit_pr_linked': {'a': True, 'b': False, 'c': False, 'd': True},
    'prs': [
        {'number': 1, 'title': 'feat', 'created_at': '2026-10-02T00:00:00Z', 'merged_at': '2026-10-03T00:00:00Z',
         'closed_at': '2026-10-03T00:00:00Z', 'base': 'main', 'labels': [], 'first_review_at': '2026-10-02T06:00:00Z'},
        # ホットフィックス。作成 10/06 00:00、マージ 12:00、その後の最初の成功は run4（完了 10/10 00:30）= 96.5h
        {'number': 2, 'title': 'hotfix: 画面', 'created_at': '2026-10-06T00:00:00Z', 'merged_at': '2026-10-06T12:00:00Z',
         'closed_at': '2026-10-06T12:00:00Z', 'base': 'main', 'labels': [], 'first_review_at': None},
        {'number': 3, 'title': 'wip', 'created_at': '2026-10-08T00:00:00Z', 'merged_at': None,
         'closed_at': None, 'base': 'main', 'labels': [], 'first_review_at': '2026-10-08T02:00:00Z'},
        # 期間の前に作られ、期間内にマージされた PR。マージ数には入れ、作成数には入れない
        {'number': 4, 'title': 'chore', 'created_at': '2026-09-28T00:00:00Z', 'merged_at': '2026-10-01T12:00:00Z',
         'closed_at': '2026-10-01T12:00:00Z', 'base': 'main', 'labels': ['revert'], 'first_review_at': None},
    ],
    'issues': [
        {'number': 10, 'created_at': '2026-10-01T10:00:00Z', 'closed_at': '2026-10-03T10:00:00Z', 'labels': []},
        {'number': 11, 'created_at': '2026-10-05T10:00:00Z', 'closed_at': None, 'labels': []},
    ],
}


class TestCompute(unittest.TestCase):
    def setUp(self):
        self.m = d.compute(DATA, START, END)

    def test_deploy_frequency(self):
        self.assertEqual(self.m['deploy_success'], 3)    # run1・3・4（run6 は期間外、run5 は取り消し）
        self.assertEqual(self.m['deploy_failure'], 1)
        self.assertAlmostEqual(self.m['deploy_per_week'], 1.5, places=1)   # 3回 ÷ 2週

    def test_lead_time(self):
        self.assertEqual(self.m['lead_time_n'], 3)
        self.assertAlmostEqual(self.m['lead_time_h_median'], 2.5, places=2)   # 1.17・2.5・4.33 の中央値

    def test_change_failure_rate(self):
        self.assertEqual(self.m['revert_prs'], 2)                      # PR #2（hotfix）と #4（ラベル revert）
        self.assertAlmostEqual(self.m['change_failure_rate'], 2 / 3)   # 2 ÷ 成功3
        self.assertAlmostEqual(self.m['deploy_failure_rate'], 0.25)    # 1 ÷ (3+1)

    def test_restore_time(self):
        # PR #4：作成 09/28 00:00、マージ 10/01 12:00、その後の最初の成功は run1（完了 10/02 01:10）= 97h10m
        # PR #2：96.5h。中央値は2つの平均
        self.assertEqual(self.m['restore_n'], 2)
        self.assertAlmostEqual(self.m['restore_h_median'], (96.5 + 97 + 10 / 60) / 2, places=2)
        self.assertEqual(self.m['deploy_restore_n'], 1)
        self.assertAlmostEqual(self.m['deploy_restore_h_median'], 2 + 20 / 60, places=2)

    def test_revert_commits(self):
        self.assertEqual(self.m['revert_commits'], 1)   # 'Revert "feat"'

    def test_prs(self):
        self.assertEqual(self.m['pr_opened'], 3)        # #4 は期間の前に作成
        self.assertEqual(self.m['pr_merged'], 3)        # #1・#2・#4
        self.assertAlmostEqual(self.m['pr_cycle_h_median'], 24)   # 24h・12h・84h の中央値
        self.assertAlmostEqual(self.m['pr_first_review_h_median'], 4.0)   # 6h と 2h の中央値
        self.assertEqual(self.m['pr_reviewed_n'], 2)

    def test_direct_commits(self):
        self.assertEqual(self.m['commits_main'], 4)
        self.assertAlmostEqual(self.m['commits_direct_ratio'], 0.5)   # b・c が PR なし

    def test_issues(self):
        self.assertEqual((self.m['issues_opened'], self.m['issues_closed']), (2, 1))

    def test_completed_at_is_preferred(self):
        import copy
        data = copy.deepcopy(DATA)
        data['runs'][0]['updated_at'] = '2027-03-01T00:00:00Z'      # 後から変わった updated_at
        data['runs'][0]['completed_at'] = '2026-10-02T01:10:00Z'    # fetch が取り直した完了時刻
        self.assertAlmostEqual(d.compute(data, START, END)['lead_time_h_median'], 2.5, places=2)

    def test_empty(self):
        empty = {'repo': 'o/r', 'runs': [], 'deploy_commits': [], 'commits': [], 'prs': [], 'issues': []}
        m = d.compute(empty, START, END)
        self.assertIsNone(m['change_failure_rate'])
        self.assertIsNone(m['deploy_failure_rate'])
        self.assertIsNone(m['lead_time_h_median'])
        self.assertEqual(m['deploy_success'], 0)
        d.render({'空': m})   # 値が無くても表示で落ちない


class TestHelpers(unittest.TestCase):
    def test_parse_period(self):
        n, repo, s, e = d.parse_period('導入前=a/b:2026-04-01..2026-09-30', 'x/y')
        self.assertEqual((n, repo), ('導入前', 'a/b'))
        self.assertEqual(s.isoformat(), '2026-04-01T00:00:00+00:00')
        self.assertEqual(e.isoformat(), '2026-09-30T23:59:59+00:00')
        self.assertEqual(d.parse_period('導入後=2026-10-01..2026-11-30', 'x/y')[1], 'x/y')

    def test_parse_period_errors(self):
        for bad in ('名前だけ', 'x=2026-10-01', 'x=2026-10-02..2026-10-01'):
            with self.assertRaises(ValueError):
                d.parse_period(bad, 'o/r')

    def test_split_paths(self):
        self.assertEqual(d.split_paths(' infra/, src/app ,,'), ['infra', 'src/app'])
        self.assertEqual(d.split_paths(''), [])
        self.assertEqual(d.split_paths(None), [])

    def test_is_revert(self):
        self.assertTrue(d.is_revert('Revert "x"', []))
        self.assertTrue(d.is_revert('hotfix: y', []))
        self.assertTrue(d.is_revert('fix', ['HotFix']))
        self.assertFalse(d.is_revert('fix: revert の説明', []))

    def test_render_has_all_rows(self):
        md = d.render({'導入後': d.compute(DATA, START, END)})
        for label, _ in d.ROWS:
            self.assertIn(label, md)


class FakeClient(d.Client):
    """パスごとに用意した応答を返す。呼ばれたパスと引数を記録する"""

    def __init__(self, routes):
        super().__init__(None)
        self.routes = routes
        self.log = []

    def get(self, path, params=None, soft=False):
        self.log.append((path, dict(params or {})))
        if (params or {}).get('page', 1) > 1:
            return {'workflow_runs': []} if path.endswith('/runs') else []
        return self.routes.get(path, [])


def pr(n, created, updated, merged=None, title='feat'):
    return {'number': n, 'title': title, 'created_at': created, 'updated_at': updated, 'merged_at': merged,
            'closed_at': merged, 'base': {'ref': 'trunk'}, 'labels': []}


def commit(sha, date):
    return {'sha': sha, 'commit': {'committer': {'date': date}, 'message': f'{sha}\n\n本文'}}


class TestFetch(unittest.TestCase):
    def setUp(self):
        self.c = FakeClient({
            '/repos/o/r': {'default_branch': 'trunk'},
            '/repos/o/r/actions/workflows/deploy.yml/runs': {'workflow_runs': [
                {'id': 1, 'conclusion': 'success', 'created_at': '2026-10-02T00:00:00Z', 'run_started_at': '2026-10-02T00:00:00Z',
                 'updated_at': '2026-10-02T00:10:00Z', 'head_sha': 'a', 'event': 'push'},
                # updated_at が完了の数か月後に変わった実行。ジョブの記録から完了時刻を取り直す
                {'id': 2, 'conclusion': 'success', 'created_at': '2026-10-03T00:00:00Z', 'run_started_at': '2026-10-03T00:00:00Z',
                 'updated_at': '2027-01-20T00:00:00Z', 'head_sha': 'b', 'event': 'push'},
                # 同じく変わったが、ジョブの記録が取れない実行。開始時刻で代える
                {'id': 3, 'conclusion': 'failure', 'created_at': '2026-10-04T00:00:00Z', 'run_started_at': '2026-10-04T00:00:00Z',
                 'updated_at': '2027-01-20T00:00:00Z', 'head_sha': 'c', 'event': 'push'}]},
            '/repos/o/r/actions/runs/2/jobs': {'jobs': [{'completed_at': '2026-10-03T00:05:00Z'},
                                                        {'completed_at': '2026-10-03T00:12:00Z'}]},
            '/repos/o/r/actions/runs/3/jobs': None,
            '/repos/o/r/pulls': [   # 更新日の新しい順
                pr(2, '2026-10-05T00:00:00Z', '2026-10-06T00:00:00Z'),
                pr(1, '2026-09-25T00:00:00Z', '2026-10-03T00:00:00Z', merged='2026-10-03T00:00:00Z'),
                pr(0, '2026-09-01T00:00:00Z', '2026-09-20T00:00:00Z'),   # 期間の前に更新。ここで止まる
            ],
            '/repos/o/r/commits': [commit('a', '2026-10-02T00:00:00Z')],
            '/repos/o/r/commits/a/pulls': [{'number': 1}],
        })
        self.data = d.fetch(self.c, 'o/r', START, END)

    def test_default_branch_is_used(self):
        self.assertEqual(self.data['branch'], 'trunk')
        runs_call = [p for path, p in self.c.log if path.endswith('/runs')][0]
        self.assertEqual(runs_call['branch'], 'trunk')

    def test_completed_at(self):
        done = {r['id']: r['completed_at'] for r in self.data['runs']}
        self.assertEqual(done[1], '2026-10-02T00:10:00Z')   # updated_at をそのまま使う
        self.assertEqual(done[2], '2026-10-03T00:12:00Z')   # ジョブの完了の最後
        self.assertEqual(done[3], '2026-10-04T00:00:00Z')   # 取れないので開始時刻
        jobs = [path for path, _ in self.c.log if path.endswith('/jobs')]
        self.assertEqual(jobs, ['/repos/o/r/actions/runs/2/jobs', '/repos/o/r/actions/runs/3/jobs'])

    def test_completed_at_lookups_start_from_oldest(self):
        c = FakeClient(self.c.routes)
        d.fetch(c, 'o/r', START, END, max_lookups=1)
        self.assertEqual([path for path, _ in c.log if path.endswith('/jobs')], ['/repos/o/r/actions/runs/2/jobs'])

    def test_prs_merged_in_period_are_kept(self):
        self.assertEqual([p['number'] for p in self.data['prs']], [2, 1])
        reviewed = [path for path, _ in self.c.log if path.endswith('/reviews')]
        self.assertEqual(reviewed, ['/repos/o/r/pulls/2/reviews'])   # 期間内に作られた PR だけを調べる

    def test_no_paths_means_all_commits(self):
        self.assertEqual([c['sha'] for c in self.data['deploy_commits']], ['a'])
        self.assertEqual(self.data['commits'][0]['message'], 'a')   # 1行目だけ残す
        self.assertEqual(self.data['commit_pr_linked'], {'a': True})

    def test_paths_query_each_path(self):
        c = FakeClient(self.c.routes)
        d.fetch(c, 'o/r', START, END, paths=['infra', 'src'], branch='main')
        queried = [p.get('path') for path, p in c.log if path == '/repos/o/r/commits']
        self.assertEqual(queried, [None, 'infra', 'src'])
        self.assertNotIn('/repos/o/r', [path for path, _ in c.log])   # ブランチを指定したら既定ブランチを聞かない


class TestRetry(unittest.TestCase):
    """GitHub が一時的に 500 を返しても再試行で続き、補助の問い合わせは失敗しても落ちない"""

    def _client(self, codes):
        calls = []
        self._orig = d.urllib.request.urlopen

        class FakeResp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout=0):
            calls.append(1)
            code = codes[min(len(calls) - 1, len(codes) - 1)]
            if code == 200:
                return FakeResp(json.dumps([{'ok': 1}]).encode())
            raise urllib.error.HTTPError(req.full_url, code, 'x', {}, io.BytesIO(b'err'))

        d.urllib.request.urlopen = fake_urlopen
        c = d.Client('t')
        c.RETRY_WAIT = (0, 0, 0)
        return c, calls

    def tearDown(self):
        d.urllib.request.urlopen = self._orig

    def test_retry_then_success(self):
        c, calls = self._client([500, 500, 200])
        self.assertEqual(c.get('/x'), [{'ok': 1}])
        self.assertEqual(len(calls), 3)

    def test_soft_returns_none_after_retries(self):
        c, calls = self._client([500])
        self.assertIsNone(c.get('/x', soft=True))
        self.assertEqual(len(calls), 4)   # 最初の1回と再試行3回

    def test_hard_exits_and_404_is_not_retried(self):
        c, calls = self._client([404])
        with self.assertRaises(SystemExit) as cm:
            c.get('/x')
        self.assertIn('DORA_DEPLOY_WORKFLOW', str(cm.exception))
        self.assertEqual(len(calls), 1)


if __name__ == '__main__':
    unittest.main()
