"""Web application: upload Word documents, download UYAP .udf files."""
from __future__ import annotations

import asyncio
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import time
import unicodedata
from contextlib import asynccontextmanager
from typing import Optional
from urllib.parse import quote

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool

from . import accounts, ratelimit
from .config import format_limits, get_settings
from .converter import SUPPORTED_EXTENSIONS, ConversionError, convert_word
from .db import connect

log = logging.getLogger("udfgen")
if not log.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    log.addHandler(_handler)
    log.setLevel(os.environ.get("LOG_LEVEL", "INFO").upper())
    log.propagate = False

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SESSION_COOKIE = "udf_session"
CSRF_COOKIE = "udf_csrf"
FORM_BODY_LIMIT = 64 * 1024
MULTIPART_OVERHEAD = 256 * 1024


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()  # fail fast on bad configuration
    with connect():
        pass
    log.info("udfgen started; tiers=%s", ", ".join(settings.tiers))
    yield


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=os.path.join(BASE_DIR, "static")), name="static")
templates = Jinja2Templates(directory=os.path.join(BASE_DIR, "templates"))
templates.env.globals["format_limits"] = format_limits

_semaphore: Optional[asyncio.Semaphore] = None


def _conversion_slots() -> asyncio.Semaphore:
    global _semaphore
    if _semaphore is None:
        _semaphore = asyncio.Semaphore(get_settings().max_concurrent_conversions)
    return _semaphore


# ----------------------------------------------------------------------------- middleware
@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
        "connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
    )
    if get_settings().cookie_secure:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    if request.cookies.get(CSRF_COOKIE) is None and "csrf_token" in request.scope.get("state", {}):
        _set_cookie(response, CSRF_COOKIE, request.state.csrf_token, max_age=None, httponly=True)
    return response


def _set_cookie(response: Response, name: str, value: str, max_age: Optional[int], httponly: bool = True) -> None:
    response.set_cookie(name, value, max_age=max_age, httponly=httponly, secure=get_settings().cookie_secure,
                        samesite="lax", path="/")


# ----------------------------------------------------------------------------- helpers
def client_ip(request: Request) -> str:
    """Client address (uvicorn applies X-Forwarded-For only from FORWARDED_ALLOW_IPS)."""
    host = request.client.host if request.client else "0.0.0.0"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host
    if ip.version == 6:
        if ip.ipv4_mapped:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))  # one IPv6 user usually owns a /64
    return str(ip)


def csrf_token(request: Request) -> str:
    token = request.cookies.get(CSRF_COOKIE)
    if not token:
        token = getattr(request.state, "csrf_token", None) or secrets.token_urlsafe(24)
        request.state.csrf_token = token
    return token


def csrf_ok(request: Request, submitted: Optional[str]) -> bool:
    cookie = request.cookies.get(CSRF_COOKIE)
    return bool(cookie and submitted and hmac.compare_digest(cookie, submitted))


def current_user(request: Request) -> Optional[accounts.User]:
    if hasattr(request.state, "user"):
        return request.state.user
    token = request.cookies.get(SESSION_COOKIE)
    user = None
    if token:
        with connect() as conn:
            user = accounts.session_user(conn, token)
    request.state.user = user
    return user


def limits_for(user: Optional[accounts.User]):
    settings = get_settings()
    if user is None:
        return settings.anon_limits
    tier = settings.tiers.get(user.tier) or settings.tiers[settings.default_tier]
    return tier.limits


def rate_key(request: Request, user: Optional[accounts.User]) -> str:
    return f"conv:user:{user.id}" if user else f"conv:ip:{client_ip(request)}"


def render(request: Request, template: str, status_code: int = 200, **context) -> HTMLResponse:
    settings = get_settings()
    user = current_user(request)
    context.update(
        request=request,
        user=user,
        csrf=csrf_token(request),
        site_name=settings.site_name,
        tier=(settings.tiers.get(user.tier) if user else None),
    )
    return templates.TemplateResponse(request, template, context, status_code=status_code)


