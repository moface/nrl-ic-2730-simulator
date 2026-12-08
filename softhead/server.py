"""Soft head with loopback preview or authenticated HTTPS access."""
import argparse
import hmac
from html import escape
from http.cookies import CookieError, SimpleCookie
from ipaddress import ip_address
import os
import signal
import json
import mimetypes
import sys
from .extensions import Extension, load_extension
from queue import Empty
import re
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import secrets
import ssl
import threading
from time import monotonic, sleep, time
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request
from .network import NETWORK_CLIENT

from .config import load_config, setup, operator_auth
from .denoise import SpeexDenoise
from .recording import RECORDING_NAME, Recorder
from .live_head import LiveHead, PANEL_LEVELS, empty_snapshot, validate_startup_levels

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / 'web'
SESSION_COOKIE = 'softhead_session'
OPERATOR_COOKIE = 'softhead_operator_session'
OPERATOR_ASSETS = {'operator.html', 'operator.css', 'operator.mjs', 'lcd-render.mjs',
                   'operator-display.mjs', 'head-protocol.mjs', 'receive-audio.mjs', 'ptt-controls.mjs', 'mic-worklet.js', 'playback-worklet.js', 'live-transport.mjs'}
OPERATOR_ACTIONS = {'activity', 'ptt-sync', 'tx-start', 'tx-stop', 'tx-audio'}
SESSION_SECONDS = 12 * 60 * 60


POWER_OFF_REQUIRED = '机身仍开着，请确认关机后再脱网'


def query_nrl_device(url, callsign, ssid, *, opener=None):
    if not url:
        return None
    body = json.dumps({'callsign': callsign, 'ssid': ssid}).encode()
    try:
        request = Request(url, data=body, headers={'Content-Type': 'application/json'})
        with (opener or NETWORK_CLIENT.open)(request, timeout=1) as response:
            result = json.load(response)
        if result.get('code') == 20001 and result.get('message') == '操作失败':
            return {}  # Unregistered SSID.
        device = result.get('data')
        if (result.get('code') == 20000 and isinstance(device, dict) and
                device.get('callsign') == callsign and device.get('ssid') == ssid and
                type(device.get('is_online')) is bool):
            return device
    except (OSError, ValueError, AttributeError):
        pass
    return None


def hardware_panel_warning(url, callsign, ssids):
    if not ssids:
        return '未配置硬机头 SSID，无法确认在线状态。请确认后再联网。'
    if not url:
        return '无法查询硬机头状态，请先确认硬机头是否已脱网。'
    online = []
    uncertain = False
    for ssid in ssids:
        device = query_nrl_device(url, callsign, ssid)
        if device is None:
            uncertain = True
        elif device.get('is_online') and device.get('dev_model') == 14:
            online.append(f'{callsign}-{ssid}')
    if online:
        return f"硬机头 {'、'.join(online)} 在线。同时联网可能使硬机头卡顿。"
    if uncertain:
        return '暂时无法确认硬机头是否在线。同时联网可能使硬机头卡顿。'
    return None


