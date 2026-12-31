from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from trading_bot.robinhood_mcp.sdk_transport import (
    _ALLOWED_TOOL_NAMES,
    ROBINHOOD_TRADING_MCP_URL,
    RobinhoodMcpEventLoopError,
    RobinhoodMcpStreamableHttpTransport,
    RobinhoodMcpStructuredResultError,
    RobinhoodMcpToolCallError,
    RobinhoodMcpToolUnavailableError,
    _require_loopback_redirect_uri,
    _require_review_read_tools,
    _structured_result,
    create_robinhood_oauth_factory,
)


def test_test_transport_calls_only_exact_public_tool_names() -> None:
    calls: list[tuple[str, dict[str, object]]] = []

    async def caller(
        tool_name: str,
        arguments: dict[str, object],
    ) -> dict[str, object]:
        calls.append((tool_name, dict(arguments)))
        return {"data": {"ok": True}}

    transport = RobinhoodMcpStreamableHttpTransport.for_test(caller)

    assert transport.get_equity_historicals({"symbols": ["SPY"]})["data"] == {
        "ok": True
    }
    assert transport.review_equity_order({"symbol": "SPY"})["data"] == {"ok": True}
    assert transport.get_equity_quotes({"symbols": ["SPY"]})["data"] == {"ok": True}
    assert transport.get_equity_orders({"account_number": "agent"})["data"] == {
        "ok": True
    }
    assert [name for name, _ in calls] == [
        "get_equity_historicals",
        "review_equity_order",
        "get_equity_quotes",
        "get_equity_orders",
    ]


def test_blocking_transport_rejects_active_event_loop() -> None:
    async def caller(
        tool_name: str,
        arguments: dict[str, object],
    ) -> dict[str, object]:
        del tool_name, arguments
        return {"data": {}}

    transport = RobinhoodMcpStreamableHttpTransport.for_test(caller)

    async def inside_loop() -> None:
        with pytest.raises(RobinhoodMcpEventLoopError):
            transport.get_equity_quotes({"symbols": ["SPY"]})

    asyncio.run(inside_loop())


def test_structured_result_requires_success_and_mapping() -> None:
    ok = SimpleNamespace(is_error=False, structured_content={"data": {"x": 1}})
    assert _structured_result("get_equity_quotes", ok) == {"data": {"x": 1}}

    with pytest.raises(RobinhoodMcpToolCallError):
        _structured_result(
            "get_equity_quotes",
            SimpleNamespace(is_error=True, structured_content=None),
        )
    with pytest.raises(RobinhoodMcpStructuredResultError):
        _structured_result(
            "get_equity_quotes",
            SimpleNamespace(is_error=False, structured_content=None),
        )
    with pytest.raises(RobinhoodMcpToolUnavailableError):
        _structured_result(
            "not_allowed",
            SimpleNamespace(is_error=False, structured_content={}),
        )


def test_tool_inventory_requires_all_four_tools_and_bounded_pagination() -> None:
    class Client:
        def __init__(self) -> None:
            self.calls: list[str | None] = []

        async def list_tools(self, *, cursor: str | None = None):
            self.calls.append(cursor)
            if cursor is None:
                return SimpleNamespace(
                    tools=[
                        SimpleNamespace(name="get_equity_historicals"),
                        SimpleNamespace(name="review_equity_order"),
                        SimpleNamespace(name="get_equity_quotes"),
                    ],
                    next_cursor="page-2",
                )
            return SimpleNamespace(
                tools=[SimpleNamespace(name="get_equity_orders")],
                next_cursor=None,
            )

    client = Client()
    asyncio.run(_require_review_read_tools(client))
    assert client.calls == [None, "page-2"]


