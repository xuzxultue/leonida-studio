--!strict
-- Leonida Studio: puts the player's own outfit back on them, so clothing textures that
-- Leonida Studio just changed are loaded again. Press F8, or let Leonida Studio rewrite
-- STAMP below (VISE hot-reloads this file and it refreshes once).
-- Based on the "Dressing a Ped From an Outfit Collection" recipe in VISE's Luau cookbook.

local STAMP = 0 -- unix seconds of the last change, written by Leonida Studio
local AUTO_WINDOW_S = 15

local auto = STAMP > 0 and math.abs(vise.time.now() - STAMP) <= AUTO_WINDOW_S
local GIVE_UP_S = 5

type Loading = { coll: number, req: string?, waited: number }
local loading: Loading? = nil

local function player(): string
    return vise.native.call("PLAYER::PLAYER_PED_ID", "->h")
end

local function release(coll: number)
    pcall(vise.native.call, "MISC::_RELEASE_OUTFIT_COLLECTION", "i32->", coll)
end

local function start_refresh()
    local coll = vise.native.call("MISC::_REQUEST_OUTFIT_COLLECTION", "->i32")
    local ok, copied = pcall(vise.native.call, "MISC::_COPY_PED_OUTFIT_TO_COLLECTION", "h,i32->b", player(), coll)
    if not (ok and copied) then
        vise.log("leonida: could not copy the outfit: " .. tostring(copied))
        release(coll)
        return
    end
    local lok, taken = pcall(vise.native.call, "VISE::_LOAD_OUTFIT_COLLECTION", "i32->b", coll)
    if not (lok and taken) then
        vise.log("leonida: the outfit could not be loaded: " .. (if lok then "the game refused it" else tostring(taken)))
        release(coll)
        return
    end
    loading = { coll = coll, waited = 0 }
end

local function poll(l: Loading): boolean
    local req = l.req or vise.native.call("MISC::_GET_APPEARANCE_OF_OUTFIT_COLLECTION", "i32->h", l.coll)
    l.req = req
    if not vise.native.call("MISC::_HAS_OUTFIT_REQUEST_LOADED", "h->b", req) then
        return false
    end
    vise.native.call("INVENTORY::_APPLY_INVENTORY_ITEM_TO_PED", "h,h,b->b", player(), req, false)
    return true
end

vise.on_unload(function(reason: string)
    if reason == "shutdown" then
        return
    end
    if loading then
        release(loading.coll)
    end
end)

vise.on_tick(function(dt: number)
    if not vise.native.available() then
        return
    end
    local ok, err = pcall(function()
        if loading == nil and (auto or vise.input.just_pressed("F8")) then
            auto = false
            start_refresh()
            return
        end
        local l = loading
        if l then
            l.waited += dt
            if poll(l) then
                vise.log("leonida: outfit refreshed")
                release(l.coll)
                loading = nil
            elseif l.waited > GIVE_UP_S then
                vise.log("leonida: the outfit took too long to load; gave up")
                release(l.coll)
                loading = nil
            end
        end
    end)
    if not ok then
        vise.log("leonida: refresh failed: " .. tostring(err))
        if loading then
            release(loading.coll)
            loading = nil
        end
    end
end)