class LiveSession:
    def __init__(self, address, allow_tx, identity, host_ssid, tx_limit, idle_seconds, recorder=None, device_status_url=None):
        self.address = address
        self.allow_tx = allow_tx
        self.identity = identity
        self.host_ssid = host_ssid
        self.tx_limit = tx_limit
        self.idle_seconds = idle_seconds
        self.recorder = recorder
        self.device_status_url = device_status_url
        self.host_status_lock = threading.Lock()
        self.host_status = None
        self.host_status_checked = 0
        self.host_status_pending = False
        self.lock = threading.Lock()
        self.head = None
        self.last_activity = monotonic()
        self.off_since = None
        self.off_since_nrl = False
        self.offline_reason = None
        self.disconnecting = False

    @property
    def active(self):
        head = self.head
        return head if head is not None and not head.stop_event.is_set() else None

    def lookup_host_online(self):
        device = query_nrl_device(self.device_status_url, self.identity.callsign, self.host_ssid)
        return device['is_online'] if device and device.get('dev_model') == 14 else None

    def host_online_hint(self):
        if not self.device_status_url:
            return None
        with self.host_status_lock:
            age = monotonic() - self.host_status_checked
            if age >= 5 and not self.host_status_pending:
                self.host_status_pending = True
                threading.Thread(target=self.refresh_host_status, daemon=True).start()
            return self.host_status if age < 10 else None

    def refresh_host_status(self):
        status = self.lookup_host_online()
        with self.host_status_lock:
            self.host_status = status
            self.host_status_checked = monotonic()
            self.host_status_pending = False

    @property
    def snapshot(self):
        head = self.active
        state = head.snapshot if head else empty_snapshot()
        host_online = self.host_online_hint() if head and not state['host_fresh'] else None
        if host_online is False:
            state = {**state, 'power_confirmed': False}
        if host_online is False and state['power'] != 'off':
            # A quiet display is cached; an authoritative offline result is not.
            state = {**state, 'power': 'unknown', 'flags': [[], []],
                     'meter': [None, None], 'meter_bytes': [None, None]}
        return {
            **state,
            'host_nrl_online': host_online,
            'network_enabled': head is not None,
            'station': f'{self.identity.callsign}-{self.identity.ssid}',
            'offline_idle_seconds': self.idle_seconds,
            'offline_reason': None if head else self.offline_reason,
        }

    def close_head(self, reason):
        if self.head is not None:
            if not self.head.close():
                return '软机头正在释放连接，请稍后重试'
            self.head = None
        self.off_since = None
        self.off_since_nrl = False
        self.offline_reason = reason
        return None

    def set_network(self, enabled):
        with self.lock:
            if self.disconnecting:
                return '正在关机并脱网，请稍候'
            if not enabled:
                return self.close_head('manual')
            if self.head is not None and self.active is None:
                error = self.close_head('manual')
                if error:
                    return error
            if self.head is None:
                self.head = LiveHead(self.address, self.allow_tx, identity=self.identity,
                                     host_ssid=self.host_ssid, tx_limit=self.tx_limit, recorder=self.recorder)
            self.last_activity = monotonic()
        return None

    def disconnect_after_power_off(self, shutdown):
        with self.lock:
            head = self.active
            if self.disconnecting:
                return '正在关机并脱网，请稍候'
            if head is None:
                return self.close_head('manual')
            self.disconnecting = True
            self.last_activity = monotonic()

        try:
            state = head.snapshot
            deadline = monotonic() + 3
            while self.radio_busy(state) and monotonic() < deadline:
                sleep(.05)
                state = head.snapshot
            if self.radio_busy(state):
                return '机身正在操作或发射，请稍后再脱网'
            if state['power'] != 'off':
                host_online = self.lookup_host_online()
                state = head.snapshot
                if self.radio_busy(state):
                    return '机身正在操作或发射，请稍后再脱网'
                if host_online is False:
                    with self.lock:
                        return self.close_head('host-offline')
            if state['power'] == 'off':
                with self.lock:
                    return self.close_head('manual')
            if not state['online']:
                return '机身电源状态未同步，软机头保持联网'
            if state['power'] in ('on', 'unknown'):
                # A power key is a toggle. Re-read the complete display, rather
                # than trusting the snapshot that preceded the user's shutdown.
                revision = state.get('power_readback_revision', 0)
                error = head.request('display-poll', 'power')
                if error:
                    return error
                deadline = monotonic() + 1.5
                while monotonic() < deadline:
                    state = head.snapshot
                    if self.radio_busy(state):
                        return '机身正在操作，请等待关机回显后再脱网'
                    if state['power'] == 'off':
                        with self.lock:
                            return self.close_head('manual')
                    if state['online'] and state['power'] == 'on' and state.get('power_readback_revision', 0) > revision:
                        break
                    sleep(.05)
                else:
                    # Some firmware replies with incremental patches, not another
                    # full LCD snapshot. An actively reporting on-state is usable
                    # only if no unconfirmed shutdown key has intervened.
                    state = head.snapshot
                    if state['power'] == 'off':
                        with self.lock:
                            return self.close_head('manual')
                    if not (state['online'] and state['power'] == 'on' and state.get('host_fresh') and
                            not state.get('power_off_requested')):
                        return '机身电源状态未同步：未确认新的回显，未发送电源指令；可等待回显或直接脱网'
                if state.get('power_off_requested'):
                    return '刚刚已发送关机指令，未重复发送电源指令；请等关机回显或直接脱网'
                if not shutdown:
                    return POWER_OFF_REQUIRED
                error = head.request('power-off-safe', 'off')
                if error:
                    return error
                deadline = monotonic() + 11
                while monotonic() < deadline:
                    state = head.snapshot
                    if state['online'] and state['power'] == 'off' and not self.radio_busy(state):
                        break
                    sleep(.05)
                else:
                    if self.lookup_host_online() is not False or self.radio_busy(head.snapshot):
                        return '未收到机身关机回显，软机头保持联网'
                    with self.lock:
                        return self.close_head('host-offline')
            with self.lock:
                return self.close_head('manual')
        finally:
            with self.lock:
                self.disconnecting = False

    @staticmethod
    def radio_busy(state):
        return state['busy'] or state['tx'] or state['tx_releasing'] or any(
            'TX' in labels for labels in state['flags'])

    def expire_idle(self):
        with self.lock:
            head = self.active
            if head is None or self.disconnecting:
                return
            state = head.snapshot
            if self.radio_busy(state):
                self.off_since = None
                return
            host_offline = not state['host_fresh'] and self.host_online_hint() is False
            now = monotonic()
            if state['power'] == 'off' or host_offline:
                if self.off_since is None:
                    self.off_since = now
                self.off_since_nrl = state['power'] != 'off'
                if now - max(self.off_since, self.last_activity) >= self.idle_seconds:
                    self.close_head('host-offline-idle' if host_offline else 'power-off-idle')
            elif self.off_since_nrl or state['power'] == 'on' or state['lcd'] != [' ' * 10] * 2:
                self.off_since = None

    def request(self, action, value):
        with self.lock:
            head = self.active
            if self.disconnecting and action not in ('tx-stop', 'activity'):
                return '正在关机并脱网，请稍候'
            if head is not None and action not in ('tx-audio', 'tx-stop'):
                self.last_activity = monotonic()
        if action == 'activity':
            return None
        return head.request(action, value) if head else '软机头已脱网'


