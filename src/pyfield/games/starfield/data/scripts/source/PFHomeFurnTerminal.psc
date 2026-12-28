Scriptname PFHomeFurnTerminal extends TerminalMenu

ObjectReference[] Property RoomMarkers Auto Const
{ One persistent EnableMarker per room tracking ON/OFF state }

String[] Property RoomNames Auto Const
{ Display names matching RoomMarkers for HUD notifications }

; Papyrus caps arrays at 128 elements; chunk into <=100-item slices (up to 800 furnishings)
ObjectReference[] Property Chunk0 Auto Const
Int[] Property Index0 Auto Const
ObjectReference[] Property Chunk1 Auto Const
Int[] Property Index1 Auto Const
ObjectReference[] Property Chunk2 Auto Const
Int[] Property Index2 Auto Const
ObjectReference[] Property Chunk3 Auto Const
Int[] Property Index3 Auto Const
ObjectReference[] Property Chunk4 Auto Const
Int[] Property Index4 Auto Const
ObjectReference[] Property Chunk5 Auto Const
Int[] Property Index5 Auto Const
ObjectReference[] Property Chunk6 Auto Const
Int[] Property Index6 Auto Const
ObjectReference[] Property Chunk7 Auto Const
Int[] Property Index7 Auto Const

Int Function ApplyChunk(ObjectReference[] akItems, Int[] akIndices, int aiRoomIndex, Bool abEnable)
    if akItems == None || akIndices == None
        return 0
    endif
    int n = akItems.Length
    if akIndices.Length < n
        n = akIndices.Length
    endif
    int k = 0
    int changed = 0
    while k < n
        if aiRoomIndex == 0 || akIndices[k] == aiRoomIndex
            ObjectReference it = akItems[k]
            if it != None
                if abEnable
                    it.EnableNoWait(false)
                else
                    it.DisableNoWait(false)
                endif
                changed += 1
            endif
        endif
        k += 1
    endwhile
    return changed
EndFunction

Function ApplyRoomItems(int aiRoomIndex, Bool abEnable)
    int changed = 0
    changed += ApplyChunk(Chunk0, Index0, aiRoomIndex, abEnable)
    changed += ApplyChunk(Chunk1, Index1, aiRoomIndex, abEnable)
    changed += ApplyChunk(Chunk2, Index2, aiRoomIndex, abEnable)
    changed += ApplyChunk(Chunk3, Index3, aiRoomIndex, abEnable)
    changed += ApplyChunk(Chunk4, Index4, aiRoomIndex, abEnable)
    changed += ApplyChunk(Chunk5, Index5, aiRoomIndex, abEnable)
    changed += ApplyChunk(Chunk6, Index6, aiRoomIndex, abEnable)
    changed += ApplyChunk(Chunk7, Index7, aiRoomIndex, abEnable)
    Debug.Trace("[PFHomeFurnTerminal] ApplyRoomItems room=" + aiRoomIndex + " enable=" + abEnable + " toggled=" + changed)
EndFunction

Event OnTerminalMenuEnter(TerminalMenu akTerminalBase, ObjectReference akTerminalRef)
    int nRooms = 0
    if RoomMarkers != None
        nRooms = RoomMarkers.Length
    endif
    int n0 = 0
    if Chunk0 != None
        n0 = Chunk0.Length
    endif
    Debug.Trace("[PFHomeFurnTerminal] OnTerminalMenuEnter rooms=" + nRooms + " chunk0=" + n0)
EndEvent

Event OnTerminalMenuItemRun(int auiMenuItemID, TerminalMenu akTerminalBase, ObjectReference akTerminalRef)
    if auiMenuItemID == 0 || auiMenuItemID == 65535
        return
    endif
    if RoomMarkers == None || RoomMarkers.Length == 0
        Debug.Trace("[PFHomeFurnTerminal] No RoomMarkers configured!")
        return
    endif
    Debug.Trace("[PFHomeFurnTerminal] OnTerminalMenuItemRun item=" + auiMenuItemID + " rooms=" + RoomMarkers.Length)
    if auiMenuItemID == 100
        int i = 0
        while i < RoomMarkers.Length
            if RoomMarkers[i] != None
                RoomMarkers[i].EnableNoWait(false)
            endif
            i += 1
        endwhile
        ApplyRoomItems(0, true)
        Debug.Notification("All room furnishings restored.")
    elseif auiMenuItemID == 101
        int j = 0
        while j < RoomMarkers.Length
            if RoomMarkers[j] != None
                RoomMarkers[j].DisableNoWait(false)
            endif
            j += 1
        endwhile
        ApplyRoomItems(0, false)
        Debug.Notification("All room furnishings cleared.")
    else
        int idx = auiMenuItemID - 1
        if idx >= 0 && idx < RoomMarkers.Length
            ObjectReference marker = RoomMarkers[idx]
            if marker != None
                String rname = "Room " + auiMenuItemID
                if RoomNames != None && idx < RoomNames.Length
                    rname = RoomNames[idx]
                endif
                Bool enableNow = marker.IsDisabled()
                if enableNow
                    marker.EnableNoWait(false)
                    ApplyRoomItems(auiMenuItemID, true)
                    Debug.Notification(rname + " furnishings restored.")
                else
                    marker.DisableNoWait(false)
                    ApplyRoomItems(auiMenuItemID, false)
                    Debug.Notification(rname + " furnishings hidden.")
                endif
            endif
        endif
    endif
EndEvent
