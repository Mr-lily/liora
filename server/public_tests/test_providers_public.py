"""Transport-level acceptance tests. All hosts, inputs, tokens and replies are synthetic."""
import asyncio
import json
import socket
import os
from xml.etree import ElementTree

import httpx
import pytest

from app.core.config import Settings
from app.services import llm, settings_store, tts, voice_catalog, voice_clone, websearch


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    # No change from environment/SQLite can affect a test's network destination.
    monkeypatch.setattr(settings_store, "effective", lambda k, d="": d)
    for name in list(os.environ):
        if name.upper().startswith(("LLM_", "TTS_", "WEBSEARCH_", "DANMAKU_WEBSEARCH")):
            monkeypatch.delenv(name,raising=False)
    real_connect = socket.socket.connect
    def no_connect(sock, address):
        # Windows implements asyncio's internal socketpair via a local TCP pair.
        if isinstance(address,tuple) and address[0] in ("127.0.0.1","::1"):
            return real_connect(sock,address)
        pytest.fail("unexpected outbound socket in an offline provider test")
    monkeypatch.setattr(socket.socket, "connect", no_connect)


@pytest.fixture
def transport(monkeypatch):
    real = httpx.AsyncClient
    def setup(fn):
        calls=[]
        def record(req):
            calls.append(req)
            return fn(req)
        def make(*a, **kw):
            return real(*a, transport=httpx.MockTransport(record), **kw)
        monkeypatch.setattr(httpx, "AsyncClient", make)
        return calls
    return setup


def cfg(**kw):
    return Settings(_env_file=None, tts_deess=False, tts_lead_trim=False, **kw)


def response_audio():
    return httpx.Response(200, content=b"ID3"+b"Z"*4096, headers={"Content-Type":"audio/mpeg"})


def generate(g):
    return run(g.generate_scripts(industry="通用",role="assistant",trigger="keyword",
                                  context=[],variables={"danmaku":"开放时间？"},max_candidates=1))


def test_defaults_are_disconnected(transport):
    calls=transport(lambda req: pytest.fail("mock contacted a provider"))
    s=cfg()
    assert (s.tts_provider,s.llm_provider,s.websearch_provider)==("mock","mock","none")
    audio,ext,_ = run(tts.TTSProxy(s).synthesize("本地", ""))
    assert ext=="wav" and audio.startswith(b"RIFF")
    assert generate(llm.LLMGateway(s)).provider=="mock"
    assert run(websearch.WebSearchClient(s).search("示例展馆"))==[]
    with pytest.raises(voice_clone.VoiceCloneError):
        run(voice_clone.create_voice(s,audio=b"0"*2048,filename="ok.wav"))
    assert calls==[]


@pytest.mark.parametrize("provider,suffix", [("openai-compatible","/v1/audio/speech"),("minimax","/v1/t2a_v2"),("azure","/cognitiveservices/v1")])
def test_real_voice_contract(transport,provider,suffix):
    def respond(req):
        assert req.url.host=="speech.example.invalid" and req.url.path==suffix
        if provider=="azure":
            assert req.headers["Ocp-Apim-Subscription-Key"]=="fixture-api-key"
            root=ElementTree.fromstring(req.content)
            assert "测试 & <" in "".join(root.itertext())
            assert root.find(".//{*}voice").attrib["name"]=="zh-CN-YunxiNeural"
            return response_audio()
        assert req.headers["Authorization"]=="Bearer fixture-api-key"
        body=json.loads(req.content)
        if provider=="minimax":
            assert body["voice_setting"]["voice_id"]=="demo-one" and req.url.params["GroupId"]=="demo-group"
            return httpx.Response(200,json={"base_resp":{"status_code":0},"data":{"audio":"4142"},"extra_info":{"audio_length":530}})
        assert body["voice"]=="demo-one" and body["input"]=="测试 & <" and body["model"]=="demo-model"
        return response_audio()
    calls=transport(respond)
    s=cfg(tts_provider=provider,tts_base_url="https://speech.example.invalid"+("/v1" if provider=="openai-compatible" else ""),
          tts_api_key="fixture-api-key",tts_model="demo-model",tts_minimax_group_id="demo-group")
    audio,ext,ms=run(tts.TTSProxy(s).synthesize("测试 & <", "zh-CN-YunxiNeural" if provider=="azure" else "demo-one"))
    assert audio and ext=="mp3" and ms>0 and len(calls)==1


