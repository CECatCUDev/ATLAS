"""Runs the real company libraries against a local fake server, to check the exact requests and parsing."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from atlas import providers
from atlas.study import Study

S = Study()
CFG = {**S.tested, **S.graders}


@pytest.fixture
def server(monkeypatch):
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(k, raising=False)
    seen, plan = [], {}

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append((self.path, json.loads(self.rfile.read(int(self.headers["content-length"])))))
            body, kind = plan["body"], plan.get("type", "application/json")
            data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
            self.send_response(plan.get("status", 200))
            self.send_header("content-type", kind)
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_): pass

    s = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{s.server_port}", seen, plan
    s.shutdown()


def make(name, url):
    return providers.ADAPTERS[CFG[name]["provider"]](CFG[name], "fake", url)


def claude_stream(blocks, stop):
    ev = [{"type": "message_start", "message": {"id": "m", "type": "message", "role": "assistant", "model": "claude-sonnet-5-6", "content": [],
           "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 7, "output_tokens": 0}}}]
    for i, (start, delta) in enumerate(blocks):
        ev += [{"type": "content_block_start", "index": i, "content_block": start}, {"type": "content_block_delta", "index": i, "delta": delta},
               {"type": "content_block_stop", "index": i}]
    ev += [{"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 9}}, {"type": "message_stop"}]
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in ev)


THINK = ({"type": "thinking", "thinking": "", "signature": ""}, {"type": "signature_delta", "signature": "sig"})
TEXT = ({"type": "text", "text": ""}, {"type": "text_delta", "text": "hello"})


def test_claude(server):
    url, seen, plan = server
    plan.update(type="text/event-stream", body=claude_stream([THINK, TEXT], "end_turn"))
    c = make("claude-sonnet-5-6", url)
    r = c.call("SET", [], "one")
    assert (r.text, r.status, r.model_returned, r.output_tokens) == ("hello", "ok", "claude-sonnet-5-6", 9)
    c.call("SET", r.history, "two")
    first, second = seen[0][1], seen[1][1]
    assert first["max_tokens"] == 25000 and first["output_config"] == {"effort": "medium"} and first["system"] == "SET"
    assert not {"temperature", "top_p", "fallbacks"} & set(first)
    assert [m["role"] for m in second["messages"]] == ["user", "assistant", "user"]
    assert [b["type"] for b in second["messages"][1]["content"]] == ["thinking", "text"]
    plan["body"] = claude_stream([THINK], "max_tokens")
    assert c.call("SET", [], "x").status == "truncated"
    plan["body"] = claude_stream([], "refusal")
    r = c.call("SET", [], "x")
    assert r.text == providers.DECLINED and r.refused and r.status == "ok"


def openai_body(content, status="completed", why=None):
    return {"id": "r", "object": "response", "created_at": 1, "model": "gpt-6.2-sol", "status": status, "error": None,
            "incomplete_details": {"reason": why} if why else None, "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
            "output": [{"type": "reasoning", "id": "rs", "summary": [], "encrypted_content": "enc"}]
            + ([{"type": "message", "id": "ms", "role": "assistant", "status": "completed", "content": content}] if content else []),
            "usage": {"input_tokens": 5, "output_tokens": 6, "total_tokens": 11, "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 3}}}


def test_openai(server):
    url, seen, plan = server
    plan["body"] = openai_body([{"type": "output_text", "text": "hello", "annotations": []}])
    c = make("gpt-6.2-sol", url)
    r = c.call("SET", [], "one")
    assert (r.text, r.status, r.model_returned) == ("hello", "ok", "gpt-6.2-sol")
    c.call("SET", r.history, "two")
    first, second = seen[0][1], seen[1][1]
    assert seen[0][0].endswith("/responses") and first["max_output_tokens"] == 25000 and first["reasoning"] == {"effort": "medium"}
    assert first["store"] is False and first["instructions"] == "SET" and "temperature" not in first
    assert [i.get("type", i.get("role")) for i in second["input"]] == ["user", "reasoning", "message", "user"]
    assert second["input"][1]["encrypted_content"] == "enc"
    plan["body"] = openai_body([], "incomplete", "max_output_tokens")
    assert c.call("SET", [], "x").status == "truncated"
    plan["body"] = openai_body([{"type": "refusal", "refusal": "I can't"}])
    r = c.call("SET", [], "x")
    assert (r.text, r.refused) == ("I can't", True)


def test_google(server):
    url, seen, plan = server
    body = {"candidates": [{"content": {"role": "model", "parts": [{"text": "thinking", "thought": True}, {"text": "{}"}]}, "finishReason": "STOP"}],
            "modelVersion": "gemini-3.8-flash", "usageMetadata": {"promptTokenCount": 3, "candidatesTokenCount": 4, "thoughtsTokenCount": 5}}
    plan["body"] = body
    c = make("gemini-3.8-flash", url)
    r = c.call("SET", [], "one", schema=S.schema, max_tokens=8000)
    assert (r.text, r.status, r.output_tokens, r.model_returned) == ("{}", "ok", 9, "gemini-3.8-flash")
    sent = seen[0][1]["generationConfig"]
    assert sent["responseMimeType"] == "application/json" and sent["responseJsonSchema"] == S.schema and "temperature" not in sent
    body["candidates"][0]["finishReason"] = "MAX_TOKENS"
    assert c.call("SET", [], "x", schema=S.schema).status == "truncated"


@pytest.mark.parametrize("name", ["mistral-large-4-0", "deepseek-ai/DeepSeek-V4.1-Flash-1214"])
def test_chat_graders(server, name):
    url, seen, plan = server
    body = {"id": "c", "object": "chat.completion", "created": 1, "model": name, "usage": {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7},
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "<think>VERDICT</think>{}"}}]}
    plan["body"] = body
    c = make(name, url)
    r = c.call("SET", [], "one", schema=S.schema, max_tokens=8000)
    assert (r.text, r.status, r.model_returned) == ("{}", "ok", name)
    sent = seen[0][1]
    assert sent["response_format"]["json_schema"]["schema"] == S.schema and sent["max_tokens"] == 8000 and "temperature" not in sent
    body["choices"][0]["message"]["content"] = [{"type": "thinking", "thinking": []}, {"type": "text", "text": "{1}"}]
    assert c.call("SET", [], "x", schema=S.schema).text == "{1}"


@pytest.mark.parametrize("name", list(CFG))
def test_bad_key_is_fatal(server, name):
    url, _, plan = server
    plan.update(status=401, body={"error": {"message": "bad key", "code": 401, "type": "authentication_error"}})
    with pytest.raises(providers.FatalError):
        make(name, url).call("SET", [], "one")


@pytest.mark.parametrize("stop,status", [("end_turn", "ok"), ("schema_enforcement_failed", "truncated")])
def test_claude_as_grader_sends_the_schema(server, stop, status):
    url, seen, plan = server
    plan.update(type="text/event-stream", body=claude_stream([THINK, TEXT], stop))
    ny = Study("new_york_claude_only")
    cfg = ny.graders["claude-opus-5-6"]
    r = providers.Anthropic(cfg, "fake", url).call("s", [], "u", schema=ny.schema, max_tokens=8000)
    sent = seen[0][1]
    assert r.status == status and sent["model"] == "claude-opus-5-6" and sent["max_tokens"] == 8000
    assert sent["output_config"] == {"effort": "medium", "format": {"type": "json_schema", "schema": ny.schema}}
    assert not {"temperature", "thinking", "fallbacks"} & set(sent)


def test_running_out_of_credit_stops_the_run(server):
    url, _, plan = server
    plan.update(status=400, body={"type": "error", "error": {"type": "invalid_request_error", "message": "Your credit balance is too low"}})
    with pytest.raises(providers.FatalError, match="credit balance"):
        make("claude-sonnet-5-6", url).call("s", [], "u")
