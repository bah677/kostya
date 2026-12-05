import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from youtube_prayer.langs import shorts_edit_mode
from youtube_shorts import story_edit
from youtube_shorts.story_titles import timed_phrases, write_titles


class NightlyStory(unittest.IsolatedAsyncioTestCase):
    def test_only_russian_shorts_follow_the_switch(self):
        for mode in ("legacy", "story_v3"):
            with patch("youtube_prayer.langs.setting", return_value=mode):
                self.assertEqual(shorts_edit_mode("ru"), mode)
                self.assertEqual(shorts_edit_mode("es"), "legacy")

    def test_caption_and_label_span_their_own_timelines(self):
        timings = [(0.8, 1.4, "Господи,"), (1.42, 1.7, "..."), (2.1, 3.2, "помоги.")]
        cues = timed_phrases(timings, "", 8)
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "story.ass"
            write_titles(path, "Мир дома", cues, 8)
            titles = path.read_text()
        self.assertIn("0:00:00.00,0:00:08.00", titles)
        self.assertIn("Мир дома", titles)
        self.assertIn(r"\fs96", titles)
        self.assertNotIn("...", titles)
        self.assertEqual(cues[0][0], 0.8)

    async def test_empty_opening_search_can_use_another_planned_insert(self):
        one, two = {"id": 11, "duration": 12}, {"id": 22, "duration": 12}

        async def search(_client, _key, query, _length):
            return [one, two] if query == "letter" else []

        async def take(_client, _folder, pool, seen, _needed, query):
            for v in pool:
                if v["id"] not in seen:
                    return {"pexels": v["id"], "query": query, "offset": 1}

        beats = [{"start": 0, "phrase": "Начало"}, {"start": 5, "phrase": "Конец"}]
        queries = [{"query": "empty", "alternate": "empty"}, {"query": "letter", "alternate": "ink"}]
        with patch.object(story_edit, "_pexels_key", return_value="test"), \
             patch.object(story_edit, "search_clips", side_effect=search), \
             patch.object(story_edit, "shortlist", new=AsyncMock(side_effect=lambda topic, b, pools: pools)), \
             patch.object(story_edit, "download_take", side_effect=take):
            shots = await story_edit.select_shots(Path("."), "Тема", beats, queries, 10)
        self.assertEqual([s["pexels"] for s in shots], [11, 22])