class PreviewServer(ThreadingHTTPServer):
    extension = Extension()
    tls = None
    authorization = None

    operator_authorization = b'operator'

    def recording_indicator(self):
        recorder = getattr(self, 'recorder', None)
        return {'enabled': bool(recorder and recorder.enabled),
                'active': bool(recorder and recorder.enabled and recorder.writing),
                'error': bool(recorder and recorder.error)}


    def recording_status(self):
        session = self.live
        head = session.active if session else None
        status = self.recorder.status()
        return {
            **status,
            'dates': sorted({re.search(r'\d{4}-\d{2}-\d{2}', entry['name'])[0] for entry in status['files']}),
            'station': f'{session.identity.callsign}-{session.identity.ssid}' if session else None,
            'host': f'{session.identity.callsign}-{session.host_ssid}' if session else None,
            'network_enabled': head is not None,
            'online': bool(head and head.snapshot['online']),
        }

    def service_actions(self):
        if self.live is not None:
            self.live.expire_idle()

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(6)
        if self.tls is not None:
            try:
                connection = self.tls.wrap_socket(connection, server_side=True,
                                                  do_handshake_on_connect=False)
            except Exception:
                connection.close()
                raise
        return connection, address


class PreviewHandler(SimpleHTTPRequestHandler):
    def log_request(self, code='-', size='-'):
        if (self.route != '/live/state' and not getattr(self, 'activity_request', False)) or code != 200:
            super().log_request(code, size)

    @property
    def proxied(self):
        return (self.server.public_origin is not None and
                ip_address(self.client_address[0]) in self.server.trusted_proxies and
                self.headers.get('Host', '').lower() == urlsplit(self.server.public_origin).netloc.lower())

    @property
    def origin(self):
        if self.proxied or self.server.tls:
            return self.server.public_origin
        return 'http://' + self.headers.get('Host', '')

    @property
    def operator_request(self):
        path = urlsplit(self.path).path
        return path == '/softhead/operator.html' or path.startswith('/softhead/operator/')


    @property
    def session_cookie(self):
        return OPERATOR_COOKIE if self.operator_request else SESSION_COOKIE


    def operator_route_allowed(self):
        if self.command == 'POST':
            return self.route == '/live/action'
        return self.route in ('/mock/operator.html', '/live/state', '/live/socket', '/audio', '/tx-monitor') or self.route.lstrip('/') in OPERATOR_ASSETS


    @property
    def route(self):
        path = urlsplit(self.path).path
        if path.startswith('/softhead/operator/'):
            return path.removeprefix('/softhead/operator')
        if path.startswith('/softhead/debug/'):
            return path.removeprefix('/softhead/debug')
        if path.startswith('/softhead/'):
            return '/mock' + path.removeprefix('/softhead')
        return path

    def login_destination(self):
        if self.operator_request and self.route in ('/mock/operator.html', '/operator.html'):
            return '/softhead/operator.html'
        if self.route in ('/mock/', '/mock/index.html', '/', '/index.html', '/live.html'):
            return '/softhead/'
        if self.route == '/mock/mobile.html':
            return '/softhead/mobile.html'
        if self.route == '/mock/recordings.html':
            return '/softhead/recordings.html'
        return None

    def login_page(self, error=''):
        title = 'IC-2730E-主控端' if self.operator_request else '登录软机头'
        body = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;min-height:100vh;display:grid;place-items:center;padding:24px;background:#191c1b;color:#edf1e9;font:16px system-ui,sans-serif}}
