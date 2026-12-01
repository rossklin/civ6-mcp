"""Religion domain — Lua builders and parsers."""

from __future__ import annotations

import logging

from civ_mcp.lua._helpers import SENTINEL, _bail
from civ_mcp.lua.models import (
    BeliefInfo,
    CityReligionInfo,
    FoundedReligion,
    PantheonStatus,
    ReligionBeliefOption,
    ReligionFoundingStatus,
    ReligionStatus,
    ReligionSummary,
)

log = logging.getLogger(__name__)


def build_pantheon_status_query() -> str:
    """Get pantheon status and available beliefs (InGame context)."""
    return """
local me = Game.GetLocalPlayer()
local pReligion = Players[me]:GetReligion()
local currentPantheon = pReligion:GetPantheon()
local faith = pReligion:GetFaithBalance()
local hasPantheon = currentPantheon >= 0
local beliefName = "None"
local beliefType = "None"
if hasPantheon then
    local entry = GameInfo.Beliefs[currentPantheon]
    if entry then
        beliefType = entry.BeliefType
        beliefName = Locale.Lookup(entry.Name)
    end
end
print("STATUS|" .. (hasPantheon and "1" or "0") .. "|" .. beliefType .. "|" .. beliefName:gsub("|","/") .. "|" .. string.format("%.1f", faith))
if not hasPantheon then
    local taken = {}
    for i = 0, 62 do
        if Players[i] and Players[i]:IsAlive() and i ~= me then
            local ok, pan = pcall(function() return Players[i]:GetReligion():GetPantheon() end)
            if ok and pan and pan >= 0 then taken[pan] = true end
        end
    end
    for belief in GameInfo.Beliefs() do
        if belief.BeliefClassType == "BELIEF_CLASS_PANTHEON" and not taken[belief.Index] then
            local name = Locale.Lookup(belief.Name):gsub("|","/")
            local desc = Locale.Lookup(belief.Description):gsub("|","/"):gsub("\\n", " ")
            print("BELIEF|" .. belief.BeliefType .. "|" .. name .. "|" .. desc)
        end
    end
end
print("{SENTINEL}")
""".replace("{SENTINEL}", SENTINEL)


def build_choose_pantheon(belief_type: str) -> str:
    """Found a pantheon with the specified belief (InGame context)."""
    return f"""
local me = Game.GetLocalPlayer()
local pReligion = Players[me]:GetReligion()
if pReligion:GetPantheon() >= 0 then {_bail("ERR:ALREADY_HAS_PANTHEON|You already have a pantheon")} end
local belief = GameInfo.Beliefs["{belief_type}"]
if belief == nil then {_bail(f"ERR:BELIEF_NOT_FOUND|{belief_type}")} end
local params = {{}}
params[PlayerOperations.PARAM_BELIEF_TYPE] = belief.Hash
UI.RequestPlayerOperation(me, PlayerOperations.FOUND_PANTHEON, params)
print("OK:PANTHEON_FOUNDED|" .. Locale.Lookup(belief.Name))
print("{SENTINEL}")
"""


