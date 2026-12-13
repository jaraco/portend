import contextlib
import errno
import socket

import pytest
from tempora import timing

import portend


def socket_infos():
    """
    Generate addr infos for connections to localhost
    """
    host = None  # all available interfaces
    port = portend.find_available_local_port()
    family = socket.AF_UNSPEC
    socktype = socket.SOCK_STREAM
    proto = 0
    flags = socket.AI_PASSIVE
    return socket.getaddrinfo(host, port, family, socktype, proto, flags)


def id_for_info(info):
    (af,) = info[:1]
    return str(af)


def build_addr_infos():
    params = list(socket_infos())
    ids = list(map(id_for_info, params))
    return locals()


@pytest.fixture(**build_addr_infos())
def listening_addr(request):
    af, socktype, proto, _canonname, sa = request.param
    sock = socket.socket(af, socktype, proto)
    sock.bind(sa)
    sock.listen(5)
    with contextlib.closing(sock):
        yield sa


@pytest.fixture(**build_addr_infos())
def nonlistening_addr(request):
    *_, sa = request.param
    return sa


@pytest.fixture
def immediate_timeout(monkeypatch):
    monkeypatch.setattr(timing.Timer, 'expired', lambda: True)


class TestChecker:
    def test_check_port_listening(self, listening_addr):
        with pytest.raises(portend.PortNotFree):
            portend.Checker().assert_free(listening_addr)

    def test_check_port_nonlistening(self, nonlistening_addr):
        portend.Checker().assert_free(nonlistening_addr)

    def test_free_with_immediate_timeout(self, nonlistening_addr, immediate_timeout):
        host, port = nonlistening_addr[:2]
        portend.free(host, port, timeout=1.0)

    def test_free_with_timeout(self, listening_addr):
        host, port = listening_addr[:2]
        with pytest.raises(portend.Timeout):
            portend.free(host, port, timeout=0.3)

    def test_occupied_with_immediate_timeout(self, listening_addr, immediate_timeout):
        host, port = listening_addr[:2]
        portend.occupied(host, port, timeout=1.0)


def test_main(listening_addr):
    target = portend.HostPort.from_addr(listening_addr)
    portend._main([target, 'occupied'])


def test_main_timeout(listening_addr):
    target = portend.HostPort.from_addr(listening_addr)
    with pytest.raises(SystemExit):
        portend._main([target, 'free', '-t', '0.1'])


