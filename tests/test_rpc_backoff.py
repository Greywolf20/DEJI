import httpx
import pytest

from basearb import rpc as rpc_module
from basearb.rpc import BaseRpc, RpcError


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    sleeps = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(rpc_module.asyncio, "sleep", fake_sleep)
    return sleeps


def make_rpc(handler):
    client = BaseRpc("https://rpc.invalid")
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return client


@pytest.mark.asyncio
async def test_retries_http_429_then_succeeds(no_sleep):
    attempts = {"n": 0}

    def handler(request):
        attempts["n"] += 1
        if attempts["n"] < 3:
            return httpx.Response(429, headers={"retry-after": "2"}, json={})
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": "0x2105"})

    assert await make_rpc(handler).chain_id() == 8453
    assert attempts["n"] == 3
    assert no_sleep[0] >= 2  # honoured Retry-After


@pytest.mark.asyncio
async def test_retries_jsonrpc_rate_limit_error():
    attempts = {"n": 0}

    def handler(request):
        attempts["n"] += 1
        if attempts["n"] == 1:
            return httpx.Response(
                200, json={"jsonrpc": "2.0", "id": 1, "error": {"code": 429, "message": "Too Many Requests"}}
            )
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": "0x10"})

    assert await make_rpc(handler).block_number() == 16
    assert attempts["n"] == 2


@pytest.mark.asyncio
async def test_gives_up_after_max_attempts():
    attempts = {"n": 0}

    def handler(request):
        attempts["n"] += 1
        return httpx.Response(503, json={})

    with pytest.raises(RpcError, match="after 5 attempts"):
        await make_rpc(handler).block_number()
    assert attempts["n"] == rpc_module.MAX_ATTEMPTS


@pytest.mark.asyncio
async def test_non_rate_limit_rpc_error_is_not_retried():
    attempts = {"n": 0}

    def handler(request):
        attempts["n"] += 1
        return httpx.Response(
            200, json={"jsonrpc": "2.0", "id": 1, "error": {"code": -32000, "message": "execution reverted"}}
        )

    with pytest.raises(RpcError, match="execution reverted"):
        await make_rpc(handler).call("eth_call", [{}, "latest"])
    assert attempts["n"] == 1


@pytest.mark.asyncio
async def test_backoff_is_exponential_and_capped(no_sleep):
    def handler(request):
        return httpx.Response(503, json={})

    with pytest.raises(RpcError):
        await make_rpc(handler).block_number()
    assert no_sleep == [0.5, 1.0, 2.0, 4.0]
    assert max(no_sleep) <= rpc_module.MAX_BACKOFF_SECONDS
