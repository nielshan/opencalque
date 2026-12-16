#!/usr/bin/env python3
"""Indlæser udfyldte opmålingsskemaer (PDF) i en OpenCalque-tegning.

For hver mållinje i tegningen skrives
  - det opmålte tal i feltet "Measured"  (felt m_<id> i PDF'en)
  - kommentaren i feltet "Comment"        (felt k_<id> i PDF'en)
Originalfilen ændres ikke: resultatet gemmes som en ny fil.

Brug:
  python3 survey/indlaes_maal.py <tegning.opencalque> <udfyldt1.pdf> [<udfyldt2.pdf> ...] [-o <ny.opencalque>]
Uden -o hedder den nye fil <tegning>_opmaalt.opencalque ved siden af originalen.
Flag: --behold  lader eksisterende Measured/Comment i tegningen stå, hvis PDF-feltet er tomt (standard).
      --ryd     sletter Measured/Comment, hvis PDF-feltet er tomt.
"""
import argparse
import json
import os
import re
import sys

try:
    from pypdf import PdfReader
except ImportError:
    sys.exit("pypdf mangler. Kør:  pip install pypdf   (eller byg Docker-billedet igen)")


def read_json(path):
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def parse_mm(text):
    """'2485', '2 485 mm', '2485,5', '2.485' -> millimeter som tal; None hvis det ikke er et tal."""
    t = text.strip().lower().replace("mm", "").replace(" ", " ").strip()
    if not t:
        return None
    t = t.replace(" ", "")
    if re.fullmatch(r"\d{1,3}(\.\d{3})+", t):      # 2.485 = 2485 (tusindtalsprikker)
        t = t.replace(".", "")
    t = t.replace(",", ".")
    try:
        v = float(t)
    except ValueError:
        return None
    return int(v) if v == int(v) else round(v, 1)


def read_fields(path):
    out = {}
    for name, field in (PdfReader(path).get_fields() or {}).items():
        v = field.get("/V")
        out[name] = "" if v is None else str(v)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("drawing")
    ap.add_argument("pdf", nargs="+")
    ap.add_argument("-o", "--out")
    ap.add_argument("--ryd", action="store_true", help="tomme PDF-felter sletter eksisterende værdi i tegningen")
    args = ap.parse_args()

    doc = read_json(args.drawing)
    nodes = doc["nodes"]
    dims = {i: n for i, n in nodes.items() if n.get("type") == "dimension"}
    # Højdepunkter (parametric survey.height): værdierne ligger i props
    heights = {i: n for i, n in nodes.items() if n.get("type") == "parametric" and n.get("kind") == "survey.height"}
    dims.update(heights)
    out = args.out or re.sub(r"\.opencalque$", "", args.drawing) + "_opmaalt.opencalque"
    if os.path.abspath(out) == os.path.abspath(args.drawing):
        sys.exit("Den nye fil må ikke have samme navn som originalen.")

    log, n_meas, n_comm = [], 0, 0
    values, comments, other = {}, {}, []
    tags = {}
    info = {}
    for pdf in args.pdf:
        fields = read_fields(pdf)
        base = os.path.basename(pdf)
        for key in ("opmaalt_af", "dato"):
            if fields.get(key, "").strip():
                info.setdefault(base, {})[key] = fields[key].strip()
        for name, val in fields.items():
            tm = re.fullmatch(r"t_(.+)", name)
            if tm:
                if tm.group(1) in dims and val.strip():
                    tags[tm.group(1)] = val.strip()
                continue
            m = re.fullmatch(r"([mk])_(.+)", name)
            if not m:
                if re.match(r"dk?_", name) and val.strip():
                    other.append((base, name, val.strip()))
                continue
            kind, did = m.groups()
            if did not in dims:
                if val.strip():
                    log.append(f"ADVARSEL {base}: feltet {name} hører til et mål, der ikke findes i tegningen (slettet eller ændret?)")
                continue
            target = values if kind == "m" else comments
            if val.strip():
                if did in target and target[did][0] != val.strip():
                    log.append(f"ADVARSEL {base}: {name} står også i en anden PDF med en anden værdi ({target[did][0]!r}); bruger {val.strip()!r}")
                target[did] = (val.strip(), base)
            elif args.ryd:
                target.setdefault(did, ("", base))

    for did, (raw, base) in values.items():
        node = dims[did]
        if did in heights:
            node = node.setdefault("props", {})
        if raw == "":
            if "measured" in node:
                del node["measured"]
                log.append(f"ryddet  {did}: Measured")
            continue
        v = parse_mm(raw)
        if v is None:
            log.append(f"ADVARSEL {base}: 'm_{did}' indeholder '{raw}', som ikke er et tal - lagt i kommentaren i stedet")
            old = comments.get(did, ("", base))[0]
            comments[did] = ((old + " | " if old else "") + f"Opmålt: {raw}", base)
            continue
        if node.get("measured") not in (None, v):
            log.append(f"ændret  {did}: Measured {node.get('measured')} -> {v}")
        node["measured"] = v
        n_meas += 1
    for did, (txt, base) in comments.items():
        node = dims[did]
        if did in heights:
            node = node.setdefault("props", {})
        if txt == "":
            if "comment" in node:
                del node["comment"]
                log.append(f"ryddet  {did}: Comment")
            continue
        node["comment"] = txt
        n_comm += 1

    n_tag = 0
    for did, tag in tags.items():
        node = dims[did]
        if did in heights:
            node = node.setdefault("props", {})
        key = "tag" if did in heights else "surveyTag"   # højdepunktets tag ligger i props; målets i surveyTag
        if node.get(key) != tag:
            n_tag += 1
        node[key] = tag
        if key == "surveyTag":
            node.pop("tag", None)   # ældre filer: OpenCalque fjerner et løst "tag" ved indlæsning

    with open(out, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)

    print(f"Indlæste {n_meas} opmålte værdier og {n_comm} kommentarer fra {len(args.pdf)} PDF'er.")
    print(f"Skrev {n_tag} nye eller ændrede tags i tegningen.")
    print(f"Ny tegning: {out}")
    for ln in log:
        print(ln)
    for base, d in info.items():
        print(f"{base}: opmålt af {d.get('opmaalt_af', '-')}, dato {d.get('dato', '-')}")
    if other:
        print("\nIkke indlæst (højde/brystning på døre og vinduer hører ikke til en mållinje):")
        for base, name, val in other:
            print(f"  {base}  {name} = {val}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
