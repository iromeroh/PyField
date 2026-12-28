Scriptname PFWaterFixtureToggle extends ObjectReference

ObjectReference[] Property WaterEffects Auto Const
{ Water spray, steam, drip, and running-water sound emitters toggled by this fixture }

Bool Property StartOn = False Auto Const

Potion Property DispenseItem Auto Const
{ Optional drink/water item (e.g. Distilled Water) given to the player when turning a sink ON }

Bool isRunning = False

Event OnInit()
    isRunning = StartOn
    ApplyState()
EndEvent

Event OnLoad()
    ApplyState()
EndEvent

Event OnActivate(ObjectReference akActionRef)
    if akActionRef == Game.GetPlayer()
        isRunning = !isRunning
        ApplyState()
        if isRunning && DispenseItem != None
            Game.GetPlayer().AddItem(DispenseItem, 1, false)
        endif
    endif
EndEvent

Function ApplyState()
    if WaterEffects == None
        return
    endif
    int i = 0
    while i < WaterEffects.Length
        ObjectReference fx = WaterEffects[i]
        if fx != None
            if isRunning
                fx.EnableNoWait()
            else
                fx.DisableNoWait()
            endif
        endif
        i += 1
    endwhile
EndFunction
