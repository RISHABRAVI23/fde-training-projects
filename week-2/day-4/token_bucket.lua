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

-- refill
local time_passed = now - last                    -- (1)
tokens = math.min(tokens + time_passed/seconds_per_token, capacity)             -- (2) (3)

local allowed = 0
if tokens >= 1 then
    tokens = tokens - 1
    allowed = 1
end

redis.call('HSET', KEYS[1], 'tokens', tokens, 'last', now)    -- (4)
return allowed