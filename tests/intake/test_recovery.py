import asyncio
import httpx
import pytest

from app.intake.handler import WebhookIntakeHandler
from app.intake.recovery import recover, health
from contracts.fakes import FakeInboxRepo, FakeQueue

@pytest.fixture
def anyio_backend():
    return "asyncio"

CHAT = "12345@g.us"
CHANNEL = "54321@newsletter"


@pytest.mark.anyio
async def test_recovery_window(monkeypatch):
    h = WebhookIntakeHandler(FakeInboxRepo(), FakeQueue())
    h.watched_chats = [CHAT, CHAT, CHANNEL, "200@c.us", "../../123@g.us"]
    monkeypatch.setenv("WAHA_RECOVERY_ENABLED","1")
    monkeypatch.delenv("WAHA_API_KEY",raising=False)
    assert (await recover(h))["state"] == "missing_key"
    monkeypatch.setenv("WAHA_API_KEY","fixture-key")
    calls = []
    def respond(req):
        calls.append(req.url.path)
        assert req.method=="GET"
        assert req.headers["X-Api-Key"]=="fixture-key"
        if "sessions" in req.url.path:
            return httpx.Response(200,json={"status":"WORKING"})
        if CHANNEL in req.url.path:
            return httpx.Response(502)
        return httpx.Response(200,json=[
            dict(id="1",body="x",**{"from":CHAT},timestamp=1700000000,sender={"pushname":"private"}),
            {"id":"2","from":CHANNEL,"body":"cross-chat"},
            {"from":CHAT,"body":"Waiting for this message"},
            {"from":CHAT,"body":"outgoing","fromMe":True},
        ])
    cls=httpx.AsyncClient
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw: cls(transport=httpx.MockTransport(respond),**kw))
    status=await recover(h)
    assert status["state"]=="partial" and status["selected"]==2
    assert status["errors"]==status["queued"]==status["unavailable"]==1
    assert len(calls)==3 and CHAT not in str(health())
    item=(await h.queue.dequeue())[1]["message"]
    assert item["sender"]=="" and item["timestamp"].startswith("2023")
    assert (await recover(h))["queued"]==0


@pytest.mark.anyio
async def test_privacy_before_download(monkeypatch):
    h=WebhookIntakeHandler(FakeInboxRepo(), FakeQueue())
    h.watched_chats=[]
    monkeypatch.setattr("app.intake.handler.parse_waha_message",lambda _:pytest.fail("parsed private content"))
    assert (await h.capture({"from":CHAT,"body":"x"}))[2] is None
    h.watched_chats=["100@c.us"]
    assert (await h.capture({"from":"100@c.us","body":"x"}))[2] is None
    monkeypatch.setenv("WAHA_RECOVERY_ENABLED","1")
    assert (await recover(h))["state"]=="disabled"


@pytest.mark.anyio
async def test_parallel_duplicate():
    h=WebhookIntakeHandler(FakeInboxRepo(), FakeQueue())
    h.watched_chats=[CHANNEL]
    items=await asyncio.gather(*(h.capture({"id":"abc","from":CHANNEL,"body":"advert"}) for _ in range(3)))
    assert sum(item[2] is not None for item in items)==1

