-- One token bucket per key. Redis runs the whole script without interruption.
-- Returns 0 if the request is allowed, otherwise the whole seconds to wait.
local capacity = tonumber(ARGV[1])
local seconds_per_token = tonumber(ARGV[2])
local now = tonumber(ARGV[3])

local saved = redis.call('HMGET', KEYS[1], 'tokens', 'last')
local tokens = tonumber(saved[1])
local last = tonumber(saved[2])

if tokens == nil then          -- new bucket
    tokens = capacity
    last = now
end

-- refill (never negative, even if one server's clock is a little behind another's)
local time_passed = math.max(now - last, 0)
tokens = math.min(tokens + time_passed / seconds_per_token, capacity)

local wait = 0
if tokens >= 1 then
    tokens = tokens - 1
else
    -- rounded UP: Redis would cut 0.4 down to 0, which means "allowed"
    wait = math.ceil((1 - tokens) * seconds_per_token)
end

redis.call('HSET', KEYS[1], 'tokens', tokens, 'last', now)
-- after this long an idle bucket is full again, so deleting it changes nothing
redis.call('EXPIRE', KEYS[1], math.ceil(capacity * seconds_per_token))
return wait
