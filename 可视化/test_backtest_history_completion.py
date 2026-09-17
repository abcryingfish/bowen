"""完成状态必须让之前已经缓存的历史列表立即看到落盘结果。"""
import json
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parent))
import backtest_job_service as jobs
import market_data_service as market


class BacktestHistoryCompletionTest(unittest.TestCase):
    def test_completed_jobs_publish_history_before_done(self):
        for mode in ('normal', 'optuna', 'cancelled'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                tag = '20260915_150001'
                summary = root / f'summary_{tag}.json'

                def runner(*args, **kwargs):
                    summary.write_text(json.dumps({'回测名称': '中文回测验证', '夏普比率': 1}), encoding='utf-8')
                    return {'run_tag': tag, 'saved_paths': {'summary': str(summary)},
                            'study': {'cancelled': mode == 'cancelled'}}

                fake_optuna = types.ModuleType('optuna_signal_study')
                fake_optuna.run_optuna_signal_study = runner
                with patch.object(market, 'BACKTEST_SUMMARY_BASE_PATH', root), \
                     patch.object(market, '_HISTORY_LIST_PATHS_CACHE_TTL_SEC', 3600), \
                     patch.object(jobs, 'run_configured_backtest', runner), \
                     patch.dict(sys.modules, {'optuna_signal_study': fake_optuna}):
                    market.invalidate_backtest_history_paths_cache()
                    self.assertEqual(market.list_backtest_history()['items'], [])
                    job = jobs.BacktestJob(job_id=mode)
                    if mode == 'normal':
                        jobs._run_job(job, {})
                    else:
                        jobs._run_optuna_job(job, {}, threading.Event())
                    self.assertEqual(job.status, 'cancelled' if mode == 'cancelled' else 'done')
                    self.assertTrue(summary.is_file())
                    self.assertEqual(market.list_backtest_history()['items'][0]['id'], tag)
                    market.invalidate_backtest_history_paths_cache()
                    self.assertEqual(market.list_backtest_history()['items'][0]['id'], tag)
            market.invalidate_backtest_history_paths_cache()


if __name__ == '__main__':
    unittest.main()
