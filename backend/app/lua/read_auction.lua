local state, failure = auction_state(KEYS, ARGV[1])
if failure then return response(failure) end
if state.activated ~= "1" then return response("recovery_required") end
state.leader_id = state.leader_id ~= "" and state.leader_id or cjson.null
state.run_id = nil
state.request_count = nil
state.activated = nil
state.creator_id = state.creator_id ~= "" and state.creator_id or cjson.null
return cjson.encode(state)
