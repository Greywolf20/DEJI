
import asyncio
import json
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest
import pytest_asyncio

from basearb import rpc as rpc_module
from basearb.rpc import BaseRpc, RpcError


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    sleeps = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(rpc_module.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(rpc_module.random, "uniform", lambda lower, upper: 1.0)
    return sleeps


@pytest_asyncio.fixture
async def rpc_factory():
    """
    Create RPC clients using MockTransport.

    Close the original HTTP client before replacing it, then
    automatically close every mock client after each test.
    """
    clients = []

    async def make_rpc(handler):
        rpc = BaseRpc("https://rpc.invalid")

        await rpc._client.aclose()

        rpc._client = httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        )

        clients.append(rpc)
        return rpc

    yield make_rpc

    for rpc in clients:
        await rpc.aclose()


@pytest.mark.asyncio
async def test_retries_http_429_then_succeeds(rpc_factory, no_sleep):
    attempts = {"n": 0}

    def handler(request):
        attempts["n"] += 1

        if attempts["n"] < 3:
            return httpx.Response(
                429,
                headers={"retry-after": "2"},
                json={},
            )

        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "result": "0x2105",
            },
        )

    rpc = await rpc_factory(handler)

    assert await rpc.chain_id() == 8453
    assert attempts["n"] == 3
    assert no_sleep[0] >= 2


@pytest.mark.asyncio
async def test_retries_jsonrpc_rate_limit_error(rpc_factory):
    attempts = {"n": 0}

    def handler(request):
        attempts["n"] += 1

        if attempts["n"] == 1:
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "error": {
                        "code": 429,
                        "message": "Too Many Requests",
                    },
                },
            )

        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "result": "0x10",
            },
        )

    rpc = await rpc_factory(handler)

    assert await rpc.block_number() == 16
    assert attempts["n"] == 2


@pytest.mark.asyncio
async def test_gives_up_after_max_attempts(rpc_factory):
    attempts = {"n": 0}

    def handler(request):
        attempts["n"] += 1
        return httpx.Response(503, json={})

    rpc = await rpc_factory(handler)

    with pytest.raises(RpcError, match="after 5 attempts"):
        await rpc.block_number()

    assert attempts["n"] == rpc_module.MAX_ATTEMPTS


@pytest.mark.asyncio
async def test_non_rate_limit_rpc_error_is_not_retried(rpc_factory):
    attempts = {"n": 0}

    def handler(request):
        attempts["n"] += 1

        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "error": {
                    "code": -32000,
                    "message": "execution reverted",
                },
            },
        )

    rpc = await rpc_factory(handler)

    with pytest.raises(RpcError, match="execution reverted"):
        await rpc.call("eth_call", [{}, "latest"])

    assert attempts["n"] == 1


@pytest.mark.asyncio
async def test_backoff_is_exponential_and_capped(
    rpc_factory,
    no_sleep,
):
    def handler(request):
        return httpx.Response(503, json={})

    rpc = await rpc_factory(handler)

    with pytest.raises(RpcError):
        await rpc.block_number()

    assert no_sleep == [0.5, 1.0, 2.0, 4.0]
    assert max(no_sleep) <= rpc_module.MAX_BACKOFF_SECONDS


@pytest.mark.parametrize("status_code", [502, 504])
@pytest.mark.asyncio
async def test_retries_http_gateway_errors(
    rpc_factory,
    status_code,
):
    attempts = {"n": 0}

    def handler(request):
        attempts["n"] += 1

        if attempts["n"] == 1:
            return httpx.Response(status_code, json={})

        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "result": "0x2105",
            },
        )

    rpc = await rpc_factory(handler)

    assert await rpc.chain_id() == 8453
    assert attempts["n"] == 2


@pytest.mark.asyncio
async def test_retries_network_timeout(rpc_factory):
    attempts = {"n": 0}

    def handler(request):
        attempts["n"] += 1

        if attempts["n"] == 1:
            raise httpx.ReadTimeout("simulated timeout")

        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "result": "0x10",
            },
        )

    rpc = await rpc_factory(handler)

    assert await rpc.block_number() == 16
    assert attempts["n"] == 2


@pytest.mark.asyncio
async def test_http_400_fails_without_retry(rpc_factory):
    attempts = {"n": 0}

    def handler(request):
        attempts["n"] += 1
        return httpx.Response(400, json={"error": "bad request"})

    rpc = await rpc_factory(handler)

    with pytest.raises(RpcError, match="HTTP 400"):
        await rpc.block_number()

    assert attempts["n"] == 1


