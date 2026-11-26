if kind(KEYS[1]) == "hash" and redis.call("HGET", KEYS[1], "id") == ARGV[1] then
    redis.call("HSET", KEYS[1], "integrity_failed", 1)
end
return response("recovery_required")
