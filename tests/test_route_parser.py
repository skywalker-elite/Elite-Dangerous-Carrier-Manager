import gc
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

import decos
import route_parser


def test_search_systems_retries_failure_and_caches_success(monkeypatch):
    monkeypatch.setattr(decos, 'time', SimpleNamespace(time=lambda: 100.0))
    systems = [{'id64': 10477373803, 'name': 'Sol'}]
    http_client = Mock()
    http_client.get.side_effect = [
        httpx.Response(503),
        httpx.Response(200, json={'min_max': systems}),
    ]
    monkeypatch.setattr(route_parser, 'HTTP_CLIENT', http_client)

    with pytest.raises(route_parser.SpanshError, match='503'):
        route_parser.searchSystems('Sol')

    assert route_parser.searchSystems('Sol') == systems
    assert route_parser.searchSystems('Sol') == systems
    assert http_client.get.call_count == 2


def test_plot_route_shares_an_in_flight_result_for_identical_routes(monkeypatch):
    request_started = Event()
    finish_request = Event()
    route = ('111', '222', 25000, 25000, 5000)
    other_route = ('111', '333', 25000, 25000, 5000)

    def post(url, *, data):
        if data['destinations'] == '222':
            request_started.set()
            assert finish_request.wait(5)
        return httpx.Response(202, json={'job': f"job-{data['destinations']}"})

    http_client = Mock()
    http_client.post.side_effect = post
    monkeypatch.setattr(route_parser, 'HTTP_CLIENT', http_client)

    # Collect any Tk objects from earlier tests on their owning thread.
    gc.collect()
    with ThreadPoolExecutor(max_workers=3) as executor:
        first = executor.submit(route_parser.plotRoute, *route)
        try:
            assert request_started.wait(5)
            duplicate = executor.submit(route_parser.plotRoute, *route)
            other = executor.submit(route_parser.plotRoute, *other_route)
            assert other.result(timeout=5) == 'job-333'
            with pytest.raises(TimeoutError):
                duplicate.result(timeout=0.1)
        finally:
            finish_request.set()
        assert first.result(timeout=5) == 'job-222'
        assert duplicate.result(timeout=5) == 'job-222'

    assert http_client.post.call_count == 2
