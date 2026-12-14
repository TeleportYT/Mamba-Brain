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


async def test_ca_bundle_keeps_public_roots(tmp_path):
    """Regression: mounting an internal CA must not drop public roots (broke the NVIDIA dev API)."""
    import subprocess

    from app.connectors.readonly import ssl_context

    ca = tmp_path / "ca.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=t",
                    "-keyout", str(tmp_path / "k"), "-out", str(ca)], check=True, capture_output=True)
    ctx = ssl_context(str(ca))
    subjects = [dict(x[0] for x in c["subject"]).get("commonName") for c in ctx.get_ca_certs()]
    assert "t" in subjects and len(subjects) > 50


@respx.mock
async def test_llm_failure_is_reported_not_dropped():
    from app.db import session_scope
    from app.engine.reasoning import Reasoner, close_clients

    respx.post("http://vllm:8000/v1/chat/completions").mock(return_value=httpx.Response(401, json={"error": "bad"}))
    async with session_scope() as s:
        r = Reasoner(s)
        r.llm = client()
        events = [e async for e in r.run("is vs-payments ok?")]
        await close_clients(r)
    err = next(e for e in events if e["type"] == "error")
    assert "HTTP 401" in err["message"] and "API key" in err["message"]
    assert events[-1]["type"] == "done"


@respx.mock
async def test_reasoning_effort_sent_and_dropped_if_rejected():
    calls = []

    def handler(req: httpx.Request):
        body = json.loads(req.content)
        calls.append(body)
        if "reasoning_effort" in body:
            return httpx.Response(400, json={"error": "unknown field reasoning_effort"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    respx.post("http://vllm:8000/v1/chat/completions").mock(side_effect=handler)
    c = LLMClient(provider="openai_compat", base_url="http://vllm:8000/v1", model="m", reasoning_effort="low")
    assert await c.complete([ChatMessage("user", "q")]) == "ok"
    assert calls[0]["reasoning_effort"] == "low" and "reasoning_effort" not in calls[1]
    await c.complete([ChatMessage("user", "q")])
    assert len(calls) == 3  # remembered, no second 400


@respx.mock
async def test_stream_reports_thinking_without_leaking_it():
    sse = (b'data: {"choices":[{"delta":{"reasoning_content":"secret plan"}}]}\n\n'
           b'data: {"choices":[{"delta":{"content":"<think>more</think>Hi there"}}]}\n\ndata: [DONE]\n\n')
    respx.post("http://vllm:8000/v1/chat/completions").mock(return_value=httpx.Response(200, content=sse))
    evs = [e async for e in client().stream_events([ChatMessage("user", "hi")])]
    assert evs[0] == ("thinking", "")
    assert "".join(t for k, t in evs if k == "content") == "Hi there"
    assert "secret" not in json.dumps(evs)


@respx.mock
async def test_busy_endpoint_is_retried_before_any_words():
    ok = b'data: {"choices":[{"delta":{"content":"fine"}}]}\n\ndata: [DONE]\n\n'
    seq = [httpx.ReadTimeout("slow"), httpx.Response(503), httpx.Response(200, content=ok)]

    def handler(req):
        r = seq.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    respx.post("http://vllm:8000/v1/chat/completions").mock(side_effect=handler)
    c = client()
    c.retry_backoff_s = 0
    events = [e async for e in c.stream_events([ChatMessage("user", "q")])]
    assert events == [("retry", "ReadTimeout"), ("retry", "HTTP 503"), ("content", "fine")]
    # never past the budget, and never for a real error such as a bad key
    seq[:] = [httpx.ReadTimeout("slow")] * 3
    try:
        _ = [e async for e in c.stream_events([ChatMessage("user", "q")])]
        raise AssertionError("expected timeout")
    except httpx.ReadTimeout:
        pass
    seq[:] = [httpx.Response(401)]
    try:
        _ = [e async for e in c.stream_events([ChatMessage("user", "q")])]
        raise AssertionError("expected 401")
    except httpx.HTTPStatusError as exc:
        assert exc.response.status_code == 401 and not seq


@respx.mock
async def test_no_retry_once_words_arrived():
    class Cut(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"choices":[{"delta":{"content":"half"}}]}\n\n'
            raise httpx.RemoteProtocolError("connection dropped")

    route = respx.post("http://vllm:8000/v1/chat/completions").mock(
        return_value=httpx.Response(200, stream=Cut()))
    c = client()
    c.retry_backoff_s = 0
    got = []
    try:
        async for e in c.stream_events([ChatMessage("user", "q")]):
            got.append(e)
        raise AssertionError("expected error")
    except httpx.RemoteProtocolError:
        pass
    assert got == [("content", "half")] and route.call_count == 1


@respx.mock
async def test_latency_probe(capsys, monkeypatch):
    from app import llmprobe

    tool = b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"a","function":{"name":"avi_pools",' \
           b'"arguments":"{}"}}]}}]}\n\ndata: [DONE]\n\n'
    plain = b'data: {"choices":[{"delta":{"reasoning_content":"hm"}}]}\n\n' \
            b'data: {"choices":[{"delta":{"content":"OK"}}]}\n\ndata: [DONE]\n\n'
    respx.post("http://vllm:8000/v1/chat/completions").mock(
        side_effect=lambda req: httpx.Response(200, content=tool if b'"tools"' in req.content else plain))
    monkeypatch.setattr(llmprobe, "get_llm", client)
    assert await llmprobe.main(["--model", "m", "--model", "qwen-x", "--runs", "2"]) == 0
    out = capsys.readouterr().out
    assert "qwen-x" in out and "called a tool 2/2" in out and out.count("with tools") == 2