def _ascii_filename(name: str) -> str:
    table = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
    name = unicodedata.normalize("NFKD", name.translate(table)).encode("ascii", "ignore").decode()
    name = re.sub(r"[^A-Za-z0-9._ -]+", "_", name).strip() or "belge"
    return name


def udf_filename(original: str) -> str:
    base = os.path.basename(original or "belge").rsplit(".", 1)[0].strip() or "belge"
    base = re.sub(r"[\x00-\x1f\\/:*?\"<>|]+", "_", base)[:150]
    return base + ".udf"


def _error(message: str, status: int, headers: Optional[dict] = None) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status, headers=headers)


def _quota_headers(decision: ratelimit.Decision) -> dict:
    headers = {}
    if decision.remaining is not None:
        headers["X-RateLimit-Remaining"] = str(max(0, decision.remaining))
        headers["X-RateLimit-Limit"] = str(decision.limit)
    return headers


def _wait_text(seconds: int) -> str:
    if seconds < 90:
        return f"{seconds} saniye"
    if seconds < 5400:
        return f"{round(seconds / 60)} dakika"
    return f"{round(seconds / 3600)} saat"


# ----------------------------------------------------------------------------- pages
@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    user = current_user(request)
    limits = limits_for(user)
    with connect() as conn:
        quota = ratelimit.peek(conn, rate_key(request, user), limits)
    return render(
        request,
        "index.html",
        limits=limits,
        quota=quota,
        max_mb=get_settings().max_upload_bytes // (1024 * 1024),
        accept=",".join(sorted(SUPPORTED_EXTENSIONS)),
    )


@app.get("/healthz", response_class=PlainTextResponse)
def healthz():
    with connect() as conn:
        conn.execute("SELECT 1")
    return "ok"


@app.get("/giris", response_class=HTMLResponse)
def login_page(request: Request, sonra: str = "/"):
    if current_user(request):
        return RedirectResponse("/", status_code=303)
    return render(request, "login.html", next=_safe_next(sonra))


def _safe_next(target: Optional[str]) -> str:
    if target and target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return "/"


@app.post("/giris", response_class=HTMLResponse)
def login(request: Request, kullanici: str = Form(""), parola: str = Form(""), csrf_token_: str = Form("", alias="csrf_token"),
          sonra: str = Form("/")):
    if not csrf_ok(request, csrf_token_):
        return render(request, "login.html", 400, error="Oturum süresi doldu, lütfen tekrar deneyin.", next=_safe_next(sonra))
    settings = get_settings()
    with connect() as conn:
        for key in (f"login:ip:{client_ip(request)}", f"login:user:{accounts.normalize_username(kullanici)}"):
            decision = ratelimit.hit(conn, key, settings.login_limits)
            if not decision.allowed:
                return render(request, "login.html", 429, next=_safe_next(sonra), username=kullanici,
                              error=f"Çok fazla deneme. {_wait_text(decision.retry_after)} sonra tekrar deneyin.")
        user = accounts.authenticate(conn, kullanici, parola)
        if user is None:
            return render(request, "login.html", 401, error="Kullanıcı adı ya da parola hatalı.",
                          next=_safe_next(sonra), username=kullanici)
        token = accounts.create_session(conn, user.id)
    response = RedirectResponse(_safe_next(sonra), status_code=303)
    _set_cookie(response, SESSION_COOKIE, token, max_age=settings.session_days * 86400)
    return response


@app.get("/kayit", response_class=HTMLResponse)
def register_page(request: Request, kod: str = ""):
    if current_user(request):
        return RedirectResponse("/", status_code=303)
    return render(request, "register.html", code=kod[:64])


