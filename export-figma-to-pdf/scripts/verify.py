"""Check the finished PDF against plan.json and the per-page Figma exports.

usage: verify.py --plan plan.json --pages DIR --pdf OUT.pdf [--shots DIR]

Prints a report and exits with code 1 if something is wrong. With --shots it
saves side-by-side images (Figma export | result) of the pages that differ most,
for a visual look.
"""
import argparse, json, os, sys
import pikepdf
import pymupdf
from PIL import Image, ImageChops, ImageStat

ap = argparse.ArgumentParser()
ap.add_argument("--plan", required=True)
ap.add_argument("--pages", required=True)
ap.add_argument("--pdf", required=True)
ap.add_argument("--shots")
args = ap.parse_args()

plan = json.load(open(args.plan))
pages = plan["pages"]
idx = {p["id"]: i for i, p in enumerate(pages)}
doc = pymupdf.open(args.pdf)
errors, notes = [], []

# pages and order
if doc.page_count != len(pages):
    errors.append(f"pages: {doc.page_count}, expected {len(pages)}")
index_file = os.path.join(args.pages, "index.txt")
if os.path.exists(index_file):
    got = {}
    for line in open(index_file):
        n, node = line.split()
        got[int(n)] = node.replace("-", ":")
    wrong = [n for n in range(1, len(pages) + 1) if got.get(n) != pages[n - 1]["id"]]
    if wrong:
        errors.append(f"downloaded files do not match the plan order: {wrong[:10]}")
else:
    notes.append("no index.txt: cannot check that each file is the right Figma page")

def small(page, dpi=24):
    pix = page.get_pixmap(dpi=dpi, alpha=False)
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)

diffs, no_text = [], []
for i in range(min(doc.page_count, len(pages))):
    with pymupdf.open(os.path.join(args.pages, f"{i+1:03d}.pdf")) as src:
        a, b = small(src[0]), small(doc[i])
        if a.size != b.size:
            errors.append(f"page {i+1}: size {b.size} differs from the Figma export {a.size}")
            continue
        d = sum(ImageStat.Stat(ImageChops.difference(a, b)).mean) / 3
        diffs.append((d, i))
        if src[0].get_text().strip() and not doc[i].get_text().strip():
            no_text.append(i + 1)
diffs.sort(reverse=True)
if diffs and diffs[0][0] > 12:
    errors.append("pages look different from the Figma export (wrong order?): " +
                  ", ".join(f"{i+1} ({d:.1f})" for d, i in diffs[:5] if d > 12))
notes.append("largest difference from the Figma export (mean, 0-255): " +
             ", ".join(f"p{i+1}={d:.1f}" for d, i in diffs[:3]))
if no_text:
    errors.append(f"text cannot be copied on pages {no_text}")

# links
want = {}
for l in plan.get("links", []):
    if l["f"] in idx and (l.get("kind", "page") != "page" or l.get("d") in idx):
        key = (idx[l["f"]], idx.get(l.get("d"), l.get("url")))
        want[key] = want.get(key, 0) + 1
have = {}
for i, page in enumerate(doc):
    for l in page.get_links():
        if l["kind"] == pymupdf.LINK_GOTO:
            key = (i, l["page"])
        elif l["kind"] == pymupdf.LINK_URI:
            key = (i, l["uri"])
        else:
            continue
        have[key] = have.get(key, 0) + 1
missing = {k: v - have.get(k, 0) for k, v in want.items() if have.get(k, 0) < v}
if missing:
    errors.append("links missing: " + ", ".join(
        f"p{k[0]+1}->{k[1]+1 if isinstance(k[1], int) else k[1]}" for k in list(missing)[:10]))
n_goto = sum(v for k, v in have.items() if isinstance(k[1], int))
n_uri = sum(v for k, v in have.items() if not isinstance(k[1], int))
notes.append(f"links: {n_goto} to pages, {n_uri} to web (plan: {sum(want.values())})")

# service information
with pikepdf.open(args.pdf) as pdf:
    extra = [k for k in pdf.Root.keys() if k not in ("/Type", "/Pages", "/Outlines", "/PageMode",
                                                      "/StructTreeRoot", "/MarkInfo", "/Lang")]
    if extra:
        errors.append(f"service keys left in the catalog: {extra}")
    if "/Info" in pdf.trailer:
        errors.append("document info (/Info) is still there")
    if "/Metadata" in pdf.Root:
        errors.append("XMP metadata is still there")

notes.append(f"size: {os.path.getsize(args.pdf)/1e6:.1f} MB")

if args.shots:
    os.makedirs(args.shots, exist_ok=True)
    for d, i in diffs[:3]:
        with pymupdf.open(os.path.join(args.pages, f"{i+1:03d}.pdf")) as src:
            a, b = small(src[0], 72), small(doc[i], 72)
        c = Image.new("RGB", (a.width * 2 + 10, a.height), "white")
        c.paste(a, (0, 0)); c.paste(b, (a.width + 10, 0))
        c.save(os.path.join(args.shots, f"page_{i+1:03d}.png"))
    notes.append(f"comparison images: {args.shots}")

for n in notes:
    print(n)
for e in errors:
    print("ERROR:", e)
print("OK" if not errors else f"{len(errors)} problem(s)")
sys.exit(1 if errors else 0)
