"""
filtrar_leads.py — Outbound Machine (Coshowroom)
================================================================================
Lee los CSVs de Phantom Buster (Instagram), filtra marcas de moda reales,
genera un borrador de DM y vuelca los leads a Notion listos para enviar.

FLUJO:
  1. Descarga 2 CSVs desde Google Drive (links públicos en .env):
       - Collector  (FOLLOWING_)  → trae el ORIGEN real de cada lead (columna query)
       - Profile    (FOLLOWING2)  → trae datos enriquecidos (followers, bio, email...)
  2. Cruza ambos por username, recuperando el Origen del Collector.
  3. Filtra: descarta referencias, categorías no-marca, followers fuera de rango.
  4. Genera el DM (formato fijo de Fran, sin IA).
  5. Upsert a Notion (no duplica: busca por Instagram antes de crear).

USO:
  python3 filtrar_leads.py              # corre completo (lee Drive → Notion)
  python3 filtrar_leads.py --dry-run    # no escribe a Notion, solo muestra qué haría
  python3 filtrar_leads.py --local a.csv b.csv   # usa CSVs locales en vez de Drive
"""

import argparse
import io
import os
import re
import sys
from collections import Counter
from typing import Optional

import pandas as pd
import requests
from dotenv import load_dotenv


# ═════════════════════════════════════════════════════════════════════
# Configuración (desde .env)
# ═════════════════════════════════════════════════════════════════════

load_dotenv()
NOTION_TOKEN = os.getenv("NOTION_TOKEN")
NOTION_DATABASE_ID = os.getenv("NOTION_DATABASE_ID")
DRIVE_LINK_COLLECTOR = os.getenv("DRIVE_LINK_COLLECTOR", "")
DRIVE_LINK_PROFILE = os.getenv("DRIVE_LINK_PROFILE", "")

NOTION_BASE_URL = "https://api.notion.com/v1"
NOTION_HEADERS = {
    "Authorization": f"Bearer {NOTION_TOKEN}",
    "Notion-Version": "2022-06-28",
    "Content-Type": "application/json",
}


# ═════════════════════════════════════════════════════════════════════
# Reglas de filtrado
# ═════════════════════════════════════════════════════════════════════

FOLLOWERS_MIN = 5_000
FOLLOWERS_MAX = 800_000

# Cuentas de referencia: NUNCA son leads (son la fuente, no el objetivo).
# Mapean handle crudo → nombre limpio para el campo Origen en Notion.
CUENTAS_REFERENCIA = {
    "wowconcept":           "WOW Concept",
    "flyingsolonyc":        "Flying Solo NYC",
    "galerieslafayette":    "Galeries Lafayette",
    "centre_commercial":    "Centre Commercial",
    "merci_paris":          "Merci Paris",
    "goodhoodstore":        "Goodhood Store",
    "hostem":               "Hostem",
    "mbfwmadrid":           "MBFW Madrid",
    "premiereclasse.paris": "Première Classe Paris",
    "wearepremierevision":  "Première Vision",
}

# Categorías que SÍ son marca de moda (whitelist, en minúsculas).
CATEGORIAS_MARCA = {
    "clothing (brand)", "clothing", "brand", "fashion designer",
    "jewelry/watches", "jewelry & watches store", "design & fashion",
    "shopping & retail", "product/service", "e-commerce website",
}

# Palabras en el nombre/handle que delatan que NO es una marca de moda.
# (revistas, agencias, premios, medios, personas, etc.)
KEYWORDS_NO_MARCA = {
    "magazine", "mag", "revista", "news", "press", "media", "editor",
    "awards", "award", "agency", "agencia", "studio creative",
    "blog", "podcast", "tv", "radio", "festival", "fair", "expo",
    "foundation", "fundacion", "association", "asociacion",
}

# Marcas globales que no tienen sentido como lead (ya son gigantes).
BLACKLIST_HANDLES = {
    "nike", "adidas", "zara", "hm", "handm", "mango", "uniqlo", "gap",
    "louisvuitton", "gucci", "prada", "chanel", "hermes", "dior",
    "balenciaga", "burberry", "versace", "fendi", "valentino",
    "thenorthface", "patagonia", "supreme", "stussy", "ralphlauren",
    "lacoste", "tommyhilfiger", "calvinklein", "levis", "diesel",
    "shein", "primark", "asos", "boohoo",
}