def build_religion_beliefs_query() -> str:
    """Get religion founding status, available religions, and beliefs by class (InGame context)."""
    return """
local me = Game.GetLocalPlayer()
local pRel = Players[me]:GetReligion()
local relCreated = pRel:GetReligionTypeCreated()
local faith = pRel:GetFaithBalance()
local pantheon = pRel:GetPantheon()

-- Current religion info
if relCreated >= 0 then
    local rRow = GameInfo.Religions[relCreated]
    if rRow then
        print("MYRELIGION|" .. rRow.ReligionType .. "|" .. Locale.Lookup(rRow.Name))
    end
end
print("STATUS|relCreated=" .. relCreated .. "|pantheon=" .. pantheon .. "|faith=" .. string.format("%.0f", faith))
if pantheon >= 0 then
    local pRow = GameInfo.Beliefs[pantheon]
    if pRow then
        print("PANTHEON|" .. pRow.BeliefType .. "|" .. Locale.Lookup(pRow.Name):gsub("|", "/"))
    end
end
-- Beliefs of our own religion, as the game's ReligionScreen reads them:
-- Game.GetReligion():GetReligions() entries carry Religion, Founder and a
-- Beliefs list of GameInfo.Beliefs indices.
if relCreated >= 0 then
    local okB, errB = pcall(function()
        for _, rel in ipairs(Game.GetReligion():GetReligions()) do
            if rel.Founder == me and rel.Religion == relCreated then
                for _, bIdx in ipairs(rel.Beliefs) do
                    local b = GameInfo.Beliefs[bIdx]
                    if b then
                        local desc = b.Description and Locale.Lookup(b.Description):gsub("|", "/"):gsub("\\n", " ") or ""
                        print("MYBELIEF|" .. b.BeliefClassType .. "|" .. b.BeliefType .. "|" .. Locale.Lookup(b.Name):gsub("|", "/") .. "|" .. desc)
                    end
                end
            end
        end
    end)
    if not okB then print("WARN|own beliefs lookup failed: " .. tostring(errB):gsub("|", "/")) end
end

-- Collect taken beliefs across all players
local takenBeliefs = {}
for i = 0, 62 do
    if Players[i] and Players[i]:IsAlive() then
        pcall(function()
            local pr = Players[i]:GetReligion()
            if pr then
                local pan = pr:GetPantheon()
                if pan >= 0 then takenBeliefs[pan] = true end
            end
        end)
    end
end

-- Collect taken religions
local takenReligions = {}
for i = 0, 62 do
    if Players[i] and Players[i]:IsAlive() then
        pcall(function()
            local pr = Players[i]:GetReligion()
            if pr then
                local rt = pr:GetReligionTypeCreated()
                if rt >= 0 then takenReligions[rt] = true end
            end
        end)
    end
end

-- Available religions (non-custom, not taken)
for row in GameInfo.Religions() do
    if row.ReligionType ~= "RELIGION_PANTHEON" and not row.ReligionType:find("CUSTOM") and not takenReligions[row.Index] then
        print("RELIGION|" .. row.ReligionType .. "|" .. Locale.Lookup(row.Name))
    end
end

-- Available beliefs by class (excluding pantheon and taken)
local classes = {"BELIEF_CLASS_FOLLOWER", "BELIEF_CLASS_FOUNDER", "BELIEF_CLASS_ENHANCER", "BELIEF_CLASS_WORSHIP"}
for _, cls in ipairs(classes) do
    for belief in GameInfo.Beliefs() do
        if belief.BeliefClassType == cls and not takenBeliefs[belief.Index] then
            local name = Locale.Lookup(belief.Name):gsub("|", "/")
            local desc = Locale.Lookup(belief.Description):gsub("|", "/"):gsub("\\n", " ")
            print("BELIEF|" .. cls .. "|" .. belief.BeliefType .. "|" .. name .. "|" .. desc)
        end
    end
end
print("{SENTINEL}")
""".replace("{SENTINEL}", SENTINEL)


def parse_religion_beliefs_response(lines: list[str]) -> ReligionFoundingStatus:
    """Parse the output of build_religion_beliefs_query."""
    status = ReligionFoundingStatus(
        has_religion=False,
        religion_type=None,
        religion_name=None,
        pantheon_index=-1,
        faith_balance=0.0,
    )
    for line in lines:
        if line.startswith("MYRELIGION|"):
            parts = line.split("|", 2)
            status.has_religion = True
            status.religion_type = parts[1]
            status.religion_name = parts[2] if len(parts) > 2 else parts[1]
        elif line.startswith("STATUS|"):
            for kv in line[7:].split("|"):
                if "=" in kv:
                    k, v = kv.split("=", 1)
                    if k == "relCreated":
                        status.has_religion = int(v) >= 0
                    elif k == "pantheon":
                        status.pantheon_index = int(v)
                    elif k == "faith":
                        status.faith_balance = float(v)
        elif line.startswith("PANTHEON|"):
            parts = line.split("|", 2)
            if len(parts) >= 3:
                status.pantheon_type = parts[1]
                status.pantheon_name = parts[2]
        elif line.startswith("MYBELIEF|"):
            parts = line.split("|", 4)
            if len(parts) >= 5:
                status.own_beliefs.append(
                    ReligionBeliefOption(
                        belief_class=parts[1],
                        belief_type=parts[2],
                        name=parts[3],
                        description=parts[4],
                    )
                )
        elif line.startswith("WARN|"):
            log.warning("religion beliefs query: %s", line[5:])
            status.warnings.append(line[5:])
        elif line.startswith("RELIGION|"):
            parts = line.split("|", 2)
            if len(parts) >= 3:
                status.available_religions.append((parts[1], parts[2]))
        elif line.startswith("BELIEF|"):
            parts = line.split("|", 4)
            if len(parts) >= 5:
                cls = parts[1]
                opt = ReligionBeliefOption(
                    belief_class=cls,
                    belief_type=parts[2],
                    name=parts[3],
                    description=parts[4],
                )
                status.beliefs_by_class.setdefault(cls, []).append(opt)
    return status


