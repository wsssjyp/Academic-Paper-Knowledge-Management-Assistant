local redis = require("resty.redis")
local to_hex = require("resty.string").to_hex
local unpack = unpack
local M = {}
local config, script, sha

local function number_env(name, default, minimum, maximum)
    local raw = os.getenv(name)
    local value = raw and tonumber(raw) or (not raw and default)
    assert(value and value >= minimum and value <= maximum, "Invalid " .. name)
    return value
end

local function quota(name, rate, burst)
    return {
        number_env("GATEWAY_" .. name .. "_RATE", rate, 0.001, 1000000),
        number_env("GATEWAY_" .. name .. "_BURST", burst, 1, 1000000),
    }
end

function M.validate_config()
    config = {global = quota("GLOBAL", 100, 200), ip = quota("IP", 20, 60),
        sensitive = quota("SENSITIVE", 2, 8)}
    local file = assert(io.open("/etc/paper-gateway/token_bucket.lua", "rb"))
    script = assert(file:read("*a"))
    file:close()
    sha = to_hex(ngx.sha1_bin(script))
end

local function reject(status, seconds, body)
    ngx.status = status
    ngx.header.content_type = "application/json; charset=utf-8"
    ngx.header["Retry-After"] = seconds
    ngx.header["Cache-Control"] = "no-store"
    ngx.say(body)
    return ngx.exit(status)
end

local function unavailable(err)
    ngx.log(ngx.ERR, "gateway rate limiter unavailable: ", err)
    return reject(503, 1, '{"detail":{"code":"gateway_unavailable","message":"服务暂时不可用，请稍后重试。"}}')
end

function M.check()
    local uri = ngx.var.uri
    local method = ngx.req.get_method()
    -- The readiness endpoint checks multiple dependencies and must stay limited.
    if (method == "GET" or method == "HEAD") and uri == "/api/v2/health/live" then
        return
    end

    local ip = ngx.var.remote_addr
    local route = ngx.var.gateway_sensitive_route
    local prefix = "paper:gateway:v1:"
    local args = {prefix .. "global", prefix .. "ip:" .. ip}
    local quotas = {config.global, config.ip}
    if route ~= "" then
        args[#args + 1] = prefix .. route .. ":" .. ip
        quotas[#quotas + 1] = config.sensitive
    end
    local key_count = #args
    for _, quota_values in ipairs(quotas) do
        args[#args + 1] = quota_values[1]
        args[#args + 1] = quota_values[2]
    end

    local client = redis:new()
    client:set_timeouts(250, 250, 250)
    local ok, err = client:connect("redis", 6379, {pool_size = 32, backlog = 64})
    if not ok then return unavailable(err) end
    local wait
    wait, err = client:evalsha(sha, key_count, unpack(args))
    if not wait and err and err:find("^NOSCRIPT") then
        wait, err = client:eval(script, key_count, unpack(args))
    end
    if type(wait) ~= "number" then
        client:close()
        return unavailable(err or "invalid Redis reply")
    end
    client:set_keepalive(10000)

    if wait > 0 then
        return reject(429, math.ceil(wait / 1000),
            '{"detail":{"code":"rate_limited","message":"请求过于频繁，请稍后重试。"}}')
    end
end

return M
