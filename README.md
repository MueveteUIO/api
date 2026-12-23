# API de MuéveteUIO

La red de transporte de Quito, los reportes de los pasajeros y lo que la app
aprende de cada viaje. FastAPI sobre la base del repositorio `database`.

| Ruta | Para qué |
| --- | --- |
| `GET /v1/network` | Líneas, paradas y tarifas con fecha. Con `ETag`: si no cambió, 304. |
| `GET /v1/lines/status?id=…` | ¿Está pasando este bus? |
| `GET` y `POST /v1/reports` | Reportes cerca de un punto. |
| `GET /v1/times` y `POST /v1/rides` | Lo que de verdad tarda cada línea. |
| `GET /v1/alerts` | Avisos, siempre con su fuente. |

## Empezar

Con la base arriba (`scripts/db up` en `database`):

```bash
cp .env.example .env     # y completa MUEVETE_CONTRIBUTOR_SECRET
uv run uvicorn --factory muevete_api.app:create_app --reload
uv run pytest            # contra una copia de la base, con el rol de producción
scripts/contract         # si cambiaste una ruta: actualiza openapi.json
```

## Reglas

- **El contrato es `openapi.json`.** El CI rechaza un cambio que rompa a los
  clientes; lo incompatible va en `/v2`.
- **Las reglas de los datos viven en la base**, no aquí.
- **Nadie se identifica.** La app manda un id aleatorio; la API guarda un hash con
  un secreto y el día.

## Licencia

© 2026 MuéveteUIO (github.com/Squierdan). Todos los derechos reservados. Los datos de la
red derivan de OpenStreetMap (ODbL 1.0).
