"""Yönetim komutları.

Örnekler (Docker içinde):
    docker compose exec app python -m app.cli davet olustur --tur sinirsiz --adet 3 --not "Büro ekibi"
    docker compose exec app python -m app.cli davet listele --hepsi
    docker compose exec app python -m app.cli davet iptal 4
    docker compose exec app python -m app.cli kullanici listele
    docker compose exec app python -m app.cli kullanici tur ahmet sinirsiz
    docker compose exec app python -m app.cli kullanici devre-disi ahmet
    docker compose exec app python -m app.cli kullanici parola ahmet
    docker compose exec app python -m app.cli turler
    docker compose exec app python -m app.cli yedek /data/yedek.sqlite3
"""
from __future__ import annotations

import argparse
import getpass
import sys
import time
from typing import List, Optional

from . import accounts
from .config import format_limits, get_settings
from .db import connect


def _date(ts: Optional[int]) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else "-"


def _table(rows: List[List[str]], header: List[str]) -> None:
    widths = [max(len(str(x)) for x in col) for col in zip(header, *rows)] if rows else [len(h) for h in header]
    line = "  ".join(h.ljust(w) for h, w in zip(header, widths))
    print(line)
    print("-" * len(line))
    for r in rows:
        print("  ".join(str(c).ljust(w) for c, w in zip(r, widths)))


def cmd_invite_create(args) -> int:
    with connect() as conn:
        codes = accounts.create_invites(conn, args.tur, args.adet, args.gun, args.not_)
    tier = get_settings().tiers[args.tur]
    print(f"{len(codes)} adet davet kodu oluşturuldu (izin türü: {tier.label} — {format_limits(tier.limits)}).")
    print("Kodlar yalnızca şimdi gösterilir; veritabanında özetleri (hash) tutulur.\n")
    for code in codes:
        print(code)
    return 0


def cmd_invite_list(args) -> int:
    with connect() as conn:
        invites = accounts.list_invites(conn, include_closed=args.hepsi)
    _table(
        [[i.id, i.hint + "-…", i.tier, i.status, _date(i.created_at), _date(i.expires_at), i.used_by or "-", i.note or ""]
         for i in invites],
        ["id", "kod", "tür", "durum", "oluşturma", "son geçerlilik", "kullanan", "not"],
    )
    return 0


def cmd_invite_revoke(args) -> int:
    with connect() as conn:
        ok = accounts.revoke_invite(conn, args.id)
    print("İptal edildi." if ok else "Kod bulunamadı ya da zaten kullanılmış/iptal edilmiş.")
    return 0 if ok else 1


def cmd_user_list(args) -> int:
    settings = get_settings()
    with connect() as conn:
        rows = accounts.list_users(conn)
    _table(
        [[r["id"], r["username"], r["tier"] + ("" if r["tier"] in settings.tiers else " (tanımsız!)"),
          "aktif" if r["is_active"] else "devre dışı", _date(r["created_at"]), _date(r["last_login_at"]), r["conversions"]]
         for r in rows],
        ["id", "kullanıcı", "tür", "durum", "kayıt", "son giriş", "dönüşüm"],
    )
    return 0


def cmd_user_tier(args) -> int:
    with connect() as conn:
        ok = accounts.set_tier(conn, args.kullanici, args.tur)
    print("Güncellendi." if ok else "Kullanıcı bulunamadı.")
    return 0 if ok else 1


def cmd_user_active(args, active: bool) -> int:
    with connect() as conn:
        ok = accounts.set_active(conn, args.kullanici, active)
    print(("Etkinleştirildi." if active else "Devre dışı bırakıldı; açık oturumları kapatıldı.") if ok else "Kullanıcı bulunamadı.")
    return 0 if ok else 1


