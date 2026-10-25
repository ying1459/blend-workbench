# SPDX-License-Identifier: GPL-3.0-or-later
"""Hit testing for native overlays, using actual window-space event coordinates."""


def pointer_in_region(window, area, event, margin=3):
    """Return WINDOW-relative coordinates only in the unobstructed editor body.

    Do not use event.mouse_region_x in a long-lived modal operator: its invoking
    context can be pinned while the pointer is over another editor or sidebar.
    Native overlapping regions and resize borders always retain their events.
    """
    try:
        if not window or not area or not any(ar.as_pointer()==area.as_pointer() for ar in window.screen.areas):
            return None
        region=next((r for r in area.regions if r.type=='WINDOW'),None)
        if not region:return None
        x,y=event.mouse_x,event.mouse_y
        if not (region.x+margin <= x < region.x+region.width-margin and
                region.y+margin <= y < region.y+region.height-margin):return None
        for overlay in area.regions:
            if overlay.type in {'HEADER','TOOL_HEADER','UI','TOOLS','FOOTER','HUD','ASSET_SHELF','ASSET_SHELF_HEADER'}:
                if overlay.width>1 and overlay.height>1 and overlay.x<=x<overlay.x+overlay.width and overlay.y<=y<overlay.y+overlay.height:
                    return None
        return x-region.x,y-region.y
    except ReferenceError:
        return None