@app.post("/kayit", response_class=HTMLResponse)
def register(request: Request, kullanici: str = Form(""), parola: str = Form(""), parola2: str = Form(""),
             davet_kodu: str = Form(""), csrf_token_: str = Form("", alias="csrf_token")):
    ctx = {"username": kullanici, "code": davet_kodu[:64]}
    if not csrf_ok(request, csrf_token_):
        return render(request, "register.html", 400, error="Oturum süresi doldu, lütfen tekrar deneyin.", **ctx)
    settings = get_settings()
    with connect() as conn:
        decision = ratelimit.hit(conn, f"register:ip:{client_ip(request)}", settings.register_limits)
        if not decision.allowed:
            return render(request, "register.html", 429,
                          error=f"Çok fazla deneme. {_wait_text(decision.retry_after)} sonra tekrar deneyin.", **ctx)
        try:
            user = accounts.register(conn, kullanici, parola, parola2, davet_kodu)
        except accounts.AccountError as exc:
            return render(request, "register.html", 400, error=str(exc), **ctx)
        token = accounts.create_session(conn, user.id)
    response = RedirectResponse("/?hosgeldin=1", status_code=303)
    _set_cookie(response, SESSION_COOKIE, token, max_age=settings.session_days * 86400)
    return response


@app.post("/cikis")
def logout(request: Request, csrf_token_: str = Form("", alias="csrf_token")):
    if csrf_ok(request, csrf_token_):
        with connect() as conn:
            accounts.delete_session(conn, request.cookies.get(SESSION_COOKIE))
    response = RedirectResponse("/", status_code=303)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


@app.get("/hesap", response_class=HTMLResponse)
def account_page(request: Request, ok: str = ""):
    user = current_user(request)
    if user is None:
        return RedirectResponse("/giris?sonra=/hesap", status_code=303)
    return _account(request, user, message="Parolanız değiştirildi." if ok else None)


def _account(request: Request, user: accounts.User, status: int = 200, **extra) -> HTMLResponse:
    day_ago = int(time.time()) - 86400
    with connect() as conn:
        today = conn.execute("SELECT COUNT(*) FROM conversions WHERE user_id=? AND ok=1 AND ts>=?",
                             (user.id, day_ago)).fetchone()[0]
        total = conn.execute("SELECT COUNT(*) FROM conversions WHERE user_id=? AND ok=1", (user.id,)).fetchone()[0]
        quota = ratelimit.peek(conn, rate_key(request, user), limits_for(user))
    return render(request, "account.html", status, limits=limits_for(user), today=today, total=total, quota=quota, **extra)


@app.post("/hesap/parola", response_class=HTMLResponse)
def change_password(request: Request, mevcut: str = Form(""), parola: str = Form(""), parola2: str = Form(""),
                    csrf_token_: str = Form("", alias="csrf_token")):
    user = current_user(request)
    if user is None:
        return RedirectResponse("/giris?sonra=/hesap", status_code=303)
    if not csrf_ok(request, csrf_token_):
        return _account(request, user, 400, error="Oturum süresi doldu, lütfen tekrar deneyin.")
    with connect() as conn:
        decision = ratelimit.hit(conn, f"login:user:{user.username}", get_settings().login_limits)
        if not decision.allowed:
            return _account(request, user, 429, error="Çok fazla deneme, lütfen daha sonra tekrar deneyin.")
        if accounts.authenticate(conn, user.username, mevcut) is None:
            return _account(request, user, 400, error="Mevcut parola hatalı.")
        try:
            accounts.validate_new_password(parola, parola2)
        except accounts.AccountError as exc:
            return _account(request, user, 400, error=str(exc))
        accounts.change_password(conn, user.id, parola, keep_token_hash=accounts.token_hash(request.cookies[SESSION_COOKIE]))
    return RedirectResponse("/hesap?ok=1", status_code=303)


# ----------------------------------------------------------------------------- API
async def _read_limited(upload: UploadFile, limit: int) -> Optional[bytes]:
    chunks = []
    size = 0
    while True:
        chunk = await upload.read(1024 * 1024)
        if not chunk:
            break
        size += len(chunk)
        if size > limit:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


