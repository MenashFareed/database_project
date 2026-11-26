local id = ARGV[1]
local expected_run_id = ARGV[2]
local name, description, category = ARGV[3], ARGV[4], ARGV[5]
local starting_price = integer(ARGV[6], 0, MAX_PRICE)
local increment = integer(ARGV[7], 1, MAX_PRICE)
local deadline_ms = integer(ARGV[8], 0, MAX_TIME)
local created_at, creator_id = ARGV[9], ARGV[10]
if not uuid(id) or not starting_price or not increment or not deadline_ms or
    not name or not description or not category or not created_at or not creator_id then
    return response("invalid_auction")
end
if expected_run_id ~= run_id() then return response("recovery_required") end

if kind(KEYS[1]) ~= "none" then
    local state, failure = auction_state(KEYS, id)
    if failure then return response(failure) end
    -- SQL can retry a rolled-back registration without making an auction
    -- that has already accepted bids available under a second definition.
    if state.activated ~= "0" or state.request_count ~= 0 or state.sequence ~= 0 then
        return response("recovery_required")
    end
else
    local deadline_type = kind(KEYS[4])
    if kind(KEYS[2]) ~= "none" or kind(KEYS[3]) ~= "none" or
        (deadline_type ~= "none" and deadline_type ~= "zset") or
        redis.call("ZSCORE", KEYS[4], id) then
        return response("recovery_required")
    end
end
redis.call("HSET", KEYS[1],
    "id", id, "run_id", expected_run_id, "name", name, "description", description, "category", category,
    "engine", "redis", "created_at", created_at, "creator_id", creator_id, "activated", 0, "status", "open", "starting_price_cents", starting_price,
    "minimum_increment_cents", increment, "current_price_cents", starting_price,
    "leader_id", "", "deadline_ms", deadline_ms, "sequence", 0, "bid_count", 0, "request_count", 0)
redis.call("ZADD", KEYS[4], deadline_ms, id)
return response("created")
