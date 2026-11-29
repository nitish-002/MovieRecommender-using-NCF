import asyncio
import json
from pathlib import Path
from typing import Dict, List, Optional

import httpx

from app.config import settings

TMDB_API_BASE = "https://api.themoviedb.org/3/movie"
TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p/w500"


class TMDBService:
    """Async TMDB poster lookup service with in-memory caching."""

    _tmdb_mapping: Dict[int, int] = {}
    _mapping_loaded: bool = False
    _poster_cache: Dict[int, Optional[str]] = {}
    _semaphore = asyncio.Semaphore(10)
    _client: Optional[httpx.AsyncClient] = None

    @classmethod
    def load_mapping(cls, force: bool = False) -> None:
        if cls._mapping_loaded and not force:
            return

        artifact_dir = Path(settings.model_artifacts_dir)
        mapping_path = artifact_dir / "tmdb_mapping.json"
        if not mapping_path.exists():
            pkg_artifacts = Path(__file__).resolve().parent.parent.parent / "model_artifacts"
            mapping_path = pkg_artifacts / "tmdb_mapping.json"

        if mapping_path.exists():
            with open(mapping_path, encoding="utf-8") as f:
                raw = json.load(f)
                cls._tmdb_mapping = {int(k): int(v) for k, v in raw.items()}
        cls._mapping_loaded = True

    @classmethod
    def _is_configured(cls) -> bool:
        return bool(settings.tmdb_read_access_token.strip() or settings.tmdb_api_key.strip())

    @classmethod
    def _get_client(cls) -> httpx.AsyncClient:
        if cls._client is None or cls._client.is_closed:
            cls._client = httpx.AsyncClient(timeout=4.0)
        return cls._client

    @classmethod
    async def close(cls) -> None:
        if cls._client is not None and not cls._client.is_closed:
            await cls._client.aclose()
            cls._client = None

    @classmethod
    async def get_poster_url(cls, movie_id: int) -> Optional[str]:
        if not cls._is_configured():
            return None

        if not cls._mapping_loaded:
            cls.load_mapping()

        if movie_id in cls._poster_cache:
            return cls._poster_cache[movie_id]

        tmdb_id = cls._tmdb_mapping.get(movie_id)
        if not tmdb_id:
            cls._poster_cache[movie_id] = None
            return None

        headers = {"Accept": "application/json"}
        params = {}
        token = settings.tmdb_read_access_token.strip()
        api_key = settings.tmdb_api_key.strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        elif api_key:
            params["api_key"] = api_key

        poster_url: Optional[str] = None
        try:
            async with cls._semaphore:
                client = cls._get_client()
                resp = await client.get(f"{TMDB_API_BASE}/{tmdb_id}", headers=headers, params=params)
                if resp.status_code == 200:
                    data = resp.json()
                    poster_path = data.get("poster_path")
                    if poster_path:
                        poster_url = f"{TMDB_IMAGE_BASE}{poster_path}"
        except Exception:
            # Fail silently and fall back to UI placeholder if TMDB is unreachable
            return None

        cls._poster_cache[movie_id] = poster_url
        return poster_url

    @classmethod
    async def enrich_movies(cls, movies: List[Dict]) -> List[Dict]:
        """Attach `poster_url` to a list of movie dicts concurrently."""
        if not movies or not cls._is_configured():
            return movies

        urls = await asyncio.gather(*(cls.get_poster_url(m["movie_id"]) for m in movies))
        for movie, url in zip(movies, urls):
            if url:
                movie["poster_url"] = url
        return movies
