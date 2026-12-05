import os
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from ai_cost_events import read_events, record
from bot.services.llm_cost_report import cost_report_from_rows, format_cost_digest
from bot.services.project_ai_budget import _SOURCES, project_reports


class BudgetTests(unittest.IsolatedAsyncioTestCase):
    def test_journal_replay_and_separate_budgets(self):
        start = datetime(2026, 12, 4, 21, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"AI_COST_JOURNAL": str(Path(tmp) / "cost.db")}):
            for source, value in (("club_db", 1), ("club_nastya_db", 10)):
                for pending in (True, False, False):
                    self.assertTrue(record(source, "fal", "kling", "video", request_id="job",
                                           at=start.timestamp(), estimate_usd=None if pending else value,
                                           unresolved=pending))
            rows = read_events("club_db", start, start + timedelta(days=1))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["estimate_usd"], 1)
            self.assertEqual(rows[0]["unresolved"], 0)
            self.assertEqual(read_events("club_db", start - timedelta(days=1), start), [])

    def test_duration_cache_uncertain_and_known_zero(self):
        day = date(2026, 12, 5)
        hour = datetime(2026, 12, 5, 1, tzinfo=timezone.utc)
        rows = [dict(provider="deepseek", model="deepseek-flash", request_count=1,
                     prompt_tokens=1_000_000, cached_input_tokens=900_000, hour=hour),
                dict(provider="openai", model="whisper-1", request_count=3, duration_sec=90, missing_duration=1),
                dict(provider="new", model="unknown", request_count=2, unresolved=2)]
        report = cost_report_from_rows(rows, day)
        self.assertAlmostEqual(report.total_usd, .015 + .0027 + .015)
        self.assertEqual(report.unresolved, 3)
        self.assertIn("Требуют сверки: 3", format_cost_digest(day, {"Клуб": report}, 80))
        self.assertAlmostEqual(cost_report_from_rows([dict(provider="openai", model="whisper-1",
            request_count=1, duration_sec=0, missing_duration=0)], day).total_usd, 0)

    async def test_source_failure_and_inactive_avatars(self):
        async def fake_read(source, path, day):
            self.assertNotIn("nastya", source)
            if source == "biblia_es":
                raise OSError()
            return []
        with patch("bot.services.project_ai_budget._read", side_effect=fake_read):
            result = await project_reports(date(2026,12,5))
        self.assertIsNone(result["БиблияБот"])
        self.assertNotIn("Другие аватары", result)
        self.assertIn("Агентство", result)
        self.assertEqual(len({name for _, name, _ in _SOURCES}), len(_SOURCES))


if __name__ == "__main__":
    unittest.main()
