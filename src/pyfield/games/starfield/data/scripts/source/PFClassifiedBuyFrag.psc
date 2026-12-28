Scriptname PFClassifiedBuyFrag extends TopicInfo Hidden

Function Fragment_End(ObjectReference akSpeakerRef)
    PFClassifiedHomeQuest q = GetOwningQuest() as PFClassifiedHomeQuest
    if q != None
        q.ShowClosingPrompt()
    endif
EndFunction
