"""Private LAN HTTPS binding. No dashboard access, file serving or credential logs."""

import asyncio
import ipaddress
import logging
import secrets
import ssl
import tempfile
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from aiohttp import web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

NETWORKS = tuple(
    ipaddress.ip_network(v) for v in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)
TTL = 300


def private_ip(value):
    try:
        addr = ipaddress.IPv4Address(value)
    except ValueError:
        return False
    return isinstance(value, str) and any(addr in n for n in NETWORKS)


def _issue(directory, ip):
    # Single-use issuer: only its public certificate survives provisioning.
    now = datetime.now(UTC)
    issuer = ec.generate_private_key(ec.SECP256R1())
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name(
        [
            x509.NameAttribute(
                NameOID.COMMON_NAME,
                "Role Sign LAN " + str(ip) + " " + secrets.token_hex(4),
            )
        ]
    )

    def builder(subject, public, ca):
        return (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(name)
            .public_key(public)
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(days=366 if ca else 365))
            .add_extension(
                x509.BasicConstraints(ca=ca, path_length=0 if ca else None),
                critical=True,
            )
            .add_extension(
                x509.KeyUsage(not ca, False, False, False, False, ca, ca, False, False),
                critical=True,
            )
            .add_extension(
                x509.SubjectKeyIdentifier.from_public_key(public), critical=False
            )
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer.public_key()),
                critical=False,
            )
        )

    root = builder(name, issuer.public_key(), True).sign(issuer, hashes.SHA256())
    server_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, str(ip))])
    cert = (
        builder(server_name, key.public_key(), False)
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ip)]), critical=False
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
        .sign(issuer, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    with tempfile.TemporaryDirectory(dir=directory.parent) as stage:
        tmp = Path(stage)
        (tmp / "trust.cer").write_bytes(root.public_bytes(serialization.Encoding.DER))
        (tmp / "server.pem").write_bytes(cert.public_bytes(pem))
        secret = tmp / "server.key"
        secret.touch(mode=0o600, exist_ok=False)
        secret.write_bytes(
            key.private_bytes(
                pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
        )
        tmp.rename(directory)


def tls(folder, host):
    ip = ipaddress.IPv4Address(host)
    directory = folder / ("lan-" + host)
    if directory.is_symlink():
        raise ValueError("directory")
    if not directory.exists():
        _issue(directory, ip)
    for n in ("trust.cer", "server.key", "server.pem"):
        if (directory / n).is_symlink() or not (directory / n).is_file():
            raise ValueError("incomplete TLS files")
    ca = x509.load_der_x509_certificate((directory / "trust.cer").read_bytes())
    cert = x509.load_pem_x509_certificate((directory / "server.pem").read_bytes())
    cert.verify_directly_issued_by(ca)
    if ip not in cert.extensions.get_extension_for_class(
        x509.SubjectAlternativeName
    ).value.get_values_for_type(x509.IPAddress):
        raise ValueError("wrong address")
    if not all(
        c.not_valid_before_utc <= datetime.now(UTC) < c.not_valid_after_utc
        for c in (ca, cert)
    ):
        raise ValueError("expired")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(directory / "server.pem", directory / "server.key")
    return ctx, ca.fingerprint(hashes.SHA256()).hex().upper()


@dataclass(eq=False, repr=False)
class Pending:
    origin: str
    action: str
    login: object
    valid: object
    accept: object
    ticket: str = field(default_factory=lambda: secrets.token_hex(32))
    code: str = field(default_factory=lambda: f"{secrets.randbelow(1000000):06d}")
    deadline: float = field(default_factory=lambda: time.monotonic() + TTL)
    attempts: int = 0
    session: str = ""
    task: asyncio.Task | None = None
    expiry: asyncio.TimerHandle | None = None


HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
}


class Portal:
    def __init__(self, host, port, expire):
        self.expire = expire
        self.host = host
        self.port = port
        self.authority = f"{host}:{port}"
        self.origin = "https://" + self.authority
        self.pending = {}
        self.runner = None
        self.fingerprint = ""
        self.html = Path(__file__).with_name("bind.html").read_text(encoding="utf-8")
        self.budget = 80
        self.reset = 0
        self._gate = asyncio.Lock()
        self._closing = None
        self._closed = False

    async def prepare(self, folder):
        # Creating or verifying a certificate must never require the TCP port.
        async with self._gate:
            if not self._closed and self.host:
                _, self.fingerprint = await asyncio.to_thread(tls, folder, self.host)

    async def _listen(self, folder):
        if not self.host:
            return
        if not private_ip(self.host) or not 1024 <= self.port <= 65535:
            raise ValueError("address")
        context, self.fingerprint = await asyncio.to_thread(tls, folder, self.host)
        if not self.pending or self._closed:
            return
        app = web.Application(client_max_size=24576)
        app.router.add_get("/bind", self.page)
        app.router.add_post("/pair", self.post)
        app.router.add_post("/submit", self.post)
        # Invalid client traffic must not be copied to AstrBot logs.
        silent = logging.getLogger("astrbot_plugin_role_sign.private_lan")
        silent.disabled = True
        silent.propagate = False
        runner = web.AppRunner(
            app,
            access_log=None,
            logger=silent,
            auto_decompress=False,
            keepalive_timeout=5,
            shutdown_timeout=2,
        )
        await runner.setup()
        try:
            await web.TCPSite(runner, "0.0.0.0", self.port, ssl_context=context).start()
        except BaseException:
            await runner.cleanup()
            raise
        self.runner = runner

    async def _close_idle(self):
        # Only one bind/cleanup can run at a time. Recheck after taking the
        # lock: a new request may have arrived since the last one ended.
        async with self._gate:
            if not self.pending and self.runner is not None:
                runner, self.runner = self.runner, None
                await runner.cleanup()

    async def wait_idle(self):
        closing = self._closing
        if closing is not None:
            await asyncio.shield(closing)

    async def stop(self):
        self._closed = True
        for key, p in list(self.pending.items()):
            self.expire(key, p)
        await self.wait_idle()
        await self._close_idle()

    def remove(self, key, p):
        if self.pending.get(key) is not p:
            return
        self.pending.pop(key)
        if p.expiry:
            p.expiry.cancel()
        p.ticket = p.session = p.code = ""
        # Do not await cleanup from the HTTP handler returning 202 or 410.
        if (
            not self.pending
            and not self._closed
            and (self._closing is None or self._closing.done())
        ):
            self._closing = asyncio.create_task(self._close_idle())

    def permitted(self, request):
        remote = request.remote
        return (
            self.runner is not None
            and bool(self.pending)
            and request.secure
            and request.headers.get("Host") == self.authority
            and (private_ip(remote) or remote == "127.0.0.1")
            and not request.query_string
        )

    async def page(self, request):
        if not self.permitted(request):
            return web.Response(status=403, headers=HEADERS)
        return web.Response(text=self.html, content_type="text/html", headers=HEADERS)

    async def post(self, request):
        def reply(status, **data):
            return web.json_response(data, status=status, headers=HEADERS)

        if (
            not self.permitted(request)
            or request.headers.get("Origin") != self.origin
            or request.content_type != "application/json"
            or "Content-Encoding" in request.headers
        ):
            return reply(403)
        now = time.monotonic()
        if now >= self.reset:
            self.reset = now + 60
            self.budget = 80
        if self.budget <= 0:
            return reply(429)
        self.budget -= 1
        try:
            async with asyncio.timeout(8):
                data = await request.json()
        except (
            ValueError,
            LookupError,
            RecursionError,
            TimeoutError,
            web.HTTPException,
        ):
            return reply(400)
        if not isinstance(data, dict) or not all(
            isinstance(v, str) for v in data.values()
        ):
            return reply(400)
        pair = request.path == "/pair"
        if data.keys() != ({"ticket", "code"} if pair else {"session", "credential"}):
            return reply(400)
        for key, p in list(self.pending.items()):
            proof = p.ticket if pair else p.session
            supplied = data["ticket" if pair else "session"]
            if (
                not proof
                or not supplied.isascii()
                or not secrets.compare_digest(proof, supplied)
            ):
                continue
            if p.task:
                return reply(410)
            if not p.valid():
                self.expire(key, p)
                return reply(410)
            if pair:
                if p.session:
                    return reply(410)
                if not data["code"].isascii() or not secrets.compare_digest(
                    p.code, data["code"]
                ):
                    p.attempts += 1
                    if p.attempts >= 5:
                        self.expire(key, p)
                        return reply(410)
                    return reply(401)
                p.session = secrets.token_hex(32)
                p.ticket = p.code = ""
                return reply(
                    200,
                    session=p.session,
                    action=p.action,
                    seconds=max(0, int(p.deadline - time.monotonic())),
                )
            raw = data["credential"].strip()
            try:
                size = len(raw.encode())
            except UnicodeError:
                return reply(400)
            if not 1 <= size <= 16384:
                return reply(400)
            # Claim synchronously before yielding to the community call. Never retry a POST.
            p.session = ""
            p.task = p.accept(raw)
            return reply(202)
        return reply(410)

    async def issue(self, folder, key, p):
        if self._closed or not self.host or key in self.pending:
            return None
        # Reserve before the first await so cancellation and shutdown can
        # invalidate an in-flight startup and concurrent owners share it.
        self.pending[key] = p
        p.expiry = asyncio.get_running_loop().call_later(
            max(0, p.deadline - time.monotonic()), self.expire, key, p
        )
        try:
            async with self._gate:
                if not self._closed and p.valid() and self.runner is None:
                    await self._listen(folder)
                if self._closed or self.runner is None or not p.valid():
                    self.remove(key, p)
                    return None
                return f"{self.origin}/bind#{p.ticket}"
        except BaseException:
            self.remove(key, p)
            raise