def test_qwen_download_without_bearer(transport):
    def respond(req):
        if req.method=="GET":
            assert req.url.host=="media.example.invalid" and "authorization" not in req.headers
            return response_audio()
        assert req.url.path=="/api/v1/services/audio/tts/SpeechSynthesizer" and req.headers["authorization"]=="Bearer fixture-api-key"
        b=json.loads(req.content)
        assert b["input"]["voice"]=="longanhuan_v3.1" and b["input"]["text"]=="测试"
        return httpx.Response(200,json={"output":{"audio":{"url":"https://media.example.invalid/mock?exp=1"}}})
    calls=transport(respond)
    s=cfg(tts_provider="qwen",tts_base_url="https://speech.example.invalid",tts_api_key="fixture-api-key",
          tts_audio_hosts="media.example.invalid")
    assert run(tts.TTSProxy(s).synthesize("测试","longanhuan_v3.1"))[0]
    assert len(calls)==2


def test_unlisted_audio_host_is_never_fetched(transport):
    calls=transport(lambda req: httpx.Response(200,json={"output":{"audio":{"url":"https://unexpected.example.invalid/a.mp3"}}}))
    s=cfg(tts_provider="qwen",tts_base_url="https://speech.example.invalid",tts_api_key="fixture-api-key")
    with pytest.raises(RuntimeError): run(tts.TTSProxy(s).synthesize("测试",""))
    assert len(calls)==1


@pytest.mark.parametrize("provider",["qwen","minimax","azure","openai-compatible","bad"])
def test_remote_missing_key_makes_no_request(transport,provider):
    calls=transport(lambda req: pytest.fail("sent private text without configured authentication"))
    s=cfg(tts_provider=provider,tts_base_url="https://speech.example.invalid",tts_api_key="",tts_model="demo-model",tts_voice="demo-voice")
    with pytest.raises(RuntimeError):
        run(tts.TTSProxy(s).synthesize("示例","demo-voice"))
    assert not calls


def test_remote_tts_fails_instead_of_caching_mock(transport):
    calls=transport(lambda req: httpx.Response(401))
    s=cfg(tts_provider="openai-compatible",tts_base_url="https://speech.example.invalid/v1",
          tts_api_key="fixture-api-key",tts_model="demo-model",tts_fallback_provider="edge")
    with pytest.raises(RuntimeError):run(tts.TTSProxy(s).synthesize("测试","demo-one"))
    assert len(calls)==1


def test_openai_compatible_local_no_bearer(transport):
    def respond(req):
        assert req.url.host=="127.0.0.1" and "authorization" not in req.headers
        return response_audio()
    calls=transport(respond)
    s=cfg(tts_provider="openai-compatible",tts_base_url="http://127.0.0.1:9000/v1",tts_model="test",tts_api_key="")
    assert run(tts.TTSProxy(s).synthesize("测试","demo"))[0] and len(calls)==1


def test_clone_enrollment_lifecycle(transport):
    def respond(req):
        assert req.url.path=="/api/v1/services/audio/tts/customization" and req.headers["authorization"]=="Bearer fixture-api-key"
        body=json.loads(req.content); assert body["model"]=="voice-enrollment"
        i=body["input"]; action=i["action"]
        if action=="create_voice":
            assert i["audio"].startswith("data:audio/wav;base64,") and i["target_model"]=="demo-model"
            return httpx.Response(200,json={"output":{"voice_id":"demo-voice"}})
        assert i["voice_id"]=="demo-voice"
        return httpx.Response(200,json={"output":{"status":"OK"} if action=="query_voice" else {}})
    calls=transport(respond)
    s=cfg(tts_provider="qwen",tts_base_url="https://speech.example.invalid",tts_api_key="fixture-api-key",tts_model="demo-model")
    vid=run(voice_clone.create_voice(s,audio=b"0"*2048,filename="sample.wav",language_hints=["zh"]))
    assert vid=="demo-voice" and run(voice_clone.query_voice(s,vid))=="ready" and run(voice_clone.delete_voice(s,vid))
    assert len(calls)==3


def test_clone_failure_does_not_echo_provider_body(transport):
    transport(lambda req:httpx.Response(400,text="do-not-display-this-private-payload"))
    s=cfg(tts_provider="qwen",tts_base_url="https://speech.example.invalid",tts_api_key="fixture-api-key")
    with pytest.raises(voice_clone.VoiceCloneError) as e: run(voice_clone.query_voice(s,"demo"))
    assert "400" in str(e.value) and "private-payload" not in str(e.value)