COUNTRY_KEYWORDS = {
    "España": [
        r"\bmadrid\b", r"\bbarcelona\b", r"\bvalencia\b", r"\bsevilla\b",
        r"\bbilbao\b", r"\bm[áa]laga\b", r"\bzaragoza\b",
        r"\bespa[ñn]a\b", r"\bspain\b", r"🇪🇸",
    ],
    "Argentina": [
        r"\bbuenos aires\b", r"\bcaba\b", r"\bargentina\b", r"🇦🇷",
    ],
}


# ═════════════════════════════════════════════════════════════════════
# Descarga desde Google Drive
# ═════════════════════════════════════════════════════════════════════

def extraer_file_id(drive_link: str) -> str:
    """Extrae el FILE_ID de un link de Drive en cualquiera de sus formatos."""
    m = re.search(r"/file/d/([^/]+)", drive_link)
    if m:
        return m.group(1)
    m = re.search(r"[?&]id=([^&]+)", drive_link)
    if m:
        return m.group(1)
    raise ValueError(f"No pude extraer el FILE_ID del link: {drive_link}")


def descargar_csv_drive(drive_link: str) -> pd.DataFrame:
    """Descarga un CSV público de Drive y lo devuelve como DataFrame."""
    file_id = extraer_file_id(drive_link)
    url = f"https://drive.google.com/uc?export=download&id={file_id}"
    res = requests.get(url, timeout=30)
    res.raise_for_status()
    return pd.read_csv(io.StringIO(res.content.decode("utf-8")))


# ═════════════════════════════════════════════════════════════════════
# Carga y normalización
# ═════════════════════════════════════════════════════════════════════

def _to_int(v) -> Optional[int]:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    try:
        return int(v)
    except (ValueError, TypeError):
        return None


def _clean(v) -> str:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return ""
    return str(v).strip()


def handle_de_url(url: str) -> str:
    """Saca el @handle de una URL de Instagram (sin @, en minúsculas)."""
    m = re.search(r"instagram\.com/([^/?]+)", _clean(url))
    return m.group(1).lower() if m else ""


def origen_limpio(ref_handle: str) -> str:
    """Convierte un handle de referencia en nombre limpio para Notion."""
    if not ref_handle:
        return ""
    if ref_handle in CUENTAS_REFERENCIA:
        return CUENTAS_REFERENCIA[ref_handle]
    # Fallback: capitaliza el handle (nunca rompe si aparece una cuenta nueva)
    return ref_handle.replace("_", " ").replace(".", " ").title()


def construir_mapa_origen(df_collector: pd.DataFrame) -> dict:
    """
    Del Collector saca: username del lead → cuenta de referencia que lo trajo.
    La columna 'query' del Collector contiene la URL de la cuenta de referencia.
    """
    mapa = {}
    for _, row in df_collector.iterrows():
        username = _clean(row.get("username")).lower()
        ref_handle = handle_de_url(row.get("query"))
        if username and ref_handle and username not in mapa:
            mapa[username] = ref_handle
    return mapa


def normalizar_perfil(row: dict, mapa_origen: dict) -> dict:
    """Normaliza una fila del Profile Scraper (enriquecido) a un lead."""
    username = _clean(row.get("profileName")).lower()
    ref_handle = mapa_origen.get(username, "")
    email = _clean(row.get("mailFound")) or _clean(row.get("publicEmail"))
    return {
        "username":   username,
        "full_name":  _clean(row.get("fullName")),
        "bio":        _clean(row.get("bio")),
        "followers":  _to_int(row.get("followersCount")),
        "category":   _clean(row.get("category")),
        "email":      email,
        "city":       _clean(row.get("businessCity")),
        "ref_handle": ref_handle,
        "origen":     origen_limpio(ref_handle),
    }


# ═════════════════════════════════════════════════════════════════════
# Filtrado
# ═════════════════════════════════════════════════════════════════════