def build_found_religion(
    religion_type: str, follower_belief: str, founder_belief: str
) -> str:
    """Found a religion with chosen name and beliefs (InGame context).

    Covers the whole flow in one command: first the Great Prophet's
    unit-level UNITOPERATION_FOUND_RELIGION request (what the game sends
    when the prophet's Found Religion button is pressed — the prophet must
    be on a completed Holy Site with movement), then the PlayerOperations
    that pick the religion and its two beliefs (the requests the game's
    own ReligionScreen sends on confirm). Complete the founding in a single
    call: the prophet check refuses if the operation was already requested
    earlier this turn.
    """
    return f"""
local me = Game.GetLocalPlayer()
local pRel = Players[me]:GetReligion()
if pRel:GetReligionTypeCreated() >= 0 then
    {_bail("ERR:ALREADY_FOUNDED|You already have a religion")}
end
local relRow = GameInfo.Religions["{religion_type}"]
if not relRow then {_bail(f"ERR:RELIGION_NOT_FOUND|{religion_type}")} end
local follower = GameInfo.Beliefs["{follower_belief}"]
if not follower then {_bail(f"ERR:BELIEF_NOT_FOUND|{follower_belief}")} end
local founder = GameInfo.Beliefs["{founder_belief}"]
if not founder then {_bail(f"ERR:BELIEF_NOT_FOUND|{founder_belief}")} end

-- Step 0: activate the Great Prophet (unit-level FOUND_RELIGION). Find an
-- owned prophet whose operation can start now — same validation the old
-- activate_great_person prophet branch used.
local frOp = GameInfo.UnitOperations["UNITOPERATION_FOUND_RELIGION"]
if not frOp then {_bail("ERR:CANNOT_FOUND|UNITOPERATION_FOUND_RELIGION not found in GameInfo")} end
local prophet = nil
for _, pu in Players[me]:GetUnits():Members() do
    local px = pu:GetX()
    if px ~= -9999 then
        local pe = GameInfo.Units[pu:GetType()]
        if pe and pe.UnitType == "UNIT_GREAT_PROPHET" then
            local fp = {{}}
            fp[UnitOperationTypes.PARAM_X] = px
            fp[UnitOperationTypes.PARAM_Y] = pu:GetY()
            local okP, canP = pcall(function()
                return UnitManager.CanStartOperation(pu, frOp.Hash, nil, fp, true)
            end)
            if okP and canP then prophet = pu; break end
        end
    end
end
if prophet == nil then
    {_bail("ERR:NO_PROPHET_READY|No Great Prophet on a completed Holy Site with movement remaining. Move the prophet onto a Holy Site, then call found_religion in the same turn.")}
end
local fparams = {{}}
fparams[UnitOperationTypes.PARAM_X] = prophet:GetX()
fparams[UnitOperationTypes.PARAM_Y] = prophet:GetY()
UnitManager.RequestOperation(prophet, frOp.Hash, fparams)

-- Step 1: Found religion with chosen type
local params = {{}}
params[PlayerOperations.PARAM_RELIGION_TYPE] = relRow.Hash
UI.RequestPlayerOperation(me, PlayerOperations.FOUND_RELIGION, params)

-- Step 2: Add follower belief
local p2 = {{}}
p2[PlayerOperations.PARAM_BELIEF_TYPE] = follower.Hash
UI.RequestPlayerOperation(me, PlayerOperations.ADD_BELIEF, p2)

-- Step 3: Add founder belief
local p3 = {{}}
p3[PlayerOperations.PARAM_BELIEF_TYPE] = founder.Hash
UI.RequestPlayerOperation(me, PlayerOperations.ADD_BELIEF, p3)

print("OK:RELIGION_FOUNDED|" .. Locale.Lookup(relRow.Name) .. "|" .. Locale.Lookup(follower.Name) .. "|" .. Locale.Lookup(founder.Name))
print("{SENTINEL}")
"""


