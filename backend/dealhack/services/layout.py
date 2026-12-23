"""Deterministic pre-render bounds checks. Not a substitute for rendering or visual QA."""
def validate_slide(slide,width=13.333,height=7.5,margin=0.24):
    violations=[]
    boxes=[]
    for i,x in enumerate(slide.get('elements',[])):
        name=x.get('name',f'element {i+1}')
        try:rect=tuple(float(x[k]) for k in ('x','y','w','h'))
        except (KeyError,TypeError,ValueError):violations.append(f'{name}: invalid geometry');continue
        px,py,pw,ph=rect
        if pw<=0 or ph<=0 or px<margin or py<margin or px+pw>width-margin or py+ph>height-margin:violations.append(f'{name}: outside slide safe area')
        # text with a set size is measured with its font by the slide builder; this rule of thumb is for the rest
        if x.get('text') and not x.get('size') and len(x['text'])>int(max(pw*ph,0)*80):violations.append(f'{name}: potential text overflow — render inspection required')
        for other,r in boxes:
            ox,oy,ow,oh=r
            if not (px+pw<=ox or ox+ow<=px or py+ph<=oy or oy+oh<=py) and not x.get('allow_overlap'):
                violations.append(f'{name}: overlaps {other}')
        boxes.append((name,rect))
    return violations
