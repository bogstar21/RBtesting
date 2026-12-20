# -*- coding: utf-8 -*-
"""SSRF-safe XML-RPC and web-session JSON-RPC clients for remote Odoo instances."""
import http.cookiejar
import ipaddress
import json
import socket
import urllib.error
import urllib.request
import xmlrpc.client
from urllib.parse import urlparse

DEFAULT_RPC_TIMEOUT = 120
USER_AGENT = "Mozilla/5.0 (compatible; OdooRunbotRunner/1.0; +https://www.odoo.com)"


class RemoteConnectionError(Exception):
    """Readable validation or connection guard error (e.g. SSRF block)."""


def _fault_text(fault):
    """Short reason from an XML-RPC Fault (last line of an Odoo traceback, or the message)."""
    text = str(getattr(fault, "faultString", "") or fault).strip()
    lines = [line for line in text.splitlines() if line.strip()]
    return (lines[-1] if lines else text)[:300]


def check_url_ssrf(url, allow_private=False):
    """Validate http(s) URL and block private/loopback IPs unless explicitly allowed."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise RemoteConnectionError("Target URL must start with http:// or https://")
    if allow_private:
        return
    for info in socket.getaddrinfo(parsed.hostname, None):
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            raise RemoteConnectionError(
                f"Refusing to call private/internal address ({ip}). Enable 'Allow Private Hosts' "
                "on the target or in Project Settings if testing against a local/internal Odoo."
            )


class _SsrfSafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Re-validate every redirect target against the SSRF guard before following."""

    def __init__(self, allow_private=False):
        self.allow_private = allow_private

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url_ssrf(newurl, allow_private=self.allow_private)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _TimeoutTransport(xmlrpc.client.Transport):
    user_agent = USER_AGENT

    def __init__(self, timeout, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._timeout = timeout

    def make_connection(self, host):
        conn = super().make_connection(host)
        conn.timeout = self._timeout
        return conn


class _TimeoutSafeTransport(xmlrpc.client.SafeTransport):
    user_agent = USER_AGENT

    def __init__(self, timeout, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._timeout = timeout

    def make_connection(self, host):
        conn = super().make_connection(host)
        conn.timeout = self._timeout
        return conn


def _xmlrpc_proxy(base_url, endpoint, timeout):
    transport_cls = _TimeoutSafeTransport if base_url.startswith("https") else _TimeoutTransport
    return xmlrpc.client.ServerProxy(
        f"{base_url}/xmlrpc/2/{endpoint}",
        transport=transport_cls(timeout),
        allow_none=True,
    )


class XmlRpcClient:
    """Standard Odoo /xmlrpc/2/* client with timeout control."""
    name = "XML-RPC"

    def __init__(self, base_url, timeout=DEFAULT_RPC_TIMEOUT):
        self.base = base_url
        self._timeout = timeout
        self._object = _xmlrpc_proxy(base_url, "object", timeout)

    def set_timeout(self, timeout):
        if timeout != self._timeout:
            self._timeout = timeout
            self._object = _xmlrpc_proxy(self.base, "object", timeout)

    def authenticate(self, db, login, password):
        return _xmlrpc_proxy(self.base, "common", self._timeout).authenticate(db, login, password, {})

    def execute_kw(self, db, uid, password, model, method, args, kwargs):
        return self._object.execute_kw(db, uid, password, model, method, args, kwargs)


class WebSessionClient:
    """Fallback /web/session/authenticate + /web/dataset/call_kw JSON-RPC client."""
    name = "web-session JSON-RPC"

    def __init__(self, base_url, timeout=DEFAULT_RPC_TIMEOUT, allow_private=False):
        self.base = base_url
        self._timeout = timeout
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
            _SsrfSafeRedirectHandler(allow_private=allow_private),
        )

    def set_timeout(self, timeout):
        self._timeout = timeout

    def _post(self, path, params):
        url = self.base + path
        payload = json.dumps({"jsonrpc": "2.0", "method": "call", "params": params, "id": 1}).encode()
        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
        )
        try:
            with self._opener.open(req, timeout=self._timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise xmlrpc.client.ProtocolError(url, e.code, str(e.reason), e.headers)
        err = data.get("error")
        if err:
            info = err.get("data") or {}
            text = info.get("debug") or info.get("message") or err.get("message") or "Unknown error"
            raise xmlrpc.client.Fault(err.get("code", 1), text)
        return data.get("result")

    last_error = ""

    def authenticate(self, db, login, password):
        self.last_error = ""
        try:
            res = self._post("/web/session/authenticate", {"db": db, "login": login, "password": password})
        except xmlrpc.client.Fault as fault:
            self.last_error = _fault_text(fault)
            return False
        return (res or {}).get("uid") or False

    def execute_kw(self, db, uid, password, model, method, args, kwargs):
        return self._post(
            f"/web/dataset/call_kw/{model}/{method}",
            {"model": model, "method": method, "args": args, "kwargs": kwargs},
        )


def connect_and_authenticate(url, db, login, api_key, allow_private=False, timeout=DEFAULT_RPC_TIMEOUT, logline=None):
    """Validate URL, connect via XML-RPC (falling back to web JSON-RPC), and return (client, uid)."""
    clean_url = url.strip().rstrip("/")
    check_url_ssrf(clean_url, allow_private=allow_private)
    if logline:
        logline(f"Connecting to {clean_url} (db={db}, login={login})")

    client = XmlRpcClient(clean_url, timeout=timeout)
    try:
        uid = client.authenticate(db, login, api_key)
    except xmlrpc.client.Fault as fault:
        raise RemoteConnectionError(
            f"The remote Odoo rejected the login: {_fault_text(fault)} "
            f"(check that Database='{db}' is the build's database name, Login and Password are correct)."
        ) from fault
    except xmlrpc.client.ProtocolError as e:
        if e.errcode not in (403, 404, 405):
            raise
        if logline:
            logline(f"XML-RPC endpoint refused ({e.errcode}); falling back to web-session JSON-RPC")
        client = WebSessionClient(clean_url, timeout=timeout, allow_private=allow_private)
        uid = client.authenticate(db, login, api_key)

    if not uid:
        reason = getattr(client, "last_error", "")
        raise RemoteConnectionError(
            "Authentication failed"
            + (f" ({reason})" if reason else " (uid is False)")
            + f": check Database='{db}', Login='{login}' and the API key/password. "
            "On a Runbot the database is the build name (e.g. 12345-18-0-all), login 'admin', password 'admin'."
        )
    if logline:
        logline(f"Authenticated via {client.name}, uid={uid}")
    return client, uid