@pytest.mark.asyncio
async def test_invalid_json_response_raises_rpc_error(rpc_factory):
    def handler(request):
        return httpx.Response(
            200,
            content=b"this is not valid JSON",
        )

    rpc = await rpc_factory(handler)

    with pytest.raises(RpcError, match="invalid JSON"):
        await rpc.block_number()


@pytest.mark.asyncio
async def test_malformed_jsonrpc_error_code_is_handled_safely(
    rpc_factory,
):
    def handler(request):
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "error": {
                    "code": [],
                    "message": "execution reverted",
                },
            },
        )

    rpc = await rpc_factory(handler)

    with pytest.raises(RpcError, match="execution reverted"):
        await rpc.block_number()


@pytest.mark.asyncio
async def test_network_failures_stop_after_max_attempts(
    rpc_factory,
):
    attempts = {"n": 0}

    def handler(request):
        attempts["n"] += 1
        raise httpx.ReadTimeout("persistent timeout")

    rpc = await rpc_factory(handler)

    with pytest.raises(RpcError, match="after 5 attempts"):
        await rpc.block_number()

    assert attempts["n"] == rpc_module.MAX_ATTEMPTS


@pytest.mark.asyncio
async def test_retry_after_http_date_is_supported(
    rpc_factory,
    no_sleep,
):
    attempts = {"n": 0}

    future_date = format_datetime(
        datetime.now(UTC) + timedelta(seconds=4),
        usegmt=True,
    )

    def handler(request):
        attempts["n"] += 1

        if attempts["n"] == 1:
            return httpx.Response(
                429,
                headers={"retry-after": future_date},
                json={},
            )

        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "result": "0x10",
            },
        )

    rpc = await rpc_factory(handler)

    assert await rpc.block_number() == 16
    assert attempts["n"] == 2
    assert no_sleep[0] >= 2


@pytest.mark.asyncio
async def test_falsy_rpc_params_are_preserved(rpc_factory):
    received = {}

    def handler(request):
        received.update(json.loads(request.content))

        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "result": "ok",
            },
        )

    rpc = await rpc_factory(handler)

    assert await rpc.call("eth_getLogs", {}) == "ok"
    assert received["params"] == {}


@pytest.mark.asyncio
async def test_static_token_metadata_calls_are_cached(rpc_factory):
    attempts = {"n": 0}

    def handler(request):
        attempts["n"] += 1
        return httpx.Response(
            200,
            json={"jsonrpc": "2.0", "id": 1, "result": "0x12"},
        )

    rpc = await rpc_factory(handler)
    call = {"to": "0x" + "11" * 20, "data": "0x313ce567"}

    assert await rpc.call("eth_call", [call, "0x100"]) == "0x12"
    assert await rpc.call("eth_call", [call, "0x101"]) == "0x12"
    assert attempts["n"] == 1
    assert rpc.cache_hits == 1


@pytest.mark.asyncio
async def test_concurrent_static_metadata_reads_are_coalesced(rpc_factory):
    attempts = {"n": 0}
    request_started = asyncio.Event()
    release_request = asyncio.Event()

    async def handler(request):
        attempts["n"] += 1
        request_started.set()
        await release_request.wait()
        return httpx.Response(
            200,
            json={"jsonrpc": "2.0", "id": 1, "result": "0x12"},
        )

    rpc = await rpc_factory(handler)
    call = {"to": "0x" + "11" * 20, "data": "0x313ce567"}
    first = asyncio.create_task(rpc.call("eth_call", [call, "0x100"]))
    await request_started.wait()
    second = asyncio.create_task(rpc.call("eth_call", [call, "0x101"]))
    release_request.set()

    assert await first == await second == "0x12"
    assert attempts["n"] == 1
    assert rpc.coalesced_hits == 1


@pytest.mark.asyncio
async def test_dynamic_pool_state_calls_are_not_cached(rpc_factory):
    attempts = {"n": 0}

    def handler(request):
        attempts["n"] += 1
        return httpx.Response(
            200,
            json={"jsonrpc": "2.0", "id": 1, "result": "0x01"},
        )

    rpc = await rpc_factory(handler)
    call = {"to": "0x" + "22" * 20, "data": "0x0902f1ac"}

    await rpc.call("eth_call", [call, "0x100"])
    await rpc.call("eth_call", [call, "0x101"])
    assert attempts["n"] == 2
