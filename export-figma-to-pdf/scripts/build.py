"""Assemble per-page Figma PDF exports into one optimized PDF with links.

usage:
  build.py --plan plan.json --pages DIR --out OUT.pdf
           [--q-img 50] [--q-mask 80] [--px-per-pt 1.5] [--round 3]
           [--no-outline]

plan.json is the result of collect.js. DIR holds 001.pdf, 002.pdf, ... in the
order of plan["pages"]. The files in DIR are only read, never changed, so the
script can be re-run with other settings from the same Figma exports.
"""
import argparse, io, json, os, sys
from decimal import Decimal
import pikepdf
import pymupdf
from PIL import Image, ImageChops

ap = argparse.ArgumentParser()
ap.add_argument("--plan", required=True)
ap.add_argument("--pages", required=True)
ap.add_argument("--out", required=True)
ap.add_argument("--q-img", type=int, default=50, help="JPEG quality of images")
ap.add_argument("--q-mask", type=int, default=80, help="JPEG quality of transparency masks")
ap.add_argument("--px-per-pt", type=float, default=1.5, help="max image pixels per page unit")
ap.add_argument("--round", type=int, default=3, help="decimals for vector numbers; 0 = off")
ap.add_argument("--no-outline", action="store_true", help="no bookmarks even if there are sections")
args = ap.parse_args()

plan = json.load(open(args.plan))
pages = plan["pages"]
idx = {p["id"]: i for i, p in enumerate(pages)}
tmp = [args.out + f".tmp{i}" for i in range(3)]

# ---- 1. merge ---------------------------------------------------------------
doc = pymupdf.open()
for i in range(len(pages)):
    path = os.path.join(args.pages, f"{i+1:03d}.pdf")
    with pymupdf.open(path) as src:
        if src.page_count != 1:
            sys.exit(f"{path}: expected 1 page, got {src.page_count}")
        doc.insert_pdf(src)
had_text = [bool(p.get_text().strip()) for p in doc]

# ---- 2. images --------------------------------------------------------------
need, smask_of, users = {}, {}, {}
for page in doc:
    for im in page.get_images(full=True):
        xref, smask = im[0], im[1]
        if smask:
            smask_of[xref] = smask
        w = h = 0
        for r in page.get_image_rects(xref):
            w, h = max(w, r.width), max(h, r.height)
        pw, ph = need.get(xref, (0, 0))
        need[xref] = (max(pw, w), max(ph, h))

def target_size(xref, w, h):
    dw, dh = need.get(xref, (0, 0))
    if not dw or not dh:          # size on page unknown (pattern fill): keep it
        return w, h
    s = min(1.0, max(dw * args.px_per_pt / w, dh * args.px_per_pt / h))  # never enlarge
    return max(1, round(w * s)), max(1, round(h * s))

def skip_reason(xref):
    obj = doc.xref_object(xref)
    if "/ImageMask true" in obj:
        return "1-bit stencil mask"
    if doc.xref_get_key(xref, "Mask")[0] != "null":
        return "colour-key or stencil mask"
    if doc.xref_get_key(xref, "Filter")[1] in ("/JBIG2Decode", "/JPXDecode", "/CCITTFaxDecode"):
        return "special encoding"
    return None

def load(xref):
    pix = pymupdf.Pixmap(doc, xref)
    if pix.alpha:
        pix = pymupdf.Pixmap(pix, 0)
    if not pix.colorspace or pix.colorspace.n not in (1, 3):   # CMYK, indexed, Lab ...
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    return Image.frombytes("L" if pix.n == 1 else "RGB", (pix.width, pix.height), pix.samples)

def jpeg(img, quality):
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality, optimize=True)
    return buf.getvalue()

def store(xref, data, img, gray):
    doc.update_stream(xref, data, compress=False)
    for k in ("DecodeParms", "Decode", "Intent", "Interpolate", "Matte"):
        doc.xref_set_key(xref, k, "null")
    doc.xref_set_key(xref, "Filter", "/DCTDecode")
    doc.xref_set_key(xref, "BitsPerComponent", "8")
    doc.xref_set_key(xref, "Width", str(img.width))
    doc.xref_set_key(xref, "Height", str(img.height))
    if gray:
        doc.xref_set_key(xref, "ColorSpace", "/DeviceGray")
    else:
        cs = doc.xref_get_key(xref, "ColorSpace")
        icc_rgb = cs[0] == "xref" and "/N 3" in doc.xref_object(int(cs[1].split()[0]))
        if not icc_rgb:
            doc.xref_set_key(xref, "ColorSpace", "/DeviceRGB")

