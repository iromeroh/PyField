Scriptname PFClassifiedHomeQuest extends Quest conditional

Int Property Price = 125000 Auto Const
{ Purchase price in Credits (0 = free claim) }

MiscObject Property Credits Auto Const Mandatory
{ Starfield.esm Credits01 (0x0000000F) }

Book Property DeedBook Auto Const Mandatory
{ Readable Data Slate deed delivered upon closing }

ObjectReference Property HomeMapMarker Auto Const Mandatory
{ Initially-disabled MapMarker enabled and revealed upon closing }

ObjectReference Property HomeWorkshopActivator Auto Const
{ Optional Player Home Workshop activator enabled upon closing }

Location Property HomeLocation Auto Const Mandatory
{ Destination location that completes the quest on arrival }

ReferenceAlias Property BrokerAlias Auto Const
{ Unique Actor alias (Landry Hollifeld) so talking to him opens the closing dialog }

ReferenceAlias Property HomeMarkerAlias Auto Const
{ Destination MapMarker alias forced on purchase so Stage 20 points straight to the new home }

Message Property ClosingPromptMsg Auto Const
{ Confirmation dialog shown when speaking to Landry Hollifeld at Stage 10 }

Message Property InsufficientFundsMsg Auto Const
{ Shown when the player does not have enough Credits }

Message Property PurchasedMsg Auto Const
{ Shown when the deed is delivered and coordinates are unlocked }

Bool Property Purchased = False Auto Hidden Conditional
Bool promptOpen = False

Function EnsureReady()
    if !Purchased
        int st = GetStage()
        if st < 5
            SetStage(5)
        elseif st == 10 && BrokerAlias != None
            RegisterForRemoteEvent(BrokerAlias, "OnActivate")
        endif
    elseif HomeWorkshopActivator != None && HomeWorkshopActivator.IsDisabled()
        HomeWorkshopActivator.EnableNoWait()
    endif
EndFunction

Event OnQuestInit()
    EnsureReady()
EndEvent

Event OnQuestStarted()
    EnsureReady()
EndEvent

Event OnMissionAccepted()
    if !Purchased && GetStage() < 10
        WwiseEvent.PlayMenuSound("UITerminalMissionBoardMissionAcceptYes")
        SetStage(10)
    endif
EndEvent

Event OnStageSet(int auiStageID, int auiItemID)
    if auiStageID == 10
        SetObjectiveDisplayed(10, true, true)
        if BrokerAlias != None
            RegisterForRemoteEvent(BrokerAlias, "OnActivate")
        endif
    elseif auiStageID == 20
        if BrokerAlias != None
            UnregisterForRemoteEvent(BrokerAlias, "OnActivate")
        endif
        SetObjectiveCompleted(10, true)
        SetObjectiveDisplayed(20, true, true)
        RegisterForRemoteEvent(Game.GetPlayer(), "OnLocationChange")
    elseif auiStageID == 100
        SetObjectiveCompleted(20, true)
        UnregisterForRemoteEvent(Game.GetPlayer(), "OnLocationChange")
        CompleteQuest()
    endif
EndEvent

Event ReferenceAlias.OnActivate(ReferenceAlias akSender, ObjectReference akActionRef)
    if akSender == BrokerAlias && akActionRef == Game.GetPlayer() && !Purchased && GetStage() == 10
        ShowClosingPrompt()
    endif
EndEvent

Function ShowClosingPrompt()
    if Purchased || promptOpen || GetStage() != 10
        return
    endif
    promptOpen = True
    if ClosingPromptMsg != None
        int choice = ClosingPromptMsg.Show()
        if choice == 0
            CompletePurchase()
        endif
    else
        CompletePurchase()
    endif
    promptOpen = False
EndFunction

Bool Function CompletePurchase()
    if Purchased
        return true
    endif
    Actor player = Game.GetPlayer()
    if Price > 0 && player.GetItemCount(Credits) < Price
        if InsufficientFundsMsg != None
            InsufficientFundsMsg.Show()
        endif
        return false
    endif
    if Price > 0
        player.RemoveItem(Credits, Price, false)
    endif
    if DeedBook != None
        player.AddItem(DeedBook, 1, false)
    endif
    if HomeMapMarker != None
        HomeMapMarker.Enable(false)
        HomeMapMarker.EnableFastTravel(true)
        HomeMapMarker.AddToMap(true)
        if HomeMarkerAlias != None
            HomeMarkerAlias.ForceRefTo(HomeMapMarker)
        endif
        Debug.Trace("[PFClassified] Unlocked HomeMapMarker=" + HomeMapMarker + " disabled=" + HomeMapMarker.IsDisabled() + " aliasRef=" + HomeMarkerAlias.GetReference())
    endif
    if HomeWorkshopActivator != None
        HomeWorkshopActivator.EnableNoWait()
    endif
    Purchased = true
    if PurchasedMsg != None
        PurchasedMsg.Show()
    endif
    SetStage(20)
    return true
EndFunction

Event Actor.OnLocationChange(Actor akSender, Location akOldLoc, Location akNewLoc)
    if akSender == Game.GetPlayer() && akNewLoc != None && HomeLocation != None
        if akNewLoc == HomeLocation || akNewLoc.IsChild(HomeLocation)
            SetStage(100)
        endif
    endif
EndEvent