def cmd_user_password(args) -> int:
    with connect() as conn:
        user = accounts.find_user(conn, args.kullanici)
        if user is None:
            print("Kullanıcı bulunamadı.")
            return 1
        p1 = getpass.getpass("Yeni parola: ")
        p2 = getpass.getpass("Yeni parola (tekrar): ")
        try:
            accounts.validate_new_password(p1, p2)
        except accounts.AccountError as exc:
            print(exc)
            return 1
        accounts.change_password(conn, user.id, p1)
    print("Parola değiştirildi; kullanıcının tüm oturumları kapatıldı.")
    return 0


def cmd_tiers(args) -> int:
    settings = get_settings()
    rows = [[t.name, t.label, format_limits(t.limits), "evet" if t.name == settings.default_tier else ""]
            for t in settings.tiers.values()]
    rows.append(["(anonim)", "Giriş yapmamış", format_limits(settings.anon_limits), ""])
    _table(rows, ["ad", "etiket", "limit", "varsayılan"])
    return 0


def cmd_backup(args) -> int:
    import os
    import sqlite3

    target = os.path.abspath(args.hedef)
    if os.path.exists(target):
        print(f"{target} zaten var; başka bir dosya adı verin.")
        return 1
    with connect() as conn:
        dest = sqlite3.connect(target)
        try:
            conn.backup(dest)  # consistent online copy, safe while the app is running
        finally:
            dest.close()
    print(f"Yedek alındı: {target}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m app.cli", description="UDF Dönüştürücü yönetim komutları")
    sub = p.add_subparsers(dest="komut", required=True)

    davet = sub.add_parser("davet", help="davet kodları").add_subparsers(dest="alt", required=True)
    c = davet.add_parser("olustur", help="tek kullanımlık davet kodu oluştur")
    c.add_argument("--tur", default=None, help="hesabın izin türü (bkz. `turler`)")
    c.add_argument("--adet", type=int, default=1)
    c.add_argument("--gun", type=float, default=None, help="kaç gün geçerli (varsayılan: süresiz)")
    c.add_argument("--not", dest="not_", default=None, help="kendi notunuz (kime verildi vb.)")
    c.set_defaults(func=cmd_invite_create)
    c = davet.add_parser("listele", help="davet kodlarını listele")
    c.add_argument("--hepsi", action="store_true", help="kullanılmış/iptal edilmişleri de göster")
    c.set_defaults(func=cmd_invite_list)
    c = davet.add_parser("iptal", help="kullanılmamış bir kodu iptal et")
    c.add_argument("id", type=int)
    c.set_defaults(func=cmd_invite_revoke)

    kul = sub.add_parser("kullanici", help="kullanıcılar").add_subparsers(dest="alt", required=True)
    kul.add_parser("listele").set_defaults(func=cmd_user_list)
    c = kul.add_parser("tur", help="kullanıcının izin türünü değiştir")
    c.add_argument("kullanici")
    c.add_argument("tur")
    c.set_defaults(func=cmd_user_tier)
    c = kul.add_parser("devre-disi", help="hesabı kapat")
    c.add_argument("kullanici")
    c.set_defaults(func=lambda a: cmd_user_active(a, False))
    c = kul.add_parser("etkinlestir", help="hesabı yeniden aç")
    c.add_argument("kullanici")
    c.set_defaults(func=lambda a: cmd_user_active(a, True))
    c = kul.add_parser("parola", help="kullanıcının parolasını sıfırla")
    c.add_argument("kullanici")
    c.set_defaults(func=cmd_user_password)

    sub.add_parser("turler", help="tanımlı izin türleri ve limitleri").set_defaults(func=cmd_tiers)
    c = sub.add_parser("yedek", help="veritabanının tutarlı bir kopyasını al (uygulama çalışırken de güvenli)")
    c.add_argument("hedef", help="yedek dosyasının yolu, ör. /data/yedek-2026-10-23.sqlite3")
    c.set_defaults(func=cmd_backup)
    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if getattr(args, "func", None) is cmd_invite_create and args.tur is None:
        args.tur = get_settings().default_tier
    try:
        return args.func(args)
    except accounts.AccountError as exc:
        print(f"Hata: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