stats = {"images": 0, "masks": 0, "kept": 0, "skipped": {}, "before": 0, "after": 0}

def recode(xref, quality, size=None, as_mask=False):
    """Downsample and re-encode one image; keep the original if JPEG is no smaller."""
    raw = len(doc.xref_stream_raw(xref) or b"")
    img = load(xref)
    if as_mask:
        img = img.convert("L")
    tw, th = size or target_size(xref, img.width, img.height)
    resized = (tw, th) != img.size
    if resized:
        img = img.resize((tw, th), Image.LANCZOS)
    data = jpeg(img, quality)
    stats["before"] += raw
    if not resized and len(data) >= raw:
        stats["kept"] += 1          # e.g. flat PNG icons: JPEG would be larger and blurrier
        stats["after"] += raw
        return (tw, th)
    store(xref, data, img, gray=img.mode == "L")
    stats["after"] += len(data)
    return (tw, th)

done = set()
for xref in need:
    if xref in done:
        continue
    done.add(xref)
    why = skip_reason(xref)
    if why:
        stats["skipped"][why] = stats["skipped"].get(why, 0) + 1
        continue
    size = recode(xref, args.q_img)
    stats["images"] += 1
    sm = smask_of.get(xref)
    if sm and sm not in done:
        done.add(sm)
        recode(sm, args.q_mask, size=size, as_mask=True)
        stats["masks"] += 1
print(f"images: {stats['images']} + {stats['masks']} masks, "
      f"{stats['before']/1e6:.1f} MB -> {stats['after']/1e6:.1f} MB, "
      f"kept as is: {stats['kept']}, not touched: {stats['skipped'] or 0}")

# ---- 3. links -----------------------------------------------------------------
n_page = n_url = 0
for l in plan.get("links", []):
    if l["f"] not in idx:
        continue
    page = doc[idx[l["f"]]]
    r = pymupdf.Rect(l["x"], l["y"], l["x"] + l["w"], l["y"] + l["h"]) & page.rect
    if r.is_empty:
        continue
    if l.get("kind", "page") == "page":
        if l.get("d") not in idx:
            continue
        page.insert_link({"kind": pymupdf.LINK_GOTO, "from": r, "page": idx[l["d"]],
                          "to": pymupdf.Point(0, l.get("dy", 0))})
        n_page += 1
    elif l.get("kind") == "url":
        # Figma already exports text hyperlinks; do not add the same one twice.
        if any(e.get("uri") == l["url"] and (e["from"] & r).get_area() > 0
               for e in page.get_links()):
            continue
        page.insert_link({"kind": pymupdf.LINK_URI, "from": r, "uri": l["url"]})
        n_url += 1
print(f"links: {n_page} to pages, {n_url} to web")

# ---- 4. bookmarks from sections ----------------------------------------------------
toc, last = [], None
for i, p in enumerate(pages):
    if p.get("section") and p["section"] != last:
        toc.append([1, p["section"], i + 1])
        last = p["section"]
use_outline = bool(toc) and not args.no_outline
if use_outline:
    doc.set_toc(toc)
    print("bookmarks:", len(toc))

doc.set_metadata({})
doc.del_xml_metadata()
doc.save(tmp[0], garbage=4, deflate=True, clean=True, no_new_id=True)
doc.close()

# ---- 5. round vector numbers ---------------------------------------------------------
def rnd(v, q):
    if isinstance(v, Decimal):
        r = v.quantize(q)
        return r.normalize() if r != 0 else Decimal(0)
    if isinstance(v, pikepdf.Array):
        return pikepdf.Array([rnd(x, q) for x in v])
    return v