def test_tool_inventory_rejects_missing_or_repeated_cursor() -> None:
    class MissingClient:
        async def list_tools(self, *, cursor: str | None = None):
            del cursor
            return SimpleNamespace(
                tools=[SimpleNamespace(name="get_equity_quotes")],
                next_cursor=None,
            )

    with pytest.raises(RobinhoodMcpToolUnavailableError, match="unavailable"):
        asyncio.run(_require_review_read_tools(MissingClient()))

    class RepeatingClient:
        async def list_tools(self, *, cursor: str | None = None):
            del cursor
            return SimpleNamespace(
                tools=[
                    SimpleNamespace(name="review_equity_order"),
                    SimpleNamespace(name="get_equity_quotes"),
                ],
                next_cursor="same",
            )

    with pytest.raises(RobinhoodMcpToolUnavailableError, match="cursor repeated"):
        asyncio.run(_require_review_read_tools(RepeatingClient()))


def test_loopback_redirect_uri_is_fail_closed() -> None:
    assert (
        _require_loopback_redirect_uri("http://127.0.0.1:8765/callback")
        == "http://127.0.0.1:8765/callback"
    )
    assert (
        _require_loopback_redirect_uri("http://localhost:8765/callback")
        == "http://localhost:8765/callback"
    )
    for value in (
        "https://localhost:8765/callback",
        "http://example.com:8765/callback",
        "http://localhost/callback",
        "http://localhost:8765/",
        "http://user@localhost:8765/callback",
        "http://localhost:8765/callback?token=x",
    ):
        with pytest.raises(ValueError):
            _require_loopback_redirect_uri(value)


def test_oauth_factory_validates_storage_without_importing_optional_sdk() -> None:
    class Storage:
        async def get_tokens(self):
            return None

        async def set_tokens(self, value) -> None:
            del value

        async def get_client_info(self):
            return None

        async def set_client_info(self, value) -> None:
            del value

    async def redirect_handler(url: str) -> None:
        del url

    async def callback_handler():
        return object()

    factory = create_robinhood_oauth_factory(
        storage=Storage(),
        redirect_handler=redirect_handler,
        callback_handler=callback_handler,
        redirect_uri="http://127.0.0.1:8765/callback",
    )

    assert callable(factory)
    assert ROBINHOOD_TRADING_MCP_URL == "https://agent.robinhood.com/mcp/trading"


def test_oauth_factory_rejects_non_token_storage() -> None:
    async def redirect_handler(url: str) -> None:
        del url

    async def callback_handler():
        return object()

    with pytest.raises(TypeError, match="TokenStorage"):
        create_robinhood_oauth_factory(
            storage=object(),
            redirect_handler=redirect_handler,
            callback_handler=callback_handler,
            redirect_uri="http://127.0.0.1:8765/callback",
        )


def test_public_facade_and_allowlist_remain_exact() -> None:
    from trading_bot.robinhood_mcp.adapter import RobinhoodReviewReadTransport

    expected = {
        "review_equity_order",
        "get_equity_quotes",
        "get_equity_orders",
        "get_equity_historicals",
    }
    assert _ALLOWED_TOOL_NAMES == (
        "get_equity_historicals",
        "get_equity_orders",
        "get_equity_quotes",
        "review_equity_order",
    )
    assert {
        name
        for name in vars(RobinhoodMcpStreamableHttpTransport)
        if not name.startswith("_")
    } == expected | {"for_test"}
    assert {
        name for name in vars(RobinhoodReviewReadTransport) if not name.startswith("_")
    } == expected

    async def caller(name, arguments):
        raise AssertionError("nonpublic tool must not reach caller")

    transport = RobinhoodMcpStreamableHttpTransport.for_test(caller)
    with pytest.raises(RobinhoodMcpToolUnavailableError):
        transport._invoke("get_accounts", {})
    with pytest.raises(RobinhoodMcpToolUnavailableError):
        asyncio.run(transport._call_tool_once("get_accounts", {}))
    with pytest.raises(RobinhoodMcpToolUnavailableError):
        _structured_result("get_accounts", object())


@pytest.mark.parametrize("advertised", [False, True])
def test_internal_account_resolution_requires_account_inventory(advertised) -> None:
    class Client:
        async def list_tools(self, *, cursor=None):
            names = list(_ALLOWED_TOOL_NAMES)
            if advertised:
                names.append("get_accounts")
            return SimpleNamespace(
                tools=[SimpleNamespace(name=name) for name in names], next_cursor=None
            )

    if advertised:
        asyncio.run(_require_review_read_tools(Client(), require_accounts=True))
    else:
        with pytest.raises(RobinhoodMcpToolUnavailableError):
            asyncio.run(_require_review_read_tools(Client(), require_accounts=True))


