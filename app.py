"""Commande groupée Chester Wool — page de commande + récap, commandes stockées dans Notion."""
import csv
import io
import json
import os
import re
from datetime import datetime, timezone, timedelta

import requests
from flask import Flask, Response, abort, jsonify, request, send_from_directory

ICI = os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__, static_folder=os.path.join(ICI, "static"))

NOTION_TOKEN = os.environ.get("NOTION_TOKEN", "")
NOTION_DB_ID = os.environ.get("NOTION_DB_ID", "42950f8c3a8e81aabd8ce0d0519d2215")
MOT_DE_PASSE = os.environ.get("MOT_DE_PASSE_RECAP", "")
TVA = float(os.environ.get("TVA", "20"))
OUVERTE = os.environ.get("COMMANDE_OUVERTE", "1") != "0"
DATE_LIMITE = datetime.fromisoformat(os.environ.get("DATE_LIMITE", "2026-12-13T23:59:59+01:00"))

NOTION = "https://api.notion.com/v1"
HEADERS = {
    "Authorization": f"Bearer {NOTION_TOKEN}",
    "Notion-Version": "2022-06-28",
    "Content-Type": "application/json",
}

with open(os.path.join(ICI, "catalog.json"), encoding="utf-8") as f:
    RAW = json.load(f)
# [cle, code, nom, composition, categorie, conditionnement, kg, prix_kg, prix_sachet, nsw, nouveau, handle]
CATALOGUE = {r[0]: {"code": r[1], "nom": r[2], "unite": r[5], "kg": r[6], "ppk": r[7], "prix": r[8]} for r in RAW}
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$")


def ouverte():
    return OUVERTE and datetime.now(timezone.utc) <= DATE_LIMITE


def totaux(lignes):
    ht = sum(CATALOGUE[k]["prix"] * q for k, q in lignes.items())
    kg = sum(CATALOGUE[k]["kg"] * q for k, q in lignes.items())
    ht = round(ht, 2)
    tva = round(ht * TVA / 100, 2)
    return {"ht": ht, "tva": tva, "ttc": round(ht + tva, 2), "kg": round(kg, 3), "n": sum(lignes.values())}


def texte(v):
    v = str(v or "")
    return [{"text": {"content": v[i:i + 1900]}} for i in range(0, len(v), 1900)] or []


def lire_texte(prop):
    return "".join(t.get("plain_text", "") for t in (prop or {}).get("rich_text", []) or (prop or {}).get("title", []))


def toutes_les_commandes():
    out, curseur = [], None
    while True:
        body = {"page_size": 100}
        if curseur:
            body["start_cursor"] = curseur
        r = requests.post(f"{NOTION}/databases/{NOTION_DB_ID}/query", headers=HEADERS, json=body, timeout=20)
        r.raise_for_status()
        data = r.json()
        for p in data["results"]:
            pr = p["properties"]
            try:
                lignes = json.loads(lire_texte(pr.get("Lignes")) or "{}")
            except ValueError:
                lignes = {}
            lignes = {k: int(q) for k, q in lignes.items() if k in CATALOGUE and int(q) > 0}
            out.append({
                "id": p["id"],
                "prenom": lire_texte(pr.get("Prénom")),
                "nom": lire_texte(pr.get("Nom")),
                "email": (pr.get("E-mail") or {}).get("email") or "",
                "lignes": lignes,
                "maj": p.get("last_edited_time"),
            })
        if not data.get("has_more"):
            return out
        curseur = data["next_cursor"]


def chercher_par_email(email):
    body = {"filter": {"property": "E-mail", "email": {"equals": email}}, "page_size": 1}
    r = requests.post(f"{NOTION}/databases/{NOTION_DB_ID}/query", headers=HEADERS, json=body, timeout=20)
    r.raise_for_status()
    res = r.json()["results"]
    return res[0]["id"] if res else None


def verifier_mdp():
    mdp = request.headers.get("X-Mot-De-Passe") or request.args.get("mdp") or ""
    if not MOT_DE_PASSE or mdp != MOT_DE_PASSE:
        abort(401)


def page_html(nom):
    with open(os.path.join(ICI, "static", nom), encoding="utf-8") as f:
        html = f.read()
    config = {"tva": TVA, "ouverte": ouverte(), "limite": DATE_LIMITE.isoformat()}
    html = html.replace("__CATALOGUE__", json.dumps(RAW, ensure_ascii=False).replace("</", "<\\/"))
    html = html.replace("__CONFIG__", json.dumps(config))
    return Response(html, mimetype="text/html")


