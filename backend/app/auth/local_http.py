"""Outer ASGI boundary: actual listener/peer, Host, Origin, maintenance lifetime."""
import ipaddress
import threading

from fastapi.responses import JSONResponse
from starlette.requests import Request

from app.auth.service import check_origin
from app.core.errors import AppError, new_request_id


class LocalBoundary:
    def __init__(self, app, *, port, testing=False):
        self.app, self.port, self.testing = app, port, testing
        self._lock, self._active, self._maintenance = threading.Lock(), 0, False

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        entered = False
        maintenance = request.url.path in {'/api/v1/system/demo/reset', '/api/v1/privacy/delete-request'}
        business = request.url.path.startswith('/api/v1/')
        async def secure_send(message):
            if message['type'] == 'http.response.start':
                headers = list(message.get('headers', []))
                headers = [(k, v) for k, v in headers if k.lower() not in {b'referrer-policy', b'x-content-type-options'}]
                headers.append((b'referrer-policy', b'no-referrer'))
                headers.append((b'x-content-type-options', b'nosniff'))
                if business:
                    cache_values = [v.decode('latin-1') for k, v in headers if k.lower() == b'cache-control']
                    directives = []
                    for value in cache_values:
                        directives.extend(part.strip() for part in value.split(',') if part.strip())
                    headers = [(k, v) for k, v in headers if k.lower() != b'cache-control']
                    if not any(part.lower() == 'no-store' for part in directives):
                        directives.append('no-store')
                    headers.append((b'cache-control', ', '.join(directives).encode('latin-1')))
                message['headers'] = headers
            await send(message)
        try:
            if request.headers.getlist('host') != [f'127.0.0.1:{self.port}']:
                raise AppError('HOST_REJECTED', 'Host 与本机监听地址不符', 400)
            peer = scope.get('client')
            try:
                loopback = peer is not None and ipaddress.ip_address(peer[0]).is_loopback
            except ValueError:
                loopback = False
            server = scope.get('server')
            if not self.testing and (not loopback or server != ('127.0.0.1', self.port)):
                raise AppError('HOST_REJECTED', '只接受本机连接', 400)
            check_origin(request)
            if request.headers.get('sec-fetch-site') not in {None, 'same-origin', 'none'}:
                raise AppError('ORIGIN_REJECTED', '请求来源不被允许', 403)
            if request.headers.getlist('x-workspace-profile'):
                raise AppError('VALIDATION_ERROR', '不支持外部身份选择', 422)
            if business:
                with self._lock:
                    if self._maintenance or (maintenance and self._active):
                        raise AppError('WORKSPACE_BUSY', '工作区正在使用，请稍后重试', 409)
                    self._active += 1
                    self._maintenance = maintenance
                    entered = True
            # ASGI return includes streamed bodies and response background tasks.
            await self.app(scope, receive, secure_send)
        except AppError as exc:
            response = JSONResponse(status_code=exc.status_code,
                content={'code': exc.code, 'message': exc.message, 'request_id': new_request_id(), 'detail': exc.detail},
                headers={'Cache-Control': 'no-store', **getattr(exc, 'headers', {})})
            await response(scope, receive, secure_send)
        finally:
            if entered:
                with self._lock:
                    self._active -= 1
                    if maintenance:
                        self._maintenance = False
