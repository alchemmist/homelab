local admitted = false
local slots = {"socrat-0", "socrat-1", "socrat-5"}

core.register_fetches("regional_first_ready", function()
    if admitted then return 1 end
    local backend = core.backends["socrat_api"]
    if not backend then return 0 end
    local healthy = false
    for _, name in ipairs(slots) do
        local server = backend.servers[name]
        if not server then return 0 end
        local s = server:get_stats()
        if s.status == "UP" and s.check_status == "L7OK" and tonumber(s.check_code) == 200 then
            healthy = true
        elseif s.status ~= "DOWN" then
            return 0
        end
    end
    admitted = healthy
    return healthy and 1 or 0
end)
