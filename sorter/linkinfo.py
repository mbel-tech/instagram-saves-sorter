"""Read a web page's title and description, refusing anything that is not a public website.

The link may come from someone else's caption, so it is treated as hostile:
- only http/https on ports 80 and 443;
- the host is resolved once, every address must be public, and the connection goes to that
  checked address (no second lookup, so DNS rebinding cannot swap it for a local one);
- no proxies, at most 3 redirects (each re-checked), 1 MB and 20 seconds in total;
- only HTML is read, with a real HTML parser that stops at </head>.
"""
import http.client
import ipaddress
import socket
import ssl
import time
import urllib.parse
from html.parser import HTMLParser

MAX_BYTES = 1024 * 1024
MAX_REDIRECTS = 3
TOTAL_SECONDS = 20
_PORTS = {"http": 80, "https": 443}
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


def _resolve_public_real(host: str, port: int) -> str:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        raise ValueError("That link's website could not be found.")
    addrs = []
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if not ip.is_global or (ip.version == 6 and ip in _NAT64):
            raise ValueError("That link points at a private or local address, so it was not opened.")
        addrs.append(str(ip))
    if not addrs:
        raise ValueError("That link's website could not be found.")
    return addrs[0]


_resolve_public = _resolve_public_real


def _normalise(url: str) -> tuple[str, urllib.parse.SplitResult]:
    url = (url or "").strip()
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in _PORTS or not parts.hostname:
        raise ValueError("Only http and https links can be read.")
    try:
        port = parts.port or _PORTS[parts.scheme]
    except ValueError:
        raise ValueError("That link has an invalid port.")
    if port != _PORTS[parts.scheme]:
        raise ValueError("Only links on the normal web ports are opened.")
    path = urllib.parse.quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
    query = urllib.parse.quote(parts.query, safe="/%:@!$&'()*+,;=-._~?")
    netloc = parts.netloc.rsplit("@", 1)[-1]
    clean = urllib.parse.urlunsplit((parts.scheme, netloc, path, query, ""))
    return clean, urllib.parse.urlsplit(clean)


class _PinnedHTTP(http.client.HTTPConnection):
    def __init__(self, host, ip, **kw):
        super().__init__(host, **kw)
        self._ip = ip

    def connect(self):
        self.sock = socket.create_connection((self._ip, self.port), self.timeout)


class _PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, ip, **kw):
        super().__init__(host, context=ssl.create_default_context(), **kw)
        self._ip = ip

    def connect(self):
        sock = socket.create_connection((self._ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def _fetch_once(url: str, deadline: float) -> tuple[int, dict, bytes]:
    parts = urllib.parse.urlsplit(url)
    ip = _resolve_public(parts.hostname, parts.port or _PORTS[parts.scheme])
    cls = _PinnedHTTPS if parts.scheme == "https" else _PinnedHTTP
    conn = cls(parts.hostname, ip, port=parts.port or _PORTS[parts.scheme], timeout=10)
    try:
        target = parts.path + ("?" + parts.query if parts.query else "")
        conn.request("GET", target, headers={"User-Agent": "Mozilla/5.0 (personal saved-posts sorter)",
                                              "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.1",
                                              "Accept-Encoding": "identity"})
        resp = conn.getresponse()
        headers = {k.lower(): v for k, v in resp.getheaders()}
        body = b""
        if 200 <= resp.status < 300 and _is_html(headers.get("content-type", "")):
            while len(body) < MAX_BYTES and time.monotonic() < deadline:
                chunk = resp.read(min(65536, MAX_BYTES - len(body)))
                if not chunk:
                    break
                body += chunk
                if b"</head>" in body[-70000:].lower():
                    break
        return resp.status, headers, body
    finally:
        conn.close()


def _is_html(ctype: str) -> bool:
    c = (ctype or "").split(";")[0].strip().lower()
    return c in ("text/html", "application/xhtml+xml", "")


class _Head(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.title = ""
        self._in_title = False
        self._depth_svg = 0
        self.done = False

    def handle_starttag(self, tag, attrs):
        if tag == "svg":
            self._depth_svg += 1
        elif tag == "title" and not self._depth_svg and not self.title:
            self._in_title = True
        elif tag == "meta":
            a = {k.lower(): (v or "") for k, v in attrs}
            key = (a.get("property") or a.get("name") or "").lower()
            if key and a.get("content") and key not in self.meta:
                self.meta[key] = a["content"].strip()
        elif tag == "body":
            self.done = True

    def handle_endtag(self, tag):
        if tag == "svg" and self._depth_svg:
            self._depth_svg -= 1
        elif tag == "title":
            self._in_title = False
        elif tag == "head":
            self.done = True

    def handle_data(self, data):
        if self._in_title:
            self.title += data


def parse_head(raw: bytes, charset: str = "utf-8") -> dict:
    try:
        doc = raw[:300_000].decode(charset, errors="replace")
    except LookupError:
        doc = raw[:300_000].decode("utf-8", errors="replace")
    p = _Head()
    for i in range(0, len(doc), 8192):
        try:
            p.feed(doc[i:i + 8192])
        except Exception:
            break
        if p.done:
            break
    title = p.meta.get("og:title") or " ".join(p.title.split())
    desc = p.meta.get("og:description") or p.meta.get("description") or ""
    return {"title": title[:300], "description": " ".join(desc.split())[:500]}


def link_info(url: str) -> dict:
    """Return {"title", "description"} for a public web page, or raise ValueError."""
    deadline = time.monotonic() + TOTAL_SECONDS
    url, _ = _normalise(url)
    try:
        for _ in range(MAX_REDIRECTS + 1):
            status, headers, body = _fetch_once(url, deadline)
            if status in (301, 302, 303, 307, 308) and headers.get("location"):
                url, _ = _normalise(urllib.parse.urljoin(url, headers["location"]))
                continue
            if status >= 400:
                raise ValueError(f"The website answered with an error ({status}).")
            ctype = headers.get("content-type", "")
            if not _is_html(ctype):
                raise ValueError("That link is not a web page (it is a file), so there is no title to read.")
            charset = "utf-8"
            for part in ctype.split(";")[1:]:
                k, _, v = part.strip().partition("=")
                if k.lower() == "charset" and v:
                    charset = v.strip('"\' ')
            return parse_head(body, charset)
        raise ValueError("That link has too many redirects.")
    except (OSError, http.client.HTTPException, ssl.SSLError):
        raise ValueError("Could not open that link. Check it in your browser.")
