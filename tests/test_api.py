import json
import time
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from conftest import admin
from muevete_api.app import create_app
from muevete_api.settings import Settings

HERE = {"lat": -0.2, "lng": -78.49}


def me() -> dict[str, str]:
    return {"X-Install-Id": str(uuid4())}


def bus(client: TestClient) -> str:
    lines = client.get("/v1/network").json()["lines"]
    return str(next(line["id"] for line in lines if line["mode"] == "bus_urbano"))


def test_network_is_cached_until_it_changes(client: TestClient, database: str) -> None:
    with admin(database) as conn:
        lines = {id for (id,) in conn.execute("select id from network.line where active")}
    first = client.get("/v1/network")
    assert lines
    assert {line["id"] for line in first.json()["lines"]} == lines
    assert first.headers["content-encoding"] == "gzip"
    again = client.get("/v1/network", headers={"If-None-Match": first.headers["etag"]})
    assert (again.status_code, again.content) == (304, b"")


def test_a_report_is_seen_nearby_without_its_author(client: TestClient) -> None:
    made = client.post("/v1/reports", json={"kind": "demora", **HERE}, headers=me())
    assert made.status_code == 201
    [seen] = client.get("/v1/reports", params=HERE).json()
    assert seen["id"] == made.json()["id"]
    assert "contributor" not in seen


def test_nothing_is_confirmed_before_it_is_saved(client: TestClient, database: str) -> None:
    with admin(database) as conn:  # the insert works and the commit fails
        conn.execute(
            """create function live.refuse() returns trigger language plpgsql
               as $$ begin raise exception 'not saved'; end $$;
               create constraint trigger refuse after insert on live.report
               deferrable initially deferred for each row execute function live.refuse()"""
        )
        try:
            answer = client.post("/v1/reports", json={"kind": "demora", **HERE}, headers=me())
        finally:
            conn.execute("drop function live.refuse() cascade")
    assert answer.status_code == 503


def test_two_people_who_wait_too_long_stop_a_line(client: TestClient, database: str) -> None:
    line = bus(client)
    with admin(database) as conn:  # whatever the hour the tests run at
        conn.execute(
            """update network.line set schedule =
               '{"weekday": {"start": "00:00", "end": "23:59"}}'::jsonb
               || '{"saturday": {"start": "00:00", "end": "23:59"}}'
               || '{"sunday": {"start": "00:00", "end": "23:59"}}' where id = %s""",
            [line],
        )

    def status() -> str:
        return str(client.get("/v1/lines/status", params={"id": line}).json()[0]["status"])

    waiting = {"kind": "no_pasa", "line_id": line, "waited_min": 70, **HERE}
    assert client.post("/v1/reports", json=waiting, headers=me()).status_code == 201
    assert status() == "sin_noticias"
    assert client.post("/v1/reports", json=waiting, headers=me()).status_code == 201
    assert status() == "posible_corte"
    seen = {"kind": "paso_bus", "line_id": line, **HERE}
    assert client.post("/v1/reports", json=seen, headers=me()).status_code == 201
    assert status() == "pasando"


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"kind": "demora", "lat": 40.4, "lng": -3.7}, 422),
        ({"kind": "demora", "lat": 0.5, "lng": -77.9}, 422),
        ({"kind": "no_pasa", **HERE}, 422),
        ({"kind": "inventado", **HERE}, 422),
        ({"kind": "demora", "line_id": "no_existe", **HERE}, 404),
        ({"kind": "demora", "telefono": "099", **HERE}, 422),
    ],
)
def test_bad_reports_are_refused(client: TestClient, body: dict[str, object], code: int) -> None:
    assert client.post("/v1/reports", json=body, headers=me()).status_code == code


def test_writing_needs_an_install_id_and_has_a_limit(settings: Settings) -> None:
    body = {"kind": "demora", **HERE}
    with TestClient(create_app(settings.model_copy(update={"writes_per_hour": 2}))) as c:
        assert c.post("/v1/reports", json=body).status_code == 422
        codes = [c.post("/v1/reports", json=body, headers=me()).status_code for _ in range(3)]
    assert codes == [201, 201, 429]


def test_rides_are_published_only_in_company(client: TestClient) -> None:
    ride = {"line_id": bus(client), "bucket": "lab.pico-am", "planned_s": 600, "observed_s": 720}
    phone = me()
    for _ in range(6):  # the same phone counts once
        assert client.post("/v1/rides", json=ride, headers=phone).status_code == 204
    assert client.get("/v1/times").json() == []
    for _ in range(4):
        client.post("/v1/rides", json=ride, headers=me())
    [learned] = client.get("/v1/times").json()
    assert (learned["rides"], learned["ride_factor"]) == (5, 1.2)
    absurd = ride | {"observed_s": 6000}
    assert client.post("/v1/rides", json=absurd, headers=me()).status_code == 422


def test_alerts_carry_their_source(client: TestClient, database: str) -> None:
    with admin(database) as conn:
        conn.execute(
            """insert into live.alert (title, body, during, source_url) values
               ('Aviso vigente', '', tstzrange(now(), null), 'https://example.com/a'),
               ('Aviso viejo', '', '[2020-01-01,2020-01-02)', 'https://example.com/b')"""
        )
    [alert] = client.get("/v1/alerts").json()
    assert (alert["title"], alert["ends_at"]) == ("Aviso vigente", None)


def test_the_phone_is_never_stored(client: TestClient, database: str) -> None:
    phone = me()
    client.post("/v1/reports", json={"kind": "demora", **HERE}, headers=phone)
    with admin(database) as conn:
        row = conn.execute("select to_jsonb(r)::text from live.report r").fetchone()
    assert row is not None
    assert phone["X-Install-Id"].replace("-", "") not in row[0].replace("-", "")


def test_ready_and_live(client: TestClient) -> None:
    assert client.get("/health/live").json() == {"status": "ok"}
    assert client.get("/health/ready").json()["network"]


def test_the_contract_is_up_to_date(client: TestClient) -> None:
    saved = json.loads(Path("openapi.json").read_text(encoding="utf-8"))
    assert client.get("/openapi.json").json() == saved, "run scripts/contract"


def test_it_runs_with_the_least_privilege(settings: Settings) -> None:
    url = settings.database_url.get_secret_value()
    with psycopg.connect(url) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("select contributor from live.report")


def test_old_reports_are_deleted(settings: Settings, database: str) -> None:
    with admin(database) as conn:
        conn.execute(
            """insert into live.report (kind, position, reported_at, expires_at, contributor)
               select 'demora', 'point(-78.49 -0.2)', now() - d, now() - d, sha256('x')
               from unnest(array['29 days', '31 days']::interval[]) d"""
        )
        with TestClient(create_app(settings)):
            for _ in range(50):
                left = conn.execute("select count(*) from live.report").fetchone()
                if left == (1,):
                    break
                time.sleep(0.1)
    assert left == (1,)
