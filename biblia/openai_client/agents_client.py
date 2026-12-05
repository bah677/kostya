"""
Клиент DeepSeek API с историей диалога из БД (messages).

Системный промт по умолчанию — из ``scripture_prompt`` (проект «Библия»).
Опционально можно передать другой промт (тесты, другая сборка).
"""

import asyncio
import html as html_module
import logging
import os
import re
import uuid
from dataclasses import dataclass
from typing import Dict, List, Literal, Optional

from openai import AsyncOpenAI

from openai_client.scripture_prompt import scripture_system_prompt
from bot.utils.telegram_html import strip_llm_code_fence
from storage.db.llm_token_normalize import extract_token_counts_and_extras

logger = logging.getLogger(__name__)

ThinkingMode = Literal["enabled", "disabled"]


@dataclass(frozen=True)
class ChatCompleteResult:
    text: Optional[str]
    finish_reason: Optional[str] = None
    completion_tokens: Optional[int] = None
    reasoning_tokens: Optional[int] = None
    provider: str = "deepseek"

# Таймауты DeepSeek: HTTP-клиент не должен быть короче asyncio.wait_for на запрос.
CRISIS_PROVIDER_TIMEOUT_SEC = 4.0
_DEEPSEEK_HTTP_TIMEOUT_SEC = 150.0
_DEEPSEEK_CHAT_WAIT_SEC = 120.0
_DEEPSEEK_HTML_FORMAT_WAIT_SEC = 120.0
_DEEPSEEK_RETRY_ATTEMPTS = 3
_DEEPSEEK_RETRY_BASE_DELAY_SEC = 2.0

# token_usage / аналитика: дополнительный вызов только для разметки → HTML (DeepSeek).
TELEGRAM_HTML_FORMAT_REQUEST_KIND = "telegram_html_format_auxiliary"

_TELEGRAM_HTML_FORMAT_SYSTEM = (
    "Ты приводишь текст к разметке Telegram Bot API (parse_mode HTML).\n"
    "На входе — ответ библейского ассистента, иногда с Markdown (** ## ``` и т.п.), "
    "да и краткий контекст диалога (если дан — для согласованности, не дублируй его в выводе).\n"
    "На выходе верни ОДИН блок текста: только теги "
    "<b>, <strong>, <i>, <em>, <u>, <s>, <code>, <pre>, "
    "<a href=\"https://…\">, <blockquote>. "
    "Стихи и цитаты Писания: <blockquote>текст\\n\\n<i>(книга глава:стих)</i></blockquote> "
    "(источник только внутри blockquote, курсивом в скобках).\n"
    "Не используй Markdown-символы. Не добавляй пояснений, только готовый HTML-текст."
)


def _strip_for_history_match(s: str) -> str:
    """Сравнение текста из БД (может быть HTML) с текстом из aiogram.message.text."""
    if not s:
        return ""
    t = re.sub(r"<[^>]+>", " ", s)
    t = html_module.unescape(t)
    return " ".join(t.split())


def _is_deepseek_retryable(exc: BaseException) -> bool:
    if isinstance(exc, asyncio.TimeoutError):
        return True
    msg = str(exc).lower()
    if "503" in msg or "too busy" in msg or "overloaded" in msg:
        return True
    if "429" in msg or "rate limit" in msg:
        return True
    status = getattr(exc, "status_code", None) or getattr(
        getattr(exc, "response", None), "status_code", None
    )
    return status in (429, 503, 502, 504)


async def _deepseek_with_retry(coro_factory, *, label: str, user_id: int):
    """Повтор при timeout / 503 / rate-limit DeepSeek."""
    last_exc: Optional[BaseException] = None
    for attempt in range(1, _DEEPSEEK_RETRY_ATTEMPTS + 1):
        try:
            return await coro_factory()
        except Exception as e:
            last_exc = e
            if attempt >= _DEEPSEEK_RETRY_ATTEMPTS or not _is_deepseek_retryable(e):
                raise
            delay = _DEEPSEEK_RETRY_BASE_DELAY_SEC * attempt
            logger.warning(
                "DeepSeek retry %s user=%s attempt=%s/%s delay=%.1fs err=%s",
                label,
                user_id,
                attempt,
                _DEEPSEEK_RETRY_ATTEMPTS,
                delay,
                e,
            )
            await asyncio.sleep(delay)
    assert last_exc is not None
    raise last_exc


