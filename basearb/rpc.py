
import asyncio
import itertools
import random
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from time import monotonic

import httpx


class RpcError(RuntimeError):
    pass


MAX_ATTEMPTS = 5
BASE_BACKOFF_SECONDS = 0.5
MAX_BACKOFF_SECONDS = 8.0
STATIC_CALL_CACHE_SECONDS = 3600
MAX_STATIC_CACHE_ENTRIES = 50_000
_STATIC_CALL_SELECTORS = {
    "0x0dfe1681",  # token0()
    "0xd21220a7",  # token1()
    "0x313ce567",  # decimals()
    "0x95d89b41",  # symbol()
    "0xd0c93a7c",  # tickSpacing()
}

RETRYABLE_STATUS = {429, 502, 503, 504}

# JSON-RPC error codes and phrases providers use for throttling.
_RATE_LIMIT_CODES = {429, -32005}
_RATE_LIMIT_PHRASES = (
    "rate limit",
    "too many requests",
    "compute units",
    "capacity exceeded",
)


class _RetryableRpc(Exception):
    def __init__(self, reason: str, retry_after: float | None = None):
        super().__init__(reason)
        self.reason = reason
        self.retry_after = retry_after


def _is_rate_limit_error(error) -> bool:
    """Identify provider rate-limit errors safely."""
    if not isinstance(error, dict):
        return False

    code = error.get("code")

    if type(code) is int and code in _RATE_LIMIT_CODES:
        return True

    message = str(error.get("message", "")).lower()

    return any(
        phrase in message
        for phrase in _RATE_LIMIT_PHRASES
    )


def _retry_after(response) -> float | None:
    """
    Parse Retry-After as either seconds or an HTTP-date.
    """
    raw = response.headers.get("retry-after")

    if raw is None:
        return None

    try:
        return max(0.0, float(raw))
    except ValueError:
        pass

    try:
        retry_time = parsedate_to_datetime(raw)

        if retry_time.tzinfo is None:
            retry_time = retry_time.replace(tzinfo=UTC)

        now = datetime.now(UTC)

        return max(
            0.0,
            (
                retry_time.astimezone(UTC) - now
            ).total_seconds(),
        )

    except (TypeError, ValueError, OverflowError):
        return None


