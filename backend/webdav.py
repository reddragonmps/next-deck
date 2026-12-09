"""WebDAV client shared by the sync engine and the folder picker.

TLS: the backend may run from a frozen bundle whose OpenSSL default CA paths
are wrong, so the host store is located explicitly instead of trusting
runtime defaults; a missing store fails loudly rather than downgrading.
Credentials ride in the auth header, never in URLs or log lines.

No XML parser is used for PROPFIND: the ArmadaOS loader's frozen runtime
ships without the xml package, so the response is read with a small
namespace-agnostic string scan instead (see _parse_propfind).
"""
import base64
import os
import ssl
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote
from urllib.request import Request, urlopen

WEBDAV_TIMEOUT_S = 30


class WebDavError(Exception):
    """Browse failure; the message is user-facing (frontend toast)."""


CA_FILE_CANDIDATES = (
    "/etc/pki/tls/ca-bundle.crt",
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/cert.pem",
    "/etc/ssl/cert.pem",
)
CA_DIR_CANDIDATES = (
    "/etc/pki/tls/certs",
    "/etc/ssl/certs",
)
ca_context_cache = None


def ca_context():
    """SSL context with a reachable CA store; raises OSError if none is
    found.

    An explicit cafile/capath replaces OpenSSL's compiled-in default paths,
    which are wrong inside a frozen bundle.
    """
    global ca_context_cache
    if ca_context_cache is None:
        ca_context_cache = _build_ca_context()
    return ca_context_cache


def _build_ca_context():
    for path in CA_FILE_CANDIDATES:
        if os.path.isfile(path):
            try:
                return ssl.create_default_context(cafile=path)
            except (OSError, ssl.SSLError):
                pass
    for path in CA_DIR_CANDIDATES:
        if os.path.isdir(path):
            try:
                return ssl.create_default_context(capath=path)
            except (OSError, ssl.SSLError):
                pass
    raise OSError("no CA store found on this system")


def _auth_header(user, password):
    token = base64.b64encode(
        "{}:{}".format(user, password).encode("utf-8")).decode("ascii")
    return "Basic " + token


def _dav_url(base_url, user, dav_path):
    """URL of a dav path; "" addresses the user's storage root."""
    quoted_user = quote(user, safe="")
    segments = "/".join(quote(seg, safe="") for seg in dav_path.split("/") if seg)
    base = "{}/remote.php/dav/files/{}".format(base_url.rstrip("/"), quoted_user)
    return base + "/" + segments if segments else base + "/"


def webdav_mkcol(base_url, user, password, dav_path):
    """MKCOL one WebDAV collection; (ok, error message).

    2xx means created, 405 means it already exists — both are success for
    the ensure-folder step.
    """
    req = Request(_dav_url(base_url, user, dav_path), method="MKCOL",
                  headers={"Authorization": _auth_header(user, password)})
    try:
        with urlopen(req, timeout=WEBDAV_TIMEOUT_S, context=ca_context()):
            pass
    except HTTPError as exc:
        if exc.code == 405:
            return True, None
        return False, "HTTP {} creating remote folder '{}'".format(exc.code, dav_path)
    except (URLError, OSError) as exc:
        return False, "{} creating remote folder '{}'".format(exc, dav_path)
    return True, None


def webdav_etag(base_url, user, password, dav_path):
    """Depth-0 PROPFIND for one collection's etag; (etag, error).

    Nextcloud propagates folder etags upward: a folder's etag changes
    whenever anything under it changes, so an unchanged etag proves
    "nothing changed under here" without listing anything. 404 (the
    collection does not exist yet) -> (None, None); any other failure ->
    (None, message), so callers can fail safe and run the sync anyway.
    """
    req = Request(_dav_url(base_url, user, dav_path), method="PROPFIND",
                  data=_ETAG_PROPFIND_BODY, headers={
                      "Authorization": _auth_header(user, password),
                      "Depth": "0",
                      "Content-Type": "text/xml",
                  })
    try:
        with urlopen(req, timeout=WEBDAV_TIMEOUT_S,
                     context=ca_context()) as resp:
            body = resp.read()
    except HTTPError as exc:
        if exc.code == 404:
            return None, None
        return None, "HTTP {} reading etag of '{}'".format(exc.code, dav_path)
    except (URLError, OSError) as exc:
        return None, "{} reading etag of '{}'".format(exc, dav_path)
    return _parse_etag(body, dav_path)


_ETAG_PROPFIND_BODY = (
    b'<?xml version="1.0"?>'
    b'<d:propfind xmlns:d="DAV:"><d:prop><d:getetag/></d:prop></d:propfind>'
)


