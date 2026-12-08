"""Authenticated browser transport. Radio and NRL protocols remain unchanged."""
from copy import deepcopy
from collections import deque
from hashlib import sha256
import json
import secrets
import select
import threading
from time import monotonic, time
from urllib.parse import parse_qs, urlsplit

# Lazy imports allow older command-line installations to retain HTTP fallback.
MAX_MESSAGE = 4096


class ControlSession:
    def __init__(self, handler):
        self.handler = handler
        self.id = secrets.token_hex(24)
        self.identity = (handler.session_cookie, handler.headers.get('Cookie', ''))
        self.tokens = {}
        self.transmissions = deque(maxlen=64)
        self.lock = threading.Lock()
        self.closed = False
        self.audio = False

    def remember(self, token, live):
        with self.lock:
            if self.closed:
                live.request('tx-stop', token)
            else:
                self.tokens[token] = live
                self.transmissions.append(sha256(token.encode()).hexdigest())
                while len(self.tokens) > 16:
                    self.tokens.pop(next(iter(self.tokens)))

    def release(self):
        with self.lock:
            tokens, self.tokens = self.tokens, {}
        for token, live in tokens.items():
            live.request('tx-stop', token)

    def finish(self):
        with self.lock:
            self.closed = True
        self.release()


def registry(server):
    # All registry accesses use this process-wide lock, including initial creation.
    with REGISTRY_LOCK:
        if not hasattr(server, 'socket_sessions'):
            server.socket_sessions = {}
        return server.socket_sessions


REGISTRY_LOCK = threading.Lock()