def _message_text(message) -> str:
    """Текст ответа; у v4 thinking может съесть весь budget → content пустой."""
    if message is None:
        return ""
    return (getattr(message, "content", None) or "").strip()


def _openai_chat_model() -> str:
    return (os.getenv("OPENAI_CHAT_MODEL") or "").strip() or "gpt-4o-mini"


async def _openai_completion(*, timeout=90.0, **kwargs):
    async with AsyncOpenAI(api_key=os.getenv("OPENAI_API_KEY"), timeout=timeout) as client:
        return await asyncio.wait_for(client.chat.completions.create(**kwargs), timeout=timeout)


async def request_with_fallback(
    client, *, model, messages, temperature, max_tokens, request_kind, user_id,
    timeout=_DEEPSEEK_CHAT_WAIT_SEC, deepseek_options=None, force_openai=False,
    user_storage=None,
):
    """Run a bounded primary request and keep provider-only options out of the fallback."""
    common = dict(messages=messages, temperature=temperature, max_tokens=max_tokens)
    if not force_openai:
        try:
            response = await asyncio.wait_for(
                client.chat.completions.create(model=model, **common, **(deepseek_options or {})),
                timeout=timeout,
            )
        except Exception as exc:
            logger.warning("DeepSeek failed kind=%s user=%s: %r", request_kind, user_id, exc)
        else:
            choice = response.choices[0] if response.choices else None
            if _message_text(choice.message if choice else None):
                return response, "deepseek", model
            logger.warning("DeepSeek empty kind=%s user=%s", request_kind, user_id)
            if user_storage is not None:
                try:
                    await user_storage.log_llm_completion_usage(
                        user_id=user_id, provider="deepseek", model=model,
                        usage=getattr(response, "usage", None), request_kind=request_kind,
                        request_id=str(uuid.uuid4()),
                    )
                except Exception:
                    logger.exception("Could not record empty DeepSeek completion")
    model = _openai_chat_model()
    logger.info("OpenAI fallback kind=%s user=%s", request_kind, user_id)
    response = await _openai_completion(model=model, timeout=min(timeout, 90.0), **common)
    return response, "openai", model


def _format_context_tail(history: List[dict], *, max_turns: int = 8, max_chars_per: int = 1200) -> str:
    lines = []
    for msg in history[-max_turns:]:
        role = msg.get("role") or ""
        content = (msg.get("content") or "")[:max_chars_per]
        if not content.strip():
            continue
        label = "Пользователь" if role == "user" else "Ассистент"
        lines.append(f"{label}: {content}")
    return "\n".join(lines)