def round_stream(target, q):
    ops = pikepdf.parse_content_stream(target)     # tokens, not regex: strings stay intact
    out = []
    for ins in ops:
        if isinstance(ins, pikepdf.ContentStreamInlineImage):
            out.append(ins)
        else:
            out.append(pikepdf.ContentStreamInstruction([rnd(o, q) for o in ins.operands],
                                                        ins.operator))
    return pikepdf.unparse_content_stream(out)

def render(path, pnos, zoom=3):
    with pymupdf.open(path) as d:
        out = []
        for i in pnos:
            pix = d[i].get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
            out.append(Image.frombytes("RGB", (pix.width, pix.height), pix.samples))
        return out

def edge_change(a, b, tol=8):
    """(share of pixels whose channel sum differs by more than tol, largest difference)."""
    diff = ImageChops.difference(a, b).convert("L", (1, 1, 1, 0))  # sum of channels
    hist = diff.histogram()
    return sum(hist[tol + 1:]) / (a.width * a.height), diff.getextrema()[1]

# Rounding moves path points by at most 0.0005 pt, so only single anti-aliased
# edge pixels may change. Anything bigger means a real shift: then do not round.
MAX_SHARE, MAX_DIFF = 0.002, 96

if args.round > 0:
    q = Decimal(1).scaleb(-args.round)
    with pikepdf.open(tmp[0]) as pdf:
        before = sum(len(o.read_raw_bytes()) for o in pdf.objects if isinstance(o, pikepdf.Stream))
        for page in pdf.pages:
            page.contents_coalesce()
            page.Contents.write(round_stream(page, q))
        for o in list(pdf.objects):
            if isinstance(o, pikepdf.Stream) and o.get("/Subtype") == "/Form":
                o.write(round_stream(o, q))
        pdf.save(tmp[1], compress_streams=True)
    # The rounding must not be visible: compare renders at 3x on sample pages.
    n = len(pages)
    sample = sorted({0, n // 4, n // 2, 3 * n // 4, n - 1})
    share = peak = 0
    for a, b in zip(render(tmp[0], sample), render(tmp[1], sample)):
        s_, p_ = edge_change(a, b)
        share, peak = max(share, s_), max(peak, p_)
    if share > MAX_SHARE or peak > MAX_DIFF:
        print(f"rounding: visible change ({share:.3%} of pixels, max {peak}) - skipped")
        os.replace(tmp[0], tmp[1])
    else:
        with pikepdf.open(tmp[1]) as pdf:
            after = sum(len(o.read_raw_bytes()) for o in pdf.objects if isinstance(o, pikepdf.Stream))
        print(f"rounding to {args.round} decimals: streams {before/1e6:.1f} -> {after/1e6:.1f} MB, "
              f"edge pixels changed at 3x: {share:.3%}, max {peak}")
        os.remove(tmp[0])
else:
    os.replace(tmp[0], tmp[1])

# merge objects that became identical after rounding
with pymupdf.open(tmp[1]) as d:
    d.save(tmp[2], garbage=4, deflate=True, clean=False, no_new_id=True)
os.remove(tmp[1])

# ---- 6. strip service information -------------------------------------------------------
keep_root = {"/Type", "/Pages"}
if use_outline:
    keep_root |= {"/Outlines", "/PageMode"}
# The tag structure of the Figma exports is lost when pages are merged, so
# page keys that point into it are dropped as well.
with pikepdf.open(tmp[2]) as pdf:
    for k in list(pdf.Root.keys()):
        if k not in keep_root:
            del pdf.Root[k]
    for p in pdf.pages:
        for k in ("/StructParents", "/PieceInfo", "/Metadata", "/Thumb", "/Tabs"):
            if k in p.obj:
                del p.obj[k]
    if "/Info" in pdf.trailer:
        del pdf.trailer["/Info"]
    pdf.remove_unreferenced_resources()
    pdf.save(args.out, compress_streams=True,
             object_stream_mode=pikepdf.ObjectStreamMode.generate,
             static_id=True, fix_metadata_version=False)
os.remove(tmp[2])

with pymupdf.open(args.out) as d:
    lost = [i + 1 for i, t in enumerate(had_text) if t and not d[i].get_text().strip()]
if lost:
    print("WARNING: text lost on pages", lost)
print("saved", args.out, os.path.getsize(args.out))
