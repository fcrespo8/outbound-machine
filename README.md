# Outbound Machine — Coshowroom

Pipeline semi-automatizado de generación de leads. Encuentra marcas de moda en
Instagram, filtra las relevantes y las vuelca a Notion con un borrador de DM
listo para que el equipo lo copie y lo envíe.

---

## Cómo funciona

```
Phantom Buster (scrapea Instagram)
        │
        ├── Following Collector → FOLLOWING_.csv   (de qué cuenta vino cada lead)
        └── Profile Scraper     → FOLLOWING2.csv   (followers, bio, email, categoría)
        │
        ▼  (suben a Google Drive)
filtrar_leads.py
        │  · cruza ambos CSVs
        │  · recupera el Origen real de cada lead
        │  · descarta lo que no es marca (revistas, agencias, personas, gigantes)
        │  · genera el DM con el formato fijo de Coshowroom
        ▼
Notion  → un lead por fila, con el DM listo para copiar y enviar
```

El empleado abre Notion, revisa los leads nuevos, copia el DM y lo manda por
Instagram. Los marcados como **"Pendiente de Enriquecer"** se revisan a mano
antes de enviar (son los que no traían categoría clara).

---

## Setup

1. Instalar dependencias:
   ```bash
   pip install -r requirements.txt
   ```

2. Crear el archivo `.env` (usá `.env` de plantilla) y completar:
   - `NOTION_TOKEN` — token de la integración "Outbound Machine" en Notion
   - `NOTION_DATABASE_ID` — ID de la base de leads
   - `DRIVE_LINK_COLLECTOR` y `DRIVE_LINK_PROFILE` — links públicos de los CSVs

3. En Notion, conectar la integración a la base:
   `...` (arriba a la derecha de la DB) → Connections → agregar "Outbound Machine"

---

## Uso

```bash
# Corre completo: descarga de Drive → filtra → vuelca a Notion
python3 filtrar_leads.py

# Prueba sin escribir nada en Notion (recomendado la primera vez)
python3 filtrar_leads.py --dry-run

# Usar CSVs locales en vez de Drive
python3 filtrar_leads.py --local FOLLOWING_.csv FOLLOWING2.csv
```

---

## Criterios de filtrado

Un lead **se descarta** si:
- Es una de las cuentas de referencia (son la fuente, no el objetivo)
- Es una marca global gigante (Nike, Zara, etc.)
- El nombre delata que no es marca (magazine, awards, agency, media...)
- Tiene menos de 5.000 o más de 800.000 seguidores
- Su categoría de Instagram no es de moda (revista, juegos, comida, etc.)

Un lead **pasa como "Pendiente de Enriquecer"** (revisión manual) si no trae
categoría de Instagram — para no perder marcas buenas sin datos.

---

## Automatización (próximo paso)

Hoy el script se corre a mano. Para que corra solo:

1. **Phantom Buster** → activar el scheduling (ej: 1 vez por semana) para que
   scrapee y suba los CSVs a Drive automáticamente. *Requiere plan pago de Phantom.*
2. **GitHub Actions** → un cron que ejecute `filtrar_leads.py` después del scrape.
   Mismo patrón que el sync de Shopify de Retail Studio.

Con eso, los leads aparecen en Notion solos, cada semana, sin tocar nada.

---

## Mapeo a Notion

| Campo Notion  | Origen del dato                          |
|---------------|------------------------------------------|
| Name          | Nombre de la marca (`fullName`)          |
| Instagram     | `@handle`                                |
| Seguidores    | `followersCount`                         |
| Estado        | "Nuevo" / "Pendiente de Enriquecer"      |
| Email         | `mailFound`                              |
| País          | inferido de la bio/ciudad                |
| Categoría IG  | `category`                               |
| Mensaje DM    | plantilla fija de Coshowroom             |
| Origen        | cuenta de referencia (nombre limpio)     |
