from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from app import accounts
from app.config import parse_limits
from app.db import connect
from app.main import app

from .make_samples import build_dilekce

DOCX = build_dilekce()


def new_client(ip: str = "203.0.113.10") -> TestClient:
    client = TestClient(app, client=(ip, 50000))
    client.get("/")  # obtains the CSRF cookie
    return client


def csrf(client: TestClient) -> str:
    return client.cookies.get("udf_csrf")


def upload(client: TestClient, data: bytes = DOCX, name: str = "Dilekçe.docx"):
    return client.post("/api/convert", files={"file": (name, data)}, headers={"X-CSRF-Token": csrf(client)})


def invite(tier: str = "sinirsiz") -> str:
    with connect() as conn:
        return accounts.create_invites(conn, tier)[0]


def register(client: TestClient, username: str, code: str, password: str = "uzun-bir-parola"):
    return client.post("/kayit", data={"kullanici": username, "parola": password, "parola2": password,
                                       "davet_kodu": code, "csrf_token": csrf(client)}, follow_redirects=False)


def test_parse_limits():
    assert parse_limits("10/hour; 50/day") == [(10, 3600), (50, 86400)]
    assert parse_limits("5/15minute") == [(5, 900)]
    assert parse_limits("") == []
    with pytest.raises(ValueError):
        parse_limits("ten per hour")


def test_index_and_health():
    client = new_client()
    r = client.get("/")
    assert r.status_code == 200 and "UYAP" in r.text
    assert "Content-Security-Policy" in r.headers
    assert client.get("/healthz").text == "ok"


def test_convert_returns_udf_with_turkish_filename():
    client = new_client("203.0.113.20")
    r = upload(client)
    assert r.status_code == 200, r.text
    assert r.content[:2] == b"PK"
    assert "filename*=UTF-8''Dilek%C3%A7e.udf" in r.headers["content-disposition"]
    assert r.headers["x-ratelimit-remaining"] == "2"


def test_csrf_is_required():
    client = new_client("203.0.113.21")
    r = client.post("/api/convert", files={"file": ("a.docx", DOCX)})
    assert r.status_code == 403


def test_bad_inputs():
    client = new_client("203.0.113.22")
    assert upload(client, b"x", "a.pdf").status_code == 415
    assert upload(client, b"0" * (1024 * 1024 + 10)).status_code == 413
    r = upload(client, b"bozuk", "a.docx")
    assert r.status_code == 422 and "Word" in r.json()["error"]


def test_anonymous_rate_limit():
    client = new_client("203.0.113.30")
    for _ in range(3):
        assert upload(client).status_code == 200
    r = upload(client)
    assert r.status_code == 429
    assert int(r.headers["retry-after"]) > 0
    assert "Davet koduyla" in r.json()["error"]
    # another address is unaffected
    assert upload(new_client("203.0.113.31")).status_code == 200


def test_ipv6_clients_share_their_64_prefix():
    a = new_client("2001:db8:1:2::1")
    for _ in range(3):
        assert upload(a).status_code == 200
    b = new_client("2001:db8:1:2::ffff")
    assert upload(b).status_code == 429


def test_invite_is_single_use_and_unlimited_tier_lifts_limit():
    code = invite("sinirsiz")
    client = new_client("203.0.113.40")
    r = register(client, "Avukat.Ali", code)
    assert r.status_code == 303
    for _ in range(6):
        assert upload(client).status_code == 200  # beyond the anonymous limit of 3
    r = client.get("/hesap")
    assert "Sınırsız" in r.text and "6 dönüştürme" in r.text

    other = new_client("203.0.113.41")
    r = register(other, "baskasi", code)
    assert r.status_code == 400 and "kullanılmış" in r.text


def test_standard_tier_has_its_own_limit():
    client = new_client("203.0.113.50")
    assert register(client, "standart1", invite("standart")).status_code == 303
    for _ in range(4):
        assert upload(client).status_code == 200
    assert upload(client).status_code == 429