class BaseRpc:
    def __init__(self, url: str, timeout: float = 12, max_concurrency: int = 8):
        if isinstance(max_concurrency, bool) or max_concurrency < 1:
            raise ValueError("max_concurrency must be at least 1")
        self.url = url
        self.timeout = timeout
        self._ids = itertools.count(1)
        self._static_call_cache: dict[tuple[str, str], tuple[float, object]] = {}
        self._inflight_static_calls: dict[tuple[str, str], asyncio.Task] = {}
        self._request_slots = asyncio.Semaphore(max_concurrency)
        self.request_counts: dict[str, int] = {}
        self.cache_hits = 0
        self.coalesced_hits = 0

        # Reuse one HTTP connection pool for all RPC requests.
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout),
            limits=httpx.Limits(
                max_connections=max_concurrency,
                max_keepalive_connections=min(max_concurrency, 8),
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
            "params": params if params is not None else [],
        }

        cache_key = self._static_call_key(method, payload["params"])
        if cache_key is not None:
            cached = self._static_call_cache.get(cache_key)
            if cached is not None and cached[0] > monotonic():
                self.cache_hits += 1
                return cached[1]
            if cached is not None:
                del self._static_call_cache[cache_key]

        if cache_key is not None:
            pending = self._inflight_static_calls.get(cache_key)
            coalesced = pending is not None
            if pending is None:
                pending = asyncio.create_task(
                    self._request_with_retry(method, payload, cache_key)
                )
                self._inflight_static_calls[cache_key] = pending

                def clear_pending(done: asyncio.Task) -> None:
                    if self._inflight_static_calls.get(cache_key) is done:
                        del self._inflight_static_calls[cache_key]

                pending.add_done_callback(clear_pending)

            if coalesced:
                self.coalesced_hits += 1
            return await asyncio.shield(pending)

        return await self._request_with_retry(method, payload, None)

    async def _request_with_retry(self, method, payload, cache_key):
        """Perform one read with bounded retries; coalesce eligible cached calls."""
        for attempt in range(MAX_ATTEMPTS):
            try:
                async with self._request_slots:
                    result = await self._attempt(method, payload)
                if cache_key is not None:
                    now = monotonic()
                    if len(self._static_call_cache) >= MAX_STATIC_CACHE_ENTRIES:
                        self._static_call_cache = {
                            key: entry
                            for key, entry in self._static_call_cache.items()
                            if entry[0] > now
                        }
                    if len(self._static_call_cache) >= MAX_STATIC_CACHE_ENTRIES:
                        oldest = min(
                            self._static_call_cache,
                            key=lambda key: self._static_call_cache[key][0],
                        )
                        del self._static_call_cache[oldest]
                    self._static_call_cache[cache_key] = (
                        now + STATIC_CALL_CACHE_SECONDS,
                        result,
                    )
                return result

            except _RetryableRpc as exc:
                if attempt == MAX_ATTEMPTS - 1:
                    raise RpcError(
                        f"{method} failed after "
                        f"{MAX_ATTEMPTS} attempts: {exc.reason}"
                    ) from exc

                delay = min(
                    MAX_BACKOFF_SECONDS,
                    BASE_BACKOFF_SECONDS * (2 ** attempt),
                )

                if exc.retry_after is not None:
                    delay = min(
                        MAX_BACKOFF_SECONDS,
                        max(delay, exc.retry_after),
                    )

                # Jitter prevents concurrent retries from synchronizing into
                # another burst against a recovering provider.
                delay = min(MAX_BACKOFF_SECONDS, delay * random.uniform(0.8, 1.2))
                await asyncio.sleep(delay)

    @staticmethod
    def _static_call_key(method: str, params) -> tuple[str, str] | None:
        if method != "eth_call" or not isinstance(params, list) or not params:
            return None

        call = params[0]
        if not isinstance(call, dict):
            return None

        address = call.get("to")
        data = call.get("data")
        if (
            not isinstance(address, str)
            or not isinstance(data, str)
            or data[:10].lower() not in _STATIC_CALL_SELECTORS
        ):
            return None

        # These selectors are argument-free and describe immutable token/pool
        # identity or metadata. Ignore the block tag so adjacent snapshots reuse
        # the result; the one-hour TTL bounds staleness for upgradeable tokens.
        if len(data) != 10:
            return None

        return address.lower(), data.lower()

    async def _attempt(self, method: str, payload: dict):
        self.request_counts[method] = self.request_counts.get(method, 0) + 1
        try:
            response = await self._client.post(
                self.url,
                json=payload,
            )

        except (
            httpx.TimeoutException,
            httpx.NetworkError,
        ) as exc:
            raise _RetryableRpc(
                f"network failure ({type(exc).__name__})"
            ) from exc

        except httpx.HTTPError as exc:
            raise RpcError(
                f"RPC HTTP failure for {method}: "
                f"{type(exc).__name__}"
            ) from exc

        # Retry selected HTTP status codes.
        if response.status_code in RETRYABLE_STATUS:
            raise _RetryableRpc(
                f"HTTP {response.status_code}",
                _retry_after(response),
            )

        # Surface non-retryable HTTP failures by status, even when the body
        # happens to contain JSON that resembles a JSON-RPC error.
        if response.is_error:
            raise RpcError(
                f"{method} returned HTTP {response.status_code}"
            )

        # Parse JSON response.
        try:
            body = response.json()

        except ValueError as exc:
            if response.is_error:
                raise RpcError(
                    f"{method} returned HTTP "
                    f"{response.status_code} with a non-JSON response"
                ) from exc

            raise RpcError(
                f"RPC returned invalid JSON for {method}"
            ) from exc

        # Handle JSON-RPC errors.
        if isinstance(body, dict) and "error" in body:
            if _is_rate_limit_error(body["error"]):
                raise _RetryableRpc(
                    f"rate limited: {body['error']}"
                )

            raise RpcError(
                f"{method} failed: {body['error']}"
            )

        # Validate JSON-RPC response structure.
        if not isinstance(body, dict) or "result" not in body:
            raise RpcError(
                f"Malformed JSON-RPC response for {method}"
            )

        return body["result"]

    async def aclose(self):
        """Close the underlying HTTP connection pool."""
        await self._client.aclose()

    async def chain_id(self) -> int:
        return int(
            await self.call("eth_chainId"),
            16,
        )

    async def block_number(self) -> int:
        return int(
            await self.call("eth_blockNumber"),
            16,
        )

    async def latest_block(self):
        return await self.call(
            "eth_getBlockByNumber",
            ["latest", False],
        )