def parse_pantheon_status_response(lines: list[str]) -> PantheonStatus:
    """Parse STATUS| and BELIEF| lines from build_pantheon_status_query."""
    has_pantheon = False
    current_belief = None
    current_belief_name = None
    faith_balance = 0.0
    beliefs: list[BeliefInfo] = []

    for line in lines:
        if line.startswith("STATUS|"):
            parts = line.split("|")
            if len(parts) >= 5:
                has_pantheon = parts[1] == "1"
                current_belief = parts[2] if parts[2] != "None" else None
                current_belief_name = parts[3] if parts[3] != "None" else None
                faith_balance = float(parts[4])
        elif line.startswith("BELIEF|"):
            parts = line.split("|")
            if len(parts) >= 4:
                beliefs.append(
                    BeliefInfo(
                        belief_type=parts[1],
                        name=parts[2],
                        description=parts[3],
                    )
                )

    return PantheonStatus(
        has_pantheon=has_pantheon,
        current_belief=current_belief,
        current_belief_name=current_belief_name,
        faith_balance=faith_balance,
        available_beliefs=beliefs,
    )


def build_religion_status_query() -> str:
    """InGame: per-city religion status for all visible cities."""
    return """
local me = Game.GetLocalPlayer()
local pVis = PlayersVisibility[me]
local pDiplo = Players[me]:GetDiplomacy()
for pid = 0, 62 do
    local p = Players[pid]
    if p and p:IsMajor() and p:IsAlive() then
        if pid == me or pDiplo:HasMet(pid) then
            local cfg = PlayerConfigurations[pid]
            local civName = Locale.Lookup(cfg:GetCivilizationShortDescription())
            for _, c in p:GetCities():Members() do
                local cx, cy = c:GetX(), c:GetY()
                if pid == me or pVis:IsRevealed(cx, cy) then
                    local cityName = Locale.Lookup(c:GetName())
                    local cityRel = c:GetReligion()
                    local majRel = cityRel:GetMajorityReligion()
                    local relName = "none"
                    if majRel >= 0 then
                        local r = GameInfo.Religions[majRel]
                        if r then relName = Locale.Lookup(r.Name) end
                    end
                    local pop = c:GetPopulation()
                    local followers = ""
                    local rels = cityRel:GetReligionsInCity()
                    if rels then
                        local parts = {}
                        for _, r in ipairs(rels) do
                            if r.Religion >= 0 then
                                local rn = GameInfo.Religions[r.Religion]
                                local rName = rn and Locale.Lookup(rn.Name) or "Unknown"
                                table.insert(parts, rName .. ":" .. r.Followers)
                            end
                        end
                        followers = table.concat(parts, ",")
                    end
                    print("RCITY|" .. pid .. "|" .. civName .. "|" .. cityName .. "|" .. relName .. "|" .. pop .. "|" .. followers)
                end
            end
        end
    end
end
local relTotals = {}
local nMajors = 0
for i = 0, 62 do
    local p = Players[i]
    if p and p:IsMajor() and p:IsAlive() then
        nMajors = nMajors + 1
        local majRel = p:GetReligion():GetReligionInMajorityOfCities()
        if majRel >= 0 then
            local r = GameInfo.Religions[majRel]
            local rName = r and Locale.Lookup(r.Name) or "Unknown"
            relTotals[rName] = (relTotals[rName] or 0) + 1
        end
    end
end
for rName, count in pairs(relTotals) do
    print("RSUMMARY|" .. rName .. "|" .. count .. "|" .. nMajors)
end
-- Founded religions and their beliefs, as the game's ReligionScreen reads
-- them: Game.GetReligion():GetReligions() entries carry Religion, Founder
-- and a Beliefs list of GameInfo.Beliefs indices. Pantheons are skipped
-- (ours is in the Pantheon section); founders we have not met are skipped.
local okR, errR = pcall(function()
    local gameRel = Game.GetReligion()
    for _, rel in ipairs(gameRel:GetReligions()) do
        local rRow = GameInfo.Religions[rel.Religion]
        local founder = rel.Founder
        if rRow and not rRow.Pantheon and gameRel:HasBeenFounded(rel.Religion)
            and founder ~= nil and founder >= 0 and (founder == me or pDiplo:HasMet(founder)) then
            local fCfg = PlayerConfigurations[founder]
            local fName = fCfg and Locale.Lookup(fCfg:GetCivilizationShortDescription()) or ("player " .. founder)
            local rName = Locale.Lookup(gameRel:GetName(rel.Religion)):gsub("|", "/")
            print("RFOUNDED|" .. founder .. "|" .. fName:gsub("|", "/") .. "|" .. rName .. "|" .. ((founder == me) and "1" or "0"))
            for _, bIdx in ipairs(rel.Beliefs) do
                local b = GameInfo.Beliefs[bIdx]
                if b then
                    local desc = b.Description and Locale.Lookup(b.Description):gsub("|", "/"):gsub("\\n", " ") or ""
                    print("RBELIEF|" .. founder .. "|" .. b.BeliefClassType .. "|" .. b.BeliefType .. "|" .. Locale.Lookup(b.Name):gsub("|", "/") .. "|" .. desc)
                end
            end
        end
    end
end)
if not okR then print("RWARN|founded religions lookup failed: " .. tostring(errR):gsub("|", "/")) end
print("{SENTINEL}")
""".replace("{SENTINEL}", SENTINEL)