def test_language_model_success_and_semantic_subpaths(transport):
    queue=['["合成样例回答"]','[0,0]','{"id":"h","facet":"f","scope":"s"}','["改写"]']
    def respond(req):
        assert req.url.path=="/v1/chat/completions" and req.headers["authorization"]=="Bearer fixture-api-key"
        b=json.loads(req.content); assert b["model"]=="test-model" and b["messages"]
        return httpx.Response(200,json={"choices":[{"message":{"content":queue.pop(0)}}]})
    calls=transport(respond)
    s=cfg(llm_provider="openai-compatible",llm_base_url="https://model.example.invalid/v1",llm_api_key="fixture-api-key",llm_model="test-model")
    g=llm.LLMGateway(s)
    r=generate(g)
    assert r.candidates==["合成样例回答"] and not r.degraded
    assert run(g.semantic_groups(["怎么预约","如何预约"]))==[0,0]
    assert run(g.classify_grounded_intent({"id":"h"}))["facet"]=="f"
    assert run(g.rewrite_grounded([{"id":"test","fact":"示例"}]))==["改写"]
    assert len(calls)==4


@pytest.mark.parametrize("url,key,model", [("","","m"),("https://model.example.invalid/v1","","m"),("https://model.example.invalid/v1","fixture-api-key","")])
def test_missing_model_configuration_never_sends(transport,url,key,model):
    calls=transport(lambda req:pytest.fail("unconfigured model made a network request"))
    g=llm.LLMGateway(cfg(llm_provider="openai-compatible",llm_base_url=url,llm_api_key=key,llm_model=model))
    r=generate(g);assert r.degraded and not r.candidates and not calls


def test_language_model_bad_reply_is_not_success(transport):
    calls=transport(lambda req:httpx.Response(401))
    g=llm.LLMGateway(cfg(llm_provider="openai-compatible",llm_base_url="https://model.example.invalid/v1",llm_api_key="fixture-api-key",llm_model="m"))
    assert generate(g).degraded and generate(g).degraded and len(calls)==2


@pytest.mark.parametrize("provider",["json-api","brave"])
def test_search_api_contract(transport,provider):
    def respond(req):
        assert req.url.host=="search.example.invalid" and req.url.path=="/search"
        if provider=="brave":
            assert req.headers["x-subscription-token"]=="fixture-api-key" and req.url.params["q"]=="示例展馆"
            results={"web":{"results":[{"title":"示例展馆","description":"示例展馆说明","url":"https://info.example.invalid/exhibit"}]}}
        else:
            assert req.headers["authorization"]=="Bearer fixture-api-key" and json.loads(req.content)=={"query":"示例展馆","limit":3}
            results={"results":[{"title":"示例展馆","snippet":"示例展馆说明","url":"https://info.example.invalid/exhibit"}]}
        return httpx.Response(200,json=results)
    calls=transport(respond)
    search=websearch.WebSearchClient(cfg(danmaku_websearch=True,websearch_provider=provider,websearch_api_url="https://search.example.invalid/search",websearch_api_key="fixture-api-key"))
    hits=run(search.search("示例展馆"))
    assert len(hits)==1 and hits[0].url=="https://info.example.invalid/exhibit" and len(calls)==1
    assert run(search.search("示例展馆"))==hits and len(calls)==1


def test_search_rejects_non_https_source_and_no_alt_provider(transport):
    calls=transport(lambda req:httpx.Response(200,json={"results":[{"title":"示例展馆","snippet":"示例展馆","url":"file:///bad"}]}))
    search=websearch.WebSearchClient(cfg(danmaku_websearch=True,websearch_provider="json-api",websearch_api_url="https://search.example.invalid/search",websearch_api_key="fixture-api-key"))
    assert run(search.search("示例展馆"))==[] and len(calls)==1


@pytest.mark.parametrize("url",["http://speech.example.invalid","https://operator:secret@example.invalid","https://example.invalid/#bad"])
def test_endpoint_policy(url):
    with pytest.raises(ValueError): settings_store.provider_url(url)


def test_websearch_global_off_is_respected_when_endpoint_exists(transport):
    calls=transport(lambda req: pytest.fail("the deployment disabled sending any search query"))
    s=cfg(danmaku_websearch=False,websearch_provider="json-api",
          websearch_api_url="https://search.example.invalid/search",websearch_api_key="fixture-api-key")
    assert run(websearch.WebSearchClient(s).search("示例展馆")) == []
    assert not calls