@app.get("/")
def accueil():
    return page_html("index.html")


@app.get("/recap")
def recap_page():
    return page_html("recap.html")


@app.get("/static/<path:p>")
def statique(p):
    return send_from_directory(app.static_folder, p)


@app.post("/api/commande")
def enregistrer():
    if not ouverte():
        return jsonify(erreur="La commande est close, les quantités ne peuvent plus être modifiées."), 403
    d = request.get_json(silent=True) or {}
    prenom = str(d.get("prenom", "")).strip()[:80]
    nom = str(d.get("nom", "")).strip()[:80]
    email = str(d.get("email", "")).strip().lower()[:120]
    if not prenom or not nom or not EMAIL_RE.match(email):
        return jsonify(erreur="Indiquez votre prénom, votre nom et un e-mail valide."), 400
    lignes = {}
    for k, q in (d.get("lignes") or {}).items():
        try:
            q = int(q)
        except (TypeError, ValueError):
            continue
        if k in CATALOGUE and 0 < q <= 200:
            lignes[k] = q
    t = totaux(lignes)
    detail = " · ".join(f"{q} × {CATALOGUE[k]['nom']} ({CATALOGUE[k]['code']})" for k, q in lignes.items())
    props = {
        "Nom complet": {"title": texte(f"{prenom} {nom}")},
        "Prénom": {"rich_text": texte(prenom)},
        "Nom": {"rich_text": texte(nom)},
        "E-mail": {"email": email},
        "Sachets": {"number": t["n"]},
        "Poids kg": {"number": t["kg"]},
        "Total HT": {"number": t["ht"]},
        "Total TTC": {"number": t["ttc"]},
        "Détail": {"rich_text": texte(detail or "Commande annulée (panier vide)")},
        "Lignes": {"rich_text": texte(json.dumps(lignes))},
    }
    try:
        existante = chercher_par_email(email)
        if existante:
            r = requests.patch(f"{NOTION}/pages/{existante}", headers=HEADERS, json={"properties": props}, timeout=20)
        else:
            r = requests.post(f"{NOTION}/pages", headers=HEADERS,
                              json={"parent": {"database_id": NOTION_DB_ID}, "properties": props}, timeout=20)
        r.raise_for_status()
    except requests.RequestException:
        app.logger.exception("Erreur Notion")
        return jsonify(erreur="L'enregistrement a échoué. Réessayez dans une minute."), 502
    return jsonify(ok=True, remplacee=bool(existante), totaux=t)


@app.get("/api/recap")
def recap():
    verifier_mdp()
    return jsonify(commandes=toutes_les_commandes(), tva=TVA, ouverte=ouverte())


@app.delete("/api/commande/<page_id>")
def supprimer(page_id):
    verifier_mdp()
    r = requests.patch(f"{NOTION}/pages/{page_id}", headers=HEADERS, json={"archived": True}, timeout=20)
    return jsonify(ok=r.ok), (200 if r.ok else 502)


@app.get("/api/recap.csv")
def recap_csv():
    verifier_mdp()
    cmds = toutes_les_commandes()
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    refs = {}
    for c in cmds:
        for k, q in c["lignes"].items():
            refs[k] = refs.get(k, 0) + q
    w.writerow(["Réf", "Fil", "Conditionnement", "Sachets", "Poids kg", "Prix kg HT", "Total HT"])
    fr = lambda x: f"{x:.2f}".replace(".", ",")
    for k in sorted(refs, key=lambda k: CATALOGUE[k]["code"]):
        p, q = CATALOGUE[k], refs[k]
        w.writerow([p["code"], p["nom"], p["unite"], q, f"{p['kg'] * q:.3f}".replace(".", ","), fr(p["ppk"]), fr(p["prix"] * q)])
    w.writerow([])
    w.writerow(["Prénom", "Nom", "E-mail", "Sachets", "HT", "TVA", "TTC", "Détail"])
    for c in sorted(cmds, key=lambda c: (c["nom"].lower(), c["prenom"].lower())):
        if not c["lignes"]:
            continue
        t = totaux(c["lignes"])
        w.writerow([c["prenom"], c["nom"], c["email"], t["n"], fr(t["ht"]), fr(t["tva"]), fr(t["ttc"]),
                    " | ".join(f"{q}x {CATALOGUE[k]['code']}" for k, q in c["lignes"].items())])
    return Response("﻿" + buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=commande-chester-wool.csv"})


if __name__ == "__main__":
    app.run(debug=True, port=5000)