def serve(handler):
    """Upgrade the already authenticated HTTP request and run one bounded socket."""
    try:
        from wsproto import WSConnection, ConnectionType
        from wsproto.utilities import LocalProtocolError, RemoteProtocolError
        from wsproto.events import AcceptConnection, Request, TextMessage, BytesMessage, Ping, CloseConnection
    except ImportError:
        handler.send_error(501, 'Install requirements.txt to enable WebSocket')
        return
    if (handler.headers.get('Origin') != handler.origin or
            handler.headers.get('Sec-Fetch-Site') not in (None, 'same-origin') or
            handler.headers.get('Upgrade', '').lower() != 'websocket'):
        handler.send_error(403)
        return
    options = parse_qs(urlsplit(handler.path).query)
    audio = options.get('channel') == ['audio']
    if options.get('channel', ['control']) not in (['audio'], ['control']):
        handler.send_error(400)
        return
    sessions = registry(handler.server)
    control = None
    with REGISTRY_LOCK:
        if audio:
            control = sessions.get(options.get('owner', [''])[0])
            if (not control or control.closed or control.audio or
                    control.identity != (handler.session_cookie, handler.headers.get('Cookie', ''))):
                handler.send_error(403)
                return
            control.audio = True
        elif len(sessions) >= 32:
            handler.send_error(503)
            return
        else:
            control = ControlSession(handler)
            sessions[control.id] = control
    upgraded = False
    close_reason = 'peer-eof'
    stale_reported = set()
    diagnostics_at = monotonic()
    diagnostics_count = 0

    def trace(event, **fields):
        # Diagnostics must never break control or PTT on legacy consoles or a
        # closed/full log pipe. JSON escapes keep the output encoding-independent.
        try:
            print(json.dumps({'component': 'browser-transport', 'event': event,
                              'connection': control.id[:8], 'channel': 'audio' if audio else 'control',
                              'role': 'operator' if handler.operator_request else 'panel',
                              **fields}, ensure_ascii=True), flush=True)
        except (OSError, ValueError, TypeError):
            pass

    def drop_stale(token_hash):
        # At most one metadata record per ended press; never record microphone bytes.
        if token_hash not in stale_reported:
            if len(stale_reported) >= 64:
                stale_reported.clear()
            stale_reported.add(token_hash)
            trace('stale-audio-dropped', session=token_hash[:8])

    try:
        ws = WSConnection(ConnectionType.SERVER)
        ws.initiate_upgrade_connection([(k.lower().encode('ascii'), v.encode('latin1')) for k, v in handler.headers.items()], handler.path)
        if not any(isinstance(e, Request) for e in ws.events()):
            handler.send_error(400)
            return
        handler.wfile.write(ws.send(AcceptConnection()))
        handler.wfile.flush()
        handler.close_connection = True
        upgraded = True
        trace('opened')
        handler.connection.settimeout(2)

        def send(data):
            handler.connection.sendall(ws.send(TextMessage(data=json.dumps(data, ensure_ascii=False, separators=(',', ':')))))

        send({'type': 'ready', 'connection': control.id, 'channel': 'audio' if audio else 'control'})
        last_state = None
        checked = heartbeat = last_peer = monotonic()
        parts, length = [], 0
        while not control.closed:
            now = monotonic()
            if getattr(handler, 'auth_expiry', None) is not None and time() >= handler.auth_expiry:
                close_reason = 'login-expired'
                handler.connection.sendall(ws.send(CloseConnection(code=1008, reason='Login expired')))
                break
            if now - last_peer > 15:
                close_reason = 'peer-heartbeat-timeout'
                break
            if not audio and now - checked >= .02:
                checked = now
                with handler.socket_context():
                    state = handler.live_snapshot()
                encoded = json.dumps(state, ensure_ascii=False, separators=(',', ':'))
                if encoded != last_state:
                    send({'type': 'state', 'state': state, 'server_time': time()})
                    last_state = encoded
            if now - heartbeat >= 5:
                send({'type': 'heartbeat', 'server_time': time()})
                handler.connection.sendall(ws.send(Ping(payload=b'alive')))
                heartbeat = now
            pending = getattr(handler.connection, 'pending', lambda: 0)()
            if not pending and not select.select([handler.connection], [], [], .02)[0]:
                continue
            data = handler.rfile.read1(4096)
            if not data:
                break
            ws.receive_data(data)
            for event in ws.events():
                last_peer = monotonic()
                if isinstance(event, Ping):
                    handler.connection.sendall(ws.send(event.response()))
                elif isinstance(event, CloseConnection):
                    close_reason = f'peer-close-{event.code}'
                    handler.connection.sendall(ws.send(event.response()))
                    return
                elif isinstance(event, (TextMessage, BytesMessage)):
                    parts.append(event.data)
                    length += len(event.data)
                    if length > MAX_MESSAGE:
                        handler.connection.sendall(ws.send(CloseConnection(code=1009, reason='Message too large')))
                        return
                    if not event.message_finished:
                        continue
                    payload = (b''.join(parts) if isinstance(event, BytesMessage) else ''.join(parts))
                    parts, length = [], 0
                    if audio:
                        if not isinstance(payload, bytes) or not 116 <= len(payload) <= 616 or (len(payload) - 16) % 100:
                            raise ValueError('Invalid audio record')
                        token = payload[:16].hex()
                        token_hash = sha256(token.encode()).hexdigest()
                        with control.lock:
                            live = control.tokens.get(token)
                            known_press = token_hash in control.transmissions
                        with handler.socket_context():
                            if live is None or live is not handler.server.live:
                                if known_press:
                                    drop_stale(token_hash)
                                    continue
                                raise ValueError('PTT session expired')
                            frames = [payload[i:i+100] for i in range(16, len(payload), 100)]
                            error = live.request('tx-audio', (token, frames))
                        if error:
                            # HTTP stop may finish before the control socket removes
                            # its token. Old audio must not close a newer press.
                            if (error == 'PTT 已释放，请重新按下' and known_press and
                                    getattr(live, 'snapshot', {}).get('tx_session') != token_hash):
                                with control.lock:
                                    control.tokens.pop(token, None)
                                drop_stale(token_hash)
                                continue
                            close_reason = 'audio-rejected'
                            trace('audio-rejected', session=token_hash[:8], error=error)
                            send({'type': 'audio-error', 'error': error})
                            return
                    else:
                        if not isinstance(payload, str):
                            raise ValueError('Control messages must be JSON')
                        message = json.loads(payload)
                        if not isinstance(message, dict) or not isinstance(message.get('id'), int):
                            raise ValueError('Invalid command')
                        if message.get('probe') is True:
                            if monotonic() - getattr(control, 'last_probe', -100) >= 4:
                                control.last_probe = monotonic()
                                send({'type': 'probe', 'id': message['id'], 'server_time': time()})
                            continue
                        if 'diagnostic' in message:
                            details = message['diagnostic']
                            if not isinstance(details, dict):
                                continue
                            stamp = monotonic()
                            if stamp - diagnostics_at >= 1:
                                diagnostics_at, diagnostics_count = stamp, 0
                            diagnostics_count += 1
                            if diagnostics_count > 20:
                                continue
                            safe = {}
                            for key in ('event', 'phase', 'reason', 'error', 'session', 'control', 'mic_state', 'end_reason'):
                                value = details.get(key)
                                if isinstance(value, str):
                                    safe[key] = value[:8 if key == 'session' else 160 if key in ('phase', 'reason') else 32]
                            for key in ('online', 'host_fresh', 'busy', 'tx', 'tx_confirmed'):
                                if type(details.get(key)) is bool:
                                    safe[key] = details[key]
                            value = details.get('elapsed_ms')
                            if type(value) in (int, float) and 0 <= value <= 86400000:
                                safe['elapsed_ms'] = round(value)
                            trace('client-diagnostic', details=safe)
                            continue
                        result = []
                        handler._socket_reply = lambda body, code=200: result.append((body, code))
                        original = handler.headers
                        handler.headers = deepcopy(original)
                        if 'X-Softhead-Context' in handler.headers:
                            del handler.headers['X-Softhead-Context']
                        context = message.get('context')
                        if context is not None:
                            if not isinstance(context, str) or len(context) > 128 or '\r' in context or '\n' in context:
                                raise ValueError('Invalid context')
                            handler.headers['X-Softhead-Context'] = context
                        try:
                            with handler.socket_context():
                                if message.get('action') == 'tx-start' and not control.audio:
                                    handler.json_reply({'error': '音频长连接尚未就绪，未发送 PTT'}, 409)
                                else:
                                    handler.handle_live_action(message)
                                if message.get('action') == 'tx-start' and result and result[-1][1] == 200 and not result[-1][0].get('error'):
                                    control.remember(message['value'], handler.server.live)
                                if message.get('action') == 'tx-stop' and result and result[-1][1] == 200:
                                    with control.lock:
                                        control.tokens.pop(message.get('value'), None)
                        finally:
                            handler.headers = original
                            del handler._socket_reply
                        body, code = result[-1] if result else ({'error': 'No command result'}, 500)
                        if message.get('action') in ('tx-start', 'tx-stop'):
                            trace('command-result', action=message['action'], status=code,
                                  error=body.get('error'),
                                  session=sha256(str(message.get('value', '')).encode()).hexdigest()[:8])
                        send({'type': 'reply', 'id': message['id'], 'status': code, **body})
    except (OSError, ValueError, KeyError, TypeError, LocalProtocolError, RemoteProtocolError) as error:
        close_reason = type(error).__name__
        trace('transport-error', error_type=type(error).__name__, errno=getattr(error, 'errno', None),
              reason=str(error)[:120] if isinstance(error, ValueError) else None)
    finally:
        if not upgraded:
            handler.close_connection = True
        # Release ownership and unregister before any diagnostic output. Even a
        # failed release must not leave the socket registry occupied forever.
        try:
            control.finish()
        finally:
            with REGISTRY_LOCK:
                if audio:
                    control.audio = False
                else:
                    sessions.pop(control.id, None)
        if upgraded:
            trace('closed', reason=close_reason)
