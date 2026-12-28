Scriptname PFCoffeeDispenser extends ObjectReference

Potion Property CoffeeItem Auto Const Mandatory
{ Vanilla Starfield coffee ALCH item dispensed on activation }

ObjectReference Property SteamEffect Auto Const
{ Optional brief steam puff played while brewing }

Float Property BrewSeconds = 2.5 Auto Const
{ Brief brew duration / cooldown in seconds }

auto state Ready
    Event OnActivate(ObjectReference akActionRef)
        if akActionRef == Game.GetPlayer()
            GotoState("Brewing")
            if SteamEffect != None
                SteamEffect.EnableNoWait()
            endif
            Utility.Wait(BrewSeconds)
            if SteamEffect != None
                SteamEffect.DisableNoWait()
            endif
            if CoffeeItem != None
                Game.GetPlayer().AddItem(CoffeeItem, 1, false)
            endif
            GotoState("Ready")
        endif
    EndEvent
EndState

state Brewing
    Event OnActivate(ObjectReference akActionRef)
    EndEvent
EndState
