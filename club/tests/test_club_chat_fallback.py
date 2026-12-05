"""Exercise both SDK requests at the HTTP boundary without live credentials."""

import asyncio
import json

import httpx
import openai
import pytest

from openai_client import club_chat


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, 402, 429, 503, "timeout", "empty", "no_choices", "missing_key"])
async def test_chat_provider_switch(monkeypatch, failure):
    requests = []
    messages = [{"role": "user", "content": "Return JSON."}]

    async def handler(request):
        payload = json.loads(request.content)
        requests.append((request.url.host, payload, request.headers["authorization"]))
        primary = request.url.host == "api.deepseek.com"
        if primary and isinstance(failure, int):
            return httpx.Response(failure, json={"error": {"message": "unavailable"}})
        if primary and failure == "timeout":
            raise httpx.ReadTimeout("timeout", request=request)
        text = " " if primary and failure == "empty" else "{}"
        choices = [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}]
        return httpx.Response(200, json={
            "id": "test", "object": "chat.completion", "created": 1, "model": payload["model"],
            "choices": [] if primary and failure == "no_choices" else choices,
        })

    def client(**kwargs):
        return openai.AsyncOpenAI(http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), **kwargs)

    monkeypatch.setattr(club_chat, "AsyncOpenAI", client)
    monkeypatch.setenv("OPENAI_API_KEY", "fallback-key")
    monkeypatch.setenv("OPENAI_CHAT_MODEL", "gpt-4o-mini")
    chat = club_chat.ClubChatClient(api_key=None if failure == "missing_key" else "primary-key", timeout=1)
    result = await chat.chat.completions.create(
        model="deepseek-chat", messages=messages, temperature=0.2, max_tokens=50,
        response_format={"type": "json_object"}, extra_body={"thinking": {"type": "disabled"}},
    )
    expected_hosts = [] if failure == "missing_key" else ["api.deepseek.com"]
    if failure:
        expected_hosts.append("api.openai.com")
    assert [host for host, _, _ in requests] == expected_hosts
    for host, data, auth in requests:
        primary = host == "api.deepseek.com"
        assert auth == ("Bearer primary-key" if primary else "Bearer fallback-key")
        assert ("thinking" in data) == primary
        assert data["messages"] == messages
        assert data["response_format"] == {"type": "json_object"}
        assert data["max_tokens"] == 50
    assert club_chat.completion_route(result, "deepseek-chat") == (
        ("openai", "gpt-4o-mini") if failure else ("deepseek", "deepseek-chat")
    )


@pytest.mark.asyncio
async def test_cancellation_does_not_send_to_backup(monkeypatch):
    async def cancelled(*args):
        raise asyncio.CancelledError
    monkeypatch.setattr(club_chat, "_request", cancelled)
    with pytest.raises(asyncio.CancelledError):
        await club_chat.ClubChatClient(api_key="primary", timeout=1).create(model="deepseek-chat", messages=[])
