import json

import httpx
import respx

from app.config import ChatMessage, LLMClient


def client():
    return LLMClient(provider="openai_compat", base_url="http://vllm:8000/v1", model="m", api_key="k")


@respx.mock
async def test_json_mode_falls_back_when_unsupported():
    calls = []

    def handler(req: httpx.Request):
        body = json.loads(req.content)
        calls.append(body)
        if "response_format" in body:
            return httpx.Response(400, json={"error": "response_format not supported"})
        return httpx.Response(200, json={"choices": [{"message": {"content": '```json\n{"premises": ["a"]}\n```'}}]})

    respx.post("http://vllm:8000/v1/chat/completions").mock(side_effect=handler)
    c = client()
    out = await c.complete([ChatMessage("user", "x")], json_mode=True)
    assert json.loads(out) == {"premises": ["a"]}
    assert len(calls) == 2 and calls[0]["max_tokens"] == 2048
    await c.complete([ChatMessage("user", "y")], json_mode=True)
    assert "response_format" not in calls[-1]  # remembered


@respx.mock
async def test_stream_and_auth_header():
    sse = (b'data: {"choices":[{"delta":{"content":"Hel"}}]}\n\n'
           b'data: {"choices":[{"delta":{"content":"lo"}}]}\n\ndata: [DONE]\n\n')
    route = respx.post("http://vllm:8000/v1/chat/completions").mock(return_value=httpx.Response(200, content=sse))
    out = "".join([t async for t in client().stream([ChatMessage("user", "hi")])])
    assert out == "Hello"
    assert route.calls[0].request.headers["authorization"] == "Bearer k"


@respx.mock
async def test_health():
    respx.get("http://vllm:8000/v1/models").mock(return_value=httpx.Response(200, json={"data": [{"id": "m"}]}))
    assert (await client().health())["ok"] is True


@respx.mock
async def test_reasoning_is_stripped():
    sse = (b'data: {"choices":[{"delta":{"content":"<think>let me"}}]}\n\n'
           b'data: {"choices":[{"delta":{"content":" think</think>Answer"}}]}\n\n'
           b'data: {"choices":[{"delta":{"reasoning_content":"hidden"}}]}\n\n'
           b'data: {"choices":[{"delta":{"content":" here"}}]}\n\ndata: [DONE]\n\n')
    respx.post("http://vllm:8000/v1/chat/completions").mock(return_value=httpx.Response(200, content=sse))
    assert "".join([t async for t in client().stream([ChatMessage("user", "q")])]) == "Answer here"
    respx.post("http://vllm:8000/v1/chat/completions").mock(return_value=httpx.Response(
        200, json={"choices": [{"message": {"content": "<think>x</think>\n{\"a\": 1}"}}]}))
    assert json.loads(await client().complete([ChatMessage("user", "q")], json_mode=True)) == {"a": 1}