@respx.mock
async def test_litellm_proxy_quirks():
    """LiteLLM answers 400 UnsupportedParamsError for params a backend doesn't take; other 400s
    (e.g. prompt too long) must not switch tool calling off for good."""
    tool = b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"a","function":{"name":"avi_pools",' \
           b'"arguments":"{}"}}]}}]}\n\ndata: [DONE]\n\n'
    bodies = []

    def handler(req):
        body = json.loads(req.content)
        bodies.append(body)
        if "reasoning_effort" in body:
            return httpx.Response(400, json={"error": {"message": "litellm.UnsupportedParamsError: hosted_vllm "
                                                       "does not support parameters: ['reasoning_effort']",
                                                       "type": "None", "param": None, "code": "400"}})
        return httpx.Response(200, content=tool)

    respx.post("http://litellm:4000/v1/chat/completions").mock(side_effect=handler)
    c = LLMClient(provider="openai_compat", base_url="http://litellm:4000/v1", model="glm",
                  api_key="sk-virtual", reasoning_effort="low")  # leakcheck: allow
    tools = [{"type": "function", "function": {"name": "avi_pools", "parameters": {"type": "object"}}}]
    out = [e async for e in c.stream_chat([ChatMessage("user", "q")], tools)]
    assert out[-1][0] == "tool_calls" and c.tools_supported and "reasoning_effort" not in bodies[-1]

    respx.post("http://litellm:4000/v1/chat/completions").mock(return_value=httpx.Response(
        400, json={"error": {"message": "ContextWindowExceededError: prompt is too long"}}))
    try:
        _ = [e async for e in c.stream_chat([ChatMessage("user", "q")], tools)]
        raise AssertionError("expected 400")
    except httpx.HTTPStatusError:
        pass
    assert c.tools_supported  # still on


def test_fast_model_role(monkeypatch):
    from app.config import get_llm, get_settings

    get_llm.cache_clear()
    monkeypatch.setattr(get_settings(), "llm_model", "glm")
    assert get_llm("fast").model == "glm"  # not set: same model
    get_llm.cache_clear()
    monkeypatch.setattr(get_settings(), "llm_fast_model", "qwen")
    assert get_llm().model == "glm" and get_llm("fast").model == "qwen"
    get_llm.cache_clear()


@respx.mock
async def test_dropped_connection_while_thinking_is_retried():
    """A busy endpoint (NVIDIA free tier, a proxy) can cut the stream with a ReadError after minutes of
    hidden thinking. Nothing visible arrived, so it is retried instead of failing the answer."""
    ok = b'data: {"choices":[{"delta":{"content":"fine"}}]}\n\ndata: [DONE]\n\n'

    class Cut(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"choices":[{"delta":{"reasoning_content":"hmm"}}]}\n\n'
            raise httpx.ReadError("connection reset")

    seq = [httpx.ReadError("reset"), httpx.Response(200, stream=Cut()), httpx.Response(200, content=ok)]

    def handler(req):
        r = seq.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    respx.post("http://vllm:8000/v1/chat/completions").mock(side_effect=handler)
    c = client()
    c.retries = 2
    c.retry_backoff_s = 0
    events = [e async for e in c.stream_events([ChatMessage("user", "q")])]
    assert events == [("retry", "ReadError"), ("thinking", ""), ("retry", "ReadError"), ("content", "fine")]


