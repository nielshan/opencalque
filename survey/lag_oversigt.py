import json, sys
from collections import Counter

doc = json.load(open(sys.argv[1], encoding="utf-8-sig"))
layers = {k: v.get("name") for k, v in (doc.get("layers") or {}).items()}
pages = [n for n in doc["nodes"].values() if n["type"] == "page"]
print("Sider:", [(p["id"], p.get("name")) for p in pages])
count = Counter()
for n in doc["nodes"].values():
    if n["type"] == "page":
        continue
    kind = n.get("kind") or ""
    count[(layers.get(n.get("layer"), "(intet lag)"), n["type"], kind)] += 1
for (lag, typ, kind), antal in sorted(count.items()):
    print(f"{lag:20} {typ:12} {kind:22} {antal}")