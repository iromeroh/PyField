Scriptname PFClassifiedBoard extends ObjectReference

Keyword Property FilterKeyword Auto Const Mandatory
{ Shared Starfield.esm keyword (LocTypePlayerHouse) filtering custom home listings across all mods }

Quest Property OwnHomeQuest Auto Const
{ Optional home listing quest owned by this mod; ensured running at ReadyStage (5) before opening }

Int Property FactionID = -1 Auto Const
{ Mission board UI theme (-1 = default neutral) }

Float Property DedupeRadius = 2.5 Auto Const
{ Radius in meters to hide duplicate Classified Ads kiosks placed by other home mods }

Event OnLoad()
    if FilterKeyword == None
        return
    endif
    ObjectReference[] nearby = Self.FindAllReferencesWithKeyword(FilterKeyword, DedupeRadius)
    int myId = Self.GetFormID()
    int i = 0
    while i < nearby.Length
        ObjectReference other = nearby[i]
        if other != None && other != Self && !other.IsDisabled()
            if other.GetFormID() < myId
                Self.DisableNoWait()
                return
            endif
        endif
        i += 1
    endwhile
EndEvent

auto state Ready
    Event OnActivate(ObjectReference akActionRef)
        if akActionRef == Game.GetPlayer()
            GotoState("Busy")
            if OwnHomeQuest != None && !OwnHomeQuest.IsCompleted()
                if !OwnHomeQuest.IsRunning()
                    OwnHomeQuest.Start()
                endif
                if OwnHomeQuest.GetStage() < 5
                    OwnHomeQuest.SetStage(5)
                endif
            endif
            Game.ShowMissionBoardMenu(FilterKeyword, FactionID)
            GotoState("Ready")
        endif
    EndEvent
EndState

state Busy
    Event OnActivate(ObjectReference akActionRef)
    EndEvent
EndState