# --- LiteLLM keys from a site login script (MAMBA_LLM_TOKEN_COMMAND) ---

def test_token_parse_plain_and_json():
    from app.config import CommandToken
    t = CommandToken("true", 3000)
    assert t.parse("logging in...\nBearer sk-abc\n") == ("sk-abc", 3000.0)
    assert t.parse('{"access_token": "jwt.x.y", "expires_in": 600}') == ("jwt.x.y", 540.0)
    assert t.parse('{"key": "sk-1"}') == ("sk-1", 3000.0)
    assert t.parse("") == ("", 3000.0)


@respx.mock
async def test_token_command_used_cached_and_refreshed_on_401(tmp_path, monkeypatch):
    from app import config
    from app.config import CommandToken
    monkeypatch.setattr(config, "get_secrets", lambda: type("S", (), {"read": lambda self, n: {"username": "svc"}})())
    counter = tmp_path / "n"
    script = tmp_path / "get-token.sh"
    script.write_text('#!/bin/sh\nn=$(cat "$1" 2>/dev/null || echo 0); n=$((n+1)); echo $n > "$1"\n'
                      'echo "debug" >&2\necho "key-$MAMBA_LLM_AUTH_USERNAME-$n"\n')
    src = CommandToken(f"sh {script} {counter}", 3000)
    seen = []

    def handler(req: httpx.Request):
        seen.append(req.headers["Authorization"])
        if req.headers["Authorization"] == "Bearer key-svc-2" or len(seen) == 1:
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})
        return httpx.Response(401, json={"error": "expired"})

    respx.post("http://litellm/v1/chat/completions").mock(side_effect=handler)
    c = LLMClient(provider="openai_compat", base_url="http://litellm/v1", model="glm", token_source=src)
    assert await c.complete([ChatMessage("user", "a")]) == "ok"          # key-svc-1, script ran once
    assert await c.complete([ChatMessage("user", "b")]) == "ok"          # 401 with key 1 -> refresh -> key 2
    assert seen == ["Bearer key-svc-1", "Bearer key-svc-1", "Bearer key-svc-2"]
    assert counter.read_text().strip() == "2"


async def test_token_command_failure_is_clear(tmp_path):
    import pytest

    from app.config import CommandToken
    with pytest.raises(RuntimeError, match="exit 3"):
        await CommandToken("sh -c 'echo secret-ish >&2; exit 3'", 60).get()
    with pytest.raises(RuntimeError, match="no key"):
        await CommandToken("true", 60).get()


def test_llm_verify_tls_switch(monkeypatch):
    from app import config
    monkeypatch.setenv("MAMBA_LLM_PROVIDER", "openai_compat")
    monkeypatch.setenv("MAMBA_LLM_VERIFY_TLS", "false")
    config.get_settings.cache_clear()
    config.get_llm.cache_clear()
    try:
        assert config.get_llm().verify is False
    finally:
        config.get_settings.cache_clear()
        config.get_llm.cache_clear()


def test_llm_extra_headers_and_user_agent(monkeypatch):
    from app import config
    monkeypatch.setenv("MAMBA_LLM_PROVIDER", "openai_compat")
    monkeypatch.setenv("MAMBA_LLM_USER_AGENT", "claude-desktop/1.0")
    monkeypatch.setenv("MAMBA_LLM_EXTRA_HEADERS", '{"X-App": "mamba"}')
    config.get_settings.cache_clear()
    try:
        h = config._llm_headers()
        assert h["User-Agent"] == "claude-desktop/1.0" and h["X-App"] == "mamba"
    finally:
        config.get_settings.cache_clear()
    # key:value,key:value form
    monkeypatch.setenv("MAMBA_LLM_EXTRA_HEADERS", "X-App: mamba, X-Env: prod")
    config.get_settings.cache_clear()
    try:
        assert config._llm_headers()["X-Env"] == "prod"
    finally:
        config.get_settings.cache_clear()


@respx.mock
async def test_extra_headers_sent_on_chat():
    seen = {}

    def handler(req):
        seen.update(req.headers)
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    respx.post("http://g/v1/chat/completions").mock(side_effect=handler)
    c = LLMClient(provider="openai_compat", base_url="http://g/v1", model="m",
                  extra_headers={"User-Agent": "claude-code/9", "X-App": "mamba"})
    await c.complete([ChatMessage("user", "x")])
    assert seen["user-agent"] == "claude-code/9" and seen["x-app"] == "mamba"