def _iter_tags(text):
    """Yield (name, closing, self_closing, body_start) for every tag.

    ``body_start`` is the offset right after the tag's ">"; an element's
    text runs from there to the next "<" (or the end). Namespace prefixes
    are stripped (any prefix, or none); comments and declarations are
    skipped. ``closing`` and ``self_closing`` are mutually exclusive.
    """
    pos = 0
    n = len(text)
    while pos < n:
        lt = text.find("<", pos)
        if lt < 0:
            return
        if text.startswith("<?", lt) or text.startswith("<!", lt):
            end = text.find(">", lt)
            if end < 0:
                return
            pos = end + 1
            continue
        gt = text.find(">", lt)
        if gt < 0:
            return
        raw = text[lt + 1:gt]
        self_closing = raw.endswith("/")
        closing = raw.startswith("/")
        if self_closing:
            raw = raw[:-1]
        if closing:
            raw = raw[1:]
        name = raw.split(":", 1)[1] if ":" in raw else raw
        name = name.strip()
        pos = gt + 1
        yield name, closing, self_closing, pos


def _parse_etag(body, dav_path):
    """The etag of a depth-0 PROPFIND response, by string scan.

    Same no-XML-package philosophy as _parse_propfind: the first
    getetag element (any namespace prefix) wins; its raw text is kept
    (quotes and escapes included) because only exact comparison matters.
    Returns (etag, error).
    """
    text = body.decode("utf-8", "replace")
    for name, closing, _self_closing, body_start in _iter_tags(text):
        if name == "getetag" and not closing:
            nxt = text.find("<", body_start)
            etag = text[body_start:nxt].strip() if nxt >= 0 else ""
            if etag:
                return etag, None
            return None, "empty etag in PROPFIND response for '{}'".format(
                dav_path)
    return None, "no etag in PROPFIND response for '{}'".format(dav_path)


def browse_sync(cfg, path):
    """PROPFIND depth 1 of a cloud folder; (display_path, [dir names]).

    Directories only — the picker selects cloud folders. ``path`` is
    validated (absolute, no ".." segments); the response is parsed
    namespace-agnostically and the queried collection itself is skipped.
    Runs in the loop's default executor: urllib blocks, the loop must not.
    """
    dav_path = _browse_path(path)
    req = Request(_dav_url(cfg["url"], cfg["user"], dav_path), method="PROPFIND",
                  data=b"", headers={
                      "Authorization": _auth_header(cfg["user"], cfg["password"]),
                      "Depth": "1",
                      "Content-Type": "text/xml",
                  })
    try:
        with urlopen(req, timeout=WEBDAV_TIMEOUT_S,
                     context=ca_context()) as resp:
            body = resp.read()
    except HTTPError as exc:
        raise WebDavError(_http_error(exc.code, dav_path)) from exc
    except (URLError, OSError) as exc:
        raise WebDavError("{} browsing '{}'".format(exc, _display(dav_path)))
    return _display(dav_path), _parse_propfind(body, cfg["user"], dav_path)


def _browse_path(path):
    """Normalize and validate a picker path; returns the "" -rooted dav form."""
    if not isinstance(path, str):
        raise WebDavError("Cloud path must be a string")
    if not path.startswith("/"):
        raise WebDavError("Cloud path must start with '/'")
    segments = [s for s in path.split("/") if s and s != "."]
    if ".." in segments:
        raise WebDavError("Cloud path must not contain '..'")
    return "/".join(segments)


def _display(dav_path):
    return "/" + dav_path if dav_path else "/"


def _http_error(code, dav_path):
    if code == 401:
        return "Server rejected the credentials (HTTP 401) browsing '{}'".format(
            _display(dav_path))
    if code == 404:
        return "Cloud folder not found: '{}' (HTTP 404)".format(_display(dav_path))
    return "HTTP {} browsing '{}'".format(code, _display(dav_path))


def _parse_propfind(body, user, dav_path):
    """Directory names from a PROPFIND response.

    A hand-rolled string scan instead of an XML parser: the ArmadaOS
    loader's frozen runtime ships without the xml package, and PROPFIND
    responses are regular enough for a scan. Namespace prefixes are
    ignored (any prefix, or none); comments and declarations are skipped.
    """
    text = body.decode("utf-8", "replace")
    requested = [s for s in dav_path.split("/") if s]
    marker = "/files/{}/".format(quote(user, safe=""))
    names = []
    href = None
    is_dir = False
    for name, closing, self_closing, body_start in _iter_tags(text):
        if name == "response":
            if closing and href is not None and is_dir:
                entry = _entry_name(href, marker, requested)
                if entry:
                    names.append(entry)
            href, is_dir = None, False
        elif name == "href" and not closing and not self_closing and href is None:
            nxt = text.find("<", body_start)
            href = text[body_start:nxt] if nxt >= 0 else text[body_start:]
        elif name == "collection":
            is_dir = True
    names.sort(key=str.lower)
    return names


def _entry_name(href, marker, requested):
    """The folder name of a direct child of the listing, or None."""
    idx = href.find(marker)
    if idx < 0:
        return None
    rel = unquote(href[idx + len(marker):]).strip()
    segs = [s for s in rel.split("/") if s]
    if segs == requested:
        return None
    if len(segs) != len(requested) + 1:
        return None
    return segs[-1]