@pytest.mark.parametrize("missing", _ALLOWED_TOOL_NAMES)
def test_inventory_missing_any_of_four_required_tools_fails(missing):
    class Client:
        async def list_tools(self, *, cursor=None):
            return SimpleNamespace(
                tools=[
                    SimpleNamespace(name=name)
                    for name in _ALLOWED_TOOL_NAMES
                    if name != missing
                ],
                next_cursor=None,
            )

    with pytest.raises(RobinhoodMcpToolUnavailableError, match="unavailable"):
        asyncio.run(_require_review_read_tools(Client()))


@pytest.mark.parametrize(
    "name",
    [
        "call_tool",
        "get_accounts",
        "get_option_historicals",
        "get_crypto_quotes",
        "place_equity_order",
        "cancel_equity_order",
        "place_option_order",
        "cancel_option_order",
        "exercise_option",
        "place_crypto_order",
        "cancel_crypto_order",
    ],
)
def test_forbidden_capabilities_never_reach_caller(name):
    async def caller(tool_name, arguments):
        raise AssertionError("forbidden capability reached provider")

    transport = RobinhoodMcpStreamableHttpTransport.for_test(caller)
    with pytest.raises(RobinhoodMcpToolUnavailableError):
        transport._invoke(name, {})
    with pytest.raises(RobinhoodMcpToolUnavailableError):
        asyncio.run(transport._call_tool_once(name, {}))
    assert not hasattr(transport, name)


