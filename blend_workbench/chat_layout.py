# SPDX-License-Identifier: GPL-3.0-or-later
"""Pure geometry shared by the GPU chat and its native child input."""


def geometry(width, height, left, side, panel, attachments=0):
    left=min(max(12,left),max(12,width-80))
    available=max(1,width-left-max(0,side)-12)
    w=min(780,available)
    compact=w<520
    tiny=w<240 or height<285
    thumbs=min(3,max(0,attachments))
    bottom=100 if compact else 55
    image_row=66 if compact and thumbs else 0
    body_top=bottom+92+image_row
    minimum=body_top+66
    h=min(minimum+(118 if panel.get('expanded') else 0),max(1,height-28))
    if h<minimum:tiny=True
    if tiny:h=min(48,max(1,height-28))
    x=left+(available-w)/2 if panel.get('x') is None else panel['x']
    x=max(left,min(x,width-side-w-12))
    y=max(12,min(panel.get('y',38),height-h-16))
    textx=x+28+(thumbs*66 if not compact else 0)
    return {'x':x,'y':y,'w':w,'h':h,'compact':compact,'tiny':tiny,
            'body':(x+14,y+bottom,w-28,92+image_row),
            'input':(textx,y+bottom+12,max(1,x+w-28-textx),70),
            'thumb_y':y+bottom+(108 if compact else 32),
            'status_y':y+body_top+12,'history_bottom':y+body_top+38,
            'header_y':y+h-40}
