local id, publish = ARGV[1], ARGV[2]
if not uuid(id) or (publish ~= "true" and publish ~= "false") then
    return response("not_found")
end
local state, failure = auction_state(KEYS, id)
if failure then return response(failure) end
if state.activated ~= "1" then return response("recovery_required") end
local time = now_ms()
if state.status ~= "open" or time < state.deadline_ms then
    return response(state.status == "closed" and "already_closed" or "not_due")
end
if state.sequence >= MAX_SEQUENCE then return response("recovery_required") end
local event = {
    auction_id = id, sequence = state.sequence + 1, type = "auction_closed", request_id = cjson.null,
    bidder_id = state.bid_count > 0 and state.leader_id or cjson.null,
    amount_cents = state.bid_count > 0 and state.current_price_cents or cjson.null, occurred_at_ms = time
}
local payload = cjson.encode(event)
append_event(KEYS, event)
redis.call("HSET", KEYS[1], "sequence", event.sequence, "status", "closed", "closed_at_ms", time)
redis.call("ZREM", KEYS[4], id)
if publish == "true" then redis.call("PUBLISH", KEYS[5], payload) end
return payload