def _make_mock_robinhood_oauth_env(
    *,
    refresh_handler,
    peer_tokens_after_refresh=None,
    initial_status: int = 401,
    initial_www_auth: str = 'Bearer error="invalid_token"',
):
    import json
    from urllib.parse import parse_qs, urlsplit

    import httpx2
    from mcp.shared.auth import (
        AuthorizationCodeResult,
        OAuthClientInformationFull,
        OAuthToken,
    )

    class _MemoryStorage:
        def __init__(self) -> None:
            self.tokens: OAuthToken | None = OAuthToken(
                access_token="expired-access-token",
                token_type="Bearer",
                expires_in=3600,
                scope="internal",
                refresh_token="stored-refresh-token",
            )
            self.client_info: OAuthClientInformationFull | None = (
                OAuthClientInformationFull(
                    client_id="rh-client-123",
                    client_name="Robinhood Trading",
                    redirect_uris=["http://127.0.0.1:8765/robinhood/callback"],
                    token_endpoint_auth_method="none",
                    grant_types=["authorization_code", "refresh_token"],
                    response_types=["code"],
                    issuer=ROBINHOOD_TRADING_MCP_URL,
                )
            )
            self.set_tokens_calls: list[str] = []

        async def get_tokens(self) -> OAuthToken | None:
            return self.tokens

        async def set_tokens(self, value: OAuthToken) -> None:
            self.tokens = value
            self.set_tokens_calls.append(value.access_token)

        async def get_client_info(self) -> OAuthClientInformationFull | None:
            return self.client_info

        async def set_client_info(self, value: OAuthClientInformationFull) -> None:
            self.client_info = value

    storage = _MemoryStorage()
    redirects: list[str] = []
    token_requests: list[dict[str, str]] = []
    mcp_auth_headers: list[str | None] = []
    captured_state: dict[str, str] = {}

    async def redirect_handler(url: str) -> None:
        redirects.append(url)
        qs = parse_qs(urlsplit(url).query)
        captured_state["state"] = qs["state"][0]

    async def callback_handler() -> AuthorizationCodeResult:
        return AuthorizationCodeResult(
            code="interactive-auth-code",
            state=captured_state["state"],
            iss=ROBINHOOD_TRADING_MCP_URL,
        )

    def http_handler(request: httpx2.Request) -> httpx2.Response:
        url = str(request.url)
        if url.endswith("/.well-known/oauth-protected-resource/mcp/trading"):
            return httpx2.Response(
                200,
                json={
                    "authorization_servers": [ROBINHOOD_TRADING_MCP_URL],
                    "bearer_methods_supported": ["header"],
                    "resource": ROBINHOOD_TRADING_MCP_URL,
                    "scopes_supported": ["internal"],
                },
            )
        if url.endswith("/.well-known/oauth-authorization-server/mcp/trading"):
            return httpx2.Response(
                200,
                json={
                    "authorization_endpoint": "https://robinhood.com/oauth",
                    "authorization_response_iss_parameter_supported": True,
                    "code_challenge_methods_supported": ["S256"],
                    "grant_types_supported": ["authorization_code", "refresh_token"],
                    "issuer": ROBINHOOD_TRADING_MCP_URL,
                    "registration_endpoint": "https://agent.robinhood.com/oauth/trading/register",
                    "response_types_supported": ["code"],
                    "scopes_supported": ["internal"],
                    "token_endpoint": "https://api.robinhood.com/oauth2/token/",
                    "token_endpoint_auth_methods_supported": ["none"],
                },
            )
        if url == "https://api.robinhood.com/oauth2/token/":
            body = parse_qs(request.content.decode("utf-8"))
            flat = {k: v[0] for k, v in body.items()}
            token_requests.append(flat)
            if flat.get("grant_type") == "refresh_token":
                resp = refresh_handler(flat)
                if peer_tokens_after_refresh is not None:
                    storage.tokens = peer_tokens_after_refresh
                return resp
            if flat.get("grant_type") == "authorization_code":
                return httpx2.Response(
                    200,
                    content=json.dumps(
                        {
                            "access_token": "interactive-fresh-token",
                            "token_type": "Bearer",
                            "expires_in": 769453,
                            "scope": "internal",
                            "refresh_token": "interactive-refresh-token",
                        }
                    ).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
            return httpx2.Response(400, json={"error": "unsupported_grant_type"})
        if url == ROBINHOOD_TRADING_MCP_URL:
            auth_hdr = request.headers.get("Authorization")
            mcp_auth_headers.append(auth_hdr)
            if auth_hdr in {
                "Bearer refreshed-access-token",
                "Bearer peer-refreshed-token",
                "Bearer interactive-fresh-token",
            }:
                return httpx2.Response(200, json={"ok": True})
            return httpx2.Response(
                initial_status,
                headers={"WWW-Authenticate": initial_www_auth},
                json={"error": "unauthorized"},
            )
        return httpx2.Response(404)

    factory = create_robinhood_oauth_factory(
        storage=storage,
        redirect_handler=redirect_handler,
        callback_handler=callback_handler,
        redirect_uri="http://127.0.0.1:8765/robinhood/callback",
    )
    return factory, storage, redirects, token_requests, mcp_auth_headers, http_handler


def test_oauth_401_silently_refreshes_without_browser_redirect() -> None:
    import json

    httpx2 = pytest.importorskip("httpx2")
    pytest.importorskip("mcp.client.auth")

    def refresh_ok(_params: dict[str, str]) -> httpx2.Response:
        return httpx2.Response(
            200,
            content=json.dumps(
                {
                    "access_token": "refreshed-access-token",
                    "token_type": "Bearer",
                    "expires_in": 769453,
                    "refresh_token": "rotated-refresh-token",
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )

    factory, storage, redirects, token_reqs, mcp_hdrs, handler = (
        _make_mock_robinhood_oauth_env(refresh_handler=refresh_ok)
    )

    async def _run() -> httpx2.Response:
        async with httpx2.AsyncClient(
            auth=factory(),
            transport=httpx2.MockTransport(handler),
        ) as client:
            return await client.post(ROBINHOOD_TRADING_MCP_URL, json={"ping": 1})

    resp = asyncio.run(_run())
    assert resp.status_code == 200
    assert redirects == []
    assert len(token_reqs) == 1
    assert token_reqs[0]["grant_type"] == "refresh_token"
    assert token_reqs[0]["refresh_token"] == "stored-refresh-token"
    assert mcp_hdrs == [
        "Bearer expired-access-token",
        "Bearer refreshed-access-token",
    ]
    assert storage.tokens is not None
    assert storage.tokens.access_token == "refreshed-access-token"
    assert storage.tokens.refresh_token == "rotated-refresh-token"
    assert storage.tokens.scope == "internal"


def test_oauth_401_adopts_peer_process_refreshed_token_on_rotation_race() -> None:
    httpx2 = pytest.importorskip("httpx2")
    auth_models = pytest.importorskip("mcp.shared.auth")
    pytest.importorskip("mcp.client.auth")

    peer_token = auth_models.OAuthToken(
        access_token="peer-refreshed-token",
        token_type="Bearer",
        expires_in=769453,
        scope="internal",
        refresh_token="peer-refresh-token",
    )

    factory, _storage, redirects, token_reqs, mcp_hdrs, handler = (
        _make_mock_robinhood_oauth_env(
            refresh_handler=lambda _p: httpx2.Response(
                400, json={"error": "invalid_grant"}
            ),
            peer_tokens_after_refresh=peer_token,
        )
    )

    async def _run() -> httpx2.Response:
        async with httpx2.AsyncClient(
            auth=factory(),
            transport=httpx2.MockTransport(handler),
        ) as client:
            return await client.post(ROBINHOOD_TRADING_MCP_URL, json={"ping": 1})

    resp = asyncio.run(_run())
    assert resp.status_code == 200
    assert redirects == []
    assert [req["grant_type"] for req in token_reqs] == ["refresh_token"]
    assert mcp_hdrs == [
        "Bearer expired-access-token",
        "Bearer peer-refreshed-token",
    ]


def test_oauth_401_falls_back_to_interactive_auth_when_refresh_rejected() -> None:
    httpx2 = pytest.importorskip("httpx2")
    pytest.importorskip("mcp.client.auth")

    factory, storage, redirects, token_reqs, mcp_hdrs, handler = (
        _make_mock_robinhood_oauth_env(
            refresh_handler=lambda _p: httpx2.Response(
                400, json={"error": "invalid_grant"}
            ),
        )
    )

    async def _run() -> httpx2.Response:
        async with httpx2.AsyncClient(
            auth=factory(),
            transport=httpx2.MockTransport(handler),
        ) as client:
            return await client.post(ROBINHOOD_TRADING_MCP_URL, json={"ping": 1})

    resp = asyncio.run(_run())
    assert resp.status_code == 200
    assert len(redirects) == 1
    assert [req["grant_type"] for req in token_reqs] == [
        "refresh_token",
        "authorization_code",
    ]
    assert mcp_hdrs[-1] == "Bearer interactive-fresh-token"
    assert storage.tokens is not None
    assert storage.tokens.access_token == "interactive-fresh-token"


def test_oauth_403_step_up_skips_refresh_and_runs_interactive_auth() -> None:
    httpx2 = pytest.importorskip("httpx2")
    pytest.importorskip("mcp.client.auth")

    factory, _storage, redirects, token_reqs, mcp_hdrs, handler = (
        _make_mock_robinhood_oauth_env(
            refresh_handler=lambda _p: (_ for _ in ()).throw(
                AssertionError("step-up must not call refresh_token")
            ),
            initial_status=403,
            initial_www_auth='Bearer error="insufficient_scope", scope="internal"',
        )
    )

    async def _run() -> httpx2.Response:
        async with httpx2.AsyncClient(
            auth=factory(),
            transport=httpx2.MockTransport(handler),
        ) as client:
            return await client.post(ROBINHOOD_TRADING_MCP_URL, json={"ping": 1})

    resp = asyncio.run(_run())
    assert resp.status_code == 200
    assert len(redirects) == 1
    assert [req["grant_type"] for req in token_reqs] == ["authorization_code"]
    assert mcp_hdrs[-1] == "Bearer interactive-fresh-token"
