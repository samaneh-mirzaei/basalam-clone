from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient

from app.api.dependencies import SessionDep
from app.data.session import get_session


def test_session_is_released_before_body_transmission():
    """A blocked network send must not hold a request transaction open."""
    events = []

    def session():
        events.append("opened")
        try:
            yield object()
        finally:
            events.append("closed")

    app = FastAPI()
    app.dependency_overrides[get_session] = session

    @app.get("/probe")
    def probe(db: SessionDep):
        async def body():
            assert events == ["opened", "closed"]
            yield b"materialized response"

        return StreamingResponse(body())

    with TestClient(app) as client:
        assert client.get("/probe").content == b"materialized response"
