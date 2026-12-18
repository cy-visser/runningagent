"""KMS credential caches are bounded (LRU) and never drop a lock that is held."""

import asyncio
import base64

from running_coach.integrations.trainingpeaks import credentials


def test_credential_caches_are_bounded_lru(monkeypatch):
    credentials.clear_tp_credential_cache()

    async def fake_read(collection: str, doc_id: str):
        return {"cookie_ciphertext": base64.b64encode(collection.encode()).decode("ascii")}

    monkeypatch.setattr(credentials, "read_document", fake_read)
    monkeypatch.setattr(credentials, "_decrypt_ciphertext_sync", lambda runner_id, ct: f"cookie-{runner_id}")

    async def scenario() -> None:
        for i in range(credentials.MAX_CACHED_RUNNERS + 40):
            assert await credentials.get_runner_tp_cookie(f"r{i}") == f"cookie-r{i}"

    asyncio.run(scenario())
    for cache in (credentials._doc_cache, credentials._decrypt_cache, credentials._runner_locks):
        assert len(cache) == credentials.MAX_CACHED_RUNNERS
    assert f"r{credentials.MAX_CACHED_RUNNERS + 39}" in credentials._doc_cache
    assert "r0" not in credentials._doc_cache and "r0" not in credentials._runner_locks
    credentials.clear_tp_credential_cache()


def test_held_runner_lock_is_not_evicted(monkeypatch):
    credentials.clear_tp_credential_cache()
    monkeypatch.setattr(credentials, "MAX_CACHED_RUNNERS", 2)

    async def scenario() -> None:
        held = credentials._runner_lock("held")
        async with held:
            for i in range(5):
                credentials._runner_lock(f"r{i}")
            assert credentials._runner_locks["held"] is held

    asyncio.run(scenario())
    credentials.clear_tp_credential_cache()
