import pytest

from basearb.rpc import BaseRpc, RpcError


@pytest.mark.asyncio
async def test_transaction_submission_is_blocked():
    rpc = BaseRpc("https://example.invalid")
    with pytest.raises(RpcError, match="blocked"):
        await rpc.call("eth_sendRawTransaction", ["0xdeadbeef"])
