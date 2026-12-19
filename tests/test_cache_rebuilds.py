"""Stats caches rebuilt off the event loop (Community.ready): built on a
worker thread, and never marked current for a game stored mid-build."""

import asyncio
import datetime
import sqlite3
import threading

from community import Community
from conftest import BASE, make_match
from models.config import GuildConfig
from services.rating import DuoCache
from services.storage import hash_replay


def _game(store, n):
    store.ingest(make_match(played_at=BASE + datetime.timedelta(hours=n)), hash_replay(bytes([n])))


def test_ready_builds_every_cache_off_the_event_loop(store):
    _game(store, 1)
    community = Community(None, GuildConfig(), store)
    threads = set()
    real = community.duos.records
    community.duos.records = lambda: threads.add(threading.get_ident()) or real()
    asyncio.run(community.ready())
    assert threads and threading.get_ident() not in threads
    built = community.ratings.book(), community.achievements.book(), community.units.units()
    assert all(b is not None for b in built)


def test_uploads_wait_only_for_ratings_and_achievements(store):
    _game(store, 1)
    community = Community(None, GuildConfig(), store)
    release = threading.Event()
    community.duos.records = lambda: release.wait(5)

    async def upload():
        await community.ready(everything=False)
        done = community._all_built
        release.set()
        await community.ready()
        return done

    assert asyncio.run(upload()) < store.change_count


def test_a_game_stored_mid_build_leaves_the_cache_stale(store):
    _game(store, 1)
    cache = DuoCache(store)
    real = store.all_matches

    def stored_during_build():
        games = real()
        _game(store, 2)  # lands after the build read its games
        return games

    store.all_matches = stored_during_build
    first = cache.records()
    store.all_matches = real
    assert cache.records() is not first


def test_other_threads_read_through_their_own_connection(store):
    """One connection shared by two threads handed each other's rows (a row
    from another query, mid-iteration); a worker thread's writes must fail
    loudly rather than land."""
    _game(store, 1)

    def on_a_worker():
        games = store.all_matches()
        try:
            store.record_map_version("abc", None)
        except sqlite3.OperationalError:
            return games, "refused"
        return games, "written"

    games, write = asyncio.run(asyncio.to_thread(on_a_worker))
    assert len(games) == 1 and write == "refused"
    assert store.all_matches()[0][0] == games[0][0]
