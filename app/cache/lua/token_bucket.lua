-- KEYS[1] bucket key
-- ARGV[1] capacity, ARGV[2] refill_per_sec, ARGV[3] cost, ARGV[4] ttl_ms
local t = redis.call('TIME')
local now_ms = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
local capacity = tonumber(ARGV[1]); local refill = tonumber(ARGV[2])
local cost = tonumber(ARGV[3]);     local ttl = tonumber(ARGV[4])
local data = redis.call('HMGET', KEYS[1], 'tokens', 'ts')
local tokens = tonumber(data[1]); local ts = tonumber(data[2])
if tokens == nil then tokens = capacity; ts = now_ms end
tokens = math.min(capacity, tokens + math.max(0, now_ms - ts) * refill / 1000)
local allowed = 0; local retry_ms = 0
if tokens >= cost then tokens = tokens - cost; allowed = 1
else retry_ms = math.ceil((cost - tokens) / refill * 1000) end
redis.call('HSET', KEYS[1], 'tokens', tokens, 'ts', now_ms)
redis.call('PEXPIRE', KEYS[1], ttl)
return {allowed, math.floor(tokens), retry_ms}
