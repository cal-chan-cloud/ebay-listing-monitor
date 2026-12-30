"""Add a card's artwork to photo_refs.npz (what photo_check.py compares listing photos with).

    python tools/photo_refs.py KEY PICTURE [--box full]     add or replace one card
    python tools/photo_refs.py KEY --remove
    python tools/photo_refs.py --list

PICTURE: a clean scan of the whole card, cut at its edges (a file or an address, about 700 pixels high or more). Only
numbers that describe its details are stored, never the picture. --box: the part with the artwork, as "left,top,right,
bottom" in card widths / heights, or one of the names below; leave out text and borders, which other cards share.
Then name the KEY in config.json, "photo": {"art": KEY, "number": as printed on the card}. Needs requirements-photo.txt.
"""
import argparse
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import photo_check as pc  # noqa: E402

BOXES = {"full": (.04, .13, .96, .56),       # full-art cards: the text starts below the middle
         "neo": (.08, .11, .92, .53),        # 1996-2002
         "ecard": (.10, .12, .95, .50),      # Expedition, Aquapolis, Skyridge, Pokemon VS
         "ex": (.06, .10, .94, .48),         # 2003-2016
         "op": (.04, .08, .96, .42)}         # One Piece alternate arts
KEEP = 900          # features per card, the strongest of each cell of the artwork first


def describe(picture, box):
    """One picture as the arrays photo_refs.npz holds."""
    h, w = picture.shape[:2]
    f = 800 / max(h, w)
    img = pc.cv2.resize(picture, None, fx=f, fy=f, interpolation=pc.cv2.INTER_AREA) if f < 1 else picture
    h, w = img.shape[:2]
    points, desc = pc.cv2.SIFT_create(nfeatures=4000).detectAndCompute(pc.cv2.cvtColor(img, pc.cv2.COLOR_BGR2GRAY), None)
    x0, y0, x1, y1 = box
    cells = {}
    for i, p in enumerate(points):
        x, y = p.pt[0] / w, p.pt[1] / h
        if x0 < x < x1 and y0 < y < y1:
            cells.setdefault((int((x - x0) / (x1 - x0) * pc.GRID[0]), int((y - y0) / (y1 - y0) * pc.GRID[1])), []).append((-p.response, i))
    order = sorted((rank, r, i) for c in cells.values() for rank, (r, i) in enumerate(sorted(c)))
    pick = [i for _, _, i in order[:KEEP]]
    return {"points": np.float32([points[i].pt for i in pick]), "desc": np.clip(np.round(desc[pick]), 0, 255).astype(np.uint8),
            "size": np.int32([h, w]), "box": np.float32(box), "tint": np.round(pc.tint(picture)).astype(np.int8)}


def read_all(path):
    if not os.path.exists(path):
        return {}
    with np.load(path) as z:
        return {n: z[n] for n in z.files}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("key", nargs="?")
    ap.add_argument("picture", nargs="?")
    ap.add_argument("--box", default="full")
    ap.add_argument("--remove", action="store_true")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--file", default=pc.REFS_PATH)
    a = ap.parse_args()
    data = read_all(a.file)
    if a.list or not a.key:
        for k in sorted({n.split("/")[0] for n in data}):
            print(f"{k:24} {len(data[k + '/points']):4} features, artwork at {[round(float(x), 2) for x in data[k + '/box']]}")
        return
    data = {n: v for n, v in data.items() if n.split("/")[0] != a.key}
    if not a.remove:
        if not a.picture:
            ap.error("a picture is needed")
        if a.picture.startswith("http"):
            import requests
            raw = np.frombuffer(requests.get(a.picture, timeout=30).content, np.uint8)
        else:
            raw = np.fromfile(a.picture, np.uint8)
        img = pc.cv2.imdecode(raw, pc.cv2.IMREAD_COLOR)
        if img is None:
            sys.exit("that is no picture")
        box = BOXES.get(a.box) or tuple(float(x) for x in a.box.split(","))
        found = describe(img, box)
        data.update({f"{a.key}/{n}": v for n, v in found.items()})
        print(f"{a.key}: {len(found['points'])} features from {img.shape[1]} x {img.shape[0]} pixels")
    np.savez_compressed(a.file, **data)
    print(f"{a.file}: {len({n.split('/')[0] for n in data})} cards, {os.path.getsize(a.file) / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
