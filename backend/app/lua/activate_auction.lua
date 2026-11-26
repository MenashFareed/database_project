local state, failure = auction_state(KEYS, ARGV[1])
if failure then return response(failure) end
if state.run_id ~= ARGV[2] then return response("recovery_required") end
if state.activated == "0" then redis.call("HSET", KEYS[1], "activated", 1) end
return response("activated")
