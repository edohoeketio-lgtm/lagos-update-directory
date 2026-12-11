"""
Phusion Passenger WSGI Entry Point for cPanel ("Setup Python App").
Mounts Lagos Updates Directory cleanly at root (/) or any subpath (e.g. /directory).
"""
import email.message
import html
import io
import json
import os
import re
import sys
import urllib.parse

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from server.app import DirectoryAppHandler, extract_trusted_client_ip
from server.db import init_db

# Initialize SQLite schema & seed data once on worker boot
try:
    init_db()
except Exception as e:
    print(f"[Passenger WSGI] DB init warning: {e}", file=sys.stderr)

_SCRIPT_NAME_RE = re.compile(r"(?:/[A-Za-z0-9._-]+)+")

_HOP_BY_HOP_HEADERS = frozenset({
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
})


def _sanitize_script_name(raw_script_name: str) -> str:
    """Validates SCRIPT_NAME against safe path segments; fails closed to '' on invalid input."""
    s = (raw_script_name or "").strip().rstrip("/")
    if not s or s == "/":
        return ""
    if not _SCRIPT_NAME_RE.fullmatch(s):
        return ""
    if any(seg in (".", "..") for seg in s.split("/")):
        return ""
    return s


def _strip_hop_by_hop_headers(headers: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Removes PEP 3333 hop-by-hop headers (including any named in Connection)."""
    extra_hop = set()
    for k, v in headers:
        if k.lower() == "connection":
            for item in str(v).split(","):
                name = item.strip().lower()
                if name:
                    extra_hop.add(name)
    forbidden = _HOP_BY_HOP_HEADERS | extra_hop
    return [(k, v) for k, v in headers if k.lower() not in forbidden]


class _WSGIHandler(DirectoryAppHandler):
    """Bridges a WSGI environ directly into DirectoryAppHandler without a raw TCP socket."""

    def __init__(self, method: str, path: str, headers_dict: dict, body: bytes, client_ip: str = "127.0.0.1"):
        self.command = method
        self.path = path
        self.request_version = "HTTP/1.1"
        self.client_address = (client_ip, 0)
        self.server = None
        self.directory = BASE_DIR

        self.headers = email.message.Message()
        for k, v in headers_dict.items():
            self.headers[k] = v

        self.rfile = io.BytesIO(body)
        self.wfile = io.BytesIO()
        self._status_code = 200
        self._status_msg = "OK"
        self._resp_headers = []
        self._reset_resp_headers_state()

    def send_response(self, code, message=None):
        self._reset_resp_headers_state()
        self._status_code = code
        self._status_msg = message or self.responses.get(code, ("",))[0] or "OK"

    def send_header(self, keyword, value):
        self._track_resp_header(keyword, str(value))
        self._resp_headers.append((keyword, str(value)))

    def end_headers(self):
        self._ensure_security_headers()

    def log_message(self, format, *args):
        pass

    def execute(self):
        method = self.command.upper()
        if method == "GET":
            self.do_GET()
        elif method == "POST":
            self.do_POST()
        elif method == "OPTIONS":
            self.do_OPTIONS()
        elif method == "HEAD":
            self.do_HEAD()
        elif method == "PUT":
            self.do_PUT()
        elif method == "DELETE":
            self.do_DELETE()
        elif method == "PATCH":
            self.do_PATCH()
        else:
            self.send_json(405, {"error": f"Method {method} not allowed"})
        return self._status_code, self._status_msg, self._resp_headers, self.wfile.getvalue()


def _build_subpath_shim(base_path: str) -> bytes:
    """Injects escaped <base> and a fetch/navigation shim when mounted under a validated subpath."""
    base = _sanitize_script_name(base_path)
    if not base:
        return b""
    esc_html = html.escape(base, quote=True)
    js_base = json.dumps(base).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    shim = (
        f'<base href="{esc_html}/">\n'
        f'<script>(function(){{'
        f'var B={js_base};'
        f'window.__APP_BASE__=B;'
        f'var _f=window.fetch;'
        f'window.fetch=function(u,o){{'
        f'if(typeof u==="string"&&u.startsWith("/")&&!u.startsWith(B+"/")&&!u.startsWith("//")){{u=B+u;}}'
        f'return _f.call(this,u,o);'
        f'}};'
        f'document.addEventListener("click",function(e){{'
        f'var a=e.target&&e.target.closest?e.target.closest("a[href]"):null;'
        f'if(!a)return;'
        f'var h=a.getAttribute("href");'
        f'if(h&&h.startsWith("/")&&!h.startsWith(B+"/")&&!h.startsWith("//")){{'
        f'a.setAttribute("href",h==="/"?(B+"/"):(B+h));'
        f'}}'
        f'}},true);'
        f'}})();</script>\n'
    )
    return shim.encode("utf-8")


def _rewrite_subpath_body(resp_body: bytes, ctype: str, script_name: str) -> bytes:
    """Rewrites root-relative asset/route references in HTML, JSON, and CSS for subpath mounts."""
    prefix_bytes = script_name.encode("utf-8")
    slug_esc = re.escape(script_name.lstrip("/").encode("utf-8"))

    if "text/html" in ctype:
        esc_html = html.escape(script_name, quote=True).encode("utf-8")
        resp_body = re.sub(
            rb'<meta\s+name=["\']app-base["\']\s+content=["\'][^"\']*["\']\s*/?>',
            b'<meta name="app-base" content="' + esc_html + b'">',
            resp_body,
            flags=re.IGNORECASE,
        )
        attr_re = re.compile(
            rb'(?P<attr>\b(?:src|href)=["\'])/(?!/'
            + rb"|"
            + slug_esc
            + rb'(?:/|["\']))'
            + rb'(?P<rest>(?:img/|uploads/|css/|js/|index(?:\.html)?|directory(?:\.html)?|listing(?:\.html)?|vendor(?:\.html)?|admin(?:\.html)?|data/listings\.json)[^"\']*|(?=["\']))'
        )
        resp_body = attr_re.sub(
            lambda m: m.group("attr") + prefix_bytes + b"/" + m.group("rest"),
            resp_body,
        )
        shim_bytes = _build_subpath_shim(script_name)
        head_match = re.search(rb"<head\b[^>]*>", resp_body, re.IGNORECASE)
        if head_match and shim_bytes:
            insert_pos = head_match.end()
            resp_body = resp_body[:insert_pos] + b"\n" + shim_bytes + resp_body[insert_pos:]
        return resp_body

    if "application/json" in ctype:
        return re.sub(
            rb'"/(?!' + slug_esc + rb'/)(img|uploads)/',
            rb'"' + prefix_bytes + rb"/\1/",
            resp_body,
        )

    if "text/css" in ctype:
        return re.sub(
            rb"""url\(\s*(['"]?)/(?!""" + slug_esc + rb"""/)(img|uploads)/""",
            rb"url(\1" + prefix_bytes + rb"/\2/",
            resp_body,
        )

    return resp_body


def application(environ, start_response):
    """Standard WSGI callable required by cPanel Phusion Passenger."""
    method = (environ.get("REQUEST_METHOD") or "GET").upper()
    script_name = _sanitize_script_name(environ.get("SCRIPT_NAME") or "")
    raw_path_info = environ.get("PATH_INFO")
    req_uri_path = urllib.parse.urlparse(environ.get("REQUEST_URI") or "").path
    query_string = environ.get("QUERY_STRING", "")

    # Mount-root trailing-slash redirect (e.g. /directory -> /directory/) without breaking /directory/directory
    is_mount_root_no_slash = bool(
        script_name
        and method in ("GET", "HEAD")
        and (
            raw_path_info == ""
            or raw_path_info is None
            or (
                raw_path_info == script_name
                and (not req_uri_path or req_uri_path == script_name)
            )
        )
    )
    if is_mount_root_no_slash:
        loc = f"{script_name}/" + (f"?{query_string}" if query_string else "")
        start_response(
            "301 Moved Permanently",
            [
                ("Location", loc),
                ("Content-Type", "text/plain; charset=utf-8"),
                ("Content-Length", "0"),
                ("X-Content-Type-Options", "nosniff"),
            ],
        )
        return [b""]

    path_info = raw_path_info or "/"

    # Normalize subpath ONLY if Passenger passed unstripped /<mount>/... in PATH_INFO
    if script_name and path_info.startswith(script_name + "/"):
        path_info = path_info[len(script_name):] or "/"

    full_path = f"{path_info}?{query_string}" if query_string else path_info

    # Extract HTTP headers from WSGI environ
    headers = {}
    if environ.get("CONTENT_TYPE"):
        headers["Content-Type"] = environ["CONTENT_TYPE"]
    if environ.get("CONTENT_LENGTH"):
        headers["Content-Length"] = environ["CONTENT_LENGTH"]
    for key, val in environ.items():
        if key.startswith("HTTP_"):
            h_name = key[5:].replace("_", "-").title()
            # Skip conditional cache headers so SimpleHTTPRequestHandler never emits
            # headerless 304 Not Modified responses (which crash LiteSpeed/Passenger WSGI with 500)
            if h_name.lower() in ("if-modified-since", "if-none-match"):
                continue
            headers[h_name] = val

    # Read request body with hard 21MB cap to prevent pre-handler memory exhaustion DoS
    _MAX_WSGI_BODY = 21 * 1024 * 1024
    try:
        content_len = int(environ.get("CONTENT_LENGTH") or 0)
    except ValueError:
        content_len = 0
    if content_len > _MAX_WSGI_BODY:
        err_body = b'{"error": "Payload too large."}'
        start_response(
            "413 Payload Too Large",
            [
                ("Content-Type", "application/json; charset=utf-8"),
                ("Content-Length", str(len(err_body))),
                ("X-Content-Type-Options", "nosniff"),
            ],
        )
        return [err_body]
    body = environ["wsgi.input"].read(content_len) if content_len > 0 and "wsgi.input" in environ else b""

    client_ip = extract_trusted_client_ip(
        environ.get("REMOTE_ADDR", "127.0.0.1"),
        environ.get("HTTP_X_FORWARDED_FOR", ""),
    )

    handler = _WSGIHandler(method, full_path, headers, body, client_ip=client_ip)
    status_code, status_msg, resp_headers, resp_body = handler.execute()

    if method == "HEAD":
        resp_body = b""
    elif script_name and resp_body:
        ctype = ""
        for k, v in resp_headers:
            if k.lower() == "content-type":
                ctype = v.lower()
                break
        new_body = _rewrite_subpath_body(resp_body, ctype, script_name)
        if new_body is not resp_body:
            resp_body = new_body
            resp_headers = [(k, v) for k, v in resp_headers if k.lower() != "content-length"]
            resp_headers.append(("Content-Length", str(len(resp_body))))

    resp_headers = _strip_hop_by_hop_headers(resp_headers)
    start_response(f"{status_code} {status_msg}", resp_headers)
    return [b""] if method == "HEAD" else [resp_body]
