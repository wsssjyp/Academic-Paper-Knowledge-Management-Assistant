"""Atomic Redis buckets and dependency circuits; disabled unless explicitly configured."""
import hashlib
import math
from contextlib import asynccontextmanager
from uuid import uuid4

from redis.asyncio import Redis

from app.config import settings
from .errors import ReliabilityError, classify


BUCKET = """
local t = redis.call('TIME'); local now = t[1]*1000 + math.floor(t[2]/1000)
local rate = tonumber(ARGV[1]); local burst = tonumber(ARGV[2])
local old = redis.call('HMGET', KEYS[1], 'tokens', 'at')
local tokens = math.min(burst, tonumber(old[1]) or burst)
tokens = math.min(burst, tokens + math.max(0, now-(tonumber(old[2]) or now))*rate/1000)
local wait = 0
if tokens >= 1 then tokens = tokens-1 else wait = math.ceil((1-tokens)*1000/rate) end
redis.call('HSET', KEYS[1], 'tokens', tokens, 'at', now)
redis.call('PEXPIRE', KEYS[1], math.ceil(burst/rate*2000)+1000)
return wait
"""

CIRCUIT_ENTER = """
local t=redis.call('TIME'); local now=t[1]*1000+math.floor(t[2]/1000)
local until_at=tonumber(redis.call('HGET', KEYS[1], 'open_until')) or 0
if until_at>now then return {0,until_at-now} end
if until_at>0 then
 local probe=tonumber(redis.call('HGET', KEYS[1], 'probe_until')) or 0
 if probe>now then return {0,probe-now} end
 redis.call('HSET',KEYS[1],'probe_token',ARGV[1],'probe_until',now+tonumber(ARGV[2]))
 redis.call('PEXPIRE',KEYS[1],tonumber(ARGV[2])+tonumber(ARGV[3]))
 return {1,1}
end
return {1,0}
"""

CIRCUIT_FINISH = """
local t=redis.call('TIME'); local now=t[1]*1000+math.floor(t[2]/1000)
local token=ARGV[1]; local outcome=ARGV[2]
local window=tonumber(ARGV[3]); local threshold=tonumber(ARGV[4]); local cooldown=tonumber(ARGV[5])
if token~='' then
 if redis.call('HGET',KEYS[1],'probe_token')~=token then return 0 end
 if outcome=='success' then redis.call('DEL',KEYS[1]); return 1 end
 redis.call('HDEL',KEYS[1],'probe_token','probe_until')
 redis.call('HSET',KEYS[1],'open_until',now+(outcome=='failure' and cooldown or 1))
else
 if tonumber(redis.call('HGET',KEYS[1],'open_until') or '0')>0 then return 0 end
 if outcome=='success' then redis.call('DEL',KEYS[1]); return 1 end
 if outcome~='failure' then return 0 end
 local last=tonumber(redis.call('HGET',KEYS[1],'last_failure')) or 0
 if now-last>window then redis.call('HSET',KEYS[1],'failures',0) end
 local count=redis.call('HINCRBY',KEYS[1],'failures',1)
 redis.call('HSET',KEYS[1],'last_failure',now)
 if count>=threshold then redis.call('HSET',KEYS[1],'open_until',now+cooldown) end
end
redis.call('PEXPIRE',KEYS[1],window+cooldown+60000)
return 1
"""


class ServiceProtection:
    def __init__(self, client=None, *, prefix="paper:reliability:"):
        self.client = client
        self.prefix = prefix

    def key(self, kind, scope):
        return self.prefix + kind + ":" + hashlib.sha256(scope.encode()).hexdigest()

    @asynccontextmanager
    async def protect(self, dependency, *, buckets=None, circuit=True):
        if not settings.service_protection_enabled:
            yield
            return
        client = self.client or Redis.from_url(settings.redis_url, socket_connect_timeout=1,
            socket_timeout=1, decode_responses=True)
        key = self.key("circuit", dependency)
        token = ""
        entered = False
        try:
            try:
                # Fail fast: no unbounded in-memory waiters or held database locks.
                for quota, identity in buckets or [(dependency, dependency)]:
                    rate, burst = settings.service_protection_limits[quota]
                    if not all(math.isfinite(x) and x > 0 for x in (rate, burst)) or burst < 1:
                        raise ValueError("Invalid quota")
                    wait = await client.eval(BUCKET, 1, self.key("bucket", identity), rate, burst)
                    if int(wait) > 0:
                        raise ReliabilityError("rate_limited", retry_after_ms=int(wait))
                if circuit:
                    candidate = uuid4().hex
                    accepted, probe = await client.eval(CIRCUIT_ENTER, 1, key, candidate,
                        60_000, int(settings.service_circuit_cooldown_seconds * 1000))
                    if not accepted:
                        raise ReliabilityError("circuit_open", retry_after_ms=int(probe))
                    token = candidate if probe else ""
                    entered = True
            except ReliabilityError:
                raise
            except Exception:
                raise ReliabilityError("service_guard_unavailable") from None
            outcome = "neutral"
            try:
                yield
                outcome = "success"
            except BaseException as exc:
                if classify(exc).code in {"timeout", "service_unavailable"}:
                    outcome = "failure"
                raise
            finally:
                if entered:
                    try:
                        await client.eval(CIRCUIT_FINISH, 1, key, token, outcome,
                            int(settings.service_circuit_window_seconds * 1000),
                            settings.service_circuit_threshold,
                            int(settings.service_circuit_cooldown_seconds * 1000))
                    except Exception:
                        # Do not turn a committed write into a false failure.
                        import logging
                        logging.getLogger(__name__).exception("Circuit completion could not be recorded")
        finally:
            if self.client is None:
                await client.aclose()


service_protection = ServiceProtection()