def descartar(lead: dict) -> tuple[bool, str]:
    """Devuelve (True, razón) si el lead debe descartarse."""
    username = lead["username"]

    # 1. Nunca mandar DM a una cuenta de referencia (es la fuente, no el lead)
    if username in CUENTAS_REFERENCIA:
        return True, "es cuenta de referencia"

    # 2. Marcas globales gigantes
    if username in BLACKLIST_HANDLES:
        return True, "blacklist (marca global)"

    # 3. Palabras en nombre/handle que delatan no-marca (revista, agencia...)
    texto = f"{username} {lead['full_name'].lower()}"
    for kw in KEYWORDS_NO_MARCA:
        if kw in texto:
            return True, f"nombre no-marca ('{kw}')"

    # 3. Rango de followers
    f = lead["followers"]
    if f is not None:
        if f < FOLLOWERS_MIN:
            return True, f"followers bajos (<{FOLLOWERS_MIN:,})"
        if f > FOLLOWERS_MAX:
            return True, f"followers altos (>{FOLLOWERS_MAX:,})"

    # 4. Categoría: si tiene categoría y NO está en la whitelist → descartar.
    #    Si NO tiene categoría (vacía) → NO se descarta acá; pasa como
    #    "Pendiente de Enriquecer" para revisión manual (Decisión 2-B).
    cat = lead["category"].lower()
    if cat and cat not in CATEGORIAS_MARCA:
        return True, f"categoría no-marca ({lead['category']})"

    return False, ""


def infer_country(bio: str, city: str = "") -> str:
    text = f"{bio} {city}".lower()
    for country, patterns in COUNTRY_KEYWORDS.items():
        for pat in patterns:
            if re.search(pat, text):
                return country
    return ""


# ═════════════════════════════════════════════════════════════════════
# Generación del DM (formato fijo de Fran — sin IA, opción B genérica)
# ═════════════════════════════════════════════════════════════════════

def generar_dm(lead: dict) -> str:
    marca = lead["full_name"] or lead["username"]
    return (
        f"Hola, llevamos tiempo siguiendo a {marca} — nos encanta vuestra "
        f"propuesta y vuestra identidad de marca.\n\n"
        f"Desde COSHOWROOM.es estamos seleccionando algunas marcas para "
        f"posibles oportunidades retail en Madrid, incluyendo espacios "
        f"vinculados al ecosistema WOW Concept, por donde pasan más de "
        f"7.000 personas al día.\n\n"
        f"Creemos que encajaríais muy bien. ¿Os interesaría que os "
        f"contemos un poco más?"
    )


# ═════════════════════════════════════════════════════════════════════
# Notion
# ═════════════════════════════════════════════════════════════════════

def notion_find_by_instagram(handle: str) -> Optional[str]:
    """Busca un lead existente por Instagram (@handle). Devuelve page_id o None."""
    payload = {
        "filter": {"property": "Instagram", "rich_text": {"equals": f"@{handle}"}},
        "page_size": 1,
    }
    res = requests.post(
        f"{NOTION_BASE_URL}/databases/{NOTION_DATABASE_ID}/query",
        headers=NOTION_HEADERS, json=payload, timeout=30,
    )
    if res.status_code != 200:
        print(f"    ! Error buscando en Notion ({res.status_code}): {res.text[:200]}")
        return None
    results = res.json().get("results", [])
    return results[0]["id"] if results else None


def build_properties(lead: dict) -> dict:
    """
    Mapeo a tu DB de Notion:
      Name        → title      (nombre de la marca)
      Instagram   → rich_text  (@handle)
      Seguidores  → number
      Estado      → status     ("Nuevo" | "Pendiente de Enriquecer")
      Email       → email
      País        → rich_text
      Categoría IG→ rich_text
      Mensaje DM  → rich_text
      Origen      → select     (nombre limpio)
    """
    tiene_categoria = bool(lead["category"])
    estado = "Nuevo" if tiene_categoria else "Pendiente de Enriquecer"
    nombre = lead["full_name"] or lead["username"]
    pais = infer_country(lead["bio"], lead["city"])
    dm = generar_dm(lead)

    props: dict = {
        "Name":       {"title": [{"text": {"content": nombre[:2000]}}]},
        "Instagram":  {"rich_text": [{"text": {"content": f"@{lead['username']}"}}]},
        "Estado":     {"status": {"name": estado}},
        "Mensaje DM": {"rich_text": [{"text": {"content": dm[:2000]}}]},
    }
    if lead["followers"] is not None:
        props["Seguidores"] = {"number": lead["followers"]}
    if lead["email"]:
        props["Email"] = {"rich_text": [{"text": {"content": lead["email"]}}]}
    if pais:
        props["País"] = {"rich_text": [{"text": {"content": pais}}]}
    if lead["category"]:
        props["Categoría IG"] = {"rich_text": [{"text": {"content": lead["category"]}}]}
    if lead["origen"]:
        props["Origen"] = {"select": {"name": lead["origen"]}}
    return props


