-- The local single-instance model uses one deadline index and one key family per auction.
local MAX_PRICE = 1000000000000
local MAX_TIME = 90000000000000
local MAX_SEQUENCE = 1000000000000

local function integer(value, low, high)
    local number = tonumber(value)
    if not number or number ~= math.floor(number) or number < low or number > high then
        return nil
    end
    return number
end

local function uuid(value)
    if not value or #value ~= 36 then return false end
    return string.match(value, "^%x%x%x%x%x%x%x%x%-%x%x%x%x%-%x%x%x%x%-%x%x%x%x%-%x+$") ~= nil
end

local function kind(key)
    return redis.call("TYPE", key).ok
end

local function run_id()
    return string.match(redis.call("INFO", "server"), "run_id:([a-f0-9]+)")
end

local function now_ms()
    local time = redis.call("TIME")
    return time[1] * 1000 + math.floor(time[2] / 1000)
end

local function stream_matches(key, state)
    local sequence = state.sequence
    local stream_type = kind(key)
    if sequence == 0 then return stream_type == "none" end
    if stream_type ~= "stream" or redis.call("XLEN", key) ~= sequence then return false end
    local stream_id = tostring(sequence) .. "-0"
    local info = redis.call("XINFO", "STREAM", key)
    local last_id, last_entry
    for index = 1, #info, 2 do
        if info[index] == "last-generated-id" then
            last_id = info[index + 1]
        elseif info[index] == "last-entry" then
            last_entry = info[index + 1]
        end
    end
    if last_id ~= stream_id or not last_entry or last_entry[1] ~= stream_id then return false end
    local fields = last_entry[2]
    if #fields ~= 14 then return false end
    local tail = {}
    for index = 1, #fields, 2 do
        tail[fields[index]] = fields[index + 1]
    end
    if tonumber(tail.sequence) ~= sequence or tail.auction_id ~= state.id or tail.bidder_id ~= state.leader_id then
        return false
    end
    if state.bid_count == 0 then
        if tail.amount_cents ~= "" then return false end
    elseif tonumber(tail.amount_cents) ~= state.current_price_cents then
        return false
    end
    if state.status == "closed" then
        return tail.type == "auction_closed" and tail.request_id == "" and
            tonumber(tail.occurred_at_ms) == tonumber(state.closed_at_ms)
    end
    local accepted_at = integer(tail.occurred_at_ms, 0, MAX_TIME)
    return tail.type == "bid_accepted" and uuid(tail.request_id) and
        accepted_at and accepted_at < state.deadline_ms
end

local function auction_state(keys, id)
    local state_type = kind(keys[1])
    if state_type == "none" then return nil, "not_found" end
    if state_type ~= "hash" then return nil, "recovery_required" end

    if redis.call("HLEN", keys[1]) > 20 then return nil, "recovery_required" end
    local fields = redis.call("HGETALL", keys[1])
    local state = {}
    for index = 1, #fields, 2 do
        state[fields[index]] = fields[index + 1]
    end
    if state.id ~= id or state.integrity_failed or not state.run_id or state.run_id ~= run_id() or
        not state.name or not state.description or not state.category or state.engine ~= "redis" or
        not state.created_at or not state.creator_id then
        return nil, "recovery_required"
    end

    state.starting_price_cents = integer(state.starting_price_cents, 0, MAX_PRICE)
    state.minimum_increment_cents = integer(state.minimum_increment_cents, 1, MAX_PRICE)
    state.current_price_cents = integer(state.current_price_cents, 0, MAX_PRICE)
    state.deadline_ms = integer(state.deadline_ms, 0, MAX_TIME)
    state.sequence = integer(state.sequence, 0, MAX_SEQUENCE)
    state.bid_count = integer(state.bid_count, 0, MAX_SEQUENCE)
    state.request_count = integer(state.request_count, 0, MAX_SEQUENCE)
    if not (state.starting_price_cents and state.minimum_increment_cents and state.current_price_cents and
        state.deadline_ms and state.sequence and state.bid_count and state.request_count) then
        return nil, "recovery_required"
    end
    if (state.status ~= "open" and state.status ~= "closed") or
        (state.activated ~= "0" and state.activated ~= "1") then return nil, "recovery_required" end

    local expected_sequence = state.bid_count + (state.status == "closed" and 1 or 0)
    local requests_type = kind(keys[3])
    local deadlines_type = kind(keys[4])
    if (requests_type ~= "hash" and requests_type ~= "none") or
        (deadlines_type ~= "zset" and deadlines_type ~= "none") or
        state.sequence ~= expected_sequence or state.bid_count > state.request_count or
        redis.call("HLEN", keys[3]) ~= state.request_count or
        not stream_matches(keys[2], state) then
        return nil, "recovery_required"
    end
    local deadline_score = tonumber(redis.call("ZSCORE", keys[4], id))
    if (state.status == "open" and deadline_score ~= state.deadline_ms) or
        (state.status == "closed" and deadline_score ~= nil) or
        (state.bid_count == 0 and (state.leader_id ~= "" or state.current_price_cents ~= state.starting_price_cents)) or
        (state.bid_count > 0 and (not uuid(state.leader_id) or state.current_price_cents < state.starting_price_cents + state.minimum_increment_cents)) then
        return nil, "recovery_required"
    end
    if state.status == "closed" then
        state.closed_at_ms = integer(state.closed_at_ms, state.deadline_ms, MAX_TIME)
        if not state.closed_at_ms then return nil, "recovery_required" end
    else
        state.closed_at_ms = cjson.null
    end
    return state
end

local function response(outcome)
    return cjson.encode({outcome = outcome, replayed = false})
end

local function append_event(keys, event)
    redis.call("XADD", keys[2], tostring(event.sequence) .. "-0",
        "sequence", event.sequence, "type", event.type, "auction_id", event.auction_id,
        "bidder_id", event.bidder_id ~= cjson.null and event.bidder_id or "",
        "request_id", event.request_id ~= cjson.null and event.request_id or "",
        "amount_cents", event.amount_cents ~= cjson.null and event.amount_cents or "",
        "occurred_at_ms", event.occurred_at_ms)
end
