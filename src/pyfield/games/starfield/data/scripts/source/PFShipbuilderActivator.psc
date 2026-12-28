Scriptname PFShipbuilderActivator extends ObjectReference
{ Zero-dependency Shipbuilder terminal for fixed overlay landing pads (lazily spawns & links OutpostShipbuilderVendor to LandingMarker). }

ObjectReference Property LandingMarker Auto Const Mandatory
{ Persistent ShipLandingMarker on the surface landing pad }

ActorBase Property OutpostShipbuilderVendor Auto Const Mandatory
{ Starfield.esm OutpostShipbuilderVendor (0x0002F8FD) }

Message Property OutpostShipbuilderMessage Auto Const Mandatory
{ Starfield.esm OutpostShipbuilderMessage (0x0002F8FE) }

ShipVendorScript myVendor = None

Function EnsureVendor()
    if myVendor == None && OutpostShipbuilderVendor != None && LandingMarker != None
        myVendor = PlaceAtMe(OutpostShipbuilderVendor, 1, false, true) as ShipVendorScript
        if myVendor != None
            myVendor.Initialize(LandingMarker)
            Debug.Trace("[PFShipbuilder] Initialized vendor=" + myVendor + " marker=" + LandingMarker)
        endif
    endif
EndFunction

Event OnActivate(ObjectReference akActionRef)
    if akActionRef != Game.GetPlayer()
        return
    endif
    EnsureVendor()
    if myVendor == None || LandingMarker == None
        Debug.Trace("[PFShipbuilder] Missing vendor or LandingMarker!")
        return
    endif
    if OutpostShipbuilderMessage != None
        int choice = OutpostShipbuilderMessage.Show()
        if choice == 0
            LandingMarker.ShowHangarMenu(0, myVendor, abOpenToAvailableTab = false)
        elseif choice == 1
            LandingMarker.ShowHangarMenu(0, myVendor, abOpenToAvailableTab = true)
        elseif choice == 2
            LandingMarker.ShowHangarMenu(1, myVendor)
        endif
    else
        LandingMarker.ShowHangarMenu(0, myVendor, abOpenToAvailableTab = false)
    endif
EndEvent
