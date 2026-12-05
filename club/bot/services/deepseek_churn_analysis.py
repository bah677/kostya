"""Одноразовый вызов DeepSeek для заключения по отчёту об отвале."""

from __future__ import annotations

import logging
from typing import Optional

from ai_cost_events import record_response
from openai_client.club_chat import ClubChatClient

from bot.texts.prompts.churn_analysis import (
    CHURN_ANALYSIS_SYSTEM,
    churn_analysis_user_content,
)

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "deepseek-v4-flash"


async def analyze_churn_with_deepseek(
    *,
    api_key: str,
    about_club_text: str,
    churn_data_json: str,
    model: str = DEFAULT_MODEL,
    timeout_sec: float = 180.0,
) -> Optional[str]:
    """Возвращает текст заключения или None при ошибке."""

    user_content = churn_analysis_user_content(
        about_club_text=about_club_text,
        churn_data_json=churn_data_json,
    )

    payload = {
        "model": model,
        "temperature": 0.35,
        "messages": [
            {"role": "system", "content": CHURN_ANALYSIS_SYSTEM},
            {"role": "user", "content": user_content},
        ],
    }

    try:
        client = ClubChatClient(api_key=api_key, timeout=timeout_sec)
        response = await client.create(**payload)
        record_response(response, model, "churn_report")
        return response.choices[0].message.content.strip()
    except Exception as e:
        logger.warning("deepseek request failed: %s", e)
        return None
