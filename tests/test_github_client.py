import httpx
import pytest
import uuid

from app.connectors.base import ConnectionContext
from app.connectors.errors import AuthError, ConnectorError, ProviderDataError, RateLimitError
from app.connectors.github import GitHubClient, GitHubConnector


def _client(handler) -> GitHubClient:
    return GitHubClient(token="test-token", transport=httpx.MockTransport(handler))


def test_pagination_follows_next_links_and_dedupes_nothing() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("page") == "2":
            return httpx.Response(
                200, json=[{"id": 3}, {"id": 2}]  # repeated item across pages
            )
        return httpx.Response(
            200,
            json=[{"id": 1}, {"id": 2}],
            headers={
                "link": '<https://api.github.com/items?page=2>; rel="next", '
                '<https://api.github.com/items?page=2>; rel="last"'
            },
        )

    with _client(handler) as client:
        items = list(client.paginate("/items"))

    # All pages loaded; dedup of repeated items is a persistence concern.
    assert [i["id"] for i in items] == [1, 2, 3, 2]


def test_pagination_unwraps_envelope_payloads() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"total_count": 2, "repositories": [{"id": 1}, {"id": 2}]}
        )

    with _client(handler) as client:
        items = list(client.paginate("/installation/repositories"))

    assert [i["id"] for i in items] == [1, 2]


def test_401_raises_auth_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"message": "bad credentials"})

    with _client(handler) as client, pytest.raises(AuthError):
        list(client.paginate("/items"))


def test_403_with_exhausted_rate_limit_raises_rate_limit(monkeypatch) -> None:
    monkeypatch.setattr("app.connectors.github.time.time", lambda: 1729999970.0)
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403,
            json={"message": "API rate limit exceeded"},
            headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1730000000"},
        )

    with _client(handler) as client, pytest.raises(RateLimitError) as exc_info:
        list(client.paginate("/items"))
    assert exc_info.value.retry_after == 30.0


def test_expired_rate_limit_reset_does_not_produce_negative_delay(monkeypatch) -> None:
    monkeypatch.setattr("app.connectors.github.time.time", lambda: 1730000001.0)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403,
            headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1730000000"},
        )

    with _client(handler) as client, pytest.raises(RateLimitError) as exc_info:
        list(client.paginate("/items"))
    assert exc_info.value.retry_after == 0.0


def test_429_carries_retry_after() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429, json={"message": "secondary rate limit"}, headers={"retry-after": "30"}
        )

    with _client(handler) as client, pytest.raises(RateLimitError) as exc_info:
        list(client.paginate("/items"))
    assert exc_info.value.retry_after == 30.0


@pytest.mark.parametrize("status_code", [401, 403])
def test_member_access_distinguishes_revoked_token_from_limited_visibility(status_code) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/installation/repositories":
            return httpx.Response(200, json={
                "repositories": [{"id": 1, "full_name": "org/repo",
                                  "owner": {"type": "Organization", "login": "org"}}],
                "total_count": 1,
            })
        if request.url.path == "/orgs/org/members":
            return httpx.Response(status_code, json={"message": "unavailable"})
        return httpx.Response(200, json=[])

    connector = GitHubConnector("token", transport=httpx.MockTransport(handler))
    context = ConnectionContext(tenant_id=uuid.uuid4(), connection_id=uuid.uuid4())
    if status_code == 401:
        with pytest.raises(AuthError):
            connector.fetch_snapshot(context)
    else:
        payload = connector.fetch_snapshot(context)
        assert any("Org members not visible" in note for note in payload["coverage_notes"])


@pytest.mark.parametrize(
    "link",
    [
        '<https://other.invalid/items?page=2>; rel="next"',
        '<https://api.github.com/items>; rel="next"',
    ],
)
def test_pagination_rejects_external_or_repeated_next_links(link) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[{"id": 1}], headers={"link": link})

    with _client(handler) as client, pytest.raises(ProviderDataError):
        list(client.paginate("/items"))


def test_github_server_errors_are_classified_as_connector_failures() -> None:
    with _client(lambda request: httpx.Response(503)) as client:
        with pytest.raises(ConnectorError, match="503"):
            client.get("/items")