class TestUnsupportedAddressFamily:
    def test_free_ignores_unsupported_ipv6_family(self, monkeypatch):
        """Issue #19: localhost resolving to ::1 on a kernel without IPv6."""
        free_port = portend.find_available_local_port()
        real_socket = socket.socket

        monkeypatch.setattr(
            socket,
            'getaddrinfo',
            lambda *args, **kwargs: [
                (
                    socket.AF_INET,
                    socket.SOCK_STREAM,
                    socket.IPPROTO_TCP,
                    '',
                    ('127.0.0.1', free_port),
                ),
                (
                    socket.AF_INET6,
                    socket.SOCK_STREAM,
                    socket.IPPROTO_TCP,
                    '',
                    ('::1', free_port, 0, 0),
                ),
            ],
        )

        def ipv4_only_socket(family=-1, type=-1, proto=-1, fileno=None):
            if family == socket.AF_INET6:
                raise OSError(
                    errno.EAFNOSUPPORT,
                    'Address family not supported by protocol',
                )
            return real_socket(family, type, proto, fileno)

        monkeypatch.setattr(socket, 'socket', ipv4_only_socket)

        portend.Checker().assert_free('localhost', free_port)
        portend.free('localhost', free_port, timeout=0.2)

    def test_occupied_detects_ipv4_when_ipv6_first_and_unsupported(self, monkeypatch):
        real_socket = socket.socket
        with contextlib.closing(
            real_socket(socket.AF_INET, socket.SOCK_STREAM)
        ) as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen(5)
            port = listener.getsockname()[1]

            monkeypatch.setattr(
                socket,
                'getaddrinfo',
                lambda *args, **kwargs: [
                    (
                        socket.AF_INET6,
                        socket.SOCK_STREAM,
                        socket.IPPROTO_TCP,
                        '',
                        ('::1', port, 0, 0),
                    ),
                    (
                        socket.AF_INET,
                        socket.SOCK_STREAM,
                        socket.IPPROTO_TCP,
                        '',
                        ('127.0.0.1', port),
                    ),
                ],
            )

            def ipv4_only_socket(family=-1, type=-1, proto=-1, fileno=None):
                if family == socket.AF_INET6:
                    raise OSError(
                        errno.EAFNOSUPPORT,
                        'Address family not supported by protocol',
                    )
                return real_socket(family, type, proto, fileno)

            monkeypatch.setattr(socket, 'socket', ipv4_only_socket)

            with pytest.raises(portend.PortNotFree):
                portend.Checker().assert_free('localhost', port)
            portend.occupied('localhost', port, timeout=0.5)

    def test_socket_other_oserror_not_swallowed(self, monkeypatch):
        monkeypatch.setattr(
            socket,
            'getaddrinfo',
            lambda *args, **kwargs: [
                (
                    socket.AF_INET,
                    socket.SOCK_STREAM,
                    socket.IPPROTO_TCP,
                    '',
                    ('127.0.0.1', 8080),
                ),
            ],
        )

        for err in (
            OSError(errno.EMFILE, 'Too many open files'),
            OSError('no errno'),
        ):
            monkeypatch.setattr(
                socket,
                'socket',
                lambda *args, _err=err, **kwargs: (_ for _ in ()).throw(_err),
            )
            with pytest.raises(OSError) as exc_info:
                portend.Checker().assert_free('localhost', 8080)
            assert exc_info.value is err

    def test_find_available_local_port_skips_unsupported_family(self, monkeypatch):
        real_socket = socket.socket
        monkeypatch.setattr(
            socket,
            'getaddrinfo',
            lambda *args, **kwargs: [
                (
                    socket.AF_INET6,
                    socket.SOCK_STREAM,
                    socket.IPPROTO_TCP,
                    '',
                    ('::1', 0, 0, 0),
                ),
                (
                    socket.AF_INET,
                    socket.SOCK_STREAM,
                    socket.IPPROTO_TCP,
                    '',
                    ('127.0.0.1', 0),
                ),
            ],
        )

        def ipv4_only_socket(family=-1, type=-1, proto=-1, fileno=None):
            if family == socket.AF_INET6:
                raise OSError(
                    errno.EAFNOSUPPORT,
                    'Address family not supported by protocol',
                )
            return real_socket(family, type, proto, fileno)

        monkeypatch.setattr(socket, 'socket', ipv4_only_socket)

        port = portend.find_available_local_port()
        assert 0 < port < 65536

    def test_find_available_local_port_skips_unavailable_bind_addr(self, monkeypatch):
        real_socket = socket.socket
        bound = []
        closed = []

        class UnavailableV6Stub:
            def bind(self, address):
                bound.append(address)
                raise OSError(
                    errno.EADDRNOTAVAIL,
                    'Cannot assign requested address',
                )

            def close(self):
                closed.append(True)

        monkeypatch.setattr(
            socket,
            'getaddrinfo',
            lambda *args, **kwargs: [
                (
                    socket.AF_INET6,
                    socket.SOCK_STREAM,
                    socket.IPPROTO_TCP,
                    '',
                    ('::1', 0, 0, 0),
                ),
                (
                    socket.AF_INET,
                    socket.SOCK_STREAM,
                    socket.IPPROTO_TCP,
                    '',
                    ('127.0.0.1', 0),
                ),
            ],
        )

        def stub_v6_socket(family=-1, type=-1, proto=-1, fileno=None):
            if family == socket.AF_INET6:
                return UnavailableV6Stub()
            return real_socket(family, type, proto, fileno)

        monkeypatch.setattr(socket, 'socket', stub_v6_socket)

        port = portend.find_available_local_port()
        assert 0 < port < 65536
        assert bound == [('::1', 0, 0, 0)]
        assert closed == [True]

    def test_find_available_local_port_reraises_when_all_bind_unavailable(
        self, monkeypatch
    ):
        closed = []

        class UnavailableStub:
            def bind(self, address):
                raise OSError(
                    errno.EADDRNOTAVAIL,
                    'Cannot assign requested address',
                )

            def close(self):
                closed.append(True)

        monkeypatch.setattr(
            socket,
            'getaddrinfo',
            lambda *args, **kwargs: [
                (
                    socket.AF_INET6,
                    socket.SOCK_STREAM,
                    socket.IPPROTO_TCP,
                    '',
                    ('::1', 0, 0, 0),
                ),
            ],
        )
        monkeypatch.setattr(socket, 'socket', lambda *args, **kwargs: UnavailableStub())

        with pytest.raises(OSError) as exc_info:
            portend.find_available_local_port()
        assert exc_info.value.errno == errno.EADDRNOTAVAIL
        assert closed == [True]

    def test_find_available_local_port_reraises_when_all_unsupported(self, monkeypatch):
        monkeypatch.setattr(
            socket,
            'getaddrinfo',
            lambda *args, **kwargs: [
                (
                    socket.AF_INET6,
                    socket.SOCK_STREAM,
                    socket.IPPROTO_TCP,
                    '',
                    ('::1', 0, 0, 0),
                ),
            ],
        )

        def unsupported_socket(*args, **kwargs):
            raise OSError(
                errno.EAFNOSUPPORT,
                'Address family not supported by protocol',
            )

        monkeypatch.setattr(socket, 'socket', unsupported_socket)

        with pytest.raises(OSError) as exc_info:
            portend.find_available_local_port()
        assert exc_info.value.errno == errno.EAFNOSUPPORT

    def test_find_available_local_port_reraises_other_oserror(self, monkeypatch):
        monkeypatch.setattr(
            socket,
            'getaddrinfo',
            lambda *args, **kwargs: [
                (
                    socket.AF_INET,
                    socket.SOCK_STREAM,
                    socket.IPPROTO_TCP,
                    '',
                    ('127.0.0.1', 0),
                ),
            ],
        )

        def failing_socket(*args, **kwargs):
            raise OSError(errno.EMFILE, 'Too many open files')

        monkeypatch.setattr(socket, 'socket', failing_socket)

        with pytest.raises(OSError) as exc_info:
            portend.find_available_local_port()
        assert exc_info.value.errno == errno.EMFILE

    def test_find_available_local_port_reraises_other_bind_error_and_closes(
        self, monkeypatch
    ):
        real_socket = socket.socket
        created = []

        class FailingBindSocket(real_socket):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                created.append(self)

            def bind(self, address):
                raise OSError(errno.EACCES, 'Permission denied')

        monkeypatch.setattr(
            socket,
            'getaddrinfo',
            lambda *args, **kwargs: [
                (
                    socket.AF_INET,
                    socket.SOCK_STREAM,
                    socket.IPPROTO_TCP,
                    '',
                    ('127.0.0.1', 0),
                ),
            ],
        )
        monkeypatch.setattr(socket, 'socket', FailingBindSocket)

        with pytest.raises(OSError) as exc_info:
            portend.find_available_local_port()
        assert exc_info.value.errno == errno.EACCES
        assert len(created) == 1
        assert created[0].fileno() == -1

    def test_find_available_local_port_empty_addrinfo(self, monkeypatch):
        monkeypatch.setattr(socket, 'getaddrinfo', lambda *args, **kwargs: [])

        with pytest.raises(OSError, match='empty list'):
            portend.find_available_local_port()