class AgentsClient:
    CHAT_MODEL = "deepseek-v4-flash"

    def __init__(self, user_storage, *, system_prompt_override: Optional[str] = None):
        self.user_storage = user_storage
        # last_chat_error: None | "empty" | "timeout" | "api_error"
        # (messaging отличает таймаут от пустого content — иначе алерт врёт)
        self.last_chat_finish_reason: Optional[str] = None
        self.last_chat_error: Optional[str] = None
        # сырой текст исключения API — для понятных алертов (402 / balance и т.п.)
        self.last_chat_error_detail: Optional[str] = None

        self.client = AsyncOpenAI(
            api_key=os.getenv("DEEPSEEK_API_KEY"),
            base_url="https://api.deepseek.com/v1",
            timeout=_DEEPSEEK_HTTP_TIMEOUT_SEC,
            max_retries=2,
        )

        # Промпт берётся по языку этого процесса: BOT_LANG=es поднимает
        # испанский диалог с Писанием, всё остальное — русский, как было.
        from bot.langs import bot_lang

        lang = bot_lang()
        self.system_prompt = (
            system_prompt_override
            if system_prompt_override is not None
            else scripture_system_prompt(lang)
        )
        src = "override" if system_prompt_override is not None else f"scripture_prompt[{lang}]"
        logger.info(
            "✅ AgentsClient: system prompt из %s (%s символов)",
            src,
            len(self.system_prompt),
        )

    # Сколько последних сообщений из DM подаём агенту в контекст.
    HISTORY_LIMIT = 20

    async def run(
        self,
        user_message: str,
        user_id: int,
        *,
        thinking: Optional[ThinkingMode] = None,
    ) -> Optional[str]:
        """Запрос к DeepSeek с историей; ответ логируется middleware'ами.

        thinking: None — поведение API по умолчанию; ``disabled`` — без reasoning
        (когда thinking съел весь max_tokens и content пустой).
        """
        self.last_chat_finish_reason = None
        self.last_chat_error = None
        self.last_chat_error_detail = None
        try:
            history = await self.user_storage.get_private_chat_history(
                user_id, limit=self.HISTORY_LIMIT
            )

            messages = [{"role": "system", "content": self.system_prompt}]
            for msg in history:
                messages.append({"role": msg["role"], "content": msg["content"]})

            if (
                not history
                or history[-1]["role"] != "user"
                or _strip_for_history_match(history[-1]["content"])
                != _strip_for_history_match(user_message)
            ):
                messages.append({"role": "user", "content": user_message})

            logger.info(
                "📨 DeepSeek request for user %s: %s messages (history_rows=%s, "
                "dup_user_skipped=%s thinking=%s)",
                user_id,
                len(messages),
                len(history),
                bool(
                    history
                    and history[-1]["role"] == "user"
                    and _strip_for_history_match(history[-1]["content"])
                    == _strip_for_history_match(user_message)
                ),
                thinking or "default",
            )

            create_kwargs = {
                "model": self.CHAT_MODEL,
                "messages": messages,
                "temperature": 0.7,
                # V4: thinking+content делят бюджет. 2048 часто резало ответ
                # на полуслове — пользователи писали «продолжи».
                "max_tokens": 8192,
            }
            if thinking:
                create_kwargs["extra_body"] = {"thinking": {"type": thinking}}

            async def _once():
                return await asyncio.wait_for(
                    self.client.chat.completions.create(**create_kwargs),
                    timeout=_DEEPSEEK_CHAT_WAIT_SEC,
                )

            response = await _deepseek_with_retry(
                _once, label="chat", user_id=user_id
            )

            usage = getattr(response, "usage", None)
            request_id = str(uuid.uuid4())
            choice = response.choices[0] if response.choices else None
            finish_reason = getattr(choice, "finish_reason", None)
            self.last_chat_finish_reason = finish_reason
            reply_text = _message_text(choice.message if choice else None)
            if not reply_text:
                self.last_chat_error = "empty"
                self.last_chat_error_detail = None
                logger.warning(
                    "DeepSeek chat empty content user=%s finish=%s",
                    user_id,
                    finish_reason,
                )

            await self.user_storage.log_llm_completion_usage(
                user_id=user_id,
                provider="deepseek",
                model=self.CHAT_MODEL,
                usage=usage,
                request_kind="chat_completion",
                request_id=request_id,
            )
            pt, ct, tt, *_ = extract_token_counts_and_extras(usage)
            await self.user_storage.log_interaction(
                user_id=user_id,
                event_category="llm",
                event_type=f"deepseek_{self.CHAT_MODEL}_chat_completion",
                data={
                    "provider": "deepseek",
                    "request_id": request_id,
                    "model": self.CHAT_MODEL,
                    "prompt_tokens": pt,
                    "completion_tokens": ct,
                    "total_tokens": tt,
                },
                source="deepseek",
                outcome="success",
            )

            return reply_text

        except asyncio.TimeoutError:
            self.last_chat_finish_reason = None
            self.last_chat_error = "timeout"
            self.last_chat_error_detail = "DeepSeek timeout"
            logger.error("❌ DeepSeek timeout for user %s", user_id)
            await self.user_storage.log_interaction(
                user_id=user_id,
                event_category="llm",
                event_type="deepseek_timeout",
                data={"model": self.CHAT_MODEL},
                source="deepseek",
                outcome="error",
            )
            return None
        except Exception as e:
            self.last_chat_finish_reason = None
            self.last_chat_error = "api_error"
            self.last_chat_error_detail = str(e)
            logger.error("❌ DeepSeek API error for user %s: %s", user_id, e)
            await self.user_storage.log_interaction(
                user_id=user_id,
                event_category="llm",
                event_type="deepseek_api_error",
                data={"model": self.CHAT_MODEL, "error": str(e)},
                source="deepseek",
                outcome="error",
            )
            return None

    async def crisis_classify(self, text: str) -> str:
        """Дешёвый классификатор crisis/ok (request_kind=crisis_classifier)."""
        resp, provider, model = await request_with_fallback(
            self.client, model=self.CHAT_MODEL,
            messages=[
                {"role": "system", "content": (
                    "Ты классификатор. Определи, находится ли человек в остром кризисе.\n"
                    "Ответь ровно одним словом: crisis или ok."
                )},
                {"role": "user", "content": (text or "")[:2000]},
            ],
            temperature=0, max_tokens=3, timeout=CRISIS_PROVIDER_TIMEOUT_SEC,
            user_id=0, request_kind="crisis_classifier", user_storage=self.user_storage,
        )
        try:
            await self.user_storage.log_llm_completion_usage(
                user_id=0,
                provider=provider,
                model=model,
                usage=getattr(resp, "usage", None),
                request_kind="crisis_classifier",
                request_id=str(uuid.uuid4()),
            )
        except Exception:
            pass
        choice = resp.choices[0] if resp.choices else None
        content = ""
        if choice is not None and choice.message is not None:
            content = (choice.message.content or "").strip()
        return content.lower().split()[0] if content else ""

    async def run_with_fallback(self, user_message: str, user_id: int) -> tuple[Optional[str], bool]:
        """Для кнопок и фоновой очереди: одна попытка DeepSeek, затем OpenAI."""
        try:
            reply = await asyncio.wait_for(
                self.run(user_message, user_id), timeout=_DEEPSEEK_CHAT_WAIT_SEC
            )
            if reply and reply.strip():
                return reply, False
        except Exception as exc:
            logger.warning("DeepSeek chat unavailable user=%s: %r", user_id, exc)
        logger.info("Switching chat to OpenAI user=%s", user_id)
        return await self.run_openai_fallback(user_message, user_id), True

    async def run_openai_fallback(
        self, user_message: str, user_id: int
    ) -> Optional[str]:
        """Третья попытка генерации через OpenAI (после двух падений DeepSeek)."""
        self.last_chat_finish_reason = None
        self.last_chat_error = None
        self.last_chat_error_detail = None
        api_key = (os.getenv("OPENAI_API_KEY") or "").strip()
        if not api_key:
            logger.warning("OpenAI fallback: no OPENAI_API_KEY")
            self.last_chat_error = "api_error"
            self.last_chat_error_detail = "OpenAI API key missing"
            return None

        model = _openai_chat_model()
        history = await self.user_storage.get_private_chat_history(
            user_id, limit=self.HISTORY_LIMIT
        )
        messages = [{"role": "system", "content": self.system_prompt}]
        for msg in history:
            messages.append({"role": msg["role"], "content": msg["content"]})
        if (
            not history
            or history[-1]["role"] != "user"
            or _strip_for_history_match(history[-1]["content"])
            != _strip_for_history_match(user_message)
        ):
            messages.append({"role": "user", "content": user_message})

        try:
            response = await _openai_completion(
                model=model, messages=messages, temperature=0.7, max_tokens=8192,
            )
            choice = response.choices[0] if response.choices else None
            self.last_chat_finish_reason = getattr(choice, "finish_reason", None)
            reply_text = _message_text(choice.message if choice else None)
            if not reply_text:
                self.last_chat_error = "empty"
                self.last_chat_error_detail = "OpenAI empty response"
            await self.user_storage.log_llm_completion_usage(
                user_id=user_id,
                provider="openai",
                model=model,
                usage=getattr(response, "usage", None),
                request_kind="chat_completion_fallback",
                request_id=str(uuid.uuid4()),
            )
            return reply_text
        except asyncio.TimeoutError:
            self.last_chat_error = "timeout"
            self.last_chat_error_detail = "OpenAI fallback timeout"
            logger.error("OpenAI fallback timeout user=%s", user_id)
            return None
        except Exception as e:
            self.last_chat_error = "api_error"
            self.last_chat_error_detail = str(e)
            logger.error("OpenAI fallback failed user=%s: %s", user_id, e)
            return None

    async def format_reply_to_telegram_html(self, raw_text: str, user_id: int) -> Optional[str]:
        """
        Отдельный вызов DeepSeek: Markdown/plain → HTML Telegram.
        В контекст подмешиваются последние реплики из того же источника, что и основной диалог.
        ``request_kind=telegram_html_format_auxiliary`` в token_usage.
        """
        try:
            hist = await self.user_storage.get_private_chat_history(
                user_id, limit=self.HISTORY_LIMIT
            )
            ctx = _format_context_tail(hist)
            if ctx.strip():
                user_block = (
                    "Контекст диалога (для согласованности; не копируй его в ответ, только разметь текст ниже):\n"
                    f"{ctx}\n\n---\n\n"
                    "Отформатируй в Telegram HTML только следующий ответ ассистента:\n\n"
                    f"{raw_text}"
                )
            else:
                user_block = (
                    "Отформатируй в Telegram HTML следующий текст (ответ ассистента):\n\n"
                    f"{raw_text}"
                )

            messages = [
                {"role": "system", "content": _TELEGRAM_HTML_FORMAT_SYSTEM},
                {"role": "user", "content": user_block},
            ]
            est_out = min(8192, max(512, len(user_block) // 3 + len(raw_text) // 2 + 1024))

            response, provider, model = await request_with_fallback(
                self.client, model=self.CHAT_MODEL, messages=messages,
                temperature=0.15, max_tokens=est_out, timeout=_DEEPSEEK_HTML_FORMAT_WAIT_SEC,
                user_id=user_id, request_kind=TELEGRAM_HTML_FORMAT_REQUEST_KIND,
                user_storage=self.user_storage,
            )

            usage = getattr(response, "usage", None)
            request_id = str(uuid.uuid4())
            out = (
                response.choices[0].message.content.strip()
                if response.choices
                and response.choices[0].message
                and response.choices[0].message.content
                else ""
            )
            out = strip_llm_code_fence(out)

            await self.user_storage.log_llm_completion_usage(
                user_id=user_id,
                provider=provider,
                model=model,
                usage=usage,
                request_kind=TELEGRAM_HTML_FORMAT_REQUEST_KIND,
                request_id=request_id,
                metadata={
                    "purpose": "telegram_html_auxiliary_format",
                    "is_auxiliary_llm_formatting": True,
                    "formatter": provider,
                    "input_chars": len(raw_text),
                    "output_chars": len(out),
                },
            )
            pt, ct, tt, *_ = extract_token_counts_and_extras(usage)
            await self.user_storage.log_interaction(
                user_id=user_id,
                event_category="llm",
                event_type=f"{provider}_{TELEGRAM_HTML_FORMAT_REQUEST_KIND}",
                data={
                    "provider": provider,
                    "request_id": request_id,
                    "model": model,
                    "request_kind": TELEGRAM_HTML_FORMAT_REQUEST_KIND,
                    "prompt_tokens": pt,
                    "completion_tokens": ct,
                    "total_tokens": tt,
                },
                source=provider,
                outcome="success",
            )
            return out or None

        except asyncio.TimeoutError:
            logger.error("❌ LLM HTML format timeout for user %s", user_id)
            await self.user_storage.log_interaction(
                user_id=user_id,
                event_category="llm",
                event_type="telegram_html_format_timeout",
                data={},
                source="llm",
                outcome="error",
            )
            return None
        except Exception as e:
            logger.error("❌ LLM HTML format error for user %s: %s", user_id, e)
            await self.user_storage.log_interaction(
                user_id=user_id,
                event_category="llm",
                event_type="telegram_html_format_error",
                data={"error": str(e)},
                source="llm",
                outcome="error",
            )
            return None

    async def complete(
        self,
        *,
        system_prompt: str,
        user_content: str,
        user_id: int,
        request_kind: str = "chat_completion",
        temperature: float = 0.6,
        max_tokens: int = 2048,
        thinking: Optional[ThinkingMode] = None,
        reasoning_effort: Optional[str] = None,
    ) -> Optional[str]:
        """Один изолированный запрос к DeepSeek без истории из БД."""
        result = await self.complete_ex(
            system_prompt=system_prompt,
            user_content=user_content,
            user_id=user_id,
            request_kind=request_kind,
            temperature=temperature,
            max_tokens=max_tokens,
            thinking=thinking,
            reasoning_effort=reasoning_effort,
        )
        return result.text if result else None

    async def complete_ex(
        self,
        *,
        system_prompt: str,
        user_content: str,
        user_id: int,
        request_kind: str = "chat_completion",
        temperature: float = 0.6,
        max_tokens: int = 2048,
        thinking: Optional[ThinkingMode] = None,
        reasoning_effort: Optional[str] = None,
        use_openai: bool = False,
    ) -> ChatCompleteResult:
        """Как complete, но с finish_reason / token counts (для retry обрыва молитвы)."""
        return await self._complete_messages_ex(
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            user_id=user_id, request_kind=request_kind, temperature=temperature,
            max_tokens=max_tokens, thinking=thinking, reasoning_effort=reasoning_effort,
            use_openai=use_openai,
        )

    async def _complete_messages_ex(
        self, *, messages, user_id, request_kind, temperature, max_tokens,
        thinking=None, reasoning_effort=None, use_openai=False,
    ) -> ChatCompleteResult:
        options = {}
        if thinking:
            options["extra_body"] = {"thinking": {"type": thinking}}
        if reasoning_effort:
            options["reasoning_effort"] = reasoning_effort
        try:
            response, provider, model = await request_with_fallback(
                self.client, model=self.CHAT_MODEL, messages=messages,
                temperature=temperature, max_tokens=max_tokens, deepseek_options=options,
                user_id=user_id, request_kind=request_kind, force_openai=use_openai,
                user_storage=self.user_storage,
            )
            usage = getattr(response, "usage", None)
            request_id = str(uuid.uuid4())
            choice = response.choices[0] if response.choices else None
            reply_text = _message_text(choice.message if choice else None)
            finish_reason = getattr(choice, "finish_reason", None) if choice else None
            completion_tokens = getattr(usage, "completion_tokens", None) if usage else None
            reasoning_tokens = None
            if usage is not None:
                details = getattr(usage, "completion_tokens_details", None)
                if details is not None:
                    reasoning_tokens = getattr(details, "reasoning_tokens", None)
                if reasoning_tokens is None:
                    # OpenAI SDK иногда кладёт в model_extra / dict
                    raw = getattr(usage, "model_extra", None) or {}
                    if isinstance(raw, dict):
                        ctd = raw.get("completion_tokens_details") or {}
                        if isinstance(ctd, dict):
                            reasoning_tokens = ctd.get("reasoning_tokens")
            if not reply_text:
                logger.warning(
                    "%s complete empty kind=%s user=%s finish=%s completion_tokens=%s reasoning=%s",
                    provider,
                    request_kind,
                    user_id,
                    finish_reason,
                    completion_tokens,
                    reasoning_tokens,
                )

            await self.user_storage.log_llm_completion_usage(
                user_id=user_id,
                provider=provider,
                model=model,
                usage=usage,
                request_kind=request_kind,
                request_id=request_id,
            )
            text = (reply_text or "").strip() or None
            logger.info(
                "%s complete done kind=%s user=%s reply_chars=%s finish=%s "
                "completion_tokens=%s reasoning_tokens=%s",
                provider,
                request_kind,
                user_id,
                len(text or ""),
                finish_reason,
                completion_tokens,
                reasoning_tokens,
            )
            return ChatCompleteResult(
                text=text, provider=provider,
                finish_reason=str(finish_reason) if finish_reason else None,
                completion_tokens=int(completion_tokens) if completion_tokens is not None else None,
                reasoning_tokens=int(reasoning_tokens) if reasoning_tokens is not None else None,
            )
        except Exception as e:
            logger.error("LLM complete (%s) user=%s: %r", request_kind, user_id, e)
            return ChatCompleteResult(text=None, finish_reason="api_error", provider="openai")

    async def complete_with_messages(
        self,
        *,
        messages: List[Dict[str, str]],
        user_id: int,
        request_kind: str = "chat_completion",
        temperature: float = 0.6,
        max_tokens: int = 2048,
    ) -> Optional[str]:
        """Запрос с полноценной историей сообщений (system/user/assistant)."""
        result = await self._complete_messages_ex(
            messages=messages, user_id=user_id, request_kind=request_kind,
            temperature=temperature, max_tokens=max_tokens,
        )
        return result.text
