"""The whole API. Rules about the data live in the database, where every client
and every import meets them; this layer validates, hides who is asking and caches.
"""

import gzip
import hashlib
import hmac
import json
import logging
import threading
import time
from collections import defaultdict, deque
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any
from uuid import UUID

import psycopg
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from psycopg.rows import DictRow, dict_row
from psycopg_pool import ConnectionPool

from . import schemas as s
from .settings import Settings

QUITO = timezone(timedelta(hours=-5))
Db = psycopg.Connection[DictRow]
log = logging.getLogger("muevete")


def limit_statements(conn: Db) -> None:
    conn.execute("set statement_timeout = '5s'")
    conn.commit()


class WriteLimit:
    """Writes per address in the last hour, in memory: one process, one count."""

    def __init__(self, per_hour: int) -> None:
        self._max = per_hour
        self._seen: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, address: str) -> bool:
        now = time.monotonic()
        with self._lock:
            if len(self._seen) > 50_000:
                self._seen.clear()  # a flood of addresses must not eat the memory
            hits = self._seen[address]
            while hits and hits[0] < now - 3600:
                hits.popleft()
            if len(hits) >= self._max:
                return False
            hits.append(now)
            return True


def create_app(settings: Settings | None = None) -> FastAPI:
    config = settings or Settings()  # from the environment
    pool: ConnectionPool[Db] = ConnectionPool(
        config.database_url.get_secret_value(),
        min_size=1,
        max_size=config.pool_size,
        kwargs={"row_factory": dict_row},
        configure=limit_statements,
        open=False,
        check=ConnectionPool.check_connection,
    )
    limit = WriteLimit(config.writes_per_hour)
    # Last network served: (etag, gzipped body). It changes a few times a year.
    network_cache: dict[str, bytes] = {}

    stopping = threading.Event()

    def forget_daily() -> None:
        """The privacy page promises that old reports and rides are deleted."""
        while True:
            try:
                with pool.connection() as conn:
                    conn.execute("select live.purge()")
            except psycopg.Error:
                log.exception("Old reports and rides were not deleted")
            if stopping.wait(86_400):
                return

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        pool.open()
        threading.Thread(target=forget_daily, daemon=True).start()
        yield
        stopping.set()
        pool.close()

    app = FastAPI(
        title="MuéveteUIO",
        version="1",
        summary="La red de transporte de Quito, en vivo.",
        description=(
            "Datos de la red: © colaboradores de OpenStreetMap, ODbL 1.0. "
            "Los tiempos son estimaciones; ningún operador publica el GPS de sus buses."
        ),
        lifespan=lifespan,
    )
    if config.web_origins:
        app.add_middleware(CORSMiddleware, allow_origins=config.web_origins, allow_methods=["GET"])

    def db() -> Iterator[Db]:
        with pool.connection() as conn:
            yield conn

    def contributor(
        request: Request,
        x_install_id: Annotated[
            UUID, Header(description="Random id the app creates when installed.")
        ],
    ) -> bytes:
        """Who is writing, as a hash that changes every day."""
        if not limit.allow(request.client.host if request.client else ""):
            raise HTTPException(429, "Demasiados envíos. Prueba más tarde.")
        today = datetime.now(QUITO).date().isoformat()
        key = config.contributor_secret.get_secret_value().encode()
        return hmac.digest(key, f"{today}|{x_install_id}".encode(), hashlib.sha256)

    # "function": saved before the answer leaves. By default FastAPI would commit after
    # sending it, and the phone could read "201" for something that was never stored.
    Database = Annotated[Db, Depends(db, scope="function")]
    Contributor = Annotated[bytes, Depends(contributor)]

    @app.exception_handler(psycopg.Error)
    def database_said_no(_: Request, error: psycopg.Error) -> JSONResponse:
        known = {
            "MU001": (422, "Ese punto está fuera de Quito."),
            "MU002": (429, "Demasiados reportes. Prueba más tarde."),
            "23503": (404, "Esa línea o parada no existe."),
        }.get(error.sqlstate or "")
        if known is None:
            # Never the message: it can quote the data.
            known = (503, "Servicio no disponible.")
        return JSONResponse({"detail": known[1]}, known[0])

    @app.get("/health/live", tags=["salud"])
    def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready", tags=["salud"])
    def ready(conn: Database) -> dict[str, str]:
        row = conn.execute(
            "select version from network.release order by imported_at desc limit 1"
        ).fetchone()
        if row is None:
            raise HTTPException(503, "La red todavía no está cargada.")
        return {"status": "ok", "network": row["version"]}

    @app.get(
        "/v1/network",
        tags=["red"],
        summary="Líneas, paradas y tarifas",
        response_model=dict[str, Any],
        responses={304: {"description": "Not modified"}},
    )
    def network(conn: Database, if_none_match: Annotated[str | None, Header()] = None) -> Response:
        row = conn.execute(
            "select version, imported_at from network.release order by imported_at desc limit 1"
        ).fetchone()
        if row is None:
            raise HTTPException(503, "La red todavía no está cargada.")
        etag = f'W/"{row["version"]}-{int(row["imported_at"].timestamp())}"'
        headers = {"ETag": etag, "Cache-Control": "public, max-age=3600"}
        if if_none_match and etag in if_none_match:
            return Response(status_code=304, headers=headers)
        body = network_cache.get(etag)
        if body is None:
            found = conn.execute("select network.bundle() as doc").fetchone()
            assert found is not None  # noqa: S101 - a function always returns a row
            text = json.dumps(found["doc"], ensure_ascii=False, separators=(",", ":"))
            body = gzip.compress(text.encode(), mtime=0)
            network_cache.clear()
            network_cache[etag] = body
        return Response(
            body, media_type="application/json", headers=headers | {"Content-Encoding": "gzip"}
        )

    @app.get("/v1/lines/status", tags=["en vivo"], summary="¿Está pasando este bus?")
    def lines_status(
        conn: Database,
        id: Annotated[list[s.Identifier], Query(min_length=1, max_length=30)],
    ) -> list[s.LineStatus]:
        rows = conn.execute(
            "select q.id as line_id, x.* from unnest(%s::text[]) q(id), live.line_status(q.id) x",
            [id],
        )
        return [s.LineStatus(**r) for r in rows]

    @app.get("/v1/reports", tags=["en vivo"], summary="Reportes vigentes cerca de un punto")
    def reports(
        conn: Database,
        lat: s.Latitude,
        lng: s.Longitude,
        radius_m: Annotated[int, Query(ge=100, le=20000)] = 2000,
    ) -> list[s.Report]:
        rows = conn.execute("select * from live.reports_near(%s, %s, %s)", [lat, lng, radius_m])
        return [s.Report(**r) for r in rows]

    @app.post(
        "/v1/reports",
        tags=["en vivo"],
        status_code=201,
        summary="Reportar algo",
        responses={c: {"model": s.Problem} for c in (404, 429)},
    )
    def report(conn: Database, who: Contributor, body: s.ReportIn) -> s.ReportCreated:
        row = conn.execute(
            "select live.submit_report(%s, %s, %s, %s, %s, %s, %s) as id",
            [body.kind, body.lat, body.lng, who, body.line_id, body.stop_id, body.waited_min],
        ).fetchone()
        assert row is not None  # noqa: S101
        return s.ReportCreated(**row)

    @app.get("/v1/times", tags=["aprendizaje"], summary="Lo que de verdad tarda cada línea")
    def times(conn: Database, response: Response) -> list[s.LineTime]:
        response.headers["Cache-Control"] = "public, max-age=3600"
        rows = conn.execute("select * from live.line_time order by line_id, bucket")
        return [s.LineTime(**r) for r in rows]

    @app.post(
        "/v1/rides",
        tags=["aprendizaje"],
        status_code=204,
        summary="Aportar un viaje terminado",
        responses={c: {"model": s.Problem} for c in (404, 429)},
    )
    def ride(conn: Database, who: Contributor, body: s.RideIn) -> None:
        conn.execute(
            """insert into live.ride (line_id, bucket, on_day, planned_s, observed_s,
                                      planned_wait_s, waited_s, contributor)
               values (%s, %s, %s, %s, %s, %s, %s, %s) on conflict do nothing""",
            [
                body.line_id,
                body.bucket,
                datetime.now(QUITO).date(),
                body.planned_s,
                body.observed_s,
                body.planned_wait_s,
                body.waited_s,
                who,
            ],
        )

    @app.get("/v1/alerts", tags=["en vivo"], summary="Avisos con fuente, vigentes o próximos")
    def alerts(conn: Database) -> list[s.Alert]:
        rows = conn.execute(
            """select id, title, body, lower(during) as starts_at, upper(during) as ends_at,
                      line_ids, modes, source_url
               from live.alert
               where during && tstzrange(now(), now() + interval '14 days')
               order by lower(during)"""
        )
        return [s.Alert(**r) for r in rows]

    return app