def notion_upsert(lead: dict) -> str:
    """Crea o actualiza el lead. Devuelve 'created' | 'updated' | 'error'."""
    props = build_properties(lead)
    page_id = notion_find_by_instagram(lead["username"])

    if page_id:
        res = requests.patch(
            f"{NOTION_BASE_URL}/pages/{page_id}",
            headers=NOTION_HEADERS, json={"properties": props}, timeout=30,
        )
    else:
        res = requests.post(
            f"{NOTION_BASE_URL}/pages",
            headers=NOTION_HEADERS,
            json={"parent": {"database_id": NOTION_DATABASE_ID}, "properties": props},
            timeout=30,
        )

    if res.status_code not in (200, 201):
        print(f"    ! Error Notion @{lead['username']} ({res.status_code}): {res.text[:200]}")
        return "error"
    return "updated" if page_id else "created"


# ═════════════════════════════════════════════════════════════════════
# Main
# ═════════════════════════════════════════════════════════════════════

def main():
    parser = argparse.ArgumentParser(description="Filtra leads de Instagram → Notion")
    parser.add_argument("--dry-run", action="store_true",
                        help="No escribe a Notion, solo muestra qué haría")
    parser.add_argument("--local", nargs=2, metavar=("COLLECTOR", "PROFILE"),
                        help="Usa CSVs locales en vez de Drive")
    args = parser.parse_args()

    # ── Cargar CSVs ──
    if args.local:
        print(f"\n▶ Leyendo CSVs locales...")
        df_collector = pd.read_csv(args.local[0])
        df_profile = pd.read_csv(args.local[1])
    else:
        if not DRIVE_LINK_COLLECTOR or not DRIVE_LINK_PROFILE:
            sys.exit("ERROR: Faltan DRIVE_LINK_COLLECTOR o DRIVE_LINK_PROFILE en .env")
        print(f"\n▶ Descargando CSVs desde Google Drive...")
        df_collector = descargar_csv_drive(DRIVE_LINK_COLLECTOR)
        df_profile = descargar_csv_drive(DRIVE_LINK_PROFILE)

    print(f"  Collector: {len(df_collector)} filas | Profile: {len(df_profile)} filas")

    if not args.dry_run and (not NOTION_TOKEN or not NOTION_DATABASE_ID):
        sys.exit("ERROR: Faltan NOTION_TOKEN o NOTION_DATABASE_ID en .env")

    # ── Cruzar: origen del Collector + datos del Profile ──
    mapa_origen = construir_mapa_origen(df_collector)
    leads = []
    vistos = set()
    for _, row in df_profile.iterrows():
        lead = normalizar_perfil(row.to_dict(), mapa_origen)
        if lead["username"] and lead["username"] not in vistos:
            vistos.add(lead["username"])
            leads.append(lead)
    print(f"  Leads únicos (enriquecidos): {len(leads)}")

    # ── Filtrar ──
    print(f"\n▶ Aplicando filtros...")
    pasaron, descartados = [], []
    for lead in leads:
        desc, razon = descartar(lead)
        (descartados if desc else pasaron).append((lead, razon))

    print(f"  Pasan filtro: {len(pasaron)}")
    print(f"  Descartados : {len(descartados)}")
    if descartados:
        print(f"\n  Razones de descarte:")
        for razon, n in Counter(r for _, r in descartados).most_common():
            print(f"    {n:3d}  {razon}")

    # ── Volcar a Notion ──
    print(f"\n▶ Subiendo a Notion {'(DRY RUN - no escribe)' if args.dry_run else ''}...")
    stats: Counter = Counter()
    for lead, _ in pasaron:
        if args.dry_run:
            result = "dry-run"
        else:
            result = notion_upsert(lead)
        stats[result] += 1
        marker = {"created": "+", "updated": "~", "error": "!", "dry-run": "."}[result]
        fol = f"{lead['followers']:,}" if lead["followers"] else "—"
        estado = "Nuevo" if lead["category"] else "Pend.Enriq."
        print(f"  {marker} @{lead['username']:28s} {fol:>10s}  "
              f"{lead['origen']:20s}  [{estado}]")

    print(f"\n▶ Resumen:")
    for k, v in stats.most_common():
        print(f"    {k:10s}: {v}")
    print()


if __name__ == "__main__":
    main()