def test_registration_validation():
    client = new_client("203.0.113.60")
    assert "Davet kodu zorunludur" in register(client, "kisi", "").text
    assert "geçersiz" in register(client, "kisi", "AAAAA-BBBBB-CCCCC-DDDDD").text
    assert "en az 10" in register(client, "kisi", invite(), password="kisa").text
    assert "Kullanıcı adı" in register(client, "a!", invite()).text
    code = invite()
    assert register(client, "ayni", code).status_code == 303
    client2 = new_client("203.0.113.61")
    assert "alınmış" in register(client2, "AYNI", invite()).text


def test_login_logout_and_bruteforce_protection():
    code = invite()
    c = new_client("203.0.113.70")
    assert register(c, "girisci", code).status_code == 303
    c.post("/cikis", data={"csrf_token": csrf(c)})
    assert "girisci" not in c.get("/").text

    r = c.post("/giris", data={"kullanici": "girisci", "parola": "yanlis-parola", "csrf_token": csrf(c)})
    assert r.status_code == 401
    r = c.post("/giris", data={"kullanici": "GIRISCI", "parola": "uzun-bir-parola", "csrf_token": csrf(c)},
               follow_redirects=False)
    assert r.status_code == 303 and "udf_session" in r.headers.get("set-cookie", "")

    attacker = new_client("203.0.113.71")
    statuses = [attacker.post("/giris", data={"kullanici": "girisci", "parola": f"x{i}", "csrf_token": csrf(attacker)}).status_code
                for i in range(6)]
    assert statuses[-1] == 429


def test_disabled_user_loses_session():
    c = new_client("203.0.113.80")
    assert register(c, "kapanacak", invite()).status_code == 303
    assert "kapanacak" in c.get("/").text
    with connect() as conn:
        accounts.set_active(conn, "kapanacak", False)
    assert "kapanacak" not in c.get("/").text


def test_change_password():
    c = new_client("203.0.113.90")
    assert register(c, "parolaci", invite()).status_code == 303
    r = c.post("/hesap/parola", data={"mevcut": "uzun-bir-parola", "parola": "yeni-uzun-parola", "parola2": "yeni-uzun-parola",
                                      "csrf_token": csrf(c)}, follow_redirects=False)
    assert r.status_code == 303
    with connect() as conn:
        assert accounts.authenticate(conn, "parolaci", "yeni-uzun-parola") is not None


def test_cli_invite_flow(capsys):
    from app import cli

    assert cli.main(["davet", "olustur", "--tur", "standart", "--adet", "2", "--not", "deneme"]) == 0
    out = capsys.readouterr().out
    codes = re.findall(r"^[A-Z2-9]{5}(?:-[A-Z2-9]{5}){3}$", out, re.M)
    assert len(codes) == 2
    assert cli.main(["davet", "listele"]) == 0
    assert "deneme" in capsys.readouterr().out
    assert cli.main(["davet", "olustur", "--tur", "yok"]) == 2


def test_oversized_body_is_rejected_before_parsing():
    client = new_client("203.0.113.100")
    big = b"0" * (3 * 1024 * 1024)
    r = client.post("/api/convert", files={"file": ("a.docx", big)}, headers={"X-CSRF-Token": csrf(client)})
    assert r.status_code == 413 and "MB" in r.json()["error"]
    r = client.post("/giris", data={"kullanici": "x" * 100_000, "parola": "y", "csrf_token": csrf(client)})
    assert r.status_code == 413


def test_cli_backup(tmp_path):
    from app import cli

    target = tmp_path / "yedek.sqlite3"
    assert cli.main(["yedek", str(target)]) == 0
    import sqlite3

    assert sqlite3.connect(target).execute("SELECT COUNT(*) FROM users").fetchone()[0] >= 0
    assert cli.main(["yedek", str(target)]) == 1
