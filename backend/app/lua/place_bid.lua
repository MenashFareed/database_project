local id, bidder, request_id = ARGV[1], ARGV[2], ARGV[3]
local amount = integer(ARGV[4], 1, MAX_PRICE)
local publish = ARGV[5]
if not uuid(id) or not uuid(bidder) or not uuid(request_id) or not amount or
    (publish ~= "true" and publish ~= "false") then
    return response("invalid_amount")
end
local state, failure = auction_state(KEYS, id)
if failure then return response(failure) end
if state.activated ~= "1" then return response("recovery_required") end

local previous = redis.call("HGET", KEYS[3], request_id)
if previous then
    local valid, receipt = pcall(cjson.decode, previous)
    if not valid or type(receipt) ~= "table" or type(receipt.response) ~= "table" then
        return response("recovery_required")
    end
    if receipt.bidder_id ~= bidder or receipt.amount_cents ~= amount then
        return response("request_conflict")
    end
    receipt.response.replayed = true
    return cjson.encode(receipt.response)
end

if state.request_count >= MAX_SEQUENCE or state.sequence >= MAX_SEQUENCE - 1 then
    return response("recovery_required")
end
local time = now_ms()
local outcome = {
    replayed = false,
    sequence = state.sequence,
    current_price_cents = state.current_price_cents,
    minimum_bid_cents = state.current_price_cents + state.minimum_increment_cents
}
local event
if state.status ~= "open" or time >= state.deadline_ms then
    outcome.outcome = "auction_closed"
elseif amount < outcome.minimum_bid_cents then
    outcome.outcome = "bid_too_low"
else
    outcome.outcome = "accepted"
    outcome.sequence = state.sequence + 1
    outcome.current_price_cents = amount
    outcome.minimum_bid_cents = amount + state.minimum_increment_cents
    outcome.occurred_at_ms = time
    event = {
        auction_id = id, bidder_id = bidder, amount_cents = amount, request_id = request_id,
        sequence = outcome.sequence, type = "bid_accepted", occurred_at_ms = time
    }
end

-- Encode before writing. An atomic Lua invocation still cannot roll back after a runtime error.
local encoded_response = cjson.encode(outcome)
local receipt = cjson.encode({bidder_id = bidder, amount_cents = amount, response = outcome})
local live_message = event and publish == "true" and cjson.encode(event)
if event then
    if KEYS[6] then
        local leaderboard_type = kind(KEYS[6])
        if leaderboard_type ~= "none" and leaderboard_type ~= "zset" then
            return response("recovery_required")
        end
    end
    append_event(KEYS, event)
    if KEYS[6] then
        redis.call("ZADD", KEYS[6], amount, request_id .. ":" .. id)
    end
    redis.call("HSET", KEYS[1], "sequence", event.sequence, "bid_count", state.bid_count + 1,
        "current_price_cents", amount, "leader_id", bidder)
end
redis.call("HSET", KEYS[3], request_id, receipt)
redis.call("HSET", KEYS[1], "request_count", state.request_count + 1)
if live_message then redis.call("PUBLISH", KEYS[5], live_message) end
return encoded_response
