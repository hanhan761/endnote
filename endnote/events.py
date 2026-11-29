"""MCP Events wire format and pinned, public-only HTTPS transport.

No destinations or secrets are guessed. Callers inject a transport in tests.
"""
import base64
import hashlib
import hmac
import http.client
import ipaddress
import json
import secrets
import socket
import ssl
from datetime import datetime, timezone
from urllib.parse import urlsplit
from .service import APIError

def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False)

def iso(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat().replace('+00:00', 'Z')

def signing_key(secret):
    try:
        if not isinstance(secret, str) or not secret.startswith('whsec_'): raise ValueError()
        key = base64.b64decode(secret[6:], validate=True)
        if not 24 <= len(key) <= 64: raise ValueError()
        return key
    except (ValueError, TypeError):
        raise APIError(400, 'invalid signing secret') from None

def headers(secret, subscription, event_id, now, body, old_secret=None):
    timestamp = str(int(now))
    message = event_id.encode() + b'.' + timestamp.encode() + b'.' + body
    signatures = []
    for key in [secret] + ([old_secret] if old_secret else []):
        signature = base64.b64encode(hmac.new(signing_key(key), message, hashlib.sha256).digest()).decode()
        signatures.append('v1,' + signature)
    return {'Content-Type': 'application/json', 'webhook-id': event_id,
            'webhook-timestamp': timestamp, 'webhook-signature': ' '.join(signatures),
            'X-MCP-Subscription-Id': subscription}

def verify_signature(secret, supplied, body, now, tolerance=300):
    try:
        stamp = int(supplied['webhook-timestamp'])
        if abs(now-stamp) > tolerance: return False
        expected = headers(secret, '', supplied['webhook-id'], stamp, body)['webhook-signature']
        return any(hmac.compare_digest(expected, part) for part in supplied['webhook-signature'].split())
    except (KeyError, ValueError, APIError): return False

def destination(url):
    try:
        parsed = urlsplit(url)
        if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
                or parsed.fragment or parsed.port not in {None, 443} or len(url) > 2048): raise ValueError()
        return parsed
    except (ValueError, TypeError): raise APIError(400, 'HTTPS callback required') from None

class PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, address):
        super().__init__(host, 443, timeout=10, context=ssl.create_default_context())
        self.address = address
    def connect(self):
        sock = socket.create_connection((self.address, 443), self.timeout)
        try: self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except BaseException:
            sock.close()
            raise

def public_post(url, body, signed_headers):
    parsed = destination(url)
    if len(body) > 262144: raise APIError(413, 'event too large')
    addresses = {item[4][0] for item in socket.getaddrinfo(parsed.hostname, 443, type=socket.SOCK_STREAM)}
    if not addresses or any(not ipaddress.ip_address(x).is_global or ipaddress.ip_address(x).is_multicast or ipaddress.ip_address(x).is_unspecified or ipaddress.ip_address(x).is_reserved for x in addresses):
        raise APIError(400, 'non-public callback blocked')
    connection = PinnedHTTPS(parsed.hostname, sorted(addresses)[0])
    try:
        path=(parsed.path or '/')+('?' + parsed.query if parsed.query else '')
        connection.request('POST', path,
                           body=body, headers=signed_headers)
        response = connection.getresponse()
        raw = response.read(16385)
        if len(raw)>16384: raise APIError(400, 'callback response too large')
        # http.client does not follow redirects.
        return response.status, raw
    finally: connection.close()

def challenge(transport, url, secret, sub_id, now):
    value = secrets.token_urlsafe(32)
    event_id = 'verification_' + secrets.token_hex(16)
    body = canonical({'type': 'verification', 'challenge': value}).encode()
    try:
        status, response = transport(url, body, headers(secret, sub_id, event_id, now, body))
        if not 200<=status<300 or not hmac.compare_digest(json.loads(response).get('challenge', ''), value):
            raise ValueError()
    except Exception:
        raise APIError(502, 'callback challenge_failed') from None