def parse_religion_status_response(lines: list[str]) -> ReligionStatus:
    cities: list[CityReligionInfo] = []
    summary: list[ReligionSummary] = []
    religions: list[FoundedReligion] = []
    warnings: list[str] = []
    for line in lines:
        if line.startswith("RCITY|"):
            parts = line.split("|")
            if len(parts) >= 7:
                followers: dict[str, int] = {}
                if parts[6]:
                    for entry in parts[6].split(","):
                        name, _, count = entry.rpartition(":")
                        if name and count:
                            try:
                                followers[name] = int(count)
                            except ValueError:
                                pass
                cities.append(
                    CityReligionInfo(
                        player_id=int(parts[1]),
                        civ_name=parts[2],
                        city_name=parts[3],
                        majority_religion=parts[4],
                        population=int(parts[5]),
                        followers=followers,
                    )
                )
        elif line.startswith("RSUMMARY|"):
            parts = line.split("|")
            if len(parts) >= 4:
                summary.append(
                    ReligionSummary(
                        religion_name=parts[1],
                        civs_with_majority=int(parts[2]),
                        total_majors=int(parts[3]),
                    )
                )
        elif line.startswith("RFOUNDED|"):
            parts = line.split("|")
            if len(parts) >= 5:
                religions.append(
                    FoundedReligion(
                        founder_id=int(parts[1]),
                        founder_name=parts[2],
                        religion_name=parts[3],
                        is_ours=parts[4] == "1",
                    )
                )
        elif line.startswith("RBELIEF|"):
            parts = line.split("|", 5)
            if len(parts) >= 6:
                founder_id = int(parts[1])
                for rel in religions:
                    if rel.founder_id == founder_id:
                        rel.beliefs.append(
                            ReligionBeliefOption(
                                belief_class=parts[2],
                                belief_type=parts[3],
                                name=parts[4],
                                description=parts[5],
                            )
                        )
                        break
        elif line.startswith("RWARN|"):
            log.warning("religion status query: %s", line[6:])
            warnings.append(line[6:])
    # Our own religion first
    religions.sort(key=lambda r: not r.is_ours)
    return ReligionStatus(
        cities=cities, summary=summary, religions=religions, warnings=warnings
    )