main{{width:min(100%,360px);padding:28px;border:1px solid #414941;border-radius:12px;background:#232824}}h1{{font-size:22px;margin:0 0 22px}}
form,label{{display:grid;gap:8px}}form{{gap:16px}}input,button{{font:inherit;border:1px solid #626d5d;border-radius:6px;padding:10px}}
input{{width:100%;color:inherit;background:#171b18}}button{{margin-top:4px;background:#cfdfa8;color:#20271c;cursor:pointer}}p{{margin:0 0 14px;color:#ffd3b0}}
</style></head><body><main><h1>{title}</h1>
{f'<p role="alert">{escape(error)}</p>' if error else ''}
<form method="post"><label>密码<input type="password" name="password" autocomplete="current-password" required></label>
<button type="submit">登录</button></form></main></body></html>""".encode()
        self.send_response(401 if error else 200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    @staticmethod
    def session_signature(key, payload, operator=False):
        context = b'softhead-operator-session-v1:' if operator else b'softhead-session-v1:'
        return hmac.digest(key, context + payload.encode(), 'sha256').hex()

    def session_expiry(self, key):
        try:
            cookies = SimpleCookie(self.headers.get('Cookie', ''))
        except CookieError:
            return None
        if self.session_cookie not in cookies:
            return None
        token = cookies[self.session_cookie].value
        if not re.fullmatch(r'\d{1,12}\.[0-9a-f]{32}\.[0-9a-f]{64}', token):
            return None
        payload, signature = token.rsplit('.', 1)
        expiry = int(payload.split('.', 1)[0])
        valid = hmac.compare_digest(signature, self.session_signature(key, payload, self.operator_request))
        return expiry if valid and expiry > time() else None

    def sign_in(self, expected, destination):
        if self.headers.get('Origin') != self.origin:
            self.send_error(403)
            return
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if not 1 <= size <= 1800 or self.headers.get_content_type() != 'application/x-www-form-urlencoded':
                raise ValueError
            self.connection.settimeout(2)
            data = parse_qs(self.rfile.read(size).decode('ascii'), max_num_fields=2, strict_parsing=True)
            if set(data) not in ({'password'}, {'username', 'password'}) or any(len(values) != 1 for values in data.values()):
                raise ValueError
            password = data['password'][0]
        except (ValueError, TimeoutError):
            self.login_page('请输入密码。')
            return
        supplied = password.encode()
        if not hmac.compare_digest(expected, supplied):
            self.login_page('密码不正确。')
            return
        payload = f'{int(time()) + SESSION_SECONDS}.{secrets.token_hex(16)}'
        signature = self.session_signature(expected, payload, self.operator_request)
        scope = '/softhead/'
        self.send_response(303)
        self.send_header('Location', destination)
        secure = 'Secure; ' if self.origin.startswith('https://') else ''
        self.send_header('Set-Cookie', f'{self.session_cookie}={payload}.{signature}; Path={scope}; '
                                      f'Max-Age={SESSION_SECONDS}; {secure}HttpOnly; SameSite=Lax')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', '0')
        self.end_headers()

    def authorized(self):
        host = self.headers.get('Host', '').lower()
        secure = bool(self.proxied or self.server.tls)
        if secure:
            if host != urlsplit(self.origin).netloc.lower():
                self.send_error(403)
                return False
        elif (host not in self.server.allowed_hosts and
              (host not in self.server.loopback_hosts or not ip_address(self.client_address[0]).is_loopback)):
            self.send_error(403)
            return False
        expected = self.server.operator_authorization if self.operator_request else self.server.authorization if secure else None
        if expected is None:
            return True
        destination = self.login_destination()
        if self.command == 'POST' and destination:
            self.sign_in(expected, destination)
            return False
        self.auth_expiry = self.session_expiry(expected)
        if self.auth_expiry is not None:
            if self.operator_request and not self.operator_route_allowed():
                self.send_error(403)
                return False
            return True
        if destination and self.command in ('GET', 'HEAD'):
            self.login_page()
        else:
            self.send_response(401)
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', '0')
            self.end_headers()
        return False

    def trusted(self):
        if hasattr(self, '_socket_reply'):
            return True
        return (self.headers.get('X-Softhead-Audio') == '1' and
                self.headers.get('Sec-Fetch-Site') in (None, 'same-origin'))

    def send_error(self, code, message=None, explain=None):
        if hasattr(self, '_socket_reply'):
            return self._socket_reply({'error': message or self.responses.get(code, ('Request failed',))[0]}, code)
        return super().send_error(code, message, explain)

    def json_reply(self, data, code=200):
        if hasattr(self, '_socket_reply'):
            return self._socket_reply(data, code)
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if not self.authorized():
            return
        if not self.trusted() or self.headers.get('Origin') != self.origin:
            self.send_error(403)
            return
        with self.server.extension.request_context(self):
            self.handle_action()

    def handle_action(self):
        if self.server.extension.handle_post(self):
            return
        if self.route == '/recordings/delete':
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 1 <= size <= 200:
                    raise ValueError
                self.connection.settimeout(2)
                body = json.loads(self.rfile.read(size))
                name = body['name']
                if not isinstance(name, str) or not RECORDING_NAME.fullmatch(name):
                    raise ValueError
                recorder = self.server.extension.recording_recorder(self, body)
                recorder.delete(name)
            except (ValueError, KeyError, TypeError, TimeoutError):
                self.json_reply({'error': '录音文件无效'}, 400)
                return
            except FileNotFoundError:
                self.json_reply({'error': '录音文件已不存在'}, 404)
                return
            except BlockingIOError as error:
                self.json_reply({'error': str(error)}, 409)
                return
            except OSError:
                self.json_reply({'error': '无法删除录音文件'}, 503)
                return
            self.json_reply({'deleted': name})
            return
        if self.route == '/recordings/state':
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 1 <= size <= 100:
                    raise ValueError
                self.connection.settimeout(2)
                enabled = json.loads(self.rfile.read(size))['enabled']
                if type(enabled) is not bool:
                    raise ValueError
            except (ValueError, KeyError, TypeError, TimeoutError):
                self.json_reply({'error': '无效的录音操作'}, 400)
                return
            try:
                if enabled and self.server.live is None:
                    raise OSError('尚未配置 NRL 连接')
                self.server.recorder.set_enabled(enabled)
            except OSError as error:
                self.json_reply({'error': str(error)}, 503)
                return
            self.json_reply(self.server.recording_status())
            return
        if self.route != '/live/action' or self.server.live is None:
            self.send_error(404)
            return
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if not 1 <= size <= 1800:
                raise ValueError
            self.connection.settimeout(2)
            body = json.loads(self.rfile.read(size))
        except (ValueError, TypeError, TimeoutError):
            self.json_reply({'error': '无效操作'}, 400)
            return
        self.handle_live_action(body)

    def handle_live_action(self, body):
        if self.server.live is None:
            self.json_reply({'error': '尚未配置 NRL 连接'}, 503)
            return
        try:
            action, value = body['action'], body['value']
            if action in ('tx-start', 'tx-stop', 'tx-audio'):
                if not isinstance(value, str) or not re.fullmatch('[a-f0-9]{32}', value):
                    raise ValueError
                if action == 'tx-audio':
                    data = body['audio']
                    if not isinstance(data, str) or not re.fullmatch(r'(?:[a-f0-9]{200}){1,6}', data):
                        raise ValueError
                    value = (value, [bytes.fromhex(data[i:i+200]) for i in range(0, len(data), 200)])
            elif action == 'ptt-sync':
                if value != 'display':
                    raise ValueError
            elif action == 'display-poll':
                if value not in ('on-sync', 'status'):
                    raise ValueError
            elif action == 'power-on-levels':
                validate_startup_levels(value)
            elif action == 'activity':
                if value != 'web':
                    raise ValueError
                self.activity_request = True
            elif action == 'network':
                if value not in ('on', 'off', 'force-on', 'off-if-powered-off', 'shutdown-and-off'):
                    raise ValueError
            elif isinstance(action, str) and action in PANEL_LEVELS:
                if type(value) is not int or not 1 <= value <= PANEL_LEVELS[action][1]:
                    raise ValueError
            elif action not in ('key', 'key-hold', 'dial', 'dial-sync', 'step', 'volume', 'mic', 'power') or not isinstance(value, str):
                raise ValueError
        except (ValueError, KeyError, TypeError, TimeoutError):
            self.json_reply({'error': '无效操作'}, 400)
            return
        if self.operator_request and action not in OPERATOR_ACTIONS:
            self.send_error(403)
            return
        if self.headers.get('X-Softhead-Release') == '1' and action != 'tx-stop':
            self.json_reply({'error': '释放通道仅接受 PTT 松开'}, 400)
            return
        if self.server.extension.before_action(self, action, value):
            return
        if action == 'power' and value == 'recover-off' and not ip_address(self.client_address[0]).is_loopback:
            self.send_error(403)
            return
        if action.startswith('tx-') and not (self.proxied or self.server.tls or
                ip_address(self.client_address[0]).is_loopback and urlsplit(self.origin).hostname in ('localhost', '127.0.0.1')):
            self.send_error(403)
            return
        if action == 'network':
            live = self.server.live
            if value == 'on' and live.active is None:
                warning = hardware_panel_warning(self.server.device_status_url, live.identity.callsign,
                                                 self.server.hardware_panel_ssids)
                if warning:
                    self.json_reply({'error': warning, 'confirm_network': True}, 409)
                    return
            if value in ('off-if-powered-off', 'shutdown-and-off'):
                error = self.server.live.disconnect_after_power_off(
                    shutdown=value == 'shutdown-and-off')
                if error == POWER_OFF_REQUIRED:
                    self.json_reply({'error': error, 'confirm_shutdown': True}, 409)
                    return
            else:
                error = self.server.live.set_network(value != 'off')
        else:
            error = self.server.live.request(action, value)
        self.json_reply({'error': error}, 409 if error else 200)

    def redirect_panel(self):
        url = urlsplit(self.path)
        base = '/softhead'
        legacy = ('/', '/index.html', '/live.html', base, base + '/index.html',
                  base + '/debug', base + '/debug/', base + '/debug/live.html', base + '/live.html')
        obsolete_query = url.path == base + '/' and any(key in parse_qs(url.query) for key in ('mode', 'protocol'))
        if url.path not in legacy and not obsolete_query:
            return False
        self.send_response(308)
        self.send_header('Location', base + '/')
        self.send_header('Content-Length', '0')
        self.end_headers()
        return True

    def end_headers(self):
        if getattr(self, 'serving_static', False):
            self.send_header('Cache-Control', 'no-cache')
        super().end_headers()

    def static_page(self, route):
        filename = route.removeprefix('/mock/').lstrip('/')
        if not filename or filename == 'index.html':
            filename = 'index.html' if route.startswith('/mock/') else 'live.html'
        if filename in ('live.html', 'protocol-preview.mjs', 'display-check.js') or '/' in filename or filename not in self.server.web_files:
            self.send_error(404)
            return
        self.serving_static = True
        asset = self.server.extension.assets.get(filename)
        if asset is not None:
            data = Path(asset).read_bytes()
            self.send_response(200)
            self.send_header('Content-Type', mimetypes.guess_type(filename)[0] or 'application/octet-stream')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(data)
            return
        self.path = '/' + filename
        if self.command == 'HEAD':
            super().do_HEAD()
        else:
            super().do_GET()

    def socket_context(self):
        return self.server.extension.request_context(self)

    def live_snapshot(self):
        if self.server.live is None:
            snapshot = {**empty_snapshot(), 'network_enabled': False, 'live_available': False}
        else:
            snapshot = dict(self.server.live.snapshot)
        snapshot['recording'] = self.server.recording_indicator()
        if not (self.proxied or self.server.tls or
                ip_address(self.client_address[0]).is_loopback and urlsplit(self.origin).hostname in ('localhost', '127.0.0.1')):
            snapshot['tx_enabled'] = False
        self.server.extension.decorate_state(self, snapshot)
        return snapshot

    def do_HEAD(self):
        if not self.redirect_panel() and self.authorized():
            if self.route.startswith('/recordings/file/'):
                self.recording_file()
            else:
                self.static_page(self.route)

    def do_GET(self):
        if self.redirect_panel() or not self.authorized():
            return
        route = self.route
        if self.server.extension.handle_get(self):
            return
        if route == '/extension':
            if not self.trusted():
                self.send_error(403)
                return
            self.json_reply({'client': self.server.extension.client, 'stylesheet': self.server.extension.stylesheet})
            return
        if route == '/tx-monitor':
            self.transmit_monitor()
            return
        if route == '/live/socket':
            from .socket_transport import serve
            serve(self)
            return
        if route == '/live/state':
            with self.server.extension.request_context(self):
                if not self.trusted():
                    self.send_error(403)
                    return
                self.json_reply(self.live_snapshot())
            return
        if route == '/recordings/state':
            if not self.trusted():
                self.send_error(403)
            else:
                self.json_reply(self.server.recording_status())
            return
        if route.startswith('/recordings/file/'):
            self.recording_file()
            return
        if route != '/audio':
            self.static_page(route)
            return
        if not self.trusted():
            self.send_error(403)
            return
        head = self.server.live.active if self.server.live else None
        if head is None:
            self.send_error(503, 'Soft head offline')
            return
        denoise = None
        query = urlsplit(self.path).query
        if query == 'denoise=speex' or query.startswith('denoise=speex&suppression='):
            try:
                suppression = -18 if query == 'denoise=speex' else int(query.split('=', 2)[2])
                if not -40 <= suppression <= 0:
                    raise ValueError
            except ValueError:
                self.send_error(400, 'Suppression must be between -40 and 0 dB')
                return
            try:
                denoise = SpeexDenoise(suppression)
            except OSError:
                self.send_error(501, 'SpeexDSP unavailable')
                return
        queue = head.audio.subscribe()
        try:
            self.stream_live_audio(head, queue, denoise)
        except OSError:
            pass
        finally:
            head.audio.unsubscribe(queue)
            if denoise:
                denoise.close()

    def recording_file(self):
        name = self.route.removeprefix('/recordings/file/')
        try:
            query = {key: values[0] for key, values in parse_qs(urlsplit(self.path).query).items()}
            recorder = self.server.extension.recording_recorder(self, query)
        except (ValueError, KeyError, TypeError):
            self.send_error(404)
            return
        path = recorder.directory / name
        if not RECORDING_NAME.fullmatch(name) or path.is_symlink() or not path.is_file():
            self.send_error(404)
            return
        try:
            stream = path.open('rb')
        except FileNotFoundError:
            self.send_error(404)
            return
        with stream:
            size = os.fstat(stream.fileno()).st_size
            start, end = 0, size - 1
            requested = self.headers.get('Range')
            if requested:
                match = re.fullmatch(r'bytes=(\d{0,19})-(\d{0,19})', requested)
                if match and (match[1] or match[2]):
                    start = int(match[1]) if match[1] else max(0, size - int(match[2]))
                    if match[1] and match[2]:
                        end = min(end, int(match[2]))
                if not match or not (match[1] or match[2]) or start > end:
                    self.send_response(416)
                    self.send_header('Content-Range', f'bytes */{size}')
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
            self.send_response(206 if requested else 200)
            self.send_header('Content-Type', 'audio/mpeg')
            self.send_header('Cache-Control', 'private, no-store')
            self.send_header('Accept-Ranges', 'bytes')
            if requested:
                self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
            remaining = end - start + 1
            self.send_header('Content-Length', str(remaining))
            self.end_headers()
            if self.command != 'HEAD':
                stream.seek(start)
                try:
                    while remaining and (data := stream.read(min(65536, remaining))):
                        self.wfile.write(data)
                        remaining -= len(data)
                except OSError:
                    pass

    def transmit_monitor(self):
        from .socket_transport import REGISTRY_LOCK
        if not self.trusted():
            self.send_error(403)
            return
        owner_id = parse_qs(urlsplit(self.path).query).get('owner', [''])[0]
        with REGISTRY_LOCK:
            owner = getattr(self.server, 'socket_sessions', {}).get(owner_id)
        if (owner is None or owner.closed or
                owner.identity != (self.session_cookie, self.headers.get('Cookie', ''))):
            self.send_error(403)
            return
        with self.socket_context():
            head = self.server.live.active if self.server.live else None
            if head is None:
                self.send_error(503)
                return
            queue = head.tx_audio.subscribe()
        try:
            self.connection.settimeout(3)
            self.send_response(200)
            self.send_header('Content-Type', 'application/octet-stream')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            while not head.stop_event.is_set() and not owner.closed and self.session_alive():
                try:
                    session, frame = queue.get(timeout=.5)
                    with owner.lock:
                        own = session in owner.transmissions
                    # Never deliver this page's own upload, even before its UI catches up.
                    self.wfile.write(b'\x00' if own else b'\x01' + frame)
                except Empty:
                    self.wfile.write(b'\x00')
        except OSError:
            pass
        finally:
            head.tx_audio.unsubscribe(queue)

    def session_alive(self):
        expiry = getattr(self, 'auth_expiry', None)
        return expiry is None or expiry > time()

    def stream_live_audio(self, head, queue, denoise):
        self.connection.settimeout(3)
        self.send_response(200)
        self.send_header('Content-Type', 'application/octet-stream')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        last_keepalive = monotonic()
        try:
            while not head.stop_event.is_set() and self.session_alive():
                try:
                    frame = queue.get(timeout=.1 if denoise else .5)
                    for output in denoise.push(frame) if denoise else (frame,):
                        self.wfile.write(b'\x01' + output)
                except Empty:
                    if denoise:
                        for output in denoise.flush():
                            self.wfile.write(b'\x01' + output)
                    if monotonic() - last_keepalive >= .5:
                        self.wfile.write(b'\x00')
                        last_keepalive = monotonic()
            if denoise and self.session_alive():
                for output in denoise.flush():
                    self.wfile.write(b'\x01' + output)
        except OSError:
            return


def main():
    parser = argparse.ArgumentParser(description='IC-2730 browser panel and NRL bridge')
    parser.add_argument('--config', type=Path, default=Path('config.toml'))
    args = parser.parse_args()
    try:
        config = load_config(args.config) if args.config.exists() or args.config != Path('config.toml') else {}
        extension = load_extension(config, args.config.parent, sys.modules[__name__])
        base_config = extension.prepare_config(config)
        web, nrl, bind, port, origin, proxies, hosts, username, password, identity = setup(base_config, args.config.parent)
        _, operator_password = operator_auth(config, args.config.parent)
        tls = None
        if origin and not proxies:
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.minimum_version = ssl.TLSVersion.TLSv1_2
            tls.load_cert_chain(args.config.parent / web['tls_cert'], args.config.parent / web['tls_key'])
    except (OSError, KeyError, ValueError, TypeError) as error:
        parser.error(str(error))

    def terminate(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, terminate)
    handler = partial(PreviewHandler, directory=str(DIST))
    with extension.server_class(PreviewServer)((bind, port), handler) as server:
        server.extension = extension
        server.tls = tls
        server.authorization = password.encode() if origin else None
        server.operator_authorization = operator_password
        server.username = username
        server.public_origin = origin
        server.trusted_proxies = proxies
        server.loopback_hosts = {f'127.0.0.1:{server.server_port}', f'localhost:{server.server_port}'}
        server.allowed_hosts = {host.lower() for host in hosts}
        server.web_files = {path.name for path in DIST.iterdir() if path.is_file()} | set(extension.assets)
        recording_root = Path(os.environ.get('SOFTHEAD_RECORDINGS', 'recordings'))

        server.device_status_url = nrl.get('device_status_url')
        server.hardware_panel_ssids = nrl.get('hardware_panel_ssids', [])
        server.recorder = Recorder(recording_root, station=identity)
        server.live = LiveSession((nrl['host'], nrl.get('port', 60050)), nrl.get('allow_tx', False),
                                  identity, nrl['host_ssid'], nrl.get('tx_limit_seconds', 60),
                                  nrl.get('offline_idle_seconds', 300), server.recorder,
                                  server.device_status_url) if identity else None
        extension.configure(server, recording_root)
        print(f'软机头网页 {origin or f"http://127.0.0.1:{server.server_port}"}/softhead/', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.recorder.set_enabled(False)
            if server.live is not None:
                server.live.set_network(False)


if __name__ == '__main__':
    main()
