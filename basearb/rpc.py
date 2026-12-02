
import asyncio
import itertools

import httpx


class RpcError(RuntimeError):
    pass


MAX_ATTEMPTS = 5
BASE_BACKOFF_SECONDS = 0.5
MAX_BACKOFF_SECONDS = 8.0
RETRYABLE_STATUS = {429, 502, 503, 504}
# JSON-RPC error codes / phrases providers use for throttling.
_RATE_LIMIT_CODES = {429, -32005}
_RATE_LIMIT_PHRASES = ("rate limit", "too many requests", "compute units", "capacity exceeded")


class _RetryableRpc(Exception):
    def __init__(self, reason: str, retry_after: float | None = None):
        super().__init__(reason)
        self.reason = reason
        self.retry_after = retry_after


def _is_rate_limit_error(error) -> bool:
    if not isinstance(error, dict):
        return False
    if error.get("code") in _RATE_LIMIT_CODES:
        return True
    message = str(error.get("message", "")).lower()
    return any(phrase in message for phrase in _RATE_LIMIT_PHRASES)


def _retry_after(response) -> float | None:
    raw = response.headers.get("retry-after")
    try:
        return max(0.0, float(raw)) if raw is not None else None
    except ValueError:
        return None


class BaseRpc:
    def __init__(self, url: str, timeout: float = 12):
        self.url = url
        self.timeout = timeout
        self._ids = itertools.count(1)

        # Reuse one HTTP connection pool for all RPC requests.
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout),
            limits=httpx.Limits(
                max_connections=10,
                max_keepalive_connections=5,
            ),
        )

    async def call(self, method: str, params=None):
        # Explicit allowlist: Phase 1 is read-only.
        allowed = {
            "eth_chainId",
            "eth_blockNumber",
            "eth_getBlockByNumber",
            "eth_getBlockByHash",
            "eth_getCode",
            "eth_call",
            "eth_getLogs",
            "eth_getTransactionReceipt",
        }

        if method not in allowed:
            raise RpcError(
                f"RPC method blocked by Phase 1 read-only policy: {method}"
            )

        payload = {
            "jsonrpc": "2.0",
            "id": next(self._ids),
            "method": method,
            "params": params or [],
        }

        # Retry network failures, HTTP 429/5xx and provider rate-limit errors
        # with exponential backoff. Other JSON-RPC errors are not retried.
        for attempt in range(MAX_ATTEMPTS):
            try:
                return await self._attempt(method, payload)
            except _RetryableRpc as exc:
                if attempt == MAX_ATTEMPTS - 1:
                    raise RpcError(
                        f"{method} failed after {MAX_ATTEMPTS} attempts: {exc.reason}"
                    ) from exc
                delay = min(MAX_BACKOFF_SECONDS, BASE_BACKOFF_SECONDS * (2 ** attempt))
                if exc.retry_after is not None:
                    delay = min(MAX_BACKOFF_SECONDS, max(delay, exc.retry_after))
                await asyncio.sleep(delay)

    async def _attempt(self, method: str, payload: dict):
        try:
            response = await self._client.post(self.url, json=payload)
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            raise _RetryableRpc(f"network failure ({type(exc).__name__})") from exc
        except httpx.HTTPError as exc:
            raise RpcError(
                f"RPC HTTP failure for {method}: {type(exc).__name__}"
            ) from exc

        if response.status_code in RETRYABLE_STATUS:
            raise _RetryableRpc(
                f"HTTP {response.status_code}", _retry_after(response)
            )

        try:
            body = response.json()
        except ValueError as exc:
            if response.is_error:
                raise RpcError(
                    f"{method} returned HTTP {response.status_code} with a non-JSON response"
                ) from exc
            raise RpcError(f"RPC returned invalid JSON for {method}") from exc

        if isinstance(body, dict) and "error" in body:
            if _is_rate_limit_error(body["error"]):
                raise _RetryableRpc(f"rate limited: {body['error']}")
            raise RpcError(f"{method} failed: {body['error']}")

        if response.is_error:
            raise RpcError(f"{method} returned HTTP {response.status_code}")

        if not isinstance(body, dict) or "result" not in body:
            raise RpcError(f"Malformed JSON-RPC response for {method}")

        return body["result"]

    async def aclose(self):
        await self._client.aclose()

    async def chain_id(self) -> int:
        return int(await self.call("eth_chainId"), 16)

    async def block_number(self) -> int:
        return int(await self.call("eth_blockNumber"), 16)

    async def latest_block(self):
        return await self.call(
            "eth_getBlockByNumber",
            ["latest", False],
        )
