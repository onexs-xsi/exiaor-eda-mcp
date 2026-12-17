"""Bounded PDF glyph review. No inference about text converted to outlines."""
from math import isfinite
from threading import Lock

_pdf_lock = Lock()


def measure(boxes, size, budget=100000):
    width,height = size
    if not (isfinite(width) and isfinite(height) and width>0 and height>0):
        raise ValueError('Invalid schematic page size')
    clipped, overlaps = [], set()
    active = []
    exhausted = False
    for index, box in sorted(boxes, key=lambda item:item[1][0]):
        left, bottom, right, top = box
        if not all(map(isfinite,box)) or right <= left or top <= bottom:
            raise ValueError('Invalid glyph geometry')
        if left < -.25 or bottom < -.25 or right > width+.25 or top > height+.25:
            clipped.append(index)
        active = [(n,b) for n,b in active if b[2] > left]
        for n, (x,y,u,v) in active:
            if budget <= 0:
                exhausted = True
                break
            budget -= 1
            w = min(u,right)-left
            h = min(v,top)-max(y,bottom)
            area = min((u-x)*(v-y),(right-left)*(top-bottom))
            if h > 0 and w*h >= .40*area:
                overlaps.add((min(index,n),max(index,n)))
        if exhausted:
            break
        active.append((index,box))
    return dict(glyphs=len(boxes), clipped=len(clipped), overlaps=len(overlaps),
                overlapping_glyphs=sorted(overlaps)[:40], clipped_glyphs=sorted(clipped)[:40],
                pair_limit=exhausted, review_required=bool(exhausted or overlaps or clipped or not boxes))


def glyphs(data):
    import pypdfium2 as pdfium
    with _pdf_lock, pdfium.PdfDocument(data) as doc:
        if len(doc) != 1:
            raise ValueError('Expected one schematic sheet')
        page = doc[0]
        try:
            text = page.get_textpage()
            try:
                count = text.count_chars()
                if not 0 <= count <= 50000:
                    return dict(review_required=True, reason='glyph_limit')
                items = []
                for i in range(count):
                    char = text.get_text_range(i,1)
                    if char and not char.isspace():
                        box = text.get_charbox(i)
                        if box[0] < box[2] and box[1] < box[3]:
                            items.append((i,box))
                return measure(items,page.get_size())
            finally:
                text.close()
        finally:
            page.close()