@app.post("/api/convert")
async def api_convert(request: Request, file: UploadFile = File(...)):
    if not csrf_ok(request, request.headers.get("X-CSRF-Token")):
        return _error("Sayfanın süresi doldu; lütfen sayfayı yenileyin.", 403)
    settings = get_settings()
    filename = file.filename or "belge.docx"
    if os.path.splitext(filename)[1].lower() not in SUPPORTED_EXTENSIONS:
        return _error("Yalnızca Word belgeleri (.docx, .doc) dönüştürülebilir.", 415)

    user = await run_in_threadpool(current_user, request)
    limits = limits_for(user)

    def _hit():
        with connect() as conn:
            return ratelimit.hit(conn, rate_key(request, user), limits)

    decision = await run_in_threadpool(_hit)
    if not decision.allowed:
        hint = "" if user else " Davet koduyla hesap açarak limiti kaldırabilirsiniz."
        return _error(
            f"Dönüştürme limitine ulaştınız ({format_limits(limits)}). {_wait_text(decision.retry_after)} sonra tekrar deneyin.{hint}",
            429,
            {"Retry-After": str(decision.retry_after), **_quota_headers(decision)},
        )

    data = await _read_limited(file, settings.max_upload_bytes)
    if data is None:
        return _error(f"Dosya çok büyük (en fazla {settings.max_upload_bytes // (1024 * 1024)} MB).", 413)
    if not data:
        return _error("Dosya boş.", 400)

    started = time.monotonic()
    ok = False
    out_size = None
    try:
        async with _conversion_slots():
            result = await run_in_threadpool(convert_word, data, filename)
        ok = True
        out_size = len(result.data)
    except ConversionError as exc:
        return _error(str(exc), 422, _quota_headers(decision))
    except Exception:
        log.exception("conversion failed")
        return _error("Belge dönüştürülürken beklenmeyen bir hata oluştu. Belge bozuk ya da desteklenmeyen öğeler içeriyor olabilir.",
                      500, _quota_headers(decision))
    finally:
        millis = int((time.monotonic() - started) * 1000)

        def _log():
            with connect() as conn:
                conn.execute("INSERT INTO conversions (ts, user_id, ok, bytes_in, bytes_out, millis) VALUES (?,?,?,?,?,?)",
                             (int(time.time()), user.id if user else None, int(ok), len(data), out_size, millis))

        await run_in_threadpool(_log)

    name = udf_filename(filename)
    headers = {
        "Content-Disposition": f"attachment; filename=\"{_ascii_filename(name)}\"; filename*=UTF-8''{quote(name)}",
        "X-Conversion-Warnings": quote(json.dumps(result.warnings, ensure_ascii=False)),
        "Cache-Control": "no-store",
        **_quota_headers(decision),
    }
    return Response(result.data, media_type="application/octet-stream", headers=headers)


# ----------------------------------------------------------------------------- request size guard
class _BodyTooLarge(Exception):
    pass


class BodyLimitMiddleware:
    """Rejects oversized request bodies before they are parsed or spooled to disk.

    Starlette buffers multipart uploads into temporary files before the endpoint
    runs, so the upload limit has to be enforced at the ASGI layer.
    """

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD", "OPTIONS"):
            return await self.inner(scope, receive, send)
        if scope["path"] == "/api/convert":
            limit = get_settings().max_upload_bytes + MULTIPART_OVERHEAD
        else:
            limit = FORM_BODY_LIMIT
        for name, value in scope.get("headers", []):
            if name == b"content-length":
                try:
                    if int(value) > limit:
                        return await self._reject(send)
                except ValueError:
                    return await self._reject(send, 400)
        received = 0
        started = False

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise _BodyTooLarge()
            return message

        async def tracking_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.inner(scope, limited_receive, tracking_send)
        except _BodyTooLarge:
            if not started:
                await self._reject(send)

    @staticmethod
    async def _reject(send, status: int = 413):
        mb = get_settings().max_upload_bytes // (1024 * 1024)
        message = f"Dosya çok büyük (en fazla {mb} MB)." if status == 413 else "Geçersiz istek."
        body = json.dumps({"error": message}, ensure_ascii=False).encode()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                                (b"connection", b"close")]})
        await send({"type": "http.response.body", "body": body})


fastapi_app = app
app = BodyLimitMiddleware(fastapi_app)
