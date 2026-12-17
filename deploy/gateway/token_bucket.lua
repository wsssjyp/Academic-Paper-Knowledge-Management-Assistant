-- KEYS: all buckets for this request. ARGV: [rate, capacity] per bucket.
-- Return 0 on admission or the time until all buckets have a token, in ms.
local time = redis.call("TIME")
local now = tonumber(time[1]) * 1000 + math.floor(tonumber(time[2]) / 1000)
local wait = 0
local balances, timestamps, expiries = {}, {}, {}

for i, key in ipairs(KEYS) do
    local rate = tonumber(ARGV[2 * i - 1])
    local capacity = tonumber(ARGV[2 * i])
    local state = redis.call("HMGET", key, "tokens", "at")
    local last = tonumber(state[2]) or now
    local tokens = math.min(capacity,
        (tonumber(state[1]) or capacity) + math.max(0, now - last) * rate / 1000)
    if tokens < 1 then
        wait = math.max(wait, math.max(0, last - now) + math.ceil((1 - tokens) * 1000 / rate))
    end
    balances[i] = tokens - 1
    timestamps[i] = math.max(now, last)
    expiries[i] = math.ceil(capacity * 1000 / rate) + (timestamps[i] - now) + 1000
end

if wait > 0 then
    return wait -- Reject without spending tokens in any bucket.
end

for i, key in ipairs(KEYS) do
    -- Redis Lua converts numeric command arguments to strings; retain fractional tokens.
    redis.call("HSET", key, "tokens", tostring(balances[i]), "at", tostring(timestamps[i]))
    redis.call("PEXPIRE", key, expiries[i])
end
return 0